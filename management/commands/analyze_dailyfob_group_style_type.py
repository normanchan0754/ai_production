import csv
from collections import defaultdict
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


START_DATE = "2025-01-01"
MIN_VALID_DAYS_PER_STAGE = 3
MIN_STYLES_PER_GROUP_CATEGORY = 5

STAGES = (
    ("D01-03", 1, 3),
    ("D04-10", 4, 10),
    ("D11-20", 11, 20),
    ("D21+", 21, None),
)

UNINFORMATIVE_TYPES = {"", "TBA", "UNDECIDED", "未定", "未定議", "未定议"}


def clean(value):
    return str(value or "").strip().upper()


def median(values):
    values = sorted(values)
    if not values:
        return 0.0
    middle = len(values) // 2
    if len(values) % 2:
        return values[middle]
    return (values[middle - 1] + values[middle]) / 2


def load_category_map(path):
    """
    Use the latest audited DialyFob.ftystyle_text -> Style_fty mapping.
    The audit is already resolved by factory/group/style and season.
    Only UNIQUE, informative categories are accepted.
    """
    if not path.exists():
        raise CommandError(
            f"Missing {path}. Run audit_dailyfob_style_feature_join first."
        )

    candidates = defaultdict(set)
    audit_status = defaultdict(set)
    audit_rows = 0

    with path.open("r", newline="", encoding="utf-8-sig") as file:
        for row in csv.DictReader(file):
            audit_rows += 1
            key = (
                clean(row.get("FACTORY")),
                clean(row.get("GROUP")),
                clean(row.get("STYLE")),
            )
            status = clean(row.get("MATCH_STATUS"))
            category = clean(row.get("STYLE_TYPE_TEXT"))
            audit_status[key].add(status)
            if status == "UNIQUE" and category not in UNINFORMATIVE_TYPES:
                candidates[key].add(category)

    result = {}
    ambiguous = 0
    for key in set(audit_status) | set(candidates):
        categories = candidates.get(key, set())
        if len(categories) == 1 and audit_status[key] == {"UNIQUE"}:
            result[key] = (next(iter(categories)), "UNIQUE")
        elif len(categories) > 1:
            result[key] = ("", "AMBIGUOUS")
            ambiguous += 1
        else:
            result[key] = ("", "NO_INFORMATIVE_CATEGORY")

    return result, audit_rows, ambiguous


def stage_for(day):
    for name, first, last in STAGES:
        if day >= first and (last is None or day <= last):
            return name
    return None


class Command(BaseCommand):
    help = (
        "Compare GROUP IE by audited Style_fty category and learning stage. "
        "Read-only; exports CSV reports."
    )

    def handle(self, *args, **options):
        try:
            daily_model = apps.get_model("pki", "DialyFob")
        except LookupError as exc:
            raise CommandError("Cannot find pki.DialyFob.") from exc

        output_dir = Path(settings.BASE_DIR) / "reports"
        audit_path = output_dir / "dailyfob_ftystyle_season_match_audit.csv"
        category_map, audit_rows, category_ambiguous = load_category_map(audit_path)

        # Keep the learning curve grain unchanged: Factory + GROUP + STYLE.
        daily = defaultdict(lambda: defaultdict(
            lambda: {"qty": 0, "earned": 0.0, "hours": 0.0, "valid_rows": 0}
        ))
        source_rows = 0
        style_keys = set()

        qs = daily_model.objects.filter(
            prod_date__gte=START_DATE,
            qty_int__gt=0,
        ).values(
            "fty_text", "group_text", "style_text", "ftystyle_text", "prod_date",
            "qty_int", "wkie_float", "wkhour_float",
        ).order_by("prod_date")

        for row in qs.iterator(chunk_size=3000):
            source_rows += 1
            factory = clean(row["fty_text"])
            group = clean(row["group_text"])
            style = clean(row["style_text"])
            factory_style = clean(row["ftystyle_text"])
            prod_date = row["prod_date"]

            if not factory or not group or not style or not prod_date:
                continue

            key = (factory, group, style)
            style_keys.add(key)
            item = daily[key][prod_date]
            qty = row["qty_int"] or 0
            item["qty"] += qty

            ie = float(row["wkie_float"] or 0)
            hours = float(row["wkhour_float"] or 0)
            if ie > 0 and hours > 0:
                item["earned"] += qty * ie
                item["hours"] += hours
                item["valid_rows"] += 1

        stage_cells = []
        category_status_counts = defaultdict(int)
        for (factory, group, style), dates in daily.items():
            category, category_status = category_map.get(
                (factory, group, style), ("", "NO_AUDIT_MATCH")
            )
            category_status_counts[category_status] += 1

            cumulative_stage = {
                name: {"days": 0, "earned": 0.0, "hours": 0.0, "rows": 0}
                for name, _, _ in STAGES
            }

            # Learning day is the ordinal positive-QTY production date.
            for learning_day, prod_date in enumerate(sorted(dates), start=1):
                stage = stage_for(learning_day)
                item = dates[prod_date]
                if stage and item["hours"] > 0:
                    cell = cumulative_stage[stage]
                    cell["days"] += 1
                    cell["earned"] += item["earned"]
                    cell["hours"] += item["hours"]
                    cell["rows"] += item["valid_rows"]

            for stage, values in cumulative_stage.items():
                if values["days"] < MIN_VALID_DAYS_PER_STAGE or values["hours"] <= 0:
                    continue
                stage_cells.append({
                    "factory": factory,
                    "group": group,
                    "style": style,
                    "stage": stage,
                    "valid_days": values["days"],
                    "valid_rows": values["rows"],
                    "hours": values["hours"],
                    "ie_percent": values["earned"] / values["hours"] * 100,
                    "category": category,
                    "category_status": category_status,
                })

        # Compare same Factory + STYLE + learning stage across at least 2 GROUPs.
        by_style_stage = defaultdict(list)
        for cell in stage_cells:
            by_style_stage[(cell["factory"], cell["style"], cell["stage"])].append(cell)

        comparisons = []
        for cells in by_style_stage.values():
            if len(cells) < 2:
                continue
            baseline = median([cell["ie_percent"] for cell in cells])
            for cell in cells:
                item = dict(cell)
                item["same_style_stage_median"] = baseline
                item["delta_pp"] = cell["ie_percent"] - baseline
                comparisons.append(item)

        detail_path = output_dir / "dailyfob_group_style_type_comparison.csv"
        detail_fields = [
            "FACTORY", "GROUP", "STYLE", "LEARNING_STAGE",
            "VALID_IE_DAYS", "VALID_IE_ROWS", "VALID_IE_HOURS",
            "WEIGHTED_IE_PERCENT", "SAME_STYLE_STAGE_MEDIAN",
            "DELTA_IE_PP", "STYLE_FTY_CATEGORY", "CATEGORY_MATCH_STATUS",
        ]
        with detail_path.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=detail_fields)
            writer.writeheader()
            for cell in sorted(
                comparisons,
                key=lambda x: (x["factory"], x["group"], x["style"], x["stage"]),
            ):
                writer.writerow({
                    "FACTORY": cell["factory"],
                    "GROUP": cell["group"],
                    "STYLE": cell["style"],
                    "LEARNING_STAGE": cell["stage"],
                    "VALID_IE_DAYS": cell["valid_days"],
                    "VALID_IE_ROWS": cell["valid_rows"],
                    "VALID_IE_HOURS": round(cell["hours"], 2),
                    "WEIGHTED_IE_PERCENT": round(cell["ie_percent"], 2),
                    "SAME_STYLE_STAGE_MEDIAN": round(cell["same_style_stage_median"], 2),
                    "DELTA_IE_PP": round(cell["delta_pp"], 2),
                    "STYLE_FTY_CATEGORY": cell["category"],
                    "CATEGORY_MATCH_STATUS": cell["category_status"],
                })

        # GROUP x category x learning-stage; minimum distinct styles protects
        # against results driven by a small number of styles.
        grouped = defaultdict(list)
        for cell in comparisons:
            if cell["category"] and cell["category_status"] == "UNIQUE":
                grouped[(cell["group"], cell["category"], cell["stage"])].append(cell)

        summary_rows = []
        for (group, category, stage), cells in grouped.items():
            styles = {cell["style"] for cell in cells}
            if len(styles) < MIN_STYLES_PER_GROUP_CATEGORY:
                continue
            deltas = [cell["delta_pp"] for cell in cells]
            summary_rows.append({
                "GROUP": group,
                "CATEGORY": category,
                "LEARNING_STAGE": stage,
                "STYLE_COUNT": len(styles),
                "OBSERVATION_COUNT": len(cells),
                "MEDIAN_DELTA_IE_PP": round(median(deltas), 2),
                "ABOVE_STYLE_BASELINE_PCT": round(
                    100 * sum(value > 0 for value in deltas) / len(deltas), 1
                ),
            })

        summary_path = output_dir / "dailyfob_group_category_ie_summary.csv"
        summary_fields = [
            "GROUP", "CATEGORY", "LEARNING_STAGE", "STYLE_COUNT",
            "OBSERVATION_COUNT", "MEDIAN_DELTA_IE_PP",
            "ABOVE_STYLE_BASELINE_PCT",
        ]
        with summary_path.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=summary_fields)
            writer.writeheader()
            writer.writerows(sorted(
                summary_rows,
                key=lambda x: (
                    x["CATEGORY"], x["LEARNING_STAGE"],
                    -x["MEDIAN_DELTA_IE_PP"], x["GROUP"],
                ),
            ))

        self.stdout.write(self.style.SUCCESS("=== GROUP x STYLE CATEGORY ANALYSIS ==="))
        self.stdout.write("Read-only; source filter: prod_date >= 2025-01-01, qty_int > 0")
        self.stdout.write(f"DialyFob source rows: {source_rows:,}")
        self.stdout.write(f"Factory/GROUP/STYLE keys: {len(style_keys):,}")
        self.stdout.write(f"Season audit rows loaded: {audit_rows:,}")
        self.stdout.write(f"Ambiguous audited category keys: {category_ambiguous:,}")
        self.stdout.write(f"Category mapping status: {dict(category_status_counts)}")
        self.stdout.write(f"Eligible GROUP-STYLE-stage cells: {len(stage_cells):,}")
        self.stdout.write(f"Matched comparison observations: {len(comparisons):,}")
        self.stdout.write(
            f"GROUP-category-stage summary rows (min {MIN_STYLES_PER_GROUP_CATEGORY} styles): "
            f"{len(summary_rows):,}"
        )
        self.stdout.write(f"Detail CSV: {detail_path}")
        self.stdout.write(f"Summary CSV: {summary_path}")
        self.stdout.write(self.style.SUCCESS(
            "Completed. No database records were changed."
        ))
