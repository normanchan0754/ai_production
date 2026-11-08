import csv
import random
from collections import defaultdict
from pathlib import Path
from statistics import median

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


MIN_STAGE_STYLES = 3
MIN_SLICE_STYLES = 5
BOOTSTRAP_ITERATIONS = 1000
RANDOM_SEED = 20261108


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


def number(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def median_or_blank(values):
    return round(median(values), 2) if values else ""


def confidence_level(style_count, observation_count, stage_count):
    if style_count >= 20 and observation_count >= 60 and stage_count >= 3:
        return "HIGH"
    if style_count >= 10 and observation_count >= 25 and stage_count >= 2:
        return "MEDIUM"
    return "LOW"


def stage_balanced_score(rows, eligible_stages=None):
    by_stage = defaultdict(list)
    for row in rows:
        by_stage[row["stage"]].append(row["delta"])

    stage_medians = []
    for stage, values in by_stage.items():
        if eligible_stages is not None and stage not in eligible_stages:
            continue
        if len(values) >= MIN_STAGE_STYLES:
            stage_medians.append(median(values))
    return median(stage_medians) if stage_medians else None


def bootstrap_interval(rows, iterations=BOOTSTRAP_ITERATIONS):
    # Resample STYLE clusters, not individual stage rows, to avoid treating
    # repeated learning stages of one style as independent observations.
    by_style = defaultdict(list)
    for row in rows:
        by_style[row["style"]].append(row)

    styles = sorted(by_style)
    if len(styles) < 2:
        return "", ""

    eligible_stages = {
        stage
        for stage in {row["stage"] for row in rows}
        if len({row["style"] for row in rows if row["stage"] == stage})
        >= MIN_STAGE_STYLES
    }
    if not eligible_stages:
        return "", ""

    rng = random.Random(RANDOM_SEED)
    scores = []
    for _ in range(iterations):
        sampled_styles = [rng.choice(styles) for _ in styles]
        sample_rows = []
        for style in sampled_styles:
            sample_rows.extend(by_style[style])
        score = stage_balanced_score(sample_rows, eligible_stages)
        if score is not None:
            scores.append(score)

    if not scores:
        return "", ""
    scores.sort()
    low_index = int(0.025 * (len(scores) - 1))
    high_index = int(0.975 * (len(scores) - 1))
    return round(scores[low_index], 2), round(scores[high_index], 2)


class Command(BaseCommand):
    help = (
        "Build a read-only GROUP capability model from matched "
        "factory/style/customer/category/learning-stage IE comparisons."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        input_path = report_dir / "dailyfob_group_customer_category_stage_detail.csv"
        rows = read_csv(input_path)

        # One row represents one GROUP's IE deviation from the median of
        # other GROUPs producing the same factory/style/customer/category/stage.
        data = []
        for row in rows:
            factory = clean(row.get("FACTORY"))
            group = clean(row.get("GROUP"))
            style = clean(row.get("STYLE"))
            customer = clean(row.get("CUSTOMER_TEXT"))
            category = clean(row.get("CATEGORY"))
            stage = clean(row.get("LEARNING_STAGE"))
            delta = number(row.get("DELTA_IE_PP"), None)
            hours = number(row.get("VALID_IE_HOURS"), 0)
            if not all((factory, group, style, customer, category, stage)):
                continue
            if delta is None or hours <= 0:
                continue
            data.append({
                "factory": factory,
                "group": group,
                "style": style,
                "customer": customer,
                "category": category,
                "stage": stage,
                "delta": delta,
                "hours": hours,
            })

        if not data:
            raise CommandError("No valid matched GROUP comparison rows found.")

        # Keep factory in the identity: the same GROUP code in two factories
        # must not be silently merged into one capability estimate.
        group_rows = defaultdict(list)
        stage_rows = defaultdict(list)
        slice_rows = defaultdict(list)
        for row in data:
            group_key = (row["factory"], row["group"])
            group_rows[group_key].append(row)
            stage_rows[group_key + (row["stage"],)].append(row)
            slice_rows[group_key + (
                row["customer"], row["category"], row["stage"]
            )].append(row)

        overall = []
        for (factory, group), items in sorted(group_rows.items()):
            styles = {row["style"] for row in items}
            stages = sorted({row["stage"] for row in items})
            eligible_stages = {
                stage for stage in stages
                if len({row["style"] for row in items if row["stage"] == stage})
                >= MIN_STAGE_STYLES
            }
            balanced = stage_balanced_score(items, eligible_stages)
            ci_low, ci_high = bootstrap_interval(items)
            pooled = median(row["delta"] for row in items)
            positive_pct = 100 * sum(row["delta"] > 0 for row in items) / len(items)
            stage_scores = {
                stage: median(row["delta"] for row in items if row["stage"] == stage)
                for stage in eligible_stages
            }
            score = round(balanced, 2) if balanced is not None else ""
            if ci_low != "" and ci_high != "":
                if ci_low > 0:
                    signal = "ABOVE_BASELINE"
                elif ci_high < 0:
                    signal = "BELOW_BASELINE"
                else:
                    signal = "NOT_DISTINGUISHABLE"
            else:
                signal = "INSUFFICIENT_DATA"

            overall.append({
                "FACTORY": factory,
                "GROUP": group,
                "STYLE_COUNT": len(styles),
                "OBSERVATION_COUNT": len(items),
                "VALID_IE_HOURS": round(sum(row["hours"] for row in items), 2),
                "CUSTOMER_COUNT": len({row["customer"] for row in items}),
                "CATEGORY_COUNT": len({row["category"] for row in items}),
                "LEARNING_STAGE_COUNT": len(stages),
                "ELIGIBLE_STAGE_COUNT": len(eligible_stages),
                "STAGE_BALANCED_CAPABILITY_DELTA_PP": score,
                "POOLED_MEDIAN_DELTA_PP": round(pooled, 2),
                "ABOVE_MATCHED_BASELINE_PCT": round(positive_pct, 1),
                "BOOTSTRAP_95CI_LOW_PP": ci_low,
                "BOOTSTRAP_95CI_HIGH_PP": ci_high,
                "CONFIDENCE_LEVEL": confidence_level(
                    len(styles), len(items), len(eligible_stages)
                ),
                "CAPABILITY_SIGNAL": signal,
            })

        stage_output = []
        for (factory, group, stage), items in sorted(stage_rows.items()):
            styles = {row["style"] for row in items}
            if len(styles) < MIN_STAGE_STYLES:
                continue
            deltas = [row["delta"] for row in items]
            stage_output.append({
                "FACTORY": factory,
                "GROUP": group,
                "LEARNING_STAGE": stage,
                "STYLE_COUNT": len(styles),
                "OBSERVATION_COUNT": len(items),
                "MEDIAN_DELTA_IE_PP": round(median(deltas), 2),
                "MEAN_DELTA_IE_PP": round(sum(deltas) / len(deltas), 2),
                "ABOVE_MATCHED_BASELINE_PCT": round(
                    100 * sum(value > 0 for value in deltas) / len(deltas), 1
                ),
            })

        slice_output = []
        for (factory, group, customer, category, stage), items in sorted(slice_rows.items()):
            styles = {row["style"] for row in items}
            if len(styles) < MIN_SLICE_STYLES:
                continue
            deltas = [row["delta"] for row in items]
            slice_output.append({
                "FACTORY": factory,
                "GROUP": group,
                "CUSTOMER_TEXT": customer,
                "CATEGORY": category,
                "LEARNING_STAGE": stage,
                "STYLE_COUNT": len(styles),
                "OBSERVATION_COUNT": len(items),
                "MEDIAN_DELTA_IE_PP": round(median(deltas), 2),
                "ABOVE_MATCHED_BASELINE_PCT": round(
                    100 * sum(value > 0 for value in deltas) / len(deltas), 1
                ),
            })

        overall_fields = [
            "FACTORY", "GROUP", "STYLE_COUNT", "OBSERVATION_COUNT",
            "VALID_IE_HOURS", "CUSTOMER_COUNT", "CATEGORY_COUNT",
            "LEARNING_STAGE_COUNT", "ELIGIBLE_STAGE_COUNT",
            "STAGE_BALANCED_CAPABILITY_DELTA_PP", "POOLED_MEDIAN_DELTA_PP",
            "ABOVE_MATCHED_BASELINE_PCT", "BOOTSTRAP_95CI_LOW_PP",
            "BOOTSTRAP_95CI_HIGH_PP", "CONFIDENCE_LEVEL", "CAPABILITY_SIGNAL",
        ]
        stage_fields = [
            "FACTORY", "GROUP", "LEARNING_STAGE", "STYLE_COUNT",
            "OBSERVATION_COUNT", "MEDIAN_DELTA_IE_PP", "MEAN_DELTA_IE_PP",
            "ABOVE_MATCHED_BASELINE_PCT",
        ]
        slice_fields = [
            "FACTORY", "GROUP", "CUSTOMER_TEXT", "CATEGORY", "LEARNING_STAGE",
            "STYLE_COUNT", "OBSERVATION_COUNT", "MEDIAN_DELTA_IE_PP",
            "ABOVE_MATCHED_BASELINE_PCT",
        ]

        overall.sort(key=lambda row: (
            row["FACTORY"], row["STAGE_BALANCED_CAPABILITY_DELTA_PP"]
            if row["STAGE_BALANCED_CAPABILITY_DELTA_PP"] != "" else -999,
        ))
        stage_output.sort(key=lambda row: (
            row["FACTORY"], row["GROUP"], row["LEARNING_STAGE"]
        ))
        slice_output.sort(key=lambda row: (
            row["FACTORY"], row["GROUP"], row["CUSTOMER_TEXT"],
            row["CATEGORY"], row["LEARNING_STAGE"]
        ))

        overall_path = report_dir / "dailyfob_group_capability_overall.csv"
        stage_path = report_dir / "dailyfob_group_capability_by_stage.csv"
        slice_path = report_dir / "dailyfob_group_capability_by_customer_category_stage.csv"
        write_csv(overall_path, overall_fields, overall)
        write_csv(stage_path, stage_fields, stage_output)
        write_csv(slice_path, slice_fields, slice_output)

        self.stdout.write(self.style.SUCCESS("=== GROUP CAPABILITY MODEL V1 ==="))
        self.stdout.write("Read-only CSV model; no source database records are changed.")
        self.stdout.write(f"Input matched comparison rows: {len(data):,}")
        self.stdout.write(f"Factory/GROUP capability units: {len(overall):,}")
        self.stdout.write(f"Factory/GROUP/stage rows: {len(stage_output):,}")
        self.stdout.write(f"Customer/category/stage rows (min {MIN_SLICE_STYLES} styles): {len(slice_output):,}")
        self.stdout.write("Overall score: median of eligible learning-stage medians, so stage mix does not dominate.")
        self.stdout.write("95% interval: STYLE-cluster bootstrap; repeated stages of one style stay together.")
        self.stdout.write("Capability delta is relative IE percentage points versus matched same-style baselines, not raw IE.")
        self.stdout.write(f"Overall: {overall_path}")
        self.stdout.write(f"By stage: {stage_path}")
        self.stdout.write(f"By customer/category/stage: {slice_path}")
        self.stdout.write(self.style.SUCCESS("Completed."))
