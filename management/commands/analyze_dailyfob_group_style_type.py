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


def category_map(rows, style_field, category_field):
    values = defaultdict(set)
    for row in rows:
        style = clean(row.get(style_field))
        category = clean(row.get(category_field))
        if style and category:
            values[style].add(category)

    result = {}
    for style, categories in values.items():
        if len(categories) == 1:
            result[style] = (next(iter(categories)), "UNIQUE")
        else:
            result[style] = ("", "AMBIGUOUS")
    return result


def stage_for(day):
    for name, first, last in STAGES:
        if day >= first and (last is None or day <= last):
            return name
    return None


class Command(BaseCommand):
    help = (
        "Compare GROUP IE by style category and matched learning stage. "
        "Read-only; exports CSV reports."
    )

    def handle(self, *args, **options):
        try:
            daily_model = apps.get_model("pki", "DialyFob")
            style_model = apps.get_model("pki", "Style_fty")
            erp_style_model = apps.get_model("pki", "Style_fty_ERP")
        except LookupError as exc:
            raise CommandError(
                "Cannot find pki.DialyFob, pki.Style_fty or pki.Style_fty_ERP."
            ) from exc

        style_rows = style_model.objects.values(
            "style_text", "style_type_text__name"
        ).iterator(chunk_size=3000)
        subtype_map = category_map(
            style_rows, "style_text", "style_type_text__name"
        )

        erp_rows = erp_style_model.objects.values(
            "style_text", "style_type_text"
        ).iterator(chunk_size=3000)
        erp_category_map = category_map(
            erp_rows, "style_text", "style_type_text"
        )

        daily = defaultdict(lambda: defaultdict(
            lambda: {"qty": 0, "earned": 0.0, "hours": 0.0, "valid_rows": 0}
        ))
        source_rows = 0

        qs = daily_model.objects.filter(
            prod_date__gte=START_DATE,
            qty_int__gt=0,
        ).values(
            "fty_text", "group_text", "style_text", "prod_date",
            "qty_int", "wkie_float", "wkhour_float",
        ).order_by("prod_date")

        for row in qs.iterator(chunk_size=3000):
            source_rows += 1
            factory = clean(row["fty_text"])
            group = clean(row["group_text"])
            style = clean(row["style_text"])
            prod_date = row["prod_date"]

            if not factory or not group or not style or not prod_date:
                continue

            item = daily[(factory, group, style)][prod_date]
            qty = row["qty_int"] or 0
            item["qty"] += qty

            ie = float(row["wkie_float"] or 0)
            hours = float(row["wkhour_float"] or 0)
            if ie > 0 and hours > 0:
                item["earned"] += qty * ie
                item["hours"] += hours
                item["valid_rows"] += 1

        stage_cells = []
        style_keys = set()

        for (factory, group, style), dates in daily.items():
            style_keys.add(style)
            cumulative_stage = {
                name: {"days": 0, "earned": 0.0, "hours": 0.0, "rows": 0}
                for name, _, _ in STAGES
            }

            # Learning day follows all positive-QTY production dates, consistent
            # with the existing learning-curve export.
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
                subtype, subtype_status = subtype_map.get(style, ("", "NO_MATCH"))
                erp_category, erp_status = erp_category_map.get(style, ("", "NO_MATCH"))
                stage_cells.append({
                    "factory": factory,
                    "group": group,
                    "style": style,
                    "stage": stage,
                    "valid_days": values["days"],
                    "valid_rows": values["rows"],
                    "hours": values["hours"],
                    "ie_percent": values["earned"] / values["hours"] * 100,
                    "subtype": subtype,
                    "subtype_status": subtype_status,
                    "erp_category": erp_category,
                    "erp_status": erp_status,
                })

        # Compare only the same factory/style/learning stage across at least
        # two GROUPs, then express each GROUP against that comparison median.
        by_style_stage = defaultdict(list)
        for cell in stage_cells:
            key = (cell["factory"], cell["style"], cell["stage"])
            by_style_stage[key].append(cell)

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

        output_dir = Path(settings.BASE_DIR) / "reports"
        output_dir.mkdir(parents=True, exist_ok=True)

        comparison_path = output_dir / "dailyfob_group_style_type_comparison.csv"
        fields = [
            "FACTORY", "GROUP", "STYLE", "LEARNING_STAGE",
            "VALID_IE_DAYS", "VALID_IE_ROWS", "VALID_IE_HOURS",
            "WEIGHTED_IE_PERCENT", "SAME_STYLE_STAGE_MEDIAN",
            "DELTA_IE_PP", "STYLE_FTY_SUBTYPE", "SUBTYPE_MATCH_STATUS",
            "ERP_MAIN_CATEGORY", "ERP_MATCH_STATUS",
        ]
        with comparison_path.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=fields)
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
                    "STYLE_FTY_SUBTYPE": cell["subtype"],
                    "SUBTYPE_MATCH_STATUS": cell["subtype_status"],
                    "ERP_MAIN_CATEGORY": cell["erp_category"],
                    "ERP_MATCH_STATUS": cell["erp_status"],
                })

        # Summarize GROUP x category. Require a minimum number of distinct
        # styles so a category result is not driven by one or two styles.
        summary_rows = []
        for source, category_field in (
            ("STYLE_FTY_SUBTYPE", "subtype"),
            ("ERP_MAIN_CATEGORY", "erp_category"),
        ):
            grouped = defaultdict(list)
            for cell in comparisons:
                category = cell[category_field]
                if category:
                    grouped[(source, cell["group"], category)].append(cell)

            for (source_name, group, category), cells in grouped.items():
                styles = {cell["style"] for cell in cells}
                if len(styles) < MIN_STYLES_PER_GROUP_CATEGORY:
                    continue
                deltas = [cell["delta_pp"] for cell in cells]
                summary_rows.append({
                    "CATEGORY_SOURCE": source_name,
                    "GROUP": group,
                    "CATEGORY": category,
                    "STYLE_COUNT": len(styles),
                    "OBSERVATION_COUNT": len(cells),
                    "MEDIAN_DELTA_IE_PP": round(median(deltas), 2),
                    "ABOVE_STYLE_BASELINE_PCT": round(
                        100 * sum(value > 0 for value in deltas) / len(deltas), 1
                    ),
                })

        summary_path = output_dir / "dailyfob_group_category_ie_summary.csv"
        summary_fields = [
            "CATEGORY_SOURCE", "GROUP", "CATEGORY", "STYLE_COUNT",
            "OBSERVATION_COUNT", "MEDIAN_DELTA_IE_PP",
            "ABOVE_STYLE_BASELINE_PCT",
        ]
        with summary_path.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=summary_fields)
            writer.writeheader()
            writer.writerows(sorted(
                summary_rows,
                key=lambda x: (
                    x["CATEGORY_SOURCE"], x["CATEGORY"],
                    -x["MEDIAN_DELTA_IE_PP"], x["GROUP"],
                ),
            ))

        subtype_matched = sum(1 for style in style_keys if style in subtype_map)
        subtype_ambiguous = sum(
            1 for style in style_keys
            if subtype_map.get(style, ("", ""))[1] == "AMBIGUOUS"
        )
        erp_matched = sum(1 for style in style_keys if style in erp_category_map)
        erp_ambiguous = sum(
            1 for style in style_keys
            if erp_category_map.get(style, ("", ""))[1] == "AMBIGUOUS"
        )

        self.stdout.write(self.style.SUCCESS("=== GROUP x STYLE CATEGORY ANALYSIS ==="))
        self.stdout.write("Read-only; source filter: prod_date >= 2025-01-01, qty_int > 0")
        self.stdout.write(f"DialyFob source rows: {source_rows:,}")
        self.stdout.write(f"Distinct production STYLEs: {len(style_keys):,}")
        self.stdout.write(
            f"Style_fty subtype matched STYLEs: {subtype_matched:,}; "
            f"ambiguous: {subtype_ambiguous:,}"
        )
        self.stdout.write(
            f"Style_fty_ERP category matched STYLEs: {erp_matched:,}; "
            f"ambiguous: {erp_ambiguous:,}"
        )
        self.stdout.write(f"Eligible GROUP-STYLE-stage cells: {len(stage_cells):,}")
        self.stdout.write(f"Matched comparison observations: {len(comparisons):,}")
        self.stdout.write(f"GROUP-category summary rows (min {MIN_STYLES_PER_GROUP_CATEGORY} styles): {len(summary_rows):,}")
        self.stdout.write(f"Detail CSV: {comparison_path}")
        self.stdout.write(f"Summary CSV: {summary_path}")
        self.stdout.write(self.style.SUCCESS("Completed. No database records were changed."))
