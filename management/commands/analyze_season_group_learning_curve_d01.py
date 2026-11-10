import csv
from collections import defaultdict
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q


SEASONS = ("SP26", "SU26", "FA26", "HO26")

# D01 onward: each distinct production date is one learning day.
LEARNING_STAGES = (
    ("D01", 1, 1),
    ("D02", 2, 2),
    ("D03", 3, 3),
    ("D04-05", 4, 5),
    ("D06-10", 6, 10),
    ("D11-20", 11, 20),
    ("D21+", 21, 999999),
)


def clean(value):
    return str(value or "").strip()


def get_stage(day_no):
    for name, start, end in LEARNING_STAGES:
        if start <= day_no <= end:
            return name
    return None


def new_total():
    return {
        "qty": 0.0,
        "ie_hours": 0.0,
        "labor_hours": 0.0,
        "observations": 0,
        "production_dates": set(),
    }


def add_total(total, prod_date, qty, ie_hours, labor_hours, observations=1):
    total["qty"] += qty
    total["ie_hours"] += ie_hours
    total["labor_hours"] += labor_hours
    total["observations"] += observations
    total["production_dates"].add(prod_date)


def efficiency(total):
    if total["labor_hours"] <= 0:
        return 0.0
    return total["ie_hours"] / total["labor_hours"] * 100


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


class Command(BaseCommand):
    help = (
        "Build D01-based seasonal GROUP learning curves by FACTORY + GROUP "
        "+ FTYSTYLE. Read-only database operation; exports CSV reports."
    )

    def handle(self, *args, **options):
        DialyFob = apps.get_model("pki", "DialyFob")

        self.stdout.write("Loading DialyFob production records...")

        # Keep blank MPO values; exclude only records whose MPO ends in S.
        mpo_eligible = Q(mpo_text__isnull=True) | ~Q(mpo_text__iendswith="S")
        qs = (
            DialyFob.objects
            .filter(
                season_text__in=SEASONS,
                qty_int__gt=0,
            )
            .filter(mpo_eligible)
            .values_list(
                "season_text",
                "CSTNAME",
                "fty_text",
                "group_text",
                "style_text",
                "ftystyle_text",
                "prod_date",
                "qty_int",
                "wkie_float",
                "wkhour_float",
            )
            .order_by("prod_date")
        )

        # The learning clock spans the four selected seasons continuously.
        # Invalid IE/hour rows still count as production days when QTY is positive.
        learning_dates = defaultdict(set)

        # Report metrics use the same four seasons.
        # Grain: season/customer/factory/group/style/ftystyle/date.
        report_daily = defaultdict(lambda: {
            "qty": 0.0,
            "ie_hours": 0.0,
            "labor_hours": 0.0,
            "observations": 0,
        })
        style_start_dates = {}
        source_rows = 0
        eligible_report_rows = 0

        for row in qs.iterator(chunk_size=5000):
            (
                season, customer, factory, group, style, ftystyle,
                prod_date, qty, wkie, labor_hours,
            ) = row

            if not prod_date:
                continue

            season = clean(season).upper()
            customer = clean(customer)
            factory = clean(factory).upper()
            group = clean(group).upper()
            style = clean(style).upper()
            ftystyle = clean(ftystyle).upper()

            try:
                qty = float(qty or 0)
                wkie = float(wkie or 0)
                labor_hours = float(labor_hours or 0)
            except (TypeError, ValueError):
                continue

            if qty <= 0 or not all((factory, group, ftystyle)):
                continue

            source_rows += 1
            learning_key = (factory, group, ftystyle)
            learning_dates[learning_key].add(prod_date)

            if season not in SEASONS or not style:
                continue

            eligible_report_rows += 1
            style_period_key = (season, factory, group, style)
            old_start = style_start_dates.get(style_period_key)
            if old_start is None or prod_date < old_start:
                style_start_dates[style_period_key] = prod_date

            report_key = (
                season, customer, factory, group, style, ftystyle, prod_date
            )
            item = report_daily[report_key]
            item["qty"] += qty
            item["observations"] += 1

            # Keep numerator and denominator consistent: both are added
            # only for source records with valid IE and labor-hour values.
            if wkie > 0 and labor_hours > 0:
                item["ie_hours"] += qty * wkie
                item["labor_hours"] += labor_hours

        if not report_daily:
            raise CommandError(
                "No eligible DialyFob records found for SP26, SU26, FA26 "
                "and HO26 after excluding MPO values ending in S."
            )

        self.stdout.write(f"Historical production records: {source_rows:,}")
        self.stdout.write(f"Target-season source records: {eligible_report_rows:,}")
        self.stdout.write(f"Learning identities: {len(learning_dates):,}")

        # Assign D01, D02... across seasons for each FACTORY + GROUP + FTYSTYLE.
        date_numbers = {}
        for key, dates in learning_dates.items():
            for day_no, prod_date in enumerate(sorted(dates), start=1):
                date_numbers[key + (prod_date,)] = day_no

        style_totals = defaultdict(new_total)
        group_totals = defaultdict(new_total)

        for key, item in report_daily.items():
            season, customer, factory, group, style, ftystyle, prod_date = key
            day_no = date_numbers.get((factory, group, ftystyle, prod_date))
            if day_no is None:
                continue

            stage = get_stage(day_no)
            if not stage:
                continue

            style_key = (
                season, customer, factory, group, style, ftystyle, stage
            )
            group_key = (season, customer, factory, group, stage)

            values = (
                prod_date,
                item["qty"],
                item["ie_hours"],
                item["labor_hours"],
                item["observations"],
            )
            add_total(style_totals[style_key], *values)
            add_total(group_totals[group_key], *values)

        stage_order = {stage[0]: index for index, stage in enumerate(LEARNING_STAGES)}

        style_rows = []
        for key, total in style_totals.items():
            season, customer, factory, group, style, ftystyle, stage = key
            style_rows.append({
                "SEASON": season,
                "CUSTOMER": customer,
                "FACTORY": factory,
                "GROUP": group,
                "STYLE": style,
                "FTYSTYLE": ftystyle,
                "SEASON_STYLE_START_DATE": style_start_dates.get(
                    (season, factory, group, style), ""
                ),
                "LEARNING_STAGE": stage,
                "QTY": round(total["qty"], 2),
                "IE_HOURS": round(total["ie_hours"], 4),
                "LABOR_HOURS": round(total["labor_hours"], 4),
                "EFFICIENCY": round(efficiency(total), 2),
                "OBSERVATIONS": total["observations"],
                "PRODUCTION_DAYS": len(total["production_dates"]),
            })

        style_rows.sort(key=lambda r: (
            r["SEASON"], r["CUSTOMER"], r["FACTORY"], r["GROUP"],
            r["STYLE"], r["FTYSTYLE"], stage_order[r["LEARNING_STAGE"]],
        ))

        group_rows = []
        for key, total in group_totals.items():
            season, customer, factory, group, stage = key
            group_rows.append({
                "SEASON": season,
                "CUSTOMER": customer,
                "FACTORY": factory,
                "GROUP": group,
                "LEARNING_STAGE": stage,
                "QTY": round(total["qty"], 2),
                "IE_HOURS": round(total["ie_hours"], 4),
                "LABOR_HOURS": round(total["labor_hours"], 4),
                "EFFICIENCY": round(efficiency(total), 2),
                "OBSERVATIONS": total["observations"],
                "PRODUCTION_DAYS": len(total["production_dates"]),
            })

        group_rows.sort(key=lambda r: (
            r["SEASON"], r["CUSTOMER"], r["FACTORY"], r["GROUP"],
            stage_order[r["LEARNING_STAGE"]],
        ))

        report_dir = Path(settings.BASE_DIR) / "reports"
        style_file = report_dir / "Season_Group_Style_Learning_Curve_D01.csv"
        group_file = report_dir / "Season_Group_Learning_Curve_D01.csv"

        group_fields = [
            "SEASON", "CUSTOMER", "FACTORY", "GROUP",
            "LEARNING_STAGE", "QTY", "IE_HOURS", "LABOR_HOURS",
            "EFFICIENCY", "OBSERVATIONS", "PRODUCTION_DAYS",
        ]
        style_fields = [
            "SEASON", "CUSTOMER", "FACTORY", "GROUP", "STYLE", "FTYSTYLE",
            "SEASON_STYLE_START_DATE", "LEARNING_STAGE", "QTY", "IE_HOURS",
            "LABOR_HOURS", "EFFICIENCY", "OBSERVATIONS", "PRODUCTION_DAYS",
        ]

        write_csv(style_file, style_fields, style_rows)
        write_csv(group_file, group_fields, group_rows)

        self.stdout.write(self.style.SUCCESS(
            "=== D01-BASED LEARNING CURVE COMPLETED ==="
        ))
        self.stdout.write(
            "Learning key: FACTORY + GROUP + FTYSTYLE; continuous across seasons."
        )
        self.stdout.write(
            "Report seasons: SP26, SU26, FA26, HO26; "
            "each SEASON + FACTORY + GROUP + STYLE has its own start date."
        )
        self.stdout.write("Excluded records: MPO ending in S (case-insensitive).")
        self.stdout.write(
            "Learning day counts every positive-QTY production date within "
            "SP26/SU26/FA26/HO26, even when IE or labor hours are invalid."
        )
        self.stdout.write(
            "Efficiency: SUM(QTY * WIE) / SUM(valid labor hours) * 100; "
            "efficiency is not capped at 100%."
        )
        self.stdout.write(f"Style-level rows: {len(style_rows):,}")
        self.stdout.write(f"GROUP-level rows: {len(group_rows):,}")
        self.stdout.write(f"Output: {style_file}")
        self.stdout.write(f"Output: {group_file}")
        self.stdout.write(
            "Production database was read only; no records were changed."
        )
