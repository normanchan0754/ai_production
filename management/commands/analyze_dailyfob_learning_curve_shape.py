import csv
import random
from collections import defaultdict
from pathlib import Path
from statistics import median

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


MIN_STYLES_PER_SUMMARY = 5
BOOTSTRAP_ITERATIONS = 1000
RANDOM_SEED = 20261110
MAX_LEARNING_DAY = 30


def clean(value):
    return str(value or "").strip().upper()


def percentile(values, p):
    values = sorted(values)
    if not values:
        return ""
    position = (len(values) - 1) * p
    lower = int(position)
    upper = min(lower + 1, len(values) - 1)
    fraction = position - lower
    return values[lower] * (1 - fraction) + values[upper] * fraction


def bootstrap_ci(values, seed):
    if len(values) < 2:
        return "", ""
    rng = random.Random(seed)
    samples = []
    for _ in range(BOOTSTRAP_ITERATIONS):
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
        "Analyze day-by-day learning curve shape from complete DialyFob history. "
        "Read-only; exports CSV reports."
    )

    def add_arguments(self, parser):
        parser.add_argument("--report-suffix", default="",
                            help="Optional suffix, e.g. shape_v1.")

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

        # Aggregate source rows to one FACTORY + GROUP + STYLE + date cell.
        daily = defaultdict(lambda: {
            "QTY": 0.0, "IE_NUMERATOR": 0.0, "HOURS": 0.0,
            "SOURCE_ROWS": 0, "VALID_IE_ROWS": 0,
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
            cell["SOURCE_ROWS"] += 1
            if wie > 0 and hours > 0:
                cell["IE_NUMERATOR"] += qty * wie
                cell["HOURS"] += hours
                cell["VALID_IE_ROWS"] += 1
            else:
                invalid_ie_rows += 1

        curves = defaultdict(list)
        for (factory, group, style, prod_date), values in daily.items():
            curves[(factory, group, style)].append((prod_date, values))

        detail = []
        coverage = []
        summary_buckets = defaultdict(list)

        for curve_no, ((factory, group, style), dates) in enumerate(sorted(curves.items()), start=1):
            dates.sort(key=lambda item: item[0])

            # Learning day counts every positive-QTY production date, including
            # dates whose IE is invalid. IE metrics use valid WIE and hours only.
            baseline_num = 0.0
            baseline_hours = 0.0
            baseline_valid_days = 0
            for learning_day, (_, values) in enumerate(dates, start=1):
                if learning_day > 2:
                    break
                if values["HOURS"] > 0 and values["IE_NUMERATOR"] > 0:
                    baseline_num += values["IE_NUMERATOR"]
                    baseline_hours += values["HOURS"]
                    baseline_valid_days += 1

            baseline_ie = (
                baseline_num / baseline_hours * 100
                if baseline_hours > 0 and baseline_valid_days >= 2 else None
            )

            cumulative_num = 0.0
            cumulative_hours = 0.0
            cumulative_qty = 0.0
            valid_days_to_date = 0
            valid_daily_ies = []

            for learning_day, (prod_date, values) in enumerate(dates, start=1):
                cumulative_qty += values["QTY"]
                daily_ie = None
                if values["HOURS"] > 0 and values["IE_NUMERATOR"] > 0:
                    daily_ie = values["IE_NUMERATOR"] / values["HOURS"] * 100
                    cumulative_num += values["IE_NUMERATOR"]
                    cumulative_hours += values["HOURS"]
                    valid_days_to_date += 1
                    valid_daily_ies.append(daily_ie)

                cumulative_ie = (
                    cumulative_num / cumulative_hours * 100
                    if cumulative_hours > 0 else None
                )
                daily_delta = daily_ie - baseline_ie if daily_ie is not None and baseline_ie is not None else None
                cumulative_delta = cumulative_ie - baseline_ie if cumulative_ie is not None and baseline_ie is not None else None

                record = {
                    "FACTORY": factory,
                    "GROUP": group,
                    "STYLE": style,
                    "PROD_DATE": prod_date.isoformat(),
                    "LEARNING_DAY": learning_day,
                    "LEARNING_DAY_BUCKET": str(learning_day) if learning_day <= MAX_LEARNING_DAY else f"{MAX_LEARNING_DAY + 1}+",
                    "DAILY_QTY": round(values["QTY"], 2),
                    "CUMULATIVE_QTY": round(cumulative_qty, 2),
                    "DAILY_IE_PERCENT": round(daily_ie, 4) if daily_ie is not None else "",
                    "CUMULATIVE_IE_PERCENT": round(cumulative_ie, 4) if cumulative_ie is not None else "",
                    "BASELINE_IE_PERCENT_D01_D02": round(baseline_ie, 4) if baseline_ie is not None else "",
                    "DAILY_IMPROVEMENT_PP": round(daily_delta, 4) if daily_delta is not None else "",
                    "CUMULATIVE_IMPROVEMENT_PP": round(cumulative_delta, 4) if cumulative_delta is not None else "",
                    "VALID_IE_DAYS_TO_DATE": valid_days_to_date,
                    "VALID_IE_ROWS": values["VALID_IE_ROWS"],
                }
                detail.append(record)

                if learning_day <= MAX_LEARNING_DAY and cumulative_delta is not None:
                    summary_buckets[(factory, group, learning_day)].append({
                        "STYLE": style,
                        "DAILY_IE": daily_ie,
                        "CUMULATIVE_IE": cumulative_ie,
                        "DAILY_DELTA": daily_delta,
                        "CUMULATIVE_DELTA": cumulative_delta,
                    })

            coverage.append({
                "FACTORY": factory,
                "GROUP": group,
                "STYLE": style,
                "PRODUCTION_DAYS": len(dates),
                "BASELINE_VALID_IE_DAYS_D01_D02": baseline_valid_days,
                "BASELINE_STATUS": "QUALIFIED" if baseline_ie is not None else "INSUFFICIENT",
                "LAST_LEARNING_DAY": len(dates),
            })

        summary = []
        for (factory, group, learning_day), rows in sorted(summary_buckets.items()):
            # One row per style per learning day.
            values_by_style = {}
            for row in rows:
                values_by_style[row["STYLE"]] = row
            rows = list(values_by_style.values())
            if len(rows) < MIN_STYLES_PER_SUMMARY:
                continue

            cumulative_deltas = [r["CUMULATIVE_DELTA"] for r in rows]
            daily_ies = [r["DAILY_IE"] for r in rows if r["DAILY_IE"] is not None]
            daily_deltas = [r["DAILY_DELTA"] for r in rows if r["DAILY_DELTA"] is not None]
            cumulative_ies = [r["CUMULATIVE_IE"] for r in rows if r["CUMULATIVE_IE"] is not None]
            low, high = bootstrap_ci(cumulative_deltas, RANDOM_SEED + learning_day + len(rows))

            summary.append({
                "FACTORY": factory,
                "GROUP": group,
                "LEARNING_DAY": learning_day,
                "STYLE_COUNT": len(rows),
                "MEDIAN_DAILY_IE_PERCENT": round(median(daily_ies), 4) if daily_ies else "",
                "MEDIAN_CUMULATIVE_IE_PERCENT": round(median(cumulative_ies), 4) if cumulative_ies else "",
                "MEDIAN_DAILY_IMPROVEMENT_PP": round(median(daily_deltas), 4) if daily_deltas else "",
                "MEDIAN_CUMULATIVE_IMPROVEMENT_PP": round(median(cumulative_deltas), 4),
                "POSITIVE_CUMULATIVE_IMPROVEMENT_PCT": round(
                    100 * sum(v > 0 for v in cumulative_deltas) / len(cumulative_deltas), 1
                ),
                "BOOTSTRAP_95CI_LOW_PP": low,
                "BOOTSTRAP_95CI_HIGH_PP": high,
            })

        report_dir = Path(settings.BASE_DIR) / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        suffix_text = f"_{suffix}" if suffix else ""

        detail_path = report_dir / f"dailyfob_learning_curve_shape_detail{suffix_text}.csv"
        summary_path = report_dir / f"dailyfob_learning_curve_shape_summary{suffix_text}.csv"
        coverage_path = report_dir / f"dailyfob_learning_curve_shape_coverage{suffix_text}.csv"

        detail_fields = [
            "FACTORY", "GROUP", "STYLE", "PROD_DATE", "LEARNING_DAY",
            "LEARNING_DAY_BUCKET", "DAILY_QTY", "CUMULATIVE_QTY",
            "DAILY_IE_PERCENT", "CUMULATIVE_IE_PERCENT",
            "BASELINE_IE_PERCENT_D01_D02", "DAILY_IMPROVEMENT_PP",
            "CUMULATIVE_IMPROVEMENT_PP", "VALID_IE_DAYS_TO_DATE", "VALID_IE_ROWS",
        ]
        summary_fields = [
            "FACTORY", "GROUP", "LEARNING_DAY", "STYLE_COUNT",
            "MEDIAN_DAILY_IE_PERCENT", "MEDIAN_CUMULATIVE_IE_PERCENT",
            "MEDIAN_DAILY_IMPROVEMENT_PP", "MEDIAN_CUMULATIVE_IMPROVEMENT_PP",
            "POSITIVE_CUMULATIVE_IMPROVEMENT_PCT",
            "BOOTSTRAP_95CI_LOW_PP", "BOOTSTRAP_95CI_HIGH_PP",
        ]
        coverage_fields = [
            "FACTORY", "GROUP", "STYLE", "PRODUCTION_DAYS",
            "BASELINE_VALID_IE_DAYS_D01_D02", "BASELINE_STATUS", "LAST_LEARNING_DAY",
        ]

        write_csv(detail_path, detail_fields, detail)
        write_csv(summary_path, summary_fields, summary)
        write_csv(coverage_path, coverage_fields, coverage)

        self.stdout.write(self.style.SUCCESS("=== DAILY LEARNING CURVE SHAPE ANALYSIS ==="))
        self.stdout.write("Read-only: no database records were changed.")
        self.stdout.write("Learning day = ordinal positive-QTY production date using all available history.")
        self.stdout.write("IE = SUM(QTY * WIE) / SUM(actual sewing hours) * 100; invalid IE rows are excluded.")
        self.stdout.write(f"Source rows: {source_rows:,}; invalid IE rows: {invalid_ie_rows:,}; blank dimensions: {blank_dimension_rows:,}")
        self.stdout.write(f"FACTORY/GROUP/STYLE curves: {len(curves):,}")
        self.stdout.write(f"Daily detail rows: {len(detail):,}; daily summary rows: {len(summary):,}")
        self.stdout.write(f"DETAIL CSV: {detail_path}")
        self.stdout.write(f"SUMMARY CSV: {summary_path}")
        self.stdout.write(f"COVERAGE CSV: {coverage_path}")
