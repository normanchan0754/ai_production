import csv
import math
import re
from collections import defaultdict
from pathlib import Path
from statistics import median

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


INPUT_FILE = "Sewing_IE_Training_Dataset.csv"
SEASON_PHASE = {"SP": 1, "SU": 2, "FA": 3, "HO": 4}
BASE_CATEGORICAL = [
    "CUSTOMER", "SEASON_PHASE", "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE",
]
BASE_NUMERIC = ["CMT", "SEASON_YEAR"]
FEATURE_SETS = (
    "CURRENT",
    "LOG_CMT",
    "CATEGORY_INTERACTION",
    "GROUP_CMT_RATIO",
)
TRAIN_POOLS = ("ALL_CMT", "CMT_ONLY")


def clean(value):
    return str(value or "").strip()


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def usable_category(value):
    value = clean(value)
    if value.upper() in {"", "TBA", "MULTIPLE", "N/A", "NA", "未分類", "未指定"}:
        return "UNKNOWN"
    return value


def parse_season(value):
    match = re.fullmatch(r"(SP|SU|FA|HO)(\\d{2,4})", clean(value).upper())
    if not match:
        return None
    phase, year_text = match.groups()
    year = int(year_text)
    if year < 100:
        year += 2000
    return year, SEASON_PHASE[phase], phase


def read_rows(path):
    if not path.exists():
        raise CommandError(f"Missing {path}. Run build_sewing_ie_training_dataset first.")
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def write_rows(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def prepare(raw_rows):
    rows = []
    for raw in raw_rows:
        season = parse_season(raw.get("SEASON"))
        target = number(raw.get("TARGET_IE_SECONDS"))
        cmt = number(raw.get("CMT"))
        uph = number(raw.get("UPH"))
        if not season or not target or target <= 0 or not cmt or cmt <= 0:
            continue
        if clean(raw.get("SEASON")).upper() == "TBA":
            continue
        rows.append({
            "SEASON": clean(raw.get("SEASON")).upper(),
            "SEASON_KEY": (season[0], season[1]),
            "SEASON_YEAR": season[0],
            "SEASON_PHASE": season[2],
            "FACTORY_STYLE": clean(raw.get("FACTORY_STYLE")).upper(),
            "TARGET": target,
            "CMT": cmt,
            "UPH": uph if uph and uph > 0 else None,
            "CUSTOMER": usable_category(raw.get("CUSTOMER")),
            "STYLE_FTY_TYPE": usable_category(raw.get("STYLE_FTY_TYPE")),
            "STYLE_FTY_ERP_TYPE": usable_category(raw.get("STYLE_FTY_ERP_TYPE")),
        })
    return rows


def metrics(actual, predicted):
    errors = [p - a for a, p in zip(actual, predicted)]
    ape = [abs(e) / a * 100 for a, e in zip(actual, errors)]
    return {
        "N": len(actual),
        "MAE_SECONDS": round(sum(abs(e) for e in errors) / len(errors), 2),
        "MAPE_PERCENT": round(sum(ape) / len(ape), 2),
        "WITHIN_15_PERCENT": round(sum(v <= 15 for v in ape) / len(ape) * 100, 2),
        "WITHIN_25_PERCENT": round(sum(v <= 25 for v in ape) / len(ape) * 100, 2),
        "BIAS_SECONDS": round(sum(errors) / len(errors), 2),
    }


def make_features(rows, feature_set, group_medians, global_median):
    import pandas as pd

    result = []
    for row in rows:
        item = {
            "CMT": row["CMT"],
            "SEASON_YEAR": row["SEASON_YEAR"],
            "SEASON_PHASE": row["SEASON_PHASE"],
            "CUSTOMER": row["CUSTOMER"],
            "STYLE_FTY_TYPE": row["STYLE_FTY_TYPE"],
            "STYLE_FTY_ERP_TYPE": row["STYLE_FTY_ERP_TYPE"],
        }
        if feature_set in {"LOG_CMT", "CATEGORY_INTERACTION", "GROUP_CMT_RATIO"}:
            item["LOG_CMT"] = math.log1p(row["CMT"])
        if feature_set == "CATEGORY_INTERACTION":
            item["CUSTOMER_STYLE_FTY"] = row["CUSTOMER"] + "|" + row["STYLE_FTY_TYPE"]
            item["CUSTOMER_STYLE_ERP"] = row["CUSTOMER"] + "|" + row["STYLE_FTY_ERP_TYPE"]
        if feature_set == "GROUP_CMT_RATIO":
            key = (row["CUSTOMER"], row["STYLE_FTY_TYPE"])
            reference = group_medians.get(key, global_median)
            item["CMT_TO_GROUP_MEDIAN"] = row["CMT"] / reference if reference else 1.0
        result.append(item)
    return pd.DataFrame(result)


class Command(BaseCommand):
    help = (
        "Compare CMT-only model feature strategies with chronological unseen-style "
        "validation. Reads CSV only; no database writes."
    )

    def add_arguments(self, parser):
        parser.add_argument("--min-train", type=int, default=35)
        parser.add_argument("--trees", type=int, default=300)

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
                "scikit-learn, numpy and pandas are required. "
                "Install with: python -m pip install scikit-learn"
            ) from exc

        report_dir = Path(settings.BASE_DIR) / "reports"
        rows = prepare(read_rows(report_dir / INPUT_FILE))
        if not rows:
            raise CommandError("No usable CMT rows with Sewing IE targets.")
        seasons = sorted({row["SEASON_KEY"] for row in rows})
        min_train = max(10, int(options["min_train"]))
        trees = max(100, int(options["trees"]))
        all_predictions = []
        skipped = []

        for target_season in seasons:
            season_rows = [r for r in rows if r["SEASON_KEY"] == target_season]
            test = [r for r in season_rows if r["UPH"] is None]
            test_styles = {r["FACTORY_STYLE"] for r in test}
            earlier = [
                r for r in rows
                if r["SEASON_KEY"] < target_season
                and r["FACTORY_STYLE"] not in test_styles
            ]
            if not test:
                continue

            for pool_name in TRAIN_POOLS:
                if pool_name == "ALL_CMT":
                    train = [r for r in earlier if r["CMT"] is not None]
                else:
                    train = [r for r in earlier if r["CMT"] is not None and r["UPH"] is None]
                if len(train) < min_train:
                    skipped.append({
                        "TEST_SEASON": season_rows[0]["SEASON"],
                        "TRAIN_POOL": pool_name,
                        "TRAIN_STYLES": len(train),
                        "TEST_STYLES": len(test),
                        "REASON": "INSUFFICIENT_TRAIN",
                    })
                    continue

                global_median = median([r["CMT"] for r in train])
                grouped = defaultdict(list)
                for r in train:
                    grouped[(r["CUSTOMER"], r["STYLE_FTY_TYPE"])].append(r["CMT"])
                group_medians = {key: median(vals) for key, vals in grouped.items() if len(vals) >= 5}

                for feature_set in FEATURE_SETS:
                    x_train = make_features(train, feature_set, group_medians, global_median)
                    x_test = make_features(test, feature_set, group_medians, global_median)
                    numeric = [c for c in x_train.columns if c not in {
                        "SEASON_PHASE", "CUSTOMER", "STYLE_FTY_TYPE",
                        "STYLE_FTY_ERP_TYPE", "CUSTOMER_STYLE_FTY", "CUSTOMER_STYLE_ERP",
                    }]
                    categorical = [c for c in x_train.columns if c not in numeric]
                    preprocess = ColumnTransformer([
                        ("num", Pipeline([
                            ("imputer", SimpleImputer(strategy="median", add_indicator=True)),
                        ]), numeric),
                        ("cat", Pipeline([
                            ("imputer", SimpleImputer(strategy="constant", fill_value="UNKNOWN")),
                            ("onehot", OneHotEncoder(handle_unknown="ignore")),
                        ]), categorical),
                    ])
                    actual = [r["TARGET"] for r in test]
                    y_train = np.log1p([r["TARGET"] for r in train])
                    estimators = {
                        "RANDOM_FOREST": RandomForestRegressor(
                            n_estimators=trees, min_samples_leaf=2,
                            max_features=0.9, random_state=42, n_jobs=-1,
                        ),
                        "EXTRA_TREES": ExtraTreesRegressor(
                            n_estimators=trees, min_samples_leaf=2,
                            max_features=0.9, random_state=42, n_jobs=-1,
                        ),
                    }
                    for model_name, estimator in estimators.items():
                        pipeline = Pipeline([
                            ("preprocess", preprocess),
                            ("model", estimator),
                        ])
                        pipeline.fit(x_train, y_train)
                        predicted = np.maximum(np.expm1(pipeline.predict(x_test)), 1.0).tolist()
                        stats = metrics(actual, predicted)
                        for row, prediction in zip(test, predicted):
                            all_predictions.append({
                                "TEST_SEASON": row["SEASON"],
                                "TRAIN_POOL": pool_name,
                                "FEATURE_SET": feature_set,
                                "MODEL": model_name,
                                "TRAIN_STYLES": len(train),
                                "FACTORY_STYLE": row["FACTORY_STYLE"],
                                "CUSTOMER": row["CUSTOMER"],
                                "CMT": round(row["CMT"], 3),
                                "STYLE_FTY_TYPE": row["STYLE_FTY_TYPE"],
                                "STYLE_FTY_ERP_TYPE": row["STYLE_FTY_ERP_TYPE"],
                                "ACTUAL_IE_SECONDS": round(row["TARGET"], 2),
                                "PREDICTED_IE_SECONDS": round(prediction, 2),
                                "ERROR_SECONDS": round(prediction - row["TARGET"], 2),
                                "ABS_ERROR_PERCENT": round(abs(prediction - row["TARGET"]) / row["TARGET"] * 100, 2),
                            })

        if not all_predictions:
            raise CommandError("No model predictions generated; check --min-train.")

        grouped_predictions = defaultdict(list)
        for row in all_predictions:
            key = (row["TRAIN_POOL"], row["FEATURE_SET"], row["MODEL"])
            grouped_predictions[key].append(row)
        summary = []
        for (pool, feature_set, model), selected in sorted(grouped_predictions.items()):
            stats = metrics(
                [r["ACTUAL_IE_SECONDS"] for r in selected],
                [r["PREDICTED_IE_SECONDS"] for r in selected],
            )
            summary.append({
                "TRAIN_POOL": pool,
                "FEATURE_SET": feature_set,
                "MODEL": model,
                **stats,
                "TEST_SEASONS": len({r["TEST_SEASON"] for r in selected}),
                "TRAINING_NOTE": (
                    "All historical CMT rows (includes rows with UPH)"
                    if pool == "ALL_CMT" else
                    "Only historical CMT-only rows (UPH missing)"
                ),
            })

        summary_fields = [
            "TRAIN_POOL", "FEATURE_SET", "MODEL", "N", "MAE_SECONDS",
            "MAPE_PERCENT", "WITHIN_15_PERCENT", "WITHIN_25_PERCENT",
            "BIAS_SECONDS", "TEST_SEASONS", "TRAINING_NOTE",
        ]
        detail_fields = [
            "TEST_SEASON", "TRAIN_POOL", "FEATURE_SET", "MODEL", "TRAIN_STYLES",
            "FACTORY_STYLE", "CUSTOMER", "CMT", "STYLE_FTY_TYPE",
            "STYLE_FTY_ERP_TYPE", "ACTUAL_IE_SECONDS", "PREDICTED_IE_SECONDS",
            "ERROR_SECONDS", "ABS_ERROR_PERCENT",
        ]
        write_rows(report_dir / "Sewing_IE_CMT_Only_Model_Comparison_Summary.csv", summary_fields, summary)
        write_rows(report_dir / "Sewing_IE_CMT_Only_Model_Comparison_Detail.csv", detail_fields, all_predictions)
        write_rows(
            report_dir / "Sewing_IE_CMT_Only_Model_Comparison_Skipped.csv",
            ["TEST_SEASON", "TRAIN_POOL", "TRAIN_STYLES", "TEST_STYLES", "REASON"],
            skipped,
        )

        self.stdout.write(self.style.SUCCESS("=== CMT-ONLY MODEL COMPARISON ==="))
        self.stdout.write(f"Usable CMT styles: {len(rows):,}")
        self.stdout.write(f"Generated predictions: {len(all_predictions):,}")
        self.stdout.write("Validation: chronological seasons; test Factory Styles excluded from training.")
        self.stdout.write("Training pools: ALL_CMT vs CMT_ONLY.")
        self.stdout.write("Feature sets: CURRENT, LOG_CMT, CATEGORY_INTERACTION, GROUP_CMT_RATIO.")
        self.stdout.write("Reports:")
        self.stdout.write(" - Sewing_IE_CMT_Only_Model_Comparison_Summary.csv")
        self.stdout.write(" - Sewing_IE_CMT_Only_Model_Comparison_Detail.csv")
        self.stdout.write(" - Sewing_IE_CMT_Only_Model_Comparison_Skipped.csv")
        self.stdout.write("CSV only; no database writes.")
