import csv
import random
from collections import defaultdict
from pathlib import Path
from statistics import median

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


STAGES = (
    ("D01-02", 1, 2),
    ("D03-05", 3, 5),
    ("D06-10", 6, 10),
    ("D11-20", 11, 20),
    ("D21+", 21, None),
)
MIN_BASELINE_VALID_DAYS = 2
MIN_STAGE_VALID_DAYS = 2
MIN_STYLES_PER_GROUP_SUMMARY = 5
BOOTSTRAP_ITERATIONS = 1000
RANDOM_SEED = 20261109


def clean(value):
    return str(value or "").strip().upper()


def stage_for(day):
    for name, first, last in STAGES:
        if day >= first and (last is None or day <= last):
            return name
    return None


def percentile(values, p):
    values = sorted(values)
    if not values:
        return ""
    position = (len(values) - 1) * p
    lower = int(position)
    upper = min(lower + 1, len(values) - 1)
    fraction = position - lower
    return values[lower] * (1 - fraction) + values[upper] * fraction


def bootstrap_ci(values, iterations=BOOTSTRAP_ITERATIONS, seed=RANDOM_SEED):
    if len(values) < 2:
        return "", ""
    rng = random.Random(seed)
    samples = []
    for _ in range(iterations):
        sample = [values[rng.randrange(len(values))] for _ in values]
        samples.append(median(sample))
    return round(percentile(samples, 0.025), 4), round(percentile(samples, 0.975), 4)


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


class Command(BaseCommand):
    help = (
        "Analyze GROUP learning curves using each style's complete production "
        "history. Read-only; exports CSV reports."
    )

    def add_arguments(self, parser):
        parser.add_argument("--report-suffix", default="",
                            help="Optional suffix, e.g. allhistory.")

    def handle(self, *args, **options):
        suffix = clean(options["report_suffix"]).strip("_-")
        if suffix and not all(c.isalnum() or c in "_-" for c in suffix):
            raise CommandError("--report-suffix may contain only letters, numbers, _ and -.")

        try:
            model = apps.get_model("pki", "DialyFob")
        except LookupError as exc:
            raise CommandError("Cannot find pki.DialyFob.") from exc

        queryset = model.objects.filter(
            qty_int__gt=0,
            prod_date__isnull=False,
        ).values(
            "fty_text", "group_text", "style_text", "prod_date",
            "qty_int", "wkie_float", "wkhour_float",
        ).order_by("prod_date")

        # One daily cell per FACTORY + GROUP + STYLE + production date.
        daily = defaultdict(lambda: {
            "QTY": 0.0, "IE_NUMERATOR": 0.0, "HOURS": 0.0,
        })
        source_rows = 0
        invalid_ie_rows = 0
        blank_dimension_rows = 0

        for row in queryset.iterator(chunk_size=5000):
            source_rows += 1
            factory = clean(row["fty_text"])
            group = clean(row["group_text"])
            style = clean(row["style_text"])
            prod_date = row["prod_date"]
            if not factory or not group or not style or not prod_date:
                blank_dimension_rows += 1
                continue

            qty = float(row["qty_int"] or 0)
            wie = float(row["wkie_float"] or 0)
            hours = float(row["wkhour_float"] or 0)
            cell = daily[(factory, group, style, prod_date)]
            cell["QTY"] += qty
            if wie > 0 and hours > 0:
                cell["IE_NUMERATOR"] += qty * wie
                cell["HOURS"] += hours
            else:
                invalid_ie_rows += 1

        curves = defaultdict(list)
        for (factory, group, style, prod_date), values in daily.items():
            curves[(factory, group, style)].append((prod_date, values))

        detail = []
        coverage = defaultdict(lambda: {\n            "CURVE_COUNT": 0,\n            "BASELINE_QUALIFIED_COUNT": 0,\n            "BASELINE_INSUFFICIENT_COUNT": 0,\n            "STAGE_QUALIFIED_COUNT": 0,\n        })
        for (factory, group, style), dates in sorted(curves.items()):
            dates.sort(key=lambda x: x[0])
            stage_totals = defaultdict(lambda: {
                "NUMERATOR": 0.0, "HOURS": 0.0, "VALID_DAYS": 0,
            })
            for learning_day, (prod_date, values) in enumerate(dates, start=1):
                stage = stage_for(learning_day)
                if not stage:
                    continue
                if values["HOURS"] > 0 and values["IE_NUMERATOR"] > 0:
                    total = stage_totals[stage]
                    total["NUMERATOR"] += values["IE_NUMERATOR"]
                    total["HOURS"] += values["HOURS"]
                    total["VALID_DAYS"] += 1

            coverage[(factory, group)]["CURVE_COUNT"] += 1
            baseline = stage_totals["D01-02"]
            if (baseline["VALID_DAYS"] < MIN_BASELINE_VALID_DAYS
                    or baseline["HOURS"] <= 0):
                coverage[(factory, group)]["BASELINE_INSUFFICIENT_COUNT"] += 1
                continue
            coverage[(factory, group)]["BASELINE_QUALIFIED_COUNT"] += 1
            baseline_ie = baseline["NUMERATOR"] / baseline["HOURS"] * 100

            for stage_name, _, _ in STAGES[1:]:
                total = stage_totals[stage_name]
                if (total["VALID_DAYS"] < MIN_STAGE_VALID_DAYS
                        or total["HOURS"] <= 0):
                    continue
                stage_ie = total["NUMERATOR"] / total["HOURS"] * 100
                coverage[(factory, group, stage_name)]["STAGE_QUALIFIED_COUNT"] += 1
                detail.append({
                    "FACTORY": factory,
                    "GROUP": group,
                    "STYLE": style,
                    "LEARNING_STAGE": stage_name,
                    "BASELINE_VALID_DAYS": baseline["VALID_DAYS"],
                    "STAGE_VALID_DAYS": total["VALID_DAYS"],
                    "BASELINE_IE_PERCENT": round(baseline_ie, 4),
                    "STAGE_IE_PERCENT": round(stage_ie, 4),
                    "IE_IMPROVEMENT_PP": round(stage_ie - baseline_ie, 4),
                    "IE_IMPROVEMENT_PCT": round(
                        (stage_ie / baseline_ie - 1) * 100, 4
                    ) if baseline_ie > 0 else "",
                })

        # GROUP summaries use one observation per STYLE, with style-cluster bootstrap.
        grouped = defaultdict(list)
        for row in detail:
            grouped[(row["FACTORY"], row["GROUP"], row["LEARNING_STAGE"])].append(row)

        summary = []
        for (factory, group, stage), rows in sorted(grouped.items()):
            values = [float(row["IE_IMPROVEMENT_PP"]) for row in rows]
            if len(values) < MIN_STYLES_PER_GROUP_SUMMARY:
                continue
            low, high = bootstrap_ci(values)
            summary.append({
                "FACTORY": factory,
                "GROUP": group,
                "LEARNING_STAGE": stage,
                "STYLE_COUNT": len(values),
                "MEDIAN_IE_IMPROVEMENT_PP": round(median(values), 4),
                "POSITIVE_STYLE_PCT": round(
                    100 * sum(value > 0 for value in values) / len(values), 1
                ),
                "BOOTSTRAP_95CI_LOW_PP": low,
                "BOOTSTRAP_95CI_HIGH_PP": high,
            })

        # Paired comparison: same FACTORY + STYLE + stage observed in >=2 GROUPs.
        paired_groups = defaultdict(list)
        for row in detail:
            paired_groups[
                (row["FACTORY"], row["STYLE"], row["LEARNING_STAGE"])
            ].append(row)

        paired_detail = []
        paired_summary_buckets = defaultdict(list)
        for (factory, style, stage), rows in paired_groups.items():
            if len({row["GROUP"] for row in rows}) < 2:
                continue
            center = median(float(row["IE_IMPROVEMENT_PP"]) for row in rows)
            for row in rows:
                delta = float(row["IE_IMPROVEMENT_PP"]) - center
                paired_detail.append({
                    "FACTORY": factory,
                    "STYLE": style,
                    "LEARNING_STAGE": stage,
                    "GROUP": row["GROUP"],
                    "IE_IMPROVEMENT_PP": row["IE_IMPROVEMENT_PP"],
                    "SAME_STYLE_STAGE_MEDIAN_IMPROVEMENT_PP": round(center, 4),
                    "GROUP_RELATIVE_LEARNING_PP": round(delta, 4),
                })
                paired_summary_buckets[(factory, row["GROUP"], stage)].append((style, delta))

        paired_summary = []
        for (factory, group, stage), pairs in sorted(paired_summary_buckets.items()):
            by_style = defaultdict(list)
            for style, delta in pairs:
                by_style[style].append(delta)
            values = [median(v) for v in by_style.values()]
            if len(values) < MIN_STYLES_PER_GROUP_SUMMARY:
                continue
            low, high = bootstrap_ci(values, seed=RANDOM_SEED + len(values))
            paired_summary.append({
                "FACTORY": factory,
                "GROUP": group,
                "LEARNING_STAGE": stage,
                "PAIRED_STYLE_COUNT": len(values),
                "MEDIAN_RELATIVE_LEARNING_PP": round(median(values), 4),
                "POSITIVE_STYLE_PCT": round(
                    100 * sum(value > 0 for value in values) / len(values), 1
                ),
                "BOOTSTRAP_95CI_LOW_PP": low,
                "BOOTSTRAP_95CI_HIGH_PP": high,
            })

        report_dir = Path(settings.BASE_DIR) / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        suffix_text = f"_{suffix}" if suffix else ""
        detail_path = report_dir / f"dailyfob_group_learning_curve_detail{suffix_text}.csv"
        summary_path = report_dir / f"dailyfob_group_learning_curve_summary{suffix_text}.csv"
        paired_detail_path = report_dir / f"dailyfob_group_learning_curve_paired_detail{suffix_text}.csv"
        paired_summary_path = report_dir / f"dailyfob_group_learning_curve_paired_summary{suffix_text}.csv"
        coverage_path = report_dir / f"dailyfob_group_learning_curve_coverage{suffix_text}.csv"

        detail_fields = [
            "FACTORY", "GROUP", "STYLE", "LEARNING_STAGE",
            "BASELINE_VALID_DAYS", "STAGE_VALID_DAYS",
            "BASELINE_IE_PERCENT", "STAGE_IE_PERCENT",
            "IE_IMPROVEMENT_PP", "IE_IMPROVEMENT_PCT",
        ]
        summary_fields = [
            "FACTORY", "GROUP", "LEARNING_STAGE", "STYLE_COUNT",
            "MEDIAN_IE_IMPROVEMENT_PP", "POSITIVE_STYLE_PCT",
            "BOOTSTRAP_95CI_LOW_PP", "BOOTSTRAP_95CI_HIGH_PP",
        ]
        paired_detail_fields = [
            "FACTORY", "STYLE", "LEARNING_STAGE", "GROUP",
            "IE_IMPROVEMENT_PP", "SAME_STYLE_STAGE_MEDIAN_IMPROVEMENT_PP",
            "GROUP_RELATIVE_LEARNING_PP",
        ]
        paired_summary_fields = [
            "FACTORY", "GROUP", "LEARNING_STAGE", "PAIRED_STYLE_COUNT",
            "MEDIAN_RELATIVE_LEARNING_PP", "POSITIVE_STYLE_PCT",
            "BOOTSTRAP_95CI_LOW_PP", "BOOTSTRAP_95CI_HIGH_PP",
        ]
        write_csv(detail_path, detail_fields, detail)
        write_csv(summary_path, summary_fields, summary)
        write_csv(paired_detail_path, paired_detail_fields, paired_detail)
        write_csv(paired_summary_path, paired_summary_fields, paired_summary)
        coverage_rows = []
        for key, values in sorted(coverage.items()):
            if len(key) == 2:
                factory, group = key
                stage = "ALL"
            else:
                factory, group, stage = key
            coverage_rows.append({"FACTORY": factory, "GROUP": group, "LEARNING_STAGE": stage, **values})
        coverage_fields = ["FACTORY", "GROUP", "LEARNING_STAGE", "CURVE_COUNT", "BASELINE_QUALIFIED_COUNT", "BASELINE_INSUFFICIENT_COUNT", "STAGE_QUALIFIED_COUNT"]
        write_csv(coverage_path, coverage_fields, coverage_rows)

        self.stdout.write(self.style.SUCCESS("=== GROUP LEARNING CURVE ANALYSIS ==="))
        self.stdout.write("Read-only: no database records were changed.")
        self.stdout.write("Learning day uses the complete available positive-QTY history; no 2025 reset.")
        self.stdout.write("IE = SUM(QTY * WIE) / SUM(actual sewing hours) * 100.")
        self.stdout.write(
            f"Source rows: {source_rows:,}; invalid IE rows: {invalid_ie_rows:,}; "
            f"blank dimension rows: {blank_dimension_rows:,}"
        )
        self.stdout.write(f"FACTORY/GROUP/STYLE curves: {len(curves):,}")
        self.stdout.write(f"Learning-stage detail rows: {len(detail):,}")
        self.stdout.write(f"GROUP-stage summary rows: {len(summary):,}")
        self.stdout.write(f"Paired same-style GROUP detail rows: {len(paired_detail):,}")
        self.stdout.write(f"Paired GROUP-stage summary rows: {len(paired_summary):,}")
        self.stdout.write(f"DETAIL CSV: {detail_path}")
        self.stdout.write(f"SUMMARY CSV: {summary_path}")
        self.stdout.write(f"PAIRED DETAIL CSV: {paired_detail_path}")
        self.stdout.write(f"PAIRED SUMMARY CSV: {paired_summary_path}")
        self.stdout.write(f"COVERAGE CSV: {coverage_path}")
