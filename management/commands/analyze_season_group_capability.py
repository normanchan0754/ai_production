import csv
from collections import defaultdict
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


SEASONS = ("SP26", "SU26", "FA26", "HO26")

CAPABILITY_STAGES = (
    ("D01-03", 1, 3),
    ("D04-10", 4, 10),
    ("D11-20", 11, 20),
    ("D21+", 21, 999999),
)

LEARNING_STAGES = (
    ("D03-05", 3, 5),
    ("D06-10", 6, 10),
    ("D11-20", 11, 20),
    ("D21+", 21, 999999),
)


def clean(value):
    return str(value or "").strip()


def get_stage(day_no, stages):
    for name, start, end in stages:
        if start <= day_no <= end:
            return name
    return None


def new_total():
    return {"qty": 0.0, "ie_hours": 0.0, "labor_hours": 0.0, "observations": 0}


def add_total(total, qty, ie_hours, labor_hours):
    total["qty"] += qty
    total["ie_hours"] += ie_hours
    total["labor_hours"] += labor_hours
    total["observations"] += 1


def efficiency(total):
    if total["labor_hours"] <= 0:
        return 0
    return total["ie_hours"] / total["labor_hours"] * 100


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


class Command(BaseCommand):
    help = (
        "Analyze historical seasonal GROUP capability and learning curve. "
        "Read-only database operation; exports CSV reports."
    )

    def handle(self, *args, **options):
        DialyFob = apps.get_model("pki", "DialyFob")
        Style_fty = apps.get_model("pki", "Style_fty")

        self.stdout.write("Loading style information...")

        # Style_fty has no ftystyle_text field.
        # Factory style number is read from DialyFob.ftystyle_text.
        style_map = {}
        style_rows = Style_fty.objects.values_list(
            "season_text_id",
            "style_text",
            "style_type_text_id",
        )
        for season, style, style_type in style_rows:
            style_map[(clean(season), clean(style))] = {
                "style_type": clean(style_type),
            }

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
                "ftystyle_text",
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
                season, customer, factory, group, style, factory_style,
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

            info = style_map.get((season, style), {})
            key = (season, customer, factory, group, style)

            daily_data[key].append({
                "prod_date": prod_date,
                "qty": qty,
                "ie_hours": qty * wkie,
                "labor_hours": labor_hours,
                "factory_style": clean(factory_style),
                "style_type": info.get("style_type", ""),
            })
            record_count += 1

        if not daily_data:
            raise CommandError(
                "No valid DialyFob records found for SP26, SU26, FA26 and HO26."
            )

        self.stdout.write(f"Loaded {record_count:,} production records.")

        style_stage_totals = defaultdict(new_total)
        group_learning_totals = defaultdict(new_total)
        style_learning_totals = defaultdict(new_total)
        style_overall_totals = defaultdict(new_total)
        style_info_map = {}

        for key, records in daily_data.items():
            season, customer, factory, group, style = key
            records.sort(key=lambda x: x["prod_date"])
            production_dates = sorted({r["prod_date"] for r in records})
            date_number = {
                date: index for index, date in enumerate(production_dates, 1)
            }

            for r in records:
                day_no = date_number[r["prod_date"]]
                common_key = (season, customer, factory, group, style)
                style_info_map[common_key] = {
                    "factory_style": r["factory_style"],
                    "style_type": r["style_type"],
                }

                add_total(
                    style_overall_totals[common_key],
                    r["qty"], r["ie_hours"], r["labor_hours"],
                )

                capability_stage = get_stage(day_no, CAPABILITY_STAGES)
                if capability_stage:
                    add_total(
                        style_stage_totals[common_key + (capability_stage,)],
                        r["qty"], r["ie_hours"], r["labor_hours"],
                    )

                learning_stage = get_stage(day_no, LEARNING_STAGES)
                if learning_stage:
                    group_key = (
                        season, customer, factory, group, learning_stage
                    )
                    add_total(
                        group_learning_totals[group_key],
                        r["qty"], r["ie_hours"], r["labor_hours"],
                    )
                    style_learning_key = (
                        season, customer, factory, group, style, learning_stage
                    )
                    add_total(
                        style_learning_totals[style_learning_key],
                        r["qty"], r["ie_hours"], r["labor_hours"],
                    )

        capability_rows = []
        for key, total in style_stage_totals.items():
            season, customer, factory, group, style, stage = key
            overall_key = (season, customer, factory, group, style)
            overall = style_overall_totals[overall_key]
            info = style_info_map.get(overall_key, {})

            capability_rows.append({
                "SEASON": season,
                "CUSTOMER": customer,
                "FACTORY": factory,
                "GROUP": group,
                "STYLE": style,
                "FACTORY_STYLE": info.get("factory_style", ""),
                "STYLE_TYPE": info.get("style_type", ""),
                "STAGE": stage,
                "QTY": round(total["qty"], 2),
                "IE_HOURS": round(total["ie_hours"], 4),
                "LABOR_HOURS": round(total["labor_hours"], 4),
                "EFFICIENCY": round(efficiency(total), 2),
                "OBSERVATIONS": total["observations"],
                "TOTAL_QTY": round(overall["qty"], 2),
                "TOTAL_EFFICIENCY": round(efficiency(overall), 2),
            })

        capability_rows.sort(key=lambda r: (
            r["SEASON"], r["CUSTOMER"], r["FACTORY"],
            r["GROUP"], r["STYLE"], r["STAGE"],
        ))

        learning_rows = []
        for key, total in group_learning_totals.items():
            season, customer, factory, group, stage = key
            learning_rows.append({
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
            })

        learning_rows.sort(key=lambda r: (
            r["SEASON"], r["CUSTOMER"], r["FACTORY"],
            r["GROUP"], r["LEARNING_STAGE"],
        ))

        style_learning_rows = []
        for key, total in style_learning_totals.items():
            season, customer, factory, group, style, stage = key
            style_learning_rows.append({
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
            })

        style_learning_rows.sort(key=lambda r: (
            r["SEASON"], r["CUSTOMER"], r["FACTORY"],
            r["GROUP"], r["STYLE"], r["LEARNING_STAGE"],
        ))

        report_dir = Path(settings.BASE_DIR) / "reports"
        capability_file = report_dir / "Season_Group_Style_Capability.csv"
        learning_file = report_dir / "Season_Group_Learning_Curve.csv"
        style_learning_file = report_dir / "Season_Group_Style_Learning_Curve.csv"

        write_csv(
            capability_file,
            [
                "SEASON", "CUSTOMER", "FACTORY", "GROUP", "STYLE",
                "FACTORY_STYLE", "STYLE_TYPE", "STAGE", "QTY",
                "IE_HOURS", "LABOR_HOURS", "EFFICIENCY",
                "OBSERVATIONS", "TOTAL_QTY", "TOTAL_EFFICIENCY",
            ],
            capability_rows,
        )
        write_csv(
            learning_file,
            [
                "SEASON", "CUSTOMER", "FACTORY", "GROUP",
                "LEARNING_STAGE", "QTY", "IE_HOURS",
                "LABOR_HOURS", "EFFICIENCY", "OBSERVATIONS",
            ],
            learning_rows,
        )

        write_csv(
            style_learning_file,
            [
                "SEASON", "CUSTOMER", "FACTORY", "GROUP", "STYLE",
                "LEARNING_STAGE", "QTY", "IE_HOURS", "LABOR_HOURS",
                "EFFICIENCY", "OBSERVATIONS",
            ],
            style_learning_rows,
        )

        self.stdout.write(self.style.SUCCESS(
            "=== SEASON GROUP CAPABILITY ANALYSIS COMPLETED ==="
        ))
        self.stdout.write(f"Source records: {record_count:,}")
        self.stdout.write(f"Style capability rows: {len(capability_rows):,}")
        self.stdout.write(f"GROUP learning rows: {len(learning_rows):,}")
        self.stdout.write(f"Output: {capability_file}")
        self.stdout.write(f"Output: {learning_file}")
        self.stdout.write(f"Output: {style_learning_file}")
        self.stdout.write(
            "Production database was read only; no records were changed."
        )
