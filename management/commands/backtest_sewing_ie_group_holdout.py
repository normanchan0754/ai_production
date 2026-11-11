import csv
import math
import re
from collections import defaultdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from .backtest_sewing_ie_customer_routed import (
    INPUT_FILE, UPH_CUSTOMERS, EXCLUDED_CUSTOMERS, FEATURE_SETS, MODELS,
    clean, number, category, parse_season, read_rows, make_features,
    calculate_metrics, write_rows,
)


def groups(value):
    return {clean(x).upper() for x in clean(value).split("|") if clean(x)}


def prepare_group_rows(raw_rows):
    rows = []
    for raw in raw_rows:
        season = parse_season(raw.get("SEASON"))
        target = number(raw.get("TARGET_IE_SECONDS"))
        style = clean(raw.get("FACTORY_STYLE")).upper()
        if not season or not target or target <= 0 or not style:
            continue
        customer = category(raw.get("CUSTOMER")).upper()
        if customer in EXCLUDED_CUSTOMERS:
            continue
        cmt = number(raw.get("CMT"))
        uph = number(raw.get("UPH"))
        cmt = cmt if cmt is not None and cmt > 0 else None
        uph = uph if uph is not None and uph > 0 else None
        route = "UPH" if customer in UPH_CUSTOMERS else "CMT"
        selected = uph if route == "UPH" else cmt
        rows.append({
            "SEASON": clean(raw.get("SEASON")).upper(),
            "SEASON_KEY": (season[0], season[1]),
            "SEASON_YEAR": season[0],
            "SEASON_PHASE": season[2],
            "FACTORY_STYLE": style,
            "CUSTOMER": customer,
            "CMT": cmt,
            "UPH": uph,
            "ROUTE": route,
            "SELECTED_INPUT": route,
            "SELECTED_VALUE": selected,
            "TARGET": target,
            "STYLE_FTY_TYPE": category(raw.get("STYLE_FTY_TYPE")),
            "STYLE_FTY_ERP_TYPE": category(raw.get("STYLE_FTY_ERP_TYPE")),
            "GROUPS": groups(raw.get("GROUPS")),
        })
    return rows


class Command(BaseCommand):
    help = (
        "Strict customer-routed backtest excluding both test Factory Styles and "
        "all earlier training rows sharing any GROUP with the test cohort. CSV only."
    )

    def add_arguments(self, parser):
        parser.add_argument("--min-train", type=int, default=35)
        parser.add_argument("--trees", type=int, default=300)

    def handle(self, *args, **options):
        try:
            import numpy as np
            from sklearn.compose import ColumnTransformer
            from sklearn.ensemble import ExtraTreesRegressor, RandomForestRegressor
            from sklearn.impute import SimpleImputer
            from sklearn.pipeline import Pipeline
            from sklearn.preprocessing import OneHotEncoder
        except ImportError as exc:
            raise CommandError("Install dependencies with: python -m pip install scikit-learn") from exc

        report_dir = Path(settings.BASE_DIR) / "reports"
        rows = prepare_group_rows(read_rows(report_dir / INPUT_FILE))
        if not rows:
            raise CommandError("No usable rows with Sewing IE targets.")
        min_train = max(10, int(options["min_train"]))
        trees = max(100, int(options["trees"]))
        predictions, coverage, skipped = [], [], []

        for target_season in sorted({r["SEASON_KEY"] for r in rows}):
            season_rows = [r for r in rows if r["SEASON_KEY"] == target_season]
            for route in ("UPH", "CMT"):
                routed = [r for r in season_rows if r["ROUTE"] == route]
                test = [r for r in routed if r["SELECTED_VALUE"] is not None]
                missing = [r for r in routed if r["SELECTED_VALUE"] is None]
                test_styles = {r["FACTORY_STYLE"] for r in test}
                test_groups = set().union(*(r["GROUPS"] for r in test)) if test else set()
                base_train = [
                    r for r in rows
                    if r["SEASON_KEY"] < target_season
                    and r["FACTORY_STYLE"] not in test_styles
                    and r["ROUTE"] == route
                    and r["SELECTED_VALUE"] is not None
                ]
                train = [r for r in base_train if not (r["GROUPS"] & test_groups)]
                coverage.append({
                    "TEST_SEASON": season_rows[0]["SEASON"],
                    "ROUTE": route,
                    "TEST_ROWS": len(test),
                    "TEST_STYLES": len(test_styles),
                    "TEST_GROUPS": len(test_groups),
                    "TRAIN_ROWS_BEFORE_GROUP_EXCLUSION": len(base_train),
                    "TRAIN_ROWS_AFTER_GROUP_EXCLUSION": len(train),
                    "EXCLUDED_TRAIN_ROWS_BY_GROUP": len(base_train) - len(train),
                    "MISSING_SELECTED_INPUT_ROWS": len(missing),
                })
                if not test:
                    continue
                if len(train) < min_train:
                    skipped.append({
                        "TEST_SEASON": season_rows[0]["SEASON"], "ROUTE": route,
                        "TRAIN_ROWS": len(train), "TEST_ROWS": len(test),
                        "TEST_GROUPS": len(test_groups), "REASON": "INSUFFICIENT_TRAIN_AFTER_GROUP_EXCLUSION",
                    })
                    continue

                for feature_set in FEATURE_SETS:
                    x_train = make_features(train, feature_set)
                    x_test = make_features(test, feature_set)
                    categorical = [c for c in x_train.columns if c in {
                        "SEASON_PHASE", "CUSTOMER", "STYLE_FTY_TYPE",
                        "STYLE_FTY_ERP_TYPE", "CUSTOMER_STYLE_FTY", "CUSTOMER_STYLE_ERP",
                    }]
                    numeric = [c for c in x_train.columns if c not in categorical]
                    preprocess = ColumnTransformer([
                        ("num", Pipeline([("imputer", SimpleImputer(strategy="median", add_indicator=True))]), numeric),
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
                    y_train = np.log1p([r["TARGET"] for r in train])
                    for model_name, estimator in estimators.items():
                        pipeline = Pipeline([("preprocess", preprocess), ("model", estimator)])
                        pipeline.fit(x_train, y_train)
                        predicted = np.maximum(np.expm1(pipeline.predict(x_test)), 1.0)
                        for row, value in zip(test, predicted):
                            predictions.append({
                                "TEST_SEASON": row["SEASON"], "ROUTE": route,
                                "FEATURE_SET": feature_set, "MODEL": model_name,
                                "TRAIN_ROWS": len(train), "TEST_GROUP_COUNT": len(test_groups),
                                "FACTORY_STYLE": row["FACTORY_STYLE"], "CUSTOMER": row["CUSTOMER"],
                                "SELECTED_INPUT": route, "SELECTED_VALUE": round(row["SELECTED_VALUE"], 4),
                                "CMT": "" if row["CMT"] is None else round(row["CMT"], 4),
                                "UPH": "" if row["UPH"] is None else round(row["UPH"], 4),
                                "STYLE_FTY_TYPE": row["STYLE_FTY_TYPE"],
                                "STYLE_FTY_ERP_TYPE": row["STYLE_FTY_ERP_TYPE"],
                                "GROUPS": " | ".join(sorted(row["GROUPS"])),
                                "ACTUAL_IE_SECONDS": round(row["TARGET"], 2),
                                "PREDICTED_IE_SECONDS": round(float(value), 2),
                                "ERROR_SECONDS": round(float(value) - row["TARGET"], 2),
                                "ABS_ERROR_PERCENT": round(abs(float(value) - row["TARGET"]) / row["TARGET"] * 100, 2),
                            })

        if not predictions:
            raise CommandError("No predictions generated; group exclusion left insufficient training rows.")

        summary = []
        grouped = defaultdict(list)
        for row in predictions:
            grouped[(row["ROUTE"], row["FEATURE_SET"], row["MODEL"])].append(row)
        for (route, feature_set, model), selected in sorted(grouped.items()):
            summary.append({
                "ROUTE": route,
                "CUSTOMER_RULE": "NIK_ONLY" if route == "UPH" else "ALL_EXCEPT_NIK_FAN",
                "FEATURE_SET": feature_set, "MODEL": model,
                **calculate_metrics(selected),
                "TEST_SEASONS": len({r["TEST_SEASON"] for r in selected}),
            })

        write_rows(report_dir / "Sewing_IE_Group_Holdout_Backtest_Summary.csv",
            ["ROUTE", "CUSTOMER_RULE", "FEATURE_SET", "MODEL", "N", "MAE_SECONDS",
             "MAPE_PERCENT", "WITHIN_15_PERCENT", "WITHIN_25_PERCENT", "BIAS_SECONDS", "TEST_SEASONS"], summary)
        write_rows(report_dir / "Sewing_IE_Group_Holdout_Backtest_Detail.csv",
            ["TEST_SEASON", "ROUTE", "FEATURE_SET", "MODEL", "TRAIN_ROWS", "TEST_GROUP_COUNT",
             "FACTORY_STYLE", "CUSTOMER", "SELECTED_INPUT", "SELECTED_VALUE", "CMT", "UPH",
             "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE", "GROUPS", "ACTUAL_IE_SECONDS",
             "PREDICTED_IE_SECONDS", "ERROR_SECONDS", "ABS_ERROR_PERCENT"], predictions)
        write_rows(report_dir / "Sewing_IE_Group_Holdout_Backtest_Coverage.csv",
            ["TEST_SEASON", "ROUTE", "TEST_ROWS", "TEST_STYLES", "TEST_GROUPS",
             "TRAIN_ROWS_BEFORE_GROUP_EXCLUSION", "TRAIN_ROWS_AFTER_GROUP_EXCLUSION",
             "EXCLUDED_TRAIN_ROWS_BY_GROUP", "MISSING_SELECTED_INPUT_ROWS"], coverage)
        write_rows(report_dir / "Sewing_IE_Group_Holdout_Backtest_Skipped.csv",
            ["TEST_SEASON", "ROUTE", "TRAIN_ROWS", "TEST_ROWS", "TEST_GROUPS", "REASON"], skipped)

        self.stdout.write(self.style.SUCCESS("=== GROUP-HOLDOUT SEWING IE BACKTEST ==="))
        self.stdout.write("NIK=UPH; FAN excluded; others=CMT.")
        self.stdout.write(f"Predictions: {len(predictions):,}")
        self.stdout.write("Training excludes earlier rows sharing ANY test GROUP, as well as test Factory Styles.")
        self.stdout.write("CSV only; no database writes.")
