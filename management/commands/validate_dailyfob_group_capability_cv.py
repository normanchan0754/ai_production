import csv
import hashlib
import math
from collections import defaultdict
from pathlib import Path
from statistics import median

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


FOLD_COUNT = 5
MIN_STAGE_STYLES = 3
MIN_SLICE_STYLES = 5
SHRINKAGE_PRIOR_STYLES = 10
DIRECTION_EPSILON_PP = 0.05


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


def fold_for_style(style):
    # Stable across machines and Python processes; all rows for one STYLE
    # are always assigned to the same fold.
    digest = hashlib.sha256(style.encode("utf-8")).hexdigest()
    return int(digest[:12], 16) % FOLD_COUNT


def shrink(raw_value, style_count, parent_value):
    weight = style_count / (style_count + SHRINKAGE_PRIOR_STYLES)
    return parent_value + (raw_value - parent_value) * weight


def build_estimates(rows):
    groups = defaultdict(list)
    stages = defaultdict(list)
    slices = defaultdict(list)

    for row in rows:
        group_key = (row["factory"], row["group"])
        stage_key = group_key + (row["stage"],)
        slice_key = group_key + (
            row["customer"], row["category"], row["stage"]
        )
        groups[group_key].append(row)
        stages[stage_key].append(row)
        slices[slice_key].append(row)

    overall = {}
    stage_estimates = {}
    slice_estimates = {}

    # GROUP estimate: median of eligible stage medians, then shrink to zero.
    for group_key, items in groups.items():
        stage_medians = []
        for stage in sorted({item["stage"] for item in items}):
            stage_items = [item for item in items if item["stage"] == stage]
            style_count = len({item["style"] for item in stage_items})
            if style_count >= MIN_STAGE_STYLES:
                stage_medians.append(median(
                    item["delta"] for item in stage_items
                ))
        if not stage_medians:
            continue

        style_count = len({item["style"] for item in items})
        raw = median(stage_medians)
        overall[group_key] = shrink(raw, style_count, 0.0)

    # GROUP x STAGE estimate, shrunk toward the GROUP estimate.
    for stage_key, items in stages.items():
        style_count = len({item["style"] for item in items})
        if style_count < MIN_STAGE_STYLES:
            continue
        parent = overall.get(stage_key[:2])
        if parent is None:
            continue
        raw = median(item["delta"] for item in items)
        stage_estimates[stage_key] = shrink(raw, style_count, parent)

    # GROUP x CUSTOMER x CATEGORY x STAGE estimate.
    for slice_key, items in slices.items():
        style_count = len({item["style"] for item in items})
        if style_count < MIN_SLICE_STYLES:
            continue

        group_key = slice_key[:2]
        stage_key = slice_key[:2] + (slice_key[-1],)
        parent = stage_estimates.get(stage_key)
        if parent is None:
            parent = overall.get(group_key)
        if parent is None:
            continue

        raw = median(item["delta"] for item in items)
        slice_estimates[slice_key] = shrink(raw, style_count, parent)

    return overall, stage_estimates, slice_estimates


def style_balanced_metrics(records, model_name):
    by_style = defaultdict(list)
    for row in records:
        by_style[(row["factory"], row["style"])].append(row)

    style_mae = []
    style_mse = []
    style_bias = []
    style_sign_match = []
    style_direction_accuracy = []
    style_direction_coverage = []

    for style_rows in by_style.values():
        errors = [r[model_name] - r["actual"] for r in style_rows]
        style_mae.append(sum(abs(e) for e in errors) / len(errors))
        style_mse.append(sum(e * e for e in errors) / len(errors))
        style_bias.append(sum(errors) / len(errors))

        actual_direction_rows = [
            r for r in style_rows
            if abs(r["actual"]) > DIRECTION_EPSILON_PP
        ]
        if actual_direction_rows:
            matched = sum(
                1 for r in actual_direction_rows
                if abs(r[model_name]) > DIRECTION_EPSILON_PP
                and (r[model_name] > 0) == (r["actual"] > 0)
            )
            style_sign_match.append(matched / len(actual_direction_rows))

        predicted_direction_rows = [
            r for r in style_rows
            if abs(r[model_name]) > DIRECTION_EPSILON_PP
        ]
        style_direction_coverage.append(
            len(predicted_direction_rows) / len(style_rows)
        )
        if predicted_direction_rows:
            correct = sum(
                1 for r in predicted_direction_rows
                if abs(r["actual"]) > DIRECTION_EPSILON_PP
                and (r[model_name] > 0) == (r["actual"] > 0)
            )
            style_direction_accuracy.append(
                correct / len(predicted_direction_rows)
            )

    if not style_mae:
        return {
            "STYLE_COUNT": 0,
            "ROW_COUNT": 0,
            "MAE_PP": "",
            "RMSE_PP": "",
            "BIAS_PP": "",
            "SIGN_MATCH_PCT": "",
            "DIRECTION_ACCURACY_PCT": "",
            "DIRECTION_COVERAGE_PCT": "",
        }

    row_count = sum(len(v) for v in by_style.values())
    return {
        "STYLE_COUNT": len(by_style),
        "ROW_COUNT": row_count,
        "MAE_PP": round(sum(style_mae) / len(style_mae), 4),
        "RMSE_PP": round(math.sqrt(sum(style_mse) / len(style_mse)), 4),
        "BIAS_PP": round(sum(style_bias) / len(style_bias), 4),
        "SIGN_MATCH_PCT": (
            round(100 * sum(style_sign_match) / len(style_sign_match), 2)
            if style_sign_match else ""
        ),
        "DIRECTION_ACCURACY_PCT": (
            round(
                100 * sum(style_direction_accuracy)
                / len(style_direction_accuracy), 2
            ) if style_direction_accuracy else ""
        ),
        "DIRECTION_COVERAGE_PCT": round(
            100 * sum(style_direction_coverage)
            / len(style_direction_coverage), 2
        ),
    }


class Command(BaseCommand):
    help = (
        "Run STYLE-grouped 5-fold validation for GROUP capability "
        "adjustments without training on held-out STYLE records."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        source_path = (
            report_dir
            / "dailyfob_group_customer_category_stage_detail.csv"
        )
        source = read_csv(source_path)

        required = {
            "FACTORY", "GROUP", "STYLE", "CUSTOMER_TEXT", "CATEGORY",
            "LEARNING_STAGE", "VALID_IE_HOURS", "DELTA_IE_PP",
        }
        missing = required - set(source[0].keys() if source else [])
        if missing:
            raise CommandError(
                "Input CSV is missing columns: " + ", ".join(sorted(missing))
            )

        valid_rows = []
        for row in source:
            factory = clean(row.get("FACTORY"))
            group = clean(row.get("GROUP"))
            style = clean(row.get("STYLE"))
            customer = clean(row.get("CUSTOMER_TEXT"))
            category = clean(row.get("CATEGORY"))
            stage = clean(row.get("LEARNING_STAGE"))
            try:
                hours = float(row.get("VALID_IE_HOURS") or 0)
                delta = float(row.get("DELTA_IE_PP"))
            except (TypeError, ValueError):
                continue

            if not all((factory, group, style, customer, category, stage)):
                continue
            if hours <= 0 or not math.isfinite(delta):
                continue

            valid_rows.append({
                "factory": factory,
                "group": group,
                "style": style,
                "customer": customer,
                "category": category,
                "stage": stage,
                "delta": delta,
                "fold": fold_for_style(style),
            })

        if not valid_rows:
            raise CommandError("No valid rows found in the input report.")

        all_predictions = []
        fold_metrics = []

        for fold in range(FOLD_COUNT):
            train_rows = [r for r in valid_rows if r["fold"] != fold]
            test_rows = [r for r in valid_rows if r["fold"] == fold]
            if not test_rows:
                continue

            overall, stage_estimates, slice_estimates = build_estimates(
                train_rows
            )

            fold_predictions = []
            for row in test_rows:
                group_key = (row["factory"], row["group"])
                stage_key = group_key + (row["stage"],)
                slice_key = group_key + (
                    row["customer"], row["category"], row["stage"]
                )

                group_prediction = overall.get(group_key, 0.0)
                stage_prediction = stage_estimates.get(
                    stage_key, group_prediction
                )
                slice_prediction = slice_estimates.get(
                    slice_key, stage_prediction
                )

                fold_predictions.append({
                    "FOLD": fold + 1,
                    "FACTORY": row["factory"],
                    "GROUP": row["group"],
                    "STYLE": row["style"],
                    "CUSTOMER_TEXT": row["customer"],
                    "CATEGORY": row["category"],
                    "LEARNING_STAGE": row["stage"],
                    "ACTUAL_DELTA_IE_PP": row["delta"],
                    "MODEL_A_ZERO": 0.0,
                    "MODEL_B_GROUP": round(group_prediction, 6),
                    "MODEL_C_HIERARCHICAL": round(slice_prediction, 6),
                    "MODEL_C_LEVEL": (
                        "SLICE" if slice_key in slice_estimates
                        else "STAGE" if stage_key in stage_estimates
                        else "GROUP" if group_key in overall
                        else "ZERO_FALLBACK"
                    ),
                })

            all_predictions.extend(fold_predictions)
            metric_records = [
                {
                    "factory": r["FACTORY"],
                    "style": r["STYLE"],
                    "actual": r["ACTUAL_DELTA_IE_PP"],
                    "MODEL_A_ZERO": r["MODEL_A_ZERO"],
                    "MODEL_B_GROUP": r["MODEL_B_GROUP"],
                    "MODEL_C_HIERARCHICAL": r["MODEL_C_HIERARCHICAL"],
                }
                for r in fold_predictions
            ]
            for model in (
                "MODEL_A_ZERO", "MODEL_B_GROUP", "MODEL_C_HIERARCHICAL"
            ):
                metrics = style_balanced_metrics(metric_records, model)
                fold_metrics.append({
                    "FOLD": fold + 1,
                    "MODEL": model,
                    **metrics,
                })

        summary_rows = []
        for model in (
            "MODEL_A_ZERO", "MODEL_B_GROUP", "MODEL_C_HIERARCHICAL"
        ):
            metric_records = [
                {
                    "factory": r["FACTORY"],
                    "style": r["STYLE"],
                    "actual": r["ACTUAL_DELTA_IE_PP"],
                    "MODEL_A_ZERO": r["MODEL_A_ZERO"],
                    "MODEL_B_GROUP": r["MODEL_B_GROUP"],
                    "MODEL_C_HIERARCHICAL": r["MODEL_C_HIERARCHICAL"],
                }
                for r in all_predictions
            ]
            metrics = style_balanced_metrics(metric_records, model)
            summary_rows.append({"MODEL": model, **metrics})

        # Improvement is measured against the zero-adjustment baseline.
        baseline_mae = next(
            float(r["MAE_PP"]) for r in summary_rows
            if r["MODEL"] == "MODEL_A_ZERO"
        )
        for row in summary_rows:
            mae = float(row["MAE_PP"]) if row["MAE_PP"] != "" else 0.0
            row["MAE_IMPROVEMENT_VS_A_PCT"] = (
                round((baseline_mae - mae) / baseline_mae * 100, 2)
                if baseline_mae else 0.0
            )

        summary_fields = [
            "MODEL", "STYLE_COUNT", "ROW_COUNT", "MAE_PP", "RMSE_PP",
            "BIAS_PP", "SIGN_MATCH_PCT", "DIRECTION_ACCURACY_PCT",
            "DIRECTION_COVERAGE_PCT", "MAE_IMPROVEMENT_VS_A_PCT",
        ]
        fold_fields = [
            "FOLD", "MODEL", "STYLE_COUNT", "ROW_COUNT", "MAE_PP",
            "RMSE_PP", "BIAS_PP", "SIGN_MATCH_PCT",
            "DIRECTION_ACCURACY_PCT", "DIRECTION_COVERAGE_PCT",
        ]
        prediction_fields = [
            "FOLD", "FACTORY", "GROUP", "STYLE", "CUSTOMER_TEXT",
            "CATEGORY", "LEARNING_STAGE", "ACTUAL_DELTA_IE_PP",
            "MODEL_A_ZERO", "MODEL_B_GROUP", "MODEL_C_HIERARCHICAL",
            "MODEL_C_LEVEL",
        ]

        summary_rows.sort(key=lambda r: r["MODEL"])
        fold_metrics.sort(key=lambda r: (r["FOLD"], r["MODEL"]))
        all_predictions.sort(key=lambda r: (
            r["FOLD"], r["FACTORY"], r["GROUP"], r["STYLE"],
            r["LEARNING_STAGE"]
        ))

        outputs = [
            (
                report_dir / "dailyfob_group_capability_cv_summary.csv",
                summary_fields, summary_rows,
            ),
            (
                report_dir / "dailyfob_group_capability_cv_by_fold.csv",
                fold_fields, fold_metrics,
            ),
            (
                report_dir / "dailyfob_group_capability_cv_predictions.csv",
                prediction_fields, all_predictions,
            ),
        ]
        for path, fields, rows in outputs:
            write_csv(path, fields, rows)

        self.stdout.write(self.style.SUCCESS(
            "=== GROUP CAPABILITY 5-FOLD VALIDATION ==="
        ))
        self.stdout.write(
            "STYLE-level split: all rows for the same STYLE stay in one fold."
        )
        self.stdout.write(f"Valid input rows: {len(valid_rows):,}")
        self.stdout.write(
            f"Distinct STYLEs: {len({r['style'] for r in valid_rows}):,}"
        )
        self.stdout.write(f"Prediction rows: {len(all_predictions):,}")
        self.stdout.write(
            "Metrics are STYLE-balanced; no held-out STYLE is used to "
            "estimate GROUP parameters."
        )
        self.stdout.write(
            "This validates relative GROUP IE adjustments, not absolute "
            "new-style production capacity."
        )
        for path, _, rows in outputs:
            self.stdout.write(f"Output ({len(rows):,} rows): {path}")
        self.stdout.write(self.style.SUCCESS("Completed."))
