import csv
from collections import defaultdict
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


SEASONS = ("SP26", "SU26", "FA26", "HO26")

# Rank each distinct production date for each season/customer/factory/group/style.
# Keep the first three production days separate to expose the initial learning curve.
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


def add_total(total, prod_date, qty, ie_hours, labor_hours):
    total["qty"] += qty
    total["ie_hours"] += ie_hours
    total["labor_hours"] += labor_hours
    total["observations"] += 1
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
        "Build a separate D01-based seasonal GROUP learning curve. "
        "Read-only database operation; exports CSV reports."
    )

    def handle(self, *args, **options):
        DialyFob = apps.get_model("pki", "DialyFob")

        self.stdout.write("Loading DialyFob production records...")

        qs = (
            DialyFob.objects
            .filter(
                season_text__in=SEASONS,
                qty_int__gt=0,
                wkie_float__gt=0,
                wkhour_float__gt=0,
            )
            .values_list(
                "season_text",
                "CSTNAME",
                "fty_text",
                "group_text",
                "style_text",
                "prod_date",
                "qty_int",
                "wkie_float",
                "wkhour_float",
            )
            .order_by(
                "season_text",
                "CSTNAME",
                "fty_text",
                "group_text",
                "style_text",
                "prod_date",
            )
        )

        daily_data = defaultdict(list)
        record_count = 0

        for row in qs.iterator(chunk_size=5000):
            (
                season, customer, factory, group, style,
                prod_date, qty, wkie, labor_hours,
            ) = row

            if not prod_date:
                continue

            season = clean(season)
            customer = clean(customer)
            factory = clean(factory)
            group = clean(group)
            style = clean(style)

            if not all([season, factory, group, style]):
                continue

            qty = float(qty or 0)
            wkie = float(wkie or 0)
            labor_hours = float(labor_hours or 0)

            if qty <= 0 or wkie <= 0 or labor_hours <= 0:
                continue

            key = (season, customer, factory, group, style)
            daily_data[key].append({
                "prod_date": prod_date,
                "qty": qty,
                "ie_hours": qty * wkie,
                "labor_hours": labor_hours,
            })
            record_count += 1

        if not daily_data:
            raise CommandError(
                "No valid DialyFob records found for SP26, SU26, FA26 and HO26."
            )

        self.stdout.write(f"Loaded {record_count:,} production records.")

        style_totals = defaultdict(new_total)
        group_totals = defaultdict(new_total)

        for key, records in daily_data.items():
            season, customer, factory, group, style = key
            production_dates = sorted({r["prod_date"] for r in records})
            date_number = {
                date: index for index, date in enumerate(production_dates, 1)
            }

            for record in records:
                stage = get_stage(date_number[record["prod_date"]])
                if not stage:
                    continue

                style_key = (
                    season, customer, factory, group, style, stage
                )
                group_key = (
                    season, customer, factory, group, stage
                )

                values = (
                    record["prod_date"],
                    record["qty"],
                    record["ie_hours"],
                    record["labor_hours"],
                )
                add_total(style_totals[style_key], *values)
                add_total(group_totals[group_key], *values)

        style_rows = []
        for key, total in style_totals.items():
            season, customer, factory, group, style, stage = key
            style_rows.append({
                "SEASON": season,
                "CUSTOMER": customer,
                "FACTORY": factory,
                "GROUP": group,
                "STYLE": style,
                "LEARNING_STAGE": stage,
                "QTY": round(total["qty"], 2),
                "IE_HOURS": round(total["ie_hours"], 4),
                "LABOR_HOURS": round(total["labor_hours"], 4),
                "EFFICIENCY": round(efficiency(total), 2),
                "OBSERVATIONS": total["observations"],
                "PRODUCTION_DAYS": len(total["production_dates"]),
            })

        style_rows.sort(key=lambda r: (
            r["SEASON"], r["CUSTOMER"], r["FACTORY"],
            r["GROUP"], r["STYLE"],
            next(i for i, stage in enumerate(LEARNING_STAGES)
                 if stage[0] == r["LEARNING_STAGE"]),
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
            next(i for i, stage in enumerate(LEARNING_STAGES)
                 if stage[0] == r["LEARNING_STAGE"]),
        ))

        report_dir = Path(settings.BASE_DIR) / "reports"
        style_file = report_dir / "Season_Group_Style_Learning_Curve_D01.csv"
        group_file = report_dir / "Season_Group_Learning_Curve_D01.csv"

        fields = [
            "SEASON", "CUSTOMER", "FACTORY", "GROUP",
            "LEARNING_STAGE", "QTY", "IE_HOURS", "LABOR_HOURS",
            "EFFICIENCY", "OBSERVATIONS", "PRODUCTION_DAYS",
        ]
        write_csv(
            style_file,
            [
                "SEASON", "CUSTOMER", "FACTORY", "GROUP", "STYLE",
                "LEARNING_STAGE", "QTY", "IE_HOURS", "LABOR_HOURS",
                "EFFICIENCY", "OBSERVATIONS", "PRODUCTION_DAYS",
            ],
            style_rows,
        )
        write_csv(group_file, fields, group_rows)

        self.stdout.write(self.style.SUCCESS(
            "=== D01-BASED LEARNING CURVE COMPLETED ==="
        ))
        self.stdout.write(f"Source records: {record_count:,}")
        self.stdout.write(f"Style-level rows: {len(style_rows):,}")
        self.stdout.write(f"GROUP-level rows: {len(group_rows):,}")
        self.stdout.write(f"Output: {style_file}")
        self.stdout.write(f"Output: {group_file}")
        self.stdout.write(
            "Production database was read only; no records were changed."
        )
