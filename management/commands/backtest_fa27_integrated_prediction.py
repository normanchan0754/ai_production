import csv
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


SEASON_ORDER = ("SP26", "SU26", "FA26", "HO26")
CAPABILITY_STAGES = ("D01-03", "D04-10", "D11-20", "D21+")
LEARNING_STAGE_MAP = {
    "D04-10": "D06-10",
    "D11-20": "D11-20",
    "D21+": "D21+",
}
CAPABILITY_FILE = "Season_Group_Style_Capability.csv"
LEARNING_FILE = "Season_Group_Style_Learning_Curve.csv"


def read_csv(path):
    if not path.exists():
        raise CommandError(f"Missing input file: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def clean(value):
    return str(value or "").strip()


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def add_stat(index, key, row):
    item = index.setdefault(key, {
        "ie_hours": 0.0,
        "labor_hours": 0.0,
        "qty": 0.0,
        "observations": 0,
        "styles": set(),
    })
    item["ie_hours"] += number(row.get("IE_HOURS")) or 0.0
    item["labor_hours"] += number(row.get("LABOR_HOURS")) or 0.0
    item["qty"] += number(row.get("QTY")) or 0.0
    item["observations"] += int(number(row.get("OBSERVATIONS")) or 0)
    style = clean(row.get("STYLE"))
    if style:
        item["styles"].add(style)


def stat_efficiency(item):
    if not item or item["labor_hours"] <= 0:
        return None
    return item["ie_hours"] / item["labor_hours"] * 100


def build_capability_index(rows, excluded_style):
    exact = {}
    category = {}
    customer = {}
    group = {}

    for row in rows:
        if clean(row.get("STAGE")) != "D01-03":
            continue
        if clean(row.get("STYLE")) == excluded_style:
            continue

        factory = clean(row.get("FACTORY"))
        group_name = clean(row.get("GROUP"))
        customer_name = clean(row.get("CUSTOMER"))
        category_name = clean(row.get("STYLE_TYPE"))
        if not all((factory, group_name)):
            continue

        add_stat(exact, (
            customer_name, category_name, factory, group_name
        ), row)
        add_stat(category, (
            category_name, factory, group_name
        ), row)
        add_stat(customer, (
            customer_name, factory, group_name
        ), row)
        add_stat(group, (factory, group_name), row)

    return exact, category, customer, group


def choose_capability(index, customer, category, factory, group):
    exact, category_index, customer_index, group_index = index
    candidates = (
        (exact.get((customer, category, factory, group)),
         "CUSTOMER_CATEGORY_GROUP"),
        (category_index.get((category, factory, group)),
         "CATEGORY_GROUP"),
        (customer_index.get((customer, factory, group)),
         "CUSTOMER_GROUP"),
        (group_index.get((factory, group)),
         "GROUP"),
    )
    for item, level in candidates:
        efficiency = stat_efficiency(item)
        if efficiency is not None:
            return efficiency, level, item
    return None, "NO_HISTORY", None


def build_learning_index(rows, excluded_style):
    customer_index = {}
    group_index = {}

    for row in rows:
        if clean(row.get("STYLE")) == excluded_style:
            continue
        season = clean(row.get("SEASON"))
        customer = clean(row.get("CUSTOMER"))
        factory = clean(row.get("FACTORY"))
        group = clean(row.get("GROUP"))
        stage = clean(row.get("LEARNING_STAGE"))
        if not all((season, factory, group, stage)):
            continue
        add_stat(customer_index, (
            customer, factory, group, stage
        ), row)
        add_stat(group_index, (factory, group, stage), row)

    return customer_index, group_index


def learning_delta(index, customer, factory, group, stage):
    customer_index, group_index = index
    base_customer = customer_index.get((customer, factory, group, "D03-05"))
    stage_customer = customer_index.get((customer, factory, group, stage))

    base = stat_efficiency(base_customer)
    current = stat_efficiency(stage_customer)
    if base is not None and current is not None:
        return current - base, "CUSTOMER_GROUP", stage_customer

    base_group = group_index.get((factory, group, "D03-05"))
    stage_group = group_index.get((factory, group, stage))
    base = stat_efficiency(base_group)
    current = stat_efficiency(stage_group)
    if base is not None and current is not None:
        return current - base, "GROUP", stage_group

    return None, "NO_HISTORY", None


def style_balanced_metrics(rows, prediction_field):
    by_style = defaultdict(list)
    for row in rows:
        by_style[(row["FACTORY"], row["STYLE"])].append(row)

    style_mae = []
    style_mse = []
    style_bias = []
    for style_rows in by_style.values():
        errors = [
            row[prediction_field] - row["ACTUAL_EFFICIENCY_PCT"]
            for row in style_rows
        ]
        style_mae.append(mean(abs(error) for error in errors))
        style_mse.append(mean(error * error for error in errors))
        style_bias.append(mean(errors))

    if not style_mae:
        return {
            "STYLE_COUNT": 0,
            "ROW_COUNT": 0,
            "MAE_PP": "",
            "RMSE_PP": "",
            "BIAS_PP": "",
        }

    return {
        "STYLE_COUNT": len(style_mae),
        "ROW_COUNT": sum(len(items) for items in by_style.values()),
        "MAE_PP": round(mean(style_mae), 4),
        "RMSE_PP": round(math.sqrt(mean(style_mse)), 4),
        "BIAS_PP": round(mean(style_bias), 4),
    }


class Command(BaseCommand):
    help = (
        "Run a chronological backtest of FA27 capability plus learning curve. "
        "Uses historical CSV reports only and does not query or modify the DB."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        capability_rows = read_csv(report_dir / CAPABILITY_FILE)
        learning_rows = read_csv(report_dir / LEARNING_FILE)

        if not capability_rows or not learning_rows:
            raise CommandError("Historical capability or learning report is empty.")

        required_capability = {
            "SEASON", "CUSTOMER", "FACTORY", "GROUP", "STYLE",
            "STYLE_TYPE", "STAGE", "IE_HOURS", "LABOR_HOURS",
            "OBSERVATIONS",
        }
        required_learning = {
            "SEASON", "CUSTOMER", "FACTORY", "GROUP", "STYLE", "LEARNING_STAGE",
            "IE_HOURS", "LABOR_HOURS", "OBSERVATIONS",
        }
        missing_capability = required_capability - set(capability_rows[0])
        missing_learning = required_learning - set(learning_rows[0])
        if missing_capability or missing_learning:
            missing = []
            if missing_capability:
                missing.append(
                    "Capability: " + ", ".join(sorted(missing_capability))
                )
            if missing_learning:
                missing.append(
                    "Learning: " + ", ".join(sorted(missing_learning))
                )
            raise CommandError("Missing required columns. " + " | ".join(missing))

        detail_rows = []
        summary_rows = []
        total_skipped = 0

        # Rolling-origin validation: each test season only sees earlier seasons.
        # SP26 is not scored because this source contains no earlier season.
        for target_season in SEASON_ORDER:
            target_position = SEASON_ORDER.index(target_season)
            training_seasons = set(SEASON_ORDER[:target_position])
            if not training_seasons:
                continue

            train_capability = [
                row for row in capability_rows
                if clean(row.get("SEASON")) in training_seasons
            ]
            test_capability = [
                row for row in capability_rows
                if clean(row.get("SEASON")) == target_season
            ]
            train_learning = [
                row for row in learning_rows
                if clean(row.get("SEASON")) in training_seasons
            ]

            if not train_capability or not train_learning or not test_capability:
                continue

            styles = sorted({
                clean(row.get("STYLE")) for row in test_capability
                if clean(row.get("STYLE"))
            })
            capability_cache = {
                style: build_capability_index(train_capability, style)
                for style in styles
            }
            learning_cache = {
                style: build_learning_index(train_learning, style)
                for style in styles
            }

            season_predictions = []
            for actual_row in test_capability:
                style = clean(actual_row.get("STYLE"))
                factory = clean(actual_row.get("FACTORY"))
                group = clean(actual_row.get("GROUP"))
                customer = clean(actual_row.get("CUSTOMER"))
                category = clean(actual_row.get("STYLE_TYPE"))
                stage = clean(actual_row.get("STAGE"))

                actual_ie = number(actual_row.get("IE_HOURS"))
                actual_labor = number(actual_row.get("LABOR_HOURS"))
                if (
                    not all((style, factory, group, stage))
                    or actual_ie is None
                    or actual_labor is None
                    or actual_labor <= 0
                ):
                    total_skipped += 1
                    continue

                actual_efficiency = actual_ie / actual_labor * 100
                capability_index = capability_cache[style]
                baseline, capability_level, capability_stat = choose_capability(
                    capability_index, customer, category, factory, group
                )
                if baseline is None:
                    total_skipped += 1
                    continue

                delta = 0.0
                learning_level = "BASELINE"
                learning_stat = None
                learning_stage = LEARNING_STAGE_MAP.get(stage)
                if learning_stage:
                    delta, learning_level, learning_stat = learning_delta(
                        learning_cache[style], customer, factory, group, learning_stage
                    )
                    if delta is None:
                        total_skipped += 1
                        continue

                combined = baseline + delta
                season_predictions.append({
                    "TARGET_SEASON": target_season,
                    "TRAIN_SEASONS": ";".join(sorted(training_seasons)),
                    "FACTORY": factory,
                    "GROUP": group,
                    "STYLE": style,
                    "CUSTOMER": customer,
                    "CATEGORY": category,
                    "CAPABILITY_STAGE": stage,
                    "LEARNING_STAGE": learning_stage or "D03-05_BASELINE",
                    "CAPABILITY_REFERENCE_LEVEL": capability_level,
                    "LEARNING_REFERENCE_LEVEL": learning_level,
                    "CAPABILITY_BASE_EFFICIENCY_PCT": round(baseline, 4),
                    "LEARNING_DELTA_PP": round(delta, 4),
                    "PREDICTED_BASELINE_ONLY_PCT": round(baseline, 4),
                    "PREDICTED_COMBINED_PCT": round(combined, 4),
                    "ACTUAL_EFFICIENCY_PCT": round(actual_efficiency, 4),
                    "BASELINE_ERROR_PP": round(
                        baseline - actual_efficiency, 4
                    ),
                    "COMBINED_ERROR_PP": round(
                        combined - actual_efficiency, 4
                    ),
                    "CAPABILITY_REFERENCE_STYLE_COUNT": (
                        len(capability_stat["styles"]) if capability_stat else 0
                    ),
                    "CAPABILITY_REFERENCE_OBSERVATIONS": (
                        capability_stat["observations"] if capability_stat else 0
                    ),
                    "LEARNING_REFERENCE_OBSERVATIONS": (
                        learning_stat["observations"] if learning_stat else 0
                    ),
                })

            detail_rows.extend(season_predictions)
            for model_name, field in (
                ("CAPABILITY_ONLY", "PREDICTED_BASELINE_ONLY_PCT"),
                ("CAPABILITY_PLUS_LEARNING", "PREDICTED_COMBINED_PCT"),
            ):
                metrics = style_balanced_metrics(season_predictions, field)
                summary_rows.append({
                    "TARGET_SEASON": target_season,
                    "TRAIN_SEASONS": ";".join(sorted(training_seasons)),
                    "MODEL": model_name,
                    **metrics,
                })

        if not detail_rows:
            raise CommandError(
                "No backtest predictions could be generated. "
                "Check season coverage and historical reference data."
            )

        # Overall metrics use the same style-balanced weighting as each season.
        for model_name, field in (
            ("CAPABILITY_ONLY", "PREDICTED_BASELINE_ONLY_PCT"),
            ("CAPABILITY_PLUS_LEARNING", "PREDICTED_COMBINED_PCT"),
        ):
            metrics = style_balanced_metrics(detail_rows, field)
            summary_rows.append({
                "TARGET_SEASON": "ALL_TEST_SEASONS",
                "TRAIN_SEASONS": "ROLLING_ORIGIN",
                "MODEL": model_name,
                **metrics,
            })

        summary_path = report_dir / "FA27_GROUP_Backtest_Summary.csv"
        detail_path = report_dir / "FA27_GROUP_Backtest_Detail.csv"
        summary_fields = [
            "TARGET_SEASON", "TRAIN_SEASONS", "MODEL",
            "STYLE_COUNT", "ROW_COUNT", "MAE_PP", "RMSE_PP", "BIAS_PP",
        ]
        detail_fields = [
            "TARGET_SEASON", "TRAIN_SEASONS", "FACTORY", "GROUP", "STYLE",
            "CUSTOMER", "CATEGORY", "CAPABILITY_STAGE", "LEARNING_STAGE",
            "CAPABILITY_REFERENCE_LEVEL", "LEARNING_REFERENCE_LEVEL",
            "CAPABILITY_BASE_EFFICIENCY_PCT", "LEARNING_DELTA_PP",
            "PREDICTED_BASELINE_ONLY_PCT", "PREDICTED_COMBINED_PCT",
            "ACTUAL_EFFICIENCY_PCT", "BASELINE_ERROR_PP", "COMBINED_ERROR_PP",
            "CAPABILITY_REFERENCE_STYLE_COUNT",
            "CAPABILITY_REFERENCE_OBSERVATIONS",
            "LEARNING_REFERENCE_OBSERVATIONS",
        ]
        write_csv(summary_path, summary_fields, summary_rows)
        write_csv(detail_path, detail_fields, detail_rows)

        self.stdout.write(self.style.SUCCESS(
            "=== FA27 GROUP INTEGRATED BACKTEST COMPLETED ==="
        ))
        self.stdout.write(
            "Rolling-origin seasons: SU26, FA26, HO26 "
            "(each season uses earlier seasons only)."
        )
        self.stdout.write(f"Backtest prediction rows: {len(detail_rows):,}")
        self.stdout.write(f"Skipped rows without valid references: {total_skipped:,}")
        self.stdout.write(f"Summary: {summary_path}")
        self.stdout.write(f"Detail: {detail_path}")
        self.stdout.write(
            "Capability references exclude the target STYLE itself. "
            "The target season and target STYLE are excluded from both capability "
            "and learning reference data."
        )
        self.stdout.write(
            "CSV-only operation; production database was not queried or changed."
        )
