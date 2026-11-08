import csv
from collections import defaultdict
from pathlib import Path
from statistics import median

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


STAGES = (
    ("D01-03", 1, 3),
    ("D04-10", 4, 10),
    ("D11-20", 11, 20),
    ("D21+", 21, None),
)
MIN_VALID_DAYS_PER_STAGE = 3
MIN_STYLES_PER_SUMMARY = 5


def clean(value):
    return str(value or "").strip().upper()


def read_csv(path):
    if not path.exists():
        raise CommandError(f"Missing input file: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def stage_for(day):
    for name, first, last in STAGES:
        if day >= first and (last is None or day <= last):
            return name
    return None


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


class Command(BaseCommand):
    help = (
        "Compare GROUP IE for the same style, customer, category and learning stage. "
        "Reads existing CSV reports only; no database access or changes."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        audit_path = report_dir / "dailyfob_ftystyle_season_match_audit.csv"
        curve_path = report_dir / "dailyfob_learning_curve_style.csv"

        audit_rows = read_csv(audit_path)
        curve_rows = read_csv(curve_path)

        # The customer and category must come from the same selected Style_fty row.
        feature_map = {}
        for row in audit_rows:
            if clean(row.get("MATCH_STATUS")) != "UNIQUE":
                continue
            key = (
                clean(row.get("FACTORY")),
                clean(row.get("GROUP")),
                clean(row.get("STYLE")),
            )
            customer = clean(row.get("CUSTOMER_TEXT"))
            category = clean(row.get("STYLE_TYPE_TEXT"))
            if customer and category:
                feature_map[key] = {
                    "customer": customer,
                    "category": category,
                    "season": clean(row.get("SELECTED_SEASON")),
                }

        # Aggregate valid daily IE and hours into learning-stage cells.
        cells = {}
        skipped_unmapped = 0
        for row in curve_rows:
            factory = clean(row.get("FACTORY"))
            group = clean(row.get("GROUP"))
            style = clean(row.get("STYLE"))
            feature = feature_map.get((factory, group, style))
            if not feature:
                skipped_unmapped += 1
                continue

            try:
                learning_day = int(row.get("LEARNING_DAY") or 0)
                hours = float(row.get("DAILY_IE_HOURS") or 0)
                daily_ie = float(row.get("DAILY_IE_PERCENT") or 0)
            except (TypeError, ValueError):
                continue

            stage = stage_for(learning_day)
            if not stage or hours <= 0 or daily_ie <= 0:
                continue

            key = (
                factory, group, style, feature["customer"],
                feature["category"], stage,
            )
            cell = cells.setdefault(key, {
                "factory": factory,
                "group": group,
                "style": style,
                "customer": feature["customer"],
                "category": feature["category"],
                "season": feature["season"],
                "stage": stage,
                "valid_days": 0,
                "hours": 0.0,
                "earned_ie": 0.0,
            })
            cell["valid_days"] += 1
            cell["hours"] += hours
            cell["earned_ie"] += daily_ie / 100.0 * hours

        eligible = [
            cell for cell in cells.values()
            if cell["valid_days"] >= MIN_VALID_DAYS_PER_STAGE
            and cell["hours"] > 0
        ]

        # Only compare groups producing the same style for the same customer,
        # category and learning stage. This prevents unlike customer/category
        # assignments from entering the same baseline.
        matched = defaultdict(list)
        for cell in eligible:
            key = (
                cell["factory"], cell["style"], cell["customer"],
                cell["category"], cell["stage"],
            )
            matched[key].append(cell)

        detail_rows = []
        for key, group_cells in matched.items():
            if len({cell["group"] for cell in group_cells}) < 2:
                continue
            rates = [
                cell["earned_ie"] / cell["hours"] * 100
                for cell in group_cells
            ]
            baseline = median(rates)
            for cell in group_cells:
                efficiency = cell["earned_ie"] / cell["hours"] * 100
                detail_rows.append({
                    "FACTORY": cell["factory"],
                    "STYLE": cell["style"],
                    "CUSTOMER_TEXT": cell["customer"],
                    "CATEGORY": cell["category"],
                    "LEARNING_STAGE": cell["stage"],
                    "GROUP": cell["group"],
                    "SELECTED_SEASON": cell["season"],
                    "VALID_IE_DAYS": cell["valid_days"],
                    "VALID_IE_HOURS": round(cell["hours"], 2),
                    "WEIGHTED_IE_PERCENT": round(efficiency, 2),
                    "SAME_STYLE_CUSTOMER_CATEGORY_STAGE_MEDIAN": round(baseline, 2),
                    "DELTA_IE_PP": round(efficiency - baseline, 2),
                })

        grouped = defaultdict(list)
        for row in detail_rows:
            key = (
                row["GROUP"], row["CUSTOMER_TEXT"],
                row["CATEGORY"], row["LEARNING_STAGE"],
            )
            grouped[key].append(row)

        summary_rows = []
        for (group, customer, category, stage), rows in grouped.items():
            styles = {row["STYLE"] for row in rows}
            if len(styles) < MIN_STYLES_PER_SUMMARY:
                continue
            deltas = [float(row["DELTA_IE_PP"]) for row in rows]
            summary_rows.append({
                "GROUP": group,
                "CUSTOMER_TEXT": customer,
                "CATEGORY": category,
                "LEARNING_STAGE": stage,
                "STYLE_COUNT": len(styles),
                "OBSERVATION_COUNT": len(rows),
                "MEDIAN_DELTA_IE_PP": round(median(deltas), 2),
                "ABOVE_MATCHED_BASELINE_PCT": round(
                    100 * sum(value > 0 for value in deltas) / len(deltas), 1
                ),
            })

        detail_fields = [
            "FACTORY", "STYLE", "CUSTOMER_TEXT", "CATEGORY",
            "LEARNING_STAGE", "GROUP", "SELECTED_SEASON",
            "VALID_IE_DAYS", "VALID_IE_HOURS", "WEIGHTED_IE_PERCENT",
            "SAME_STYLE_CUSTOMER_CATEGORY_STAGE_MEDIAN", "DELTA_IE_PP",
        ]
        summary_fields = [
            "GROUP", "CUSTOMER_TEXT", "CATEGORY", "LEARNING_STAGE",
            "STYLE_COUNT", "OBSERVATION_COUNT", "MEDIAN_DELTA_IE_PP",
            "ABOVE_MATCHED_BASELINE_PCT",
        ]

        detail_path = report_dir / "dailyfob_group_customer_category_stage_detail.csv"
        summary_path = report_dir / "dailyfob_group_customer_category_stage_summary.csv"
        write_csv(detail_path, detail_fields, sorted(
            detail_rows,
            key=lambda row: (
                row["CUSTOMER_TEXT"], row["CATEGORY"],
                row["LEARNING_STAGE"], row["GROUP"], row["STYLE"],
            ),
        ))
        write_csv(summary_path, summary_fields, sorted(
            summary_rows,
            key=lambda row: (
                row["CUSTOMER_TEXT"], row["CATEGORY"],
                row["LEARNING_STAGE"], -row["MEDIAN_DELTA_IE_PP"],
                row["GROUP"],
            ),
        ))

        self.stdout.write(self.style.SUCCESS(
            "=== GROUP x CUSTOMER x CATEGORY x LEARNING STAGE ==="
        ))
        self.stdout.write("Read-only CSV analysis; no database query or changes.")
        self.stdout.write(f"Style_fty audit rows: {len(audit_rows):,}")
        self.stdout.write(f"Learning-curve rows: {len(curve_rows):,}")
        self.stdout.write(f"Mapped factory/GROUP/style keys: {len(feature_map):,}")
        self.stdout.write(f"Unmapped or blank-customer/category curve rows: {skipped_unmapped:,}")
        self.stdout.write(f"Eligible GROUP/style/stage cells (min {MIN_VALID_DAYS_PER_STAGE} valid days): {len(eligible):,}")
        self.stdout.write(f"Matched same-style/customer/category/stage keys: {sum(len(v) >= 2 for v in matched.values()):,}")
        self.stdout.write(f"Matched comparison observations: {len(detail_rows):,}")
        self.stdout.write(f"Summary rows (min {MIN_STYLES_PER_SUMMARY} styles): {len(summary_rows):,}")
        self.stdout.write(f"Detail CSV: {detail_path}")
        self.stdout.write(f"Summary CSV: {summary_path}")
        self.stdout.write(self.style.SUCCESS("Completed."))
