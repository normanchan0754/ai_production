import csv
import math
import re
from pathlib import Path
from statistics import median

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


INPUT_FILE = "Sewing_IE_Training_Dataset.csv"
SEASON_PHASE = {"SP": 1, "SU": 2, "FA": 3, "HO": 4}
CATEGORICAL_FEATURES = [
    "CUSTOMER", "SEASON_PHASE", "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE",
]
NUMERIC_FEATURES = ["CMT", "UPH", "SEASON_YEAR"]
MODEL_FEATURES = NUMERIC_FEATURES + CATEGORICAL_FEATURES
SCENARIOS = ("BOTH", "CMT_ONLY", "UPH_ONLY", "ANY_METRIC")


def clean(value):
    return str(value or "").strip()


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def parse_season(value):
    match = re.fullmatch(r"(SP|SU|FA|HO)(\d{2,4})", clean(value).upper())
    if not match:
        return None
    phase, year_text = match.groups()
    year = int(year_text)
    if year < 100:
        year += 2000
    return (year, SEASON_PHASE[phase], phase)


def read_dataset(path):
    if not path.exists():
        raise CommandError(
            f"Missing {path}. Run build_sewing_ie_training_dataset first."
        )
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def usable_category(value):
    value = clean(value)
    if value.upper() in {"", "TBA", "MULTIPLE", "N/A", "NA", "未分類", "未指定"}:
        return ""
    return value


def prepare_rows(rows):
    prepared = []
    for row in rows:
        season = parse_season(row.get("SEASON"))
        target = number(row.get("TARGET_IE_SECONDS"))
        if season is None or target is None or target <= 0:
            continue
        cmt = number(row.get("CMT"))
        uph = number(row.get("UPH"))
        cmt = cmt if cmt is not None and cmt > 0 else None
        uph = uph if uph is not None and uph > 0 else None
        if cmt is not None and uph is not None:
            pattern = "BOTH"
        elif cmt is not None:
            pattern = "CMT_ONLY"
        elif uph is not None:
            pattern = "UPH_ONLY"
        else:
            pattern = "NEITHER"

        item = {
            "SEASON": clean(row.get("SEASON")).upper(),
            "SEASON_KEY": (season[0], season[1]),
            "SEASON_YEAR": season[0],
            "SEASON_PHASE": season[2],
            "FACTORY_STYLE": clean(row.get("FACTORY_STYLE")).upper(),
            "TARGET_IE_SECONDS": target,
            "CMT": cmt,
            "UPH": uph,
            "INPUT_PATTERN": pattern,
            "CUSTOMER": usable_category(row.get("CUSTOMER")),
            "STYLE_FTY_TYPE": usable_category(row.get("STYLE_FTY_TYPE")),
            "STYLE_FTY_ERP_TYPE": usable_category(row.get("STYLE_FTY_ERP_TYPE")),
        }
        # TBA is not a usable season for a forward-looking style prediction.
        if item["SEASON"] == "TBA" or not item["FACTORY_STYLE"]:
            continue
        prepared.append(item)
    return prepared


def test_scenario_match(row, scenario):
    if scenario == "BOTH":
        return row["CMT"] is not None and row["UPH"] is not None
    if scenario == "CMT_ONLY":
        return row["CMT"] is not None and row["UPH"] is None
    if scenario == "UPH_ONLY":
        return row["UPH"] is not None and row["CMT"] is None
    return row["CMT"] is not None or row["UPH"] is not None


def train_scenario_match(row, scenario):
    # For a missing-input test, train on all historical examples that contain
    # that input. The imputer learns from BOTH and single-input examples.
    if scenario == "BOTH":
        return row["CMT"] is not None and row["UPH"] is not None
    if scenario in {"CMT_ONLY", "ANY_METRIC"}:
        return row["CMT"] is not None or row["UPH"] is not None if scenario == "ANY_METRIC" else row["CMT"] is not None
    if scenario == "UPH_ONLY":
        return row["UPH"] is not None
    return False


def metrics(actual, predicted):
    errors = [p - a for a, p in zip(actual, predicted)]
    absolute = [abs(error) for error in errors]
    ape = [abs(error) / a * 100 for a, error in zip(actual, errors) if a > 0]
    return {
        "MAE_SECONDS": round(sum(absolute) / len(absolute), 2),
        "MEDIAN_AE_SECONDS": round(median(absolute), 2),
        "MAPE_PERCENT": round(sum(ape) / len(ape), 2) if ape else "",
        "WITHIN_15_PERCENT": round(
            sum(value <= 15 for value in ape) / len(ape) * 100, 2
        ) if ape else "",
        "WITHIN_25_PERCENT": round(
            sum(value <= 25 for value in ape) / len(ape) * 100, 2
        ) if ape else "",
        "BIAS_SECONDS": round(sum(errors) / len(errors), 2),
    }


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


class Command(BaseCommand):
    help = (
        "Chronological unseen-style backtest for Sewing IE prediction. "
        "Uses CSV only; no database writes."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--min-train",
            type=int,
            default=40,
            help="Minimum training styles required for a scenario (default: 40).",
        )
        parser.add_argument(
            "--models",
            default="extra_trees,random_forest",
            help="Comma-separated models: extra_trees,random_forest.",
        )

    def handle(self, *args, **options):
        try:
            import numpy as np
            import pandas as pd
            from sklearn.compose import ColumnTransformer
            from sklearn.ensemble import ExtraTreesRegressor, RandomForestRegressor
            from sklearn.impute import SimpleImputer
            from sklearn.pipeline import Pipeline
            from sklearn.preprocessing import OneHotEncoder
        except ImportError as exc:
            raise CommandError(
                "scikit-learn and numpy are required. Install with: "
                "python -m pip install scikit-learn"
            ) from exc

        report_dir = Path(settings.BASE_DIR) / "reports"
        source = read_dataset(report_dir / INPUT_FILE)
        rows = prepare_rows(source)
        if not rows:
            raise CommandError("No usable historical rows with Sewing IE targets.")

        seasons = sorted({row["SEASON_KEY"] for row in rows})
        model_names = [
            item.strip().lower() for item in options["models"].split(",")
            if item.strip()
        ]
        allowed = {"extra_trees", "random_forest"}
        unknown = set(model_names) - allowed
        if unknown:
            raise CommandError("Unsupported model(s): " + ", ".join(sorted(unknown)))

        numeric = NUMERIC_FEATURES
        categorical = CATEGORICAL_FEATURES
        preprocess = ColumnTransformer([
            ("numeric", Pipeline([
                ("imputer", SimpleImputer(strategy="median", add_indicator=True)),
            ]), numeric),
            ("categorical", Pipeline([
                ("imputer", SimpleImputer(strategy="constant", fill_value="UNKNOWN")),
                ("onehot", OneHotEncoder(handle_unknown="ignore")),
            ]), categorical),
        ])

        estimators = {}
        if "extra_trees" in model_names:
            estimators["EXTRA_TREES"] = ExtraTreesRegressor(
                n_estimators=350, min_samples_leaf=2,
                max_features=0.9, random_state=42, n_jobs=-1,
            )
        if "random_forest" in model_names:
            estimators["RANDOM_FOREST"] = RandomForestRegressor(
                n_estimators=350, min_samples_leaf=2,
                max_features=0.9, random_state=42, n_jobs=-1,
            )

        result_rows = []
        detail_rows = []
        min_train = max(10, options["min_train"])

        # Each season is tested only against earlier seasons. All styles appearing
        # in the target season are removed from training to simulate genuinely new styles.
        for target_season in seasons:
            test_season_rows = [r for r in rows if r["SEASON_KEY"] == target_season]
            test_styles = {r["FACTORY_STYLE"] for r in test_season_rows}
            earlier_rows = [
                r for r in rows
                if r["SEASON_KEY"] < target_season
                and r["FACTORY_STYLE"] not in test_styles
            ]
            season_label = test_season_rows[0]["SEASON"] if test_season_rows else ""

            for scenario in SCENARIOS:
                train = [r for r in earlier_rows if train_scenario_match(r, scenario)]
                test = [r for r in test_season_rows if test_scenario_match(r, scenario)]
                train = [r for r in train if r["TARGET_IE_SECONDS"] > 0]
                test = [r for r in test if r["TARGET_IE_SECONDS"] > 0]

                if len(train) < min_train or not test:
                    result_rows.append({
                        "TEST_SEASON": season_label,
                        "SCENARIO": scenario,
                        "MODEL": "SKIPPED",
                        "TRAIN_STYLES": len(train),
                        "TEST_STYLES": len(test),
                        "REASON": "INSUFFICIENT_TRAIN_OR_TEST",
                    })
                    continue

                train_x = [
                    {field: row[field] for field in MODEL_FEATURES}
                    for row in train
                ]
                test_x = [
                    {field: row[field] for field in MODEL_FEATURES}
                    for row in test
                ]
                x_train = pd.DataFrame(train_x)
                x_test = pd.DataFrame(test_x)
                y_train = np.log1p([r["TARGET_IE_SECONDS"] for r in train])
                actual = [r["TARGET_IE_SECONDS"] for r in test]

                baseline_value = median([r["TARGET_IE_SECONDS"] for r in train])
                baseline_pred = [baseline_value] * len(test)
                baseline_stats = metrics(actual, baseline_pred)
                result_rows.append({
                    "TEST_SEASON": season_label,
                    "SCENARIO": scenario,
                    "MODEL": "TRAIN_MEDIAN_BASELINE",
                    "TRAIN_STYLES": len(train),
                    "TEST_STYLES": len(test),
                    **baseline_stats,
                })

                for model_name, estimator in estimators.items():
                    pipeline = Pipeline([
                        ("preprocess", preprocess),
                        ("model", estimator),
                    ])
                    pipeline.fit(x_train, y_train)
                    predicted = np.expm1(pipeline.predict(x_test))
                    predicted = np.maximum(predicted, 1.0).tolist()
                    stats = metrics(actual, predicted)
                    result_rows.append({
                        "TEST_SEASON": season_label,
                        "SCENARIO": scenario,
                        "MODEL": model_name,
                        "TRAIN_STYLES": len(train),
                        "TEST_STYLES": len(test),
                        **stats,
                    })
                    for row, prediction in zip(test, predicted):
                        detail_rows.append({
                            "TEST_SEASON": season_label,
                            "SCENARIO": scenario,
                            "MODEL": model_name,
                            "FACTORY_STYLE": row["FACTORY_STYLE"],
                            "CUSTOMER": row["CUSTOMER"],
                            "CMT": row["CMT"],
                            "UPH": row["UPH"],
                            "STYLE_FTY_TYPE": row["STYLE_FTY_TYPE"],
                            "STYLE_FTY_ERP_TYPE": row["STYLE_FTY_ERP_TYPE"],
                            "ACTUAL_IE_SECONDS": round(row["TARGET_IE_SECONDS"], 2),
                            "PREDICTED_IE_SECONDS": round(prediction, 2),
                            "ERROR_SECONDS": round(prediction - row["TARGET_IE_SECONDS"], 2),
                            "ABS_ERROR_PERCENT": round(
                                abs(prediction - row["TARGET_IE_SECONDS"])
                                / row["TARGET_IE_SECONDS"] * 100, 2
                            ),
                        })

        summary_path = report_dir / "Sewing_IE_Prediction_Backtest_Summary.csv"
        detail_path = report_dir / "Sewing_IE_Prediction_Backtest_Detail.csv"
        summary_fields = [
            "TEST_SEASON", "SCENARIO", "MODEL", "TRAIN_STYLES", "TEST_STYLES",
            "MAE_SECONDS", "MEDIAN_AE_SECONDS", "MAPE_PERCENT",
            "WITHIN_15_PERCENT", "WITHIN_25_PERCENT", "BIAS_SECONDS", "REASON",
        ]
        detail_fields = [
            "TEST_SEASON", "SCENARIO", "MODEL", "FACTORY_STYLE", "CUSTOMER",
            "CMT", "UPH", "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE",
            "ACTUAL_IE_SECONDS", "PREDICTED_IE_SECONDS",
            "ERROR_SECONDS", "ABS_ERROR_PERCENT",
        ]
        write_csv(summary_path, summary_fields, result_rows)
        write_csv(detail_path, detail_fields, detail_rows)

        self.stdout.write(self.style.SUCCESS("=== SEWING IE CHRONOLOGICAL BACKTEST ==="))
        self.stdout.write(
            "Unseen-style validation: each test season uses earlier seasons only, "
            "and test-season styles are excluded from training."
        )
        self.stdout.write(f"Usable IE target rows (excluding TBA): {len(rows):,}")
        self.stdout.write(f"Summary: {summary_path.name}")
        self.stdout.write(f"Detail: {detail_path.name}")
        self.stdout.write("No database writes.")
