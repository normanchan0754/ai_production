from collections import defaultdict
from statistics import median

from django.apps import apps
from django.db.models import Q


SEASON_ORDER = {"HO": 0, "FA": 1, "SU": 2, "SP": 3}
LEARNING_STAGES = (
    ("D01", 1, 1),
    ("D02", 2, 2),
    ("D03", 3, 3),
    ("D04-05", 4, 5),
    ("D06-10", 6, 10),
    ("D11-20", 11, 20),
    ("D21+", 21, 999999),
)
IE_BANDS = ("IE1", "IE2", "IE3", "IE4", "IE5", "IE_UNCLASSIFIED")
GROUP_BY_FIELDS = {
    "customer": ("CUSTOMER", "Customer"),
    "season": ("SEASON", "Season"),
    "ie_band": ("IE_BAND", "IE BAND"),
    "style_type": ("STYLE_TYPE", "Style Type"),
    "style_number": ("FTYSTYLE", "Factory Style"),
    "group": ("GROUP", "GROUP"),
    "style": ("STYLE", "STYLE"),
}


def _clean(value):
    return str(value or "").strip()


def _season_sort_key(value):
    """Newest year first; within a year HO, FA, SU, SP."""
    season = _clean(value).upper()
    prefix, year = season[:2], season[2:]
    return (int(year), -SEASON_ORDER[prefix])


def _is_report_season(value):
    season = _clean(value).upper()
    return len(season) == 4 and season[:2] in SEASON_ORDER and season[2:].isdigit()


def _ie_band(seconds):
    if seconds <= 3600:
        return "IE1"
    if seconds <= 5400:
        return "IE2"
    if seconds <= 7200:
        return "IE3"
    if seconds <= 9000:
        return "IE4"
    return "IE5"


def _stage(day_no):
    for name, start, end in LEARNING_STAGES:
        if start <= day_no <= end:
            return name
    return None


def get_filter_options():
    Factory = apps.get_model("pki", "Factory")
    Customer = apps.get_model("pki", "Customer")
    Season = apps.get_model("pki", "Season")
    Styletype = apps.get_model("pki", "Styletype")
    DialyFob = apps.get_model("pki", "DialyFob")

    return {
        "factories": list(Factory.objects.filter(used_bool=True).order_by("name")
                          .values_list("name", flat=True)),
        "customers": list(Customer.objects.filter(used_bool=True).order_by("name")
                          .values_list("name", flat=True)),
        "seasons": sorted(
            [name for name in Season.objects.filter(used_bool=True)
             .values_list("name", flat=True) if _is_report_season(name)],
            key=_season_sort_key, reverse=True,
        ),
        "style_numbers": list(
            DialyFob.objects.exclude(ftystyle_text__isnull=True)
            .exclude(ftystyle_text="").order_by("ftystyle_text")
            .values_list("ftystyle_text", flat=True).distinct()
        ),
        "ie_bands": list(IE_BANDS),
        "style_types": list(Styletype.objects.order_by("name")
                            .values_list("name", flat=True)) + ["未分類", "MULTIPLE"],
    }


def build_learning_curve(params):
    """Read-only D01 learning curve; learning identity stays factory/group/ftystyle."""
    DialyFob = apps.get_model("pki", "DialyFob")
    StyleERP = apps.get_model("pki", "Style_fty_ERP")

    factories = params.getlist("factory")
    customers = params.getlist("customer")
    seasons = params.getlist("season")
    ie_bands = params.getlist("ie_band")
    style_types = params.getlist("style_type")
    style_numbers = params.getlist("style_number")
    learning_days = params.getlist("learning_day")
    search = _clean(params.get("search")).casefold()
    group_by = [x for x in params.getlist("group_by") if x in GROUP_BY_FIELDS]

    # ERP style type mapping: DialyFob.fty_text corresponds to
    # Style_fty_ERP.factoryname_text (not ftyarea_text).
    style_type_map = defaultdict(set)
    erp_rows = StyleERP.objects.values_list(
        "season_text", "factoryname_text", "style_text", "style_type_text"
    ).iterator(chunk_size=5000)
    for season, factory, style, style_type in erp_rows:
        key = (_clean(season).upper(), _clean(factory).upper(), _clean(style).upper())
        if all(key) and _clean(style_type):
            style_type_map[key].add(_clean(style_type))

    # Resolve ambiguous ERP mappings without multiplying production quantities.
    def resolve_style_type(season, factory, style):
        values = style_type_map.get((season, factory, style), set())
        if len(values) == 1:
            return next(iter(values))
        if len(values) > 1:
            return "MULTIPLE"
        return "未分類"

    mpo_eligible = Q(mpo_text__isnull=True) | ~Q(mpo_text__iendswith="S")
    source = (
        DialyFob.objects.filter(qty_int__gt=0).filter(mpo_eligible)
        .values_list(
            "season_text", "CSTNAME", "fty_text", "group_text", "style_text",
            "ftystyle_text", "prod_date", "qty_int", "wkie_float", "wkhour_float",
        ).order_by("prod_date")
    )

    learning_dates = defaultdict(set)
    identity_ie_values = defaultdict(list)
    report_daily = defaultdict(lambda: {
        "qty": 0.0, "ie_hours": 0.0, "labor_hours": 0.0, "observations": 0,
    })

    for row in source.iterator(chunk_size=5000):
        season, customer, factory, group, style, ftystyle, prod_date, qty, wkie, labor = row
        if not prod_date:
            continue
        season = _clean(season).upper()
        customer = _clean(customer).upper()
        factory = _clean(factory).upper()
        group = _clean(group).upper()
        style = _clean(style).upper()
        ftystyle = _clean(ftystyle).upper()
        try:
            qty = float(qty or 0)
            wkie = float(wkie or 0)
            labor = float(labor or 0)
        except (TypeError, ValueError):
            continue
        if qty <= 0 or not all((factory, group, ftystyle)):
            continue

        identity = (factory, group, ftystyle)
        learning_dates[identity].add(prod_date)
        if wkie > 0:
            identity_ie_values[identity].append(wkie * 3600)

        if not _is_report_season(season) or not style:
            continue

        style_type = resolve_style_type(season, factory, style)
        key = (season, customer, factory, group, style, ftystyle, prod_date, style_type)
        item = report_daily[key]
        item["qty"] += qty
        item["observations"] += 1
        if wkie > 0 and labor > 0:
            item["ie_hours"] += qty * wkie
            item["labor_hours"] += labor

    identity_ie = {
        key: median(values) for key, values in identity_ie_values.items() if values
    }
    identity_band = {key: _ie_band(value) for key, value in identity_ie.items()}

    date_number = {}
    for identity, dates in learning_dates.items():
        for day_no, prod_date in enumerate(sorted(dates), start=1):
            date_number[identity + (prod_date,)] = day_no

    # Apply filters to style-level daily rows only after the historical D01 clock
    # and identity-level median IE bands have been calculated.
    totals = defaultdict(lambda: {
        "qty": 0.0, "ie_hours": 0.0, "labor_hours": 0.0,
        "observations": 0, "identities": set(), "identity_dates": set(),
    })

    for key, item in report_daily.items():
        season, customer, factory, group, style, ftystyle, prod_date, style_type = key
        identity = (factory, group, ftystyle)
        day_no = date_number.get(identity + (prod_date,))
        stage = _stage(day_no) if day_no else None
        if not stage:
            continue
        if learning_days and stage not in learning_days:
            continue
        band = identity_band.get(identity, "IE_UNCLASSIFIED")

        if factories and factory not in factories:
            continue
        if customers and customer not in [x.upper() for x in customers]:
            continue
        if seasons and season not in [x.upper() for x in seasons]:
            continue
        if ie_bands and band not in ie_bands:
            continue
        if style_types and style_type not in style_types:
            continue
        if style_numbers and ftystyle not in [x.upper() for x in style_numbers]:
            continue
        if search:
            haystack = " ".join((factory, group, style, ftystyle, customer, style_type)).casefold()
            if search not in haystack:
                continue

        dimension_values = {
            "CUSTOMER": customer,
            "SEASON": season,
            "IE_BAND": band,
            "STYLE_TYPE": style_type,
            "FTYSTYLE": ftystyle,
            "GROUP": group,
            "STYLE": style,
        }
        dimensions = tuple(dimension_values[GROUP_BY_FIELDS[name][0]] for name in group_by)
        total_key = (factory, stage) + dimensions
        total = totals[total_key]
        total["qty"] += item["qty"]
        total["ie_hours"] += item["ie_hours"]
        total["labor_hours"] += item["labor_hours"]
        total["observations"] += item["observations"]
        total["identities"].add(identity)
        total["identity_dates"].add((identity, prod_date))

    columns = [
        {"field": "FACTORY", "title": "Factory"},
        {"field": "LEARNING_STAGE", "title": "Learning Day"},
    ]
    columns.extend(
        {"field": GROUP_BY_FIELDS[name][0], "title": GROUP_BY_FIELDS[name][1]}
        for name in group_by
    )
    columns.extend([
        {"field": "STYLE_COUNT", "title": "Style Count"},
        {"field": "QTY", "title": "Quantity"},
        {"field": "IE_HOURS", "title": "IE Hours"},
        {"field": "LABOR_HOURS", "title": "Labor Hours"},
        {"field": "EFFICIENCY", "title": "Efficiency"},
        {"field": "OBSERVATIONS", "title": "Records"},
        {"field": "PRODUCTION_DAYS", "title": "Production Days"},
    ])

    rows = []
    for key, total in totals.items():
        factory, stage, *dimension_values = key
        row = {"FACTORY": factory, "LEARNING_STAGE": stage}
        for index, name in enumerate(group_by):
            row[GROUP_BY_FIELDS[name][0]] = dimension_values[index]
        row.update({
            "STYLE_COUNT": len(total["identities"]),
            "QTY": round(total["qty"], 2),
            "IE_HOURS": round(total["ie_hours"], 4),
            "LABOR_HOURS": round(total["labor_hours"], 4),
            "EFFICIENCY": round(
                total["ie_hours"] / total["labor_hours"] * 100, 2
            ) if total["labor_hours"] > 0 else 0,
            "OBSERVATIONS": total["observations"],
            "PRODUCTION_DAYS": len(total["identity_dates"]),
        })
        rows.append(row)

    stage_order = {item[0]: index for index, item in enumerate(LEARNING_STAGES)}
    rows.sort(key=lambda row: (
        row["FACTORY"], row.get("GROUP", ""), stage_order[row["LEARNING_STAGE"]],
        *[str(row.get(GROUP_BY_FIELDS[name][0], "")) for name in group_by],
    ))
    return {"columns": columns, "rows": rows, "total": len(rows)}
