import math
from collections import defaultdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from .backtest_sewing_ie_customer_routed import (
    INPUT_FILE, FEATURE_SETS, MODELS, clean, number, category,
    parse_season, read_rows, make_features, calculate_metrics, write_rows,
)


def parse_groups(value):
    return {clean(item).upper() for item in clean(value).split("|") if clean(item)}


def is_ordinary(row):
    # Keep a style when either source classifies STYLE_FTY as ordinary.
    return (
        category(row.get("STYLE_FTY_TYPE")) == "普通"
        or category(row.get("STYLE_FTY_ERP_TYPE")) == "普通"
    )


def prepare_ordinary_rows(raw_rows):
    rows = []
    for raw in raw_rows:
        customer = category(raw.get("CUSTOMER")).upper()
        if customer != "NIK" or not is_ordinary(raw):
            continue

        season = parse_season(raw.get("SEASON"))
        target = number(raw.get("TARGET_IE_SECONDS"))
        style = clean(raw.get("FACTORY_STYLE")).upper()
        uph = number(raw.get("UPH"))
        uph = uph if uph is not None and uph > 0 else None

        if not season or target is None or target <= 0 or not style:
            continue

        rows.append({
            "SEASON": clean(raw.get("SEASON")).upper(),
            "SEASON_KEY": (season[0], season[1]),
            "SEASON_YEAR": season[0],
            "SEASON_PHASE": season[2],
            "FACTORY_STYLE": style,
            "CUSTOMER": customer,
            "CMT": number(raw.get("CMT")),
            "UPH": uph,
            "ROUTE": "UPH",
            "SELECTED_INPUT": "UPH",
            "SELECTED_VALUE": uph,
            "TARGET": target,
            "STYLE_FTY_TYPE": category(raw.get("STYLE_FTY_TYPE")),
            "STYLE_FTY_ERP_TYPE": category(raw.get("STYLE_FTY_ERP_TYPE")),
            "GROUPS": parse_groups(raw.get("GROUPS")),
        })
    return rows


def make_model_pipeline(feature_set, model_name, trees):
    from sklearn.compose import ColumnTransformer
    from sklearn.ensemble import ExtraTreesRegressor, RandomForestRegressor
    from sklearn.impute import SimpleImputer
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import OneHotEncoder

    # Determine columns from a small feature template; the feature builder is shared
    # with the main customer-routed backtest.
    numeric = ["METRIC_VALUE", "LOG_METRIC_VALUE", "SEASON_YEAR"]
    categorical = ["SEASON_PHASE", "CUSTOMER", "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE"]
    if feature_set == "CATEGORY_INTERACTION":
        categorical += ["CUSTOMER_STYLE_FTY", "CUSTOMER_STYLE_ERP"]

    preprocess = ColumnTransformer([
        ("num", Pipeline([
            ("imputer", SimpleImputer(strategy="median", add_indicator=True)),
        ]), numeric),
        ("cat", Pipeline([
            ("imputer", SimpleImputer(strategy="constant", fill_value="UNKNOWN")),
            ("onehot", OneHotEncoder(handle_unknown="ignore")),
        ]), categorical),
    ])

    estimators = {
        "EXTRA_TREES": ExtraTreesRegressor(
            n_estimators=trees, min_samples_leaf=2, max_features=0.9,
            random_state=42, n_jobs=-1,
        ),
        "RANDOM_FOREST": RandomForestRegressor(
            n_estimators=trees, min_samples_leaf=2, max_features=0.9,
            random_state=42, n_jobs=-1,
        ),
    }
    return Pipeline([("preprocess", preprocess), ("model", estimators[model_name])])


def uph_band(value):
    if value < 1.0:
        return "0.00-0.99"
    if value < 1.5:
        return "1.00-1.49"
    if value < 2.0:
        return "1.50-1.99"
    if value < 2.5:
        return "2.00-2.49"
    return "2.50+"


class Command(BaseCommand):
    help = (
        "NIK ordinary-style per-Factory-Style GROUP holdout backtest. "
        "For each test style, exclude only that style and its GROUPs from earlier UPH training rows. CSV only."
    )

    def add_arguments(self, parser):
        parser.add_argument("--min-train", type=int, default=35)
        parser.add_argument("--trees", type=int, default=300)

    def handle(self, *args, **options):
        try:
            import numpy as np
            import pandas  # noqa: F401 - required by shared feature builder
        except ImportError as exc:
            raise CommandError(
                "numpy, pandas and scikit-learn are required. "
                "Install with: python -m pip install scikit-learn"
            ) from exc

        report_dir = Path(settings.BASE_DIR) / "reports"
        rows = prepare_ordinary_rows(read_rows(report_dir / INPUT_FILE))
        if not rows:
            raise CommandError("No NIK ordinary-style rows with Sewing IE targets and UPH.")

        min_train = max(10, int(options["min_train"]))
        trees = max(100, int(options["trees"]))
        predictions, coverage, skipped = [], [], []

        seasons = sorted({row["SEASON_KEY"] for row in rows})
        for target_season in seasons:
            test_rows = [
                row for row in rows
                if row["SEASON_KEY"] == target_season
                and row["SELECTED_VALUE"] is not None
            ]

            for test in test_rows:
                base_train = [
                    row for row in rows
                    if row["SEASON_KEY"] < target_season
                    and row["FACTORY_STYLE"] != test["FACTORY_STYLE"]
                    and row["SELECTED_VALUE"] is not None
                ]
                train = [
                    row for row in base_train
                    if not (row["GROUPS"] & test["GROUPS"])
                ]

                coverage.append({
                    "TEST_SEASON": test["SEASON"],
                    "FACTORY_STYLE": test["FACTORY_STYLE"],
                    "GROUPS": " | ".join(sorted(test["GROUPS"])),
                    "TEST_UPH": round(test["SELECTED_VALUE"], 4),
                    "TRAIN_ROWS_BEFORE_GROUP_EXCLUSION": len(base_train),
                    "TRAIN_ROWS_AFTER_GROUP_EXCLUSION": len(train),
                    "EXCLUDED_TRAIN_ROWS_BY_GROUP": len(base_train) - len(train),
                    "TRAIN_STYLES_AFTER_EXCLUSION": len({r["FACTORY_STYLE"] for r in train}),
                })

                if len(train) < min_train:
                    skipped.append({
                        "TEST_SEASON": test["SEASON"],
                        "FACTORY_STYLE": test["FACTORY_STYLE"],
                        "GROUPS": " | ".join(sorted(test["GROUPS"])),
                        "TRAIN_ROWS": len(train),
                        "REASON": "INSUFFICIENT_TRAIN_AFTER_STYLE_GROUP_EXCLUSION",
                    })
                    continue

                for feature_set in FEATURE_SETS:
                    x_train = make_features(train, feature_set)
                    x_test = make_features([test], feature_set)
                    y_train = np.log1p([row["TARGET"] for row in train])

                    for model_name in MODELS:
                        pipeline = make_model_pipeline(feature_set, model_name, trees)
                        pipeline.fit(x_train, y_train)
                        predicted = max(float(np.expm1(pipeline.predict(x_test)[0])), 1.0)
                        error = predicted - test["TARGET"]
                        predictions.append({
                            "TEST_SEASON": test["SEASON"],
                            "FACTORY_STYLE": test["FACTORY_STYLE"],
                            "CUSTOMER": "NIK",
                            "FEATURE_SET": feature_set,
                            "MODEL": model_name,
                            "TRAIN_ROWS": len(train),
                            "GROUPS": " | ".join(sorted(test["GROUPS"])),
                            "UPH": round(test["UPH"], 4),
                            "UPH_BAND": uph_band(test["UPH"]),
                            "STYLE_FTY_TYPE": test["STYLE_FTY_TYPE"],
                            "STYLE_FTY_ERP_TYPE": test["STYLE_FTY_ERP_TYPE"],
                            "ACTUAL_IE_SECONDS": round(test["TARGET"], 2),
                            "PREDICTED_IE_SECONDS": round(predicted, 2),
                            "ERROR_SECONDS": round(error, 2),
                            "ABS_ERROR_PERCENT": round(abs(error) / test["TARGET"] * 100, 2),
                        })

        if not predictions:
            raise CommandError(
                "No predictions generated. Check ordinary-style coverage or lower --min-train."
            )

        summary = []
        grouped = defaultdict(list)
        for row in predictions:
            grouped[(row["FEATURE_SET"], row["MODEL"])].append(row)
        for (feature_set, model), selected in sorted(grouped.items()):
            summary.append({
                "CUSTOMER": "NIK",
                "STYLE_SCOPE": "STYLE_FTY_TYPE=普通 OR STYLE_FTY_ERP_TYPE=普通",
                "FEATURE_SET": feature_set,
                "MODEL": model,
                **calculate_metrics(selected),
                "TEST_STYLES": len({r["FACTORY_STYLE"] for r in selected}),
                "TEST_SEASONS": len({r["TEST_SEASON"] for r in selected}),
            })

        band_summary = []
        by_band = defaultdict(list)
        for row in predictions:
            by_band[(row["UPH_BAND"], row["FEATURE_SET"], row["MODEL"])].append(row)
        for (band, feature_set, model), selected in sorted(by_band.items()):
            band_summary.append({
                "UPH_BAND": band,
                "FEATURE_SET": feature_set,
                "MODEL": model,
                **calculate_metrics(selected),
                "TEST_STYLES": len({r["FACTORY_STYLE"] for r in selected}),
            })

        write_rows(report_dir / "Sewing_IE_NIK_Ordinary_Group_Holdout_Summary.csv",
            ["CUSTOMER", "STYLE_SCOPE", "FEATURE_SET", "MODEL", "N", "MAE_SECONDS",
             "MAPE_PERCENT", "WITHIN_15_PERCENT", "WITHIN_25_PERCENT", "BIAS_SECONDS",
             "TEST_STYLES", "TEST_SEASONS"], summary)
        write_rows(report_dir / "Sewing_IE_NIK_Ordinary_Group_Holdout_Detail.csv",
            ["TEST_SEASON", "FACTORY_STYLE", "CUSTOMER", "FEATURE_SET", "MODEL",
             "TRAIN_ROWS", "GROUPS", "UPH", "UPH_BAND", "STYLE_FTY_TYPE",
             "STYLE_FTY_ERP_TYPE", "ACTUAL_IE_SECONDS", "PREDICTED_IE_SECONDS",
             "ERROR_SECONDS", "ABS_ERROR_PERCENT"], predictions)
        write_rows(report_dir / "Sewing_IE_NIK_Ordinary_Group_Holdout_UPH_Bands.csv",
            ["UPH_BAND", "FEATURE_SET", "MODEL", "N", "MAE_SECONDS", "MAPE_PERCENT",
             "WITHIN_15_PERCENT", "WITHIN_25_PERCENT", "BIAS_SECONDS", "TEST_STYLES"],
            band_summary)
        write_rows(report_dir / "Sewing_IE_NIK_Ordinary_Group_Holdout_Coverage.csv",
            ["TEST_SEASON", "FACTORY_STYLE", "GROUPS", "TEST_UPH",
             "TRAIN_ROWS_BEFORE_GROUP_EXCLUSION", "TRAIN_ROWS_AFTER_GROUP_EXCLUSION",
             "EXCLUDED_TRAIN_ROWS_BY_GROUP", "TRAIN_STYLES_AFTER_EXCLUSION"], coverage)
        write_rows(report_dir / "Sewing_IE_NIK_Ordinary_Group_Holdout_Skipped.csv",
            ["TEST_SEASON", "FACTORY_STYLE", "GROUPS", "TRAIN_ROWS", "REASON"], skipped)

        self.stdout.write(self.style.SUCCESS("=== NIK ORDINARY STYLE PER-STYLE GROUP HOLDOUT ==="))
        self.stdout.write(f"Eligible test rows: {len(rows):,}")
        self.stdout.write(f"Predictions: {len(predictions):,}")
        self.stdout.write(f"Skipped styles: {len(skipped):,}")
        self.stdout.write("Each test style excludes only its own Factory Style and overlapping GROUPs.")
        self.stdout.write("NIK uses UPH; ordinary scope is either style type field == 普通.")
        self.stdout.write("CSV only; no database writes.")
