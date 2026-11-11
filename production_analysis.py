from collections import defaultdict
from datetime import timedelta

from django.apps import apps
from django.db.models import Max, Min, Q, Sum


def _text(value):
    return str(value or "").strip()


def _number(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _aggregate():
    return {"qty": 0.0, "ie_hours": 0.0, "labor_hours": 0.0,
            "fob_weight": 0.0, "cmt_weight": 0.0, "fob_qty": 0.0, "cmt_qty": 0.0,
            "records": 0, "dates": set(), "styles": set(), "groups": set()}


def _add(item, row):
    season, customer, factory, group, style, ftystyle, prod_date, qty, wkie, labor, fob, cmt = row[:12]
    qty, wkie, labor, fob, cmt = map(_number, (qty, wkie, labor, fob, cmt))
    item["qty"] += qty
    if wkie > 0 and labor > 0:
        item["ie_hours"] += qty * wkie
        item["labor_hours"] += labor
    item["fob_weight"] += fob
    item["cmt_weight"] += cmt
    item["records"] += 1
    if prod_date:
        item["dates"].add(prod_date)
    if ftystyle:
        item["styles"].add(ftystyle)
    if group:
        item["groups"].add(group)


def _finish(item):
    labor = item["labor_hours"]
    qty = item["qty"]
    ttl_fob = item["fob_weight"]
    ttl_cmt = item["cmt_weight"]
    return {
        "QTY": round(qty),
        "IE_HOURS": round(item["ie_hours"]),
        "LABOR_HOURS": round(labor),
        "EFFICIENCY": round(item["ie_hours"] / labor * 100) if labor > 0 else None,
        "TTL_FOB": round(ttl_fob),
        "TTL_CMT": round(ttl_cmt),
        "AVG_FOB": round(ttl_fob / qty) if qty > 0 else None,
        "FOB_H": round(ttl_fob / labor) if labor > 0 else None,
        "AVG_CMT": round(ttl_cmt / qty) if qty > 0 else None,
        "CMT_H": round(ttl_cmt / labor) if labor > 0 else None,
        "RECORDS": item["records"],
        "PRODUCTION_DAYS": len(item["dates"]),
        "STYLE_COUNT": len(item["styles"]),
        "GROUP_COUNT": len(item["groups"]),
    }


def get_production_options():
    DialyFob = apps.get_model("pki", "DialyFob")
    Season = apps.get_model("pki", "Season")
    query = DialyFob.objects.filter(qty_int__gt=0)
    date_range = query.aggregate(min_date=Min("prod_date"), max_date=Max("prod_date"))
    min_date, max_date = date_range["min_date"], date_range["max_date"]
    # Initial date range is a single day: latest production date.
    default_start = max_date
    default_end = max_date
    active_seasons = Season.objects.filter(used_bool=True).order_by("name").values_list("name", flat=True)
    return {
        "factories": sorted(x for x in query.values_list("fty_text", flat=True).distinct() if _text(x)),
        "customers": sorted(x for x in query.values_list("CSTNAME", flat=True).distinct() if _text(x)),
        "seasons": list(active_seasons),
        "groups": sorted(x for x in query.values_list("group_text", flat=True).distinct() if _text(x)),
        "min_date": min_date.isoformat() if min_date else "",
        "max_date": max_date.isoformat() if max_date else "",
        "default_start": default_start.isoformat() if default_start else "",
        "default_end": default_end.isoformat() if default_end else "",
    }


def build_production_analysis(params):
    DialyFob = apps.get_model("pki", "DialyFob")
    options = get_production_options()
    base = DialyFob.objects.filter(qty_int__gt=0)
    start_date = _text(params.get("start_date")) or options["default_start"]
    end_date = _text(params.get("end_date")) or options["default_end"]
    factories = [x.upper() for x in params.getlist("factory") if _text(x)]
    customers = [x.upper() for x in params.getlist("customer") if _text(x)]
    seasons = [x.upper() for x in params.getlist("season") if _text(x)]
    groups = [x.upper() for x in params.getlist("group") if _text(x)]
    search = _text(params.get("search"))
    if start_date:
        base = base.filter(prod_date__gte=start_date)
    if end_date:
        base = base.filter(prod_date__lte=end_date)
    if factories:
        base = base.filter(fty_text__in=factories)
    if customers:
        base = base.filter(CSTNAME__in=customers)
    if seasons:
        base = base.filter(season_text__in=seasons)
    if groups:
        base = base.filter(group_text__in=groups)
    if search:
        base = base.filter(Q(style_text__icontains=search) | Q(ftystyle_text__icontains=search)
                           | Q(mpo_text__icontains=search) | Q(group_text__icontains=search))

    source = base.values_list(
        "season_text", "CSTNAME", "fty_text", "group_text", "style_text",
        "ftystyle_text", "prod_date", "qty_int", "wkie_float", "wkhour_float",
        "fob_float", "cmt_float", "Similar_text",
    ).iterator(chunk_size=5000)
    overall = _aggregate()
    by_factory, by_group, by_style, same_style = defaultdict(_aggregate), defaultdict(_aggregate), defaultdict(_aggregate), defaultdict(_aggregate)
    for row in source:
        season, customer, factory, group, style, ftystyle, prod_date = row[:7]
        factory, group = _text(factory).upper(), _text(group).upper()
        style, ftystyle, customer = _text(style).upper(), _text(ftystyle).upper(), _text(customer).upper()
        _add(overall, row)
        _add(by_factory[factory or "(BLANK)"], row)
        _add(by_group[(factory or "(BLANK)", group or "(BLANK)")], row)
        _add(by_style[(factory or "(BLANK)", customer, _text(season), style, ftystyle)], row)
        sample_style = _text(row[12]).upper()
        if sample_style and group:
            _add(same_style[(factory or "(BLANK)", sample_style, ftystyle, group)], row)

    # Lifetime active production days: distinct dates with QTY > 0, independent of report filters.
    style_active_dates = defaultdict(set)
    compare_active_dates = defaultdict(set)
    lifetime_rows = (DialyFob.objects.filter(qty_int__gt=0, prod_date__isnull=False)
                     .values_list("fty_text", "CSTNAME", "season_text", "style_text",
                                  "ftystyle_text", "Similar_text", "group_text", "prod_date")
                     .iterator(chunk_size=5000))
    for factory, customer, season, style, ftystyle, sample_style, group, prod_date in lifetime_rows:
        factory = _text(factory).upper() or "(BLANK)"
        customer = _text(customer).upper()
        season = _text(season)
        style = _text(style).upper()
        ftystyle = _text(ftystyle).upper()
        sample_style = _text(sample_style).upper()
        group = _text(group).upper()
        if ftystyle:
            style_active_dates[(factory, customer, season, style, ftystyle)].add(prod_date)
        if sample_style and group and ftystyle:
            compare_active_dates[(factory, sample_style, ftystyle, group)].add(prod_date)
    # Factory Performance uses all recorded factory labor hours in the date/factory
    # selection, including rows with zero production quantity.
    factory_labor_query = DialyFob.objects.all()
    if start_date:
        factory_labor_query = factory_labor_query.filter(prod_date__gte=start_date)
    if end_date:
        factory_labor_query = factory_labor_query.filter(prod_date__lte=end_date)
    if factories:
        factory_labor_query = factory_labor_query.filter(fty_text__in=factories)
    factory_labor = {}
    for row in factory_labor_query.values("fty_text").annotate(total_labor=Sum("wkhour_float")):
        name = _text(row["fty_text"]).upper() or "(BLANK)"
        factory_labor[name] = _number(row["total_labor"])

    factory_rows = []
    for name in set(by_factory) | set(factory_labor):
        item = by_factory.get(name, _aggregate())
        result = {"FACTORY": name, **_finish(item)}
        result["LABOR_HOURS"] = round(factory_labor.get(name, 0.0))
        result["FOB_H"] = (
            round(result["TTL_FOB"] / result["LABOR_HOURS"])
            if result["LABOR_HOURS"] > 0 else None
        )
        result["CMT_H"] = (
            round(result["TTL_CMT"] / result["LABOR_HOURS"])
            if result["LABOR_HOURS"] > 0 else None
        )
        result["EFFICIENCY"] = (
            round(result["IE_HOURS"] / result["LABOR_HOURS"] * 100)
            if result["LABOR_HOURS"] > 0 else None
        )
        factory_rows.append(result)
    factory_rows.sort(key=lambda x: x["QTY"], reverse=True)
    group_rows = [{"FACTORY": key[0], "GROUP": key[1], **_finish(item)} for key, item in by_group.items()]
    group_rows.sort(key=lambda x: (x["FACTORY"], -x["QTY"]))
    style_rows = []
    for k, item in by_style.items():
        result = {"FACTORY": k[0], "CUSTOMER": k[1], "SEASON": k[2],
                  "STYLE": k[3], "FACTORY_STYLE": k[4], **_finish(item)}
        result["PRODUCTION_DAYS"] = len(style_active_dates.get(k, ()))
        style_rows.append(result)
    style_rows.sort(key=lambda x: x["QTY"], reverse=True)
    # Keep only Sample Styles produced by at least two distinct GROUPs
    # within the same factory; a single-group style is not a comparison.
    sample_style_groups = defaultdict(set)
    for factory, sample_style, factory_style, group in same_style:
        sample_style_groups[(factory, sample_style)].add(group)

    compare_rows = [
        {"FACTORY": k[0], "SAMPLE_STYLE": k[1], "FACTORY_STYLE": k[2],
         "GROUP": k[3], **_finish(v),
         "PRODUCTION_DAYS": len(compare_active_dates.get(k, ())) }
        for k, v in same_style.items()
        if len(sample_style_groups[(k[0], k[1])]) >= 2
    ]
    compare_rows.sort(key=lambda x: (x["SAMPLE_STYLE"], x["FACTORY"], x["FACTORY_STYLE"], x["GROUP"]))
    return {
        "filters": {"start_date": start_date, "end_date": end_date},
        "summary": _finish(overall),
        "factory_rows": factory_rows, "group_rows": group_rows,
        "style_rows": style_rows[:1000], "same_style_rows": compare_rows[:1000],
        "counts": {"style": len(style_rows), "same_style": len(compare_rows)},
    }


def build_active_learning_matrix(params):
    """Build a D01-D20 matrix using the same continuous learning clock as Learning Curve."""
    DialyFob = apps.get_model("pki", "DialyFob")
    mpo_eligible = Q(mpo_text__isnull=True) | ~Q(mpo_text__iendswith="S")

    # Calculate learning dates across all history, independently of report filters.
    history = (DialyFob.objects.filter(qty_int__gt=0).filter(mpo_eligible)
               .values_list("fty_text", "group_text", "ftystyle_text", "prod_date")
               .order_by("prod_date"))
    identity_dates = defaultdict(set)
    for factory, group, ftystyle, prod_date in history.iterator(chunk_size=5000):
        identity = (_text(factory).upper(), _text(group).upper(), _text(ftystyle).upper())
        if prod_date and all(identity):
            identity_dates[identity].add(prod_date)

    # Use the median historical IE per style identity; DialyFob.wkie_float is hours/piece.
    ie_values = defaultdict(list)
    ie_history = (DialyFob.objects.filter(qty_int__gt=0).filter(mpo_eligible)
                  .values_list("fty_text", "group_text", "ftystyle_text", "wkie_float")
                  .iterator(chunk_size=5000))
    for factory, group, ftystyle, wkie in ie_history:
        identity = (_text(factory).upper(), _text(group).upper(), _text(ftystyle).upper())
        ie_hours = _number(wkie)
        if all(identity) and ie_hours > 0:
            ie_values[identity].append(ie_hours * 3600)
    style_ie = {}
    for identity, values in ie_values.items():
        values.sort()
        mid = len(values) // 2
        style_ie[identity] = round(values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2)

    date_numbers = {}
    for identity, dates in identity_dates.items():
        for day_no, prod_date in enumerate(sorted(dates), start=1):
            if day_no <= 20:
                date_numbers[identity + (prod_date,)] = day_no

    # Filters select which identities appear in the matrix. Once selected,
    # show their complete D01-D20 history, including dates outside the filter range.
    selected = DialyFob.objects.filter(qty_int__gt=0).filter(mpo_eligible)
    start_date = _text(params.get("start_date"))
    end_date = _text(params.get("end_date"))
    factories = [x.upper() for x in params.getlist("factory") if _text(x)]
    customers = [x.upper() for x in params.getlist("customer") if _text(x)]
    seasons = [x.upper() for x in params.getlist("season") if _text(x)]
    groups = [x.upper() for x in params.getlist("group") if _text(x)]
    search = _text(params.get("search"))
    if start_date:
        selected = selected.filter(prod_date__gte=start_date)
    if end_date:
        selected = selected.filter(prod_date__lte=end_date)
    if factories:
        selected = selected.filter(fty_text__in=factories)
    if customers:
        selected = selected.filter(CSTNAME__in=customers)
    if seasons:
        selected = selected.filter(season_text__in=seasons)
    if groups:
        selected = selected.filter(group_text__in=groups)
    if search:
        selected = selected.filter(Q(style_text__icontains=search) | Q(ftystyle_text__icontains=search)
                                   | Q(mpo_text__icontains=search) | Q(group_text__icontains=search))

    # Keep only identities whose latest selected-range production day is D01-D20.
    selected_dates = defaultdict(set)
    for factory, group, ftystyle, prod_date in selected.values_list(
        "fty_text", "group_text", "ftystyle_text", "prod_date"
    ).distinct().iterator(chunk_size=5000):
        identity = (_text(factory).upper(), _text(group).upper(), _text(ftystyle).upper())
        if all(identity) and prod_date:
            selected_dates[identity].add(prod_date)

    selected_identities = set()
    selected_learning_days = {}
    for identity, dates_in_filter in selected_dates.items():
        all_dates = sorted(identity_dates.get(identity, ()))
        latest_learning_day = max(
            (day_no for day_no, prod_date in enumerate(all_dates, start=1)
             if prod_date in dates_in_filter),
            default=0,
        )
        # Only identities whose latest in-filter production date is within D01-D20
        # are eligible. Keep the actual learning-day number for display.
        if 1 <= latest_learning_day <= 20:
            selected_identities.add(identity)
            selected_learning_days[identity] = latest_learning_day

    matrix = defaultdict(lambda: defaultdict(lambda: {"qty": 0.0, "ie": 0.0, "labor": 0.0}))
    if selected_identities:
        selected_factories = {key[0] for key in selected_identities}
        history_rows = (DialyFob.objects.filter(qty_int__gt=0).filter(mpo_eligible)
                        .filter(fty_text__in=selected_factories)
                        .values_list("fty_text", "group_text", "ftystyle_text",
                                     "prod_date", "qty_int", "wkie_float", "wkhour_float")
                        .iterator(chunk_size=5000))
        for factory, group, ftystyle, prod_date, qty, wkie, labor in history_rows:
            identity = (_text(factory).upper(), _text(group).upper(), _text(ftystyle).upper())
            if identity not in selected_identities or not prod_date:
                continue
            day_no = date_numbers.get(identity + (prod_date,))
            if not day_no:
                continue
            qty, wkie, labor = map(_number, (qty, wkie, labor))
            cell = matrix[identity][day_no]
            cell["qty"] += qty
            if wkie > 0 and labor > 0:
                cell["ie"] += qty * wkie
                cell["labor"] += labor

    result = []
    for key, days in matrix.items():
        factory, group, ftystyle = key
        total_qty = sum(x["qty"] for x in days.values())
        total_ie = sum(x["ie"] for x in days.values())
        total_labor = sum(x["labor"] for x in days.values())
        row = {
            "FACTORY": factory, "GROUP": group,
            "FACTORY_STYLE": ftystyle,
            "LEARNING_DAY": selected_learning_days.get(key, 0),
            "QTY": round(total_qty),
            "STYLE_IE": style_ie.get(key), "LABOR_HOURS": round(total_labor),
            "EFFICIENCY": round(total_ie / total_labor * 100) if total_labor > 0 else None,
            "DAYS": {},
        }
        for day_no, cell in days.items():
            row["DAYS"][f"D{day_no:02d}"] = {
                "QTY": round(cell["qty"]),
                "EFFICIENCY": round(cell["ie"] / cell["labor"] * 100)
                if cell["labor"] > 0 else None,
            }
        result.append(row)
    result.sort(key=lambda x: (x["FACTORY"], x["GROUP"], x["FACTORY_STYLE"]))
    return {"days": [f"D{i:02d}" for i in range(1, 21)], "rows": result, "total": len(result)}
