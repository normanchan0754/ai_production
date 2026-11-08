import csv
from collections import defaultdict
from pathlib import Path
from statistics import median

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


MIN_STAGE_STYLES = 3
MIN_SLICE_STYLES = 5


def read_csv(path):
    if not path.exists():
        raise CommandError(f"Missing input file: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def clean(value):
    return str(value or "").strip()


def median_or_none(values):
    return median(values) if values else None


def stage_medians(rows, min_styles=MIN_STAGE_STYLES):
    by_stage = defaultdict(list)
    for row in rows:
        by_stage[row["stage"]].append(row)

    result = {}
    for stage, items in by_stage.items():
        style_count = len({item["style"] for item in items})
        if style_count < min_styles:
            continue
        result[stage] = {
            "median": median(item["delta"] for item in items),
            "style_count": style_count,
        }
    return result


def balanced_score(stage_results):
    values = [item["median"] for item in stage_results.values()]
    return median_or_none(values)


def direction(value):
    if value is None or abs(value) < 0.000001:
        return "NEUTRAL"
    return "ABOVE" if value > 0 else "BELOW"


class Command(BaseCommand):
    help = (
        "Audit whether GROUP capability is stable across learning stages, "
        "customer/category slices, and individual STYLE removal."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        source_path = report_dir / "dailyfob_group_customer_category_stage_detail.csv"
        source = read_csv(source_path)

        groups = defaultdict(list)
        slices = defaultdict(list)
        for row in source:
            factory = clean(row.get("FACTORY"))
            group = clean(row.get("GROUP"))
            style = clean(row.get("STYLE"))
            customer = clean(row.get("CUSTOMER_TEXT"))
            category = clean(row.get("CATEGORY"))
            stage = clean(row.get("LEARNING_STAGE"))
            try:
                delta = float(row.get("DELTA_IE_PP"))
                hours = float(row.get("VALID_IE_HOURS") or 0)
            except (TypeError, ValueError):
                continue

            if not all((factory, group, style, customer, category, stage)):
                continue
            if hours <= 0:
                continue

            item = {
                "factory": factory,
                "group": group,
                "style": style,
                "customer": customer,
                "category": category,
                "stage": stage,
                "delta": delta,
            }
            group_key = (factory, group)
            groups[group_key].append(item)
            slices[group_key + (customer, category, stage)].append(item)

        if not groups:
            raise CommandError("No valid GROUP capability detail rows found.")

        summary_rows = []
        for (factory, group), items in sorted(groups.items()):
            styles = sorted({item["style"] for item in items})
            customers = {item["customer"] for item in items}
            categories = {item["category"] for item in items}
            stages = stage_medians(items)
            full_score = balanced_score(stages)

            stage_values = [item["median"] for item in stages.values()]
            above_count = sum(value > 0 for value in stage_values)
            below_count = sum(value < 0 for value in stage_values)
            neutral_count = len(stage_values) - above_count - below_count

            if above_count and not below_count:
                stage_direction = "CONSISTENT_ABOVE"
            elif below_count and not above_count:
                stage_direction = "CONSISTENT_BELOW"
            elif above_count and below_count:
                stage_direction = "MIXED"
            else:
                stage_direction = "NEUTRAL_OR_INSUFFICIENT"

            # Leave one complete STYLE out at a time. A stage remains eligible
            # only when at least three distinct styles remain in that stage.
            loo_scores = []
            loo_incomplete = 0
            for omitted_style in styles:
                remaining = [
                    item for item in items if item["style"] != omitted_style
                ]
                score = balanced_score(stage_medians(remaining))
                if score is None:
                    loo_incomplete += 1
                else:
                    loo_scores.append(score)

            full_direction = direction(full_score)
            if not loo_scores:
                loo_stability = "INSUFFICIENT_DATA"
            elif loo_incomplete:
                loo_stability = "INCOMPLETE_SOME_STYLE_REMOVALS"
            elif full_direction == "NEUTRAL":
                loo_stability = (
                    "STABLE_NEUTRAL"
                    if all(direction(value) == "NEUTRAL" for value in loo_scores)
                    else "SIGN_CHANGES"
                )
            elif all(direction(value) == full_direction for value in loo_scores):
                loo_stability = "STABLE_SIGN"
            else:
                loo_stability = "SIGN_CHANGES"

            group_slices = []
            for key, slice_items in slices.items():
                if key[:2] != (factory, group):
                    continue
                if len({item["style"] for item in slice_items}) < MIN_SLICE_STYLES:
                    continue
                group_slices.append({
                    "customer": key[2],
                    "category": key[3],
                    "stage": key[4],
                    "style_count": len({item["style"] for item in slice_items}),
                    "median": median(item["delta"] for item in slice_items),
                })

            slice_above = sum(item["median"] > 0 for item in group_slices)
            slice_below = sum(item["median"] < 0 for item in group_slices)
            slice_neutral = len(group_slices) - slice_above - slice_below
            non_neutral_slices = slice_above + slice_below
            if full_direction == "ABOVE":
                matching_slices = slice_above
            elif full_direction == "BELOW":
                matching_slices = slice_below
            else:
                matching_slices = slice_neutral

            summary_rows.append({
                "FACTORY": factory,
                "GROUP": group,
                "STYLE_COUNT": len(styles),
                "OBSERVATION_COUNT": len(items),
                "CUSTOMER_COUNT": len(customers),
                "CATEGORY_COUNT": len(categories),
                "ELIGIBLE_STAGE_COUNT": len(stages),
                "STAGE_ABOVE_COUNT": above_count,
                "STAGE_BELOW_COUNT": below_count,
                "STAGE_NEUTRAL_COUNT": neutral_count,
                "STAGE_DIRECTION": stage_direction,
                "STAGE_BALANCED_DELTA_PP": (
                    round(full_score, 2) if full_score is not None else ""
                ),
                "LOO_STYLE_TEST_COUNT": len(loo_scores),
                "LOO_INCOMPLETE_COUNT": loo_incomplete,
                "LOO_SCORE_MIN_PP": (
                    round(min(loo_scores), 2) if loo_scores else ""
                ),
                "LOO_SCORE_MAX_PP": (
                    round(max(loo_scores), 2) if loo_scores else ""
                ),
                "LOO_DIRECTION_STABILITY": loo_stability,
                "CUSTOMER_CATEGORY_STAGE_SLICE_COUNT": len(group_slices),
                "SLICE_ABOVE_COUNT": slice_above,
                "SLICE_BELOW_COUNT": slice_below,
                "SLICE_NEUTRAL_COUNT": slice_neutral,
                "SLICE_MATCH_DIRECTION_PCT": (
                    round(100 * matching_slices / len(group_slices), 1)
                    if group_slices else ""
                ),
            })

        slice_rows = []
        for (factory, group, customer, category, stage), items in sorted(slices.items()):
            style_count = len({item["style"] for item in items})
            if style_count < MIN_SLICE_STYLES:
                continue
            value = median(item["delta"] for item in items)
            slice_rows.append({
                "FACTORY": factory,
                "GROUP": group,
                "CUSTOMER_TEXT": customer,
                "CATEGORY": category,
                "LEARNING_STAGE": stage,
                "STYLE_COUNT": style_count,
                "OBSERVATION_COUNT": len(items),
                "MEDIAN_DELTA_IE_PP": round(value, 2),
                "DIRECTION": direction(value),
            })

        summary_fields = [
            "FACTORY", "GROUP", "STYLE_COUNT", "OBSERVATION_COUNT",
            "CUSTOMER_COUNT", "CATEGORY_COUNT", "ELIGIBLE_STAGE_COUNT",
            "STAGE_ABOVE_COUNT", "STAGE_BELOW_COUNT", "STAGE_NEUTRAL_COUNT",
            "STAGE_DIRECTION", "STAGE_BALANCED_DELTA_PP",
            "LOO_STYLE_TEST_COUNT", "LOO_INCOMPLETE_COUNT",
            "LOO_SCORE_MIN_PP", "LOO_SCORE_MAX_PP",
            "LOO_DIRECTION_STABILITY",
            "CUSTOMER_CATEGORY_STAGE_SLICE_COUNT",
            "SLICE_ABOVE_COUNT", "SLICE_BELOW_COUNT", "SLICE_NEUTRAL_COUNT",
            "SLICE_MATCH_DIRECTION_PCT",
        ]
        slice_fields = [
            "FACTORY", "GROUP", "CUSTOMER_TEXT", "CATEGORY",
            "LEARNING_STAGE", "STYLE_COUNT", "OBSERVATION_COUNT",
            "MEDIAN_DELTA_IE_PP", "DIRECTION",
        ]

        summary_rows.sort(key=lambda row: (row["FACTORY"], row["GROUP"]))
        slice_rows.sort(key=lambda row: (
            row["FACTORY"], row["GROUP"], row["CUSTOMER_TEXT"],
            row["CATEGORY"], row["LEARNING_STAGE"],
        ))

        summary_path = report_dir / "dailyfob_group_capability_stability.csv"
        slice_path = report_dir / "dailyfob_group_capability_stability_by_slice.csv"
        write_csv(summary_path, summary_fields, summary_rows)
        write_csv(slice_path, slice_fields, slice_rows)

        self.stdout.write(self.style.SUCCESS("=== GROUP CAPABILITY STABILITY AUDIT ==="))
        self.stdout.write(f"Input detail rows: {len(source):,}")
        self.stdout.write(f"Factory/GROUP units: {len(summary_rows):,}")
        self.stdout.write(f"Customer/category/stage slices (min {MIN_SLICE_STYLES} styles): {len(slice_rows):,}")
        self.stdout.write("Leave-one-STYLE-out test removes all learning-stage rows for one STYLE at a time.")
        self.stdout.write("A result is INCOMPLETE if removing a STYLE leaves no eligible learning stage.")
        self.stdout.write(f"Summary: {summary_path}")
        self.stdout.write(f"By slice: {slice_path}")
        self.stdout.write(self.style.SUCCESS("Completed."))
