import csv
import math
import re
from collections import defaultdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


INPUT_FILE = "Sewing_IE_Training_Dataset.csv"
SEASON_PHASE = {"SP": 1, "SU": 2, "FA": 3, "HO": 4}
UPH_CUSTOMERS = {"NIK"}
EXCLUDED_CUSTOMERS = {"FAN"}
FEATURE_SETS = ("CURRENT", "CATEGORY_INTERACTION")
MODELS = ("EXTRA_TREES", "RANDOM_FOREST")


def clean(value):
    return str(value or "").strip()


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def category(value):
    value = clean(value)
    if value.upper() in {"", "TBA", "MULTIPLE", "N/A", "NA", "未分類", "未指定"}:
        return "UNKNOWN"
    return value


def parse_season(value):
    match = re.fullmatch(r"(SP|SU|FA|HO)(\d{2,4})", clean(value).upper())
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
        })
    return rows


def make_features(rows, feature_set):
    import pandas as pd

    result = []
    for row in rows:
        value = row["SELECTED_VALUE"]
        item = {
            "METRIC_VALUE": value,
            "LOG_METRIC_VALUE": math.log1p(value),
            "SEASON_YEAR": row["SEASON_YEAR"],
            "SEASON_PHASE": row["SEASON_PHASE"],
            "CUSTOMER": row["CUSTOMER"],
            "STYLE_FTY_TYPE": row["STYLE_FTY_TYPE"],
            "STYLE_FTY_ERP_TYPE": row["STYLE_FTY_ERP_TYPE"],
        }
        if feature_set == "CATEGORY_INTERACTION":
            item["CUSTOMER_STYLE_FTY"] = row["CUSTOMER"] + "|" + row["STYLE_FTY_TYPE"]
            item["CUSTOMER_STYLE_ERP"] = row["CUSTOMER"] + "|" + row["STYLE_FTY_ERP_TYPE"]
        result.append(item)
    return pd.DataFrame(result)


def calculate_metrics(rows):
    if not rows:
        return {"N": 0, "MAE_SECONDS": "", "MAPE_PERCENT": "",
                "WITHIN_15_PERCENT": "", "WITHIN_25_PERCENT": "", "BIAS_SECONDS": ""}
    errors = [r["PREDICTED_IE_SECONDS"] - r["ACTUAL_IE_SECONDS"] for r in rows]
    ape = [abs(e) / r["ACTUAL_IE_SECONDS"] * 100 for e, r in zip(errors, rows)]
    return {
        "N": len(rows),
        "MAE_SECONDS": round(sum(abs(e) for e in errors) / len(errors), 2),
        "MAPE_PERCENT": round(sum(ape) / len(ape), 2),
        "WITHIN_15_PERCENT": round(sum(v <= 15 for v in ape) / len(ape) * 100, 2),
        "WITHIN_25_PERCENT": round(sum(v <= 25 for v in ape) / len(ape) * 100, 2),
        "BIAS_SECONDS": round(sum(errors) / len(errors), 2),
    }


class Command(BaseCommand):
    help = (
        "Customer-routed Sewing IE backtest: NIK uses UPH; FAN is excluded; "
        "all other customers use CMT. Chronological unseen-style validation; CSV only, no DB writes."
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
            raise CommandError(
                "scikit-learn, numpy and pandas are required. "
                "Install with: python -m pip install scikit-learn"
            ) from exc

        report_dir = Path(settings.BASE_DIR) / "reports"
        rows = prepare(read_rows(report_dir / INPUT_FILE))
        if not rows:
            raise CommandError("No usable rows with Sewing IE targets.")

        min_train = max(10, int(options["min_train"]))
        trees = max(100, int(options["trees"]))
        seasons = sorted({r["SEASON_KEY"] for r in rows})
        predictions = []
        skipped = []
        coverage = []

        for target_season in seasons:
            season_rows = [r for r in rows if r["SEASON_KEY"] == target_season]
            for route in ("UPH", "CMT"):
                routed_season = [r for r in season_rows if r["ROUTE"] == route]
                test = [r for r in routed_season if r["SELECTED_VALUE"] is not None]
                missing = [r for r in routed_season if r["SELECTED_VALUE"] is None]
                coverage.append({
                    "TEST_SEASON": season_rows[0]["SEASON"],
                    "ROUTE": route,
                    "CUSTOMER_RULE": "NIK_ONLY" if route == "UPH" else "ALL_EXCEPT_NIK_FAN",
                    "TARGET_ROWS": len(routed_season),
                    "PREDICTABLE_ROWS": len(test),
                    "MISSING_SELECTED_INPUT_ROWS": len(missing),
                    "COVERAGE_PERCENT": round(len(test) / len(routed_season) * 100, 2)
                    if routed_season else "",
                })
                if not test:
                    continue

                test_styles = {r["FACTORY_STYLE"] for r in test}
                if route == "UPH":
                    eligible_customers = UPH_CUSTOMERS
                    train = [
                        r for r in rows
                        if r["SEASON_KEY"] < target_season
                        and r["FACTORY_STYLE"] not in test_styles
                        and r["CUSTOMER"] in eligible_customers
                        and r["UPH"] is not None
                    ]
                else:
                    train = [
                        r for r in rows
                        if r["SEASON_KEY"] < target_season
                        and r["FACTORY_STYLE"] not in test_styles
                        and r["CUSTOMER"] not in UPH_CUSTOMERS
                        and r["CUSTOMER"] != "UNKNOWN"
                        and r["CMT"] is not None
                    ]

                if len(train) < min_train:
                    skipped.append({
                        "TEST_SEASON": season_rows[0]["SEASON"],
                        "ROUTE": route,
                        "TRAIN_ROWS": len(train),
                        "TEST_ROWS": len(test),
                        "REASON": "INSUFFICIENT_TRAIN",
                    })
                    continue

                for feature_set in FEATURE_SETS:
                    x_train = make_features(train, feature_set)
                    x_test = make_features(test, feature_set)
                    categorical = [
                        c for c in x_train.columns
                        if c in {
                            "SEASON_PHASE", "CUSTOMER", "STYLE_FTY_TYPE",
                            "STYLE_FTY_ERP_TYPE", "CUSTOMER_STYLE_FTY",
                            "CUSTOMER_STYLE_ERP",
                        }
                    ]
                    numeric = [c for c in x_train.columns if c not in categorical]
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
                            n_estimators=trees, min_samples_leaf=2,
                            max_features=0.9, random_state=42, n_jobs=-1,
                        ),
                        "RANDOM_FOREST": RandomForestRegressor(
                            n_estimators=trees, min_samples_leaf=2,
                            max_features=0.9, random_state=42, n_jobs=-1,
                        ),
                    }
                    y_train = np.log1p([r["TARGET"] for r in train])
                    for model_name, estimator in estimators.items():
                        pipeline = Pipeline([
                            ("preprocess", preprocess),
                            ("model", estimator),
                        ])
                        pipeline.fit(x_train, y_train)
                        predicted = np.maximum(np.expm1(pipeline.predict(x_test)), 1.0)
                        for row, prediction in zip(test, predicted):
                            predictions.append({
                                "TEST_SEASON": row["SEASON"],
                                "ROUTE": route,
                                "FEATURE_SET": feature_set,
                                "MODEL": model_name,
                                "TRAIN_ROWS": len(train),
                                "FACTORY_STYLE": row["FACTORY_STYLE"],
                                "CUSTOMER": row["CUSTOMER"],
                                "SELECTED_INPUT": route,
                                "SELECTED_VALUE": round(row["SELECTED_VALUE"], 4),
                                "CMT": "" if row["CMT"] is None else round(row["CMT"], 4),
                                "UPH": "" if row["UPH"] is None else round(row["UPH"], 4),
                                "STYLE_FTY_TYPE": row["STYLE_FTY_TYPE"],
                                "STYLE_FTY_ERP_TYPE": row["STYLE_FTY_ERP_TYPE"],
                                "ACTUAL_IE_SECONDS": round(row["TARGET"], 2),
                                "PREDICTED_IE_SECONDS": round(float(prediction), 2),
                                "ERROR_SECONDS": round(float(prediction) - row["TARGET"], 2),
                                "ABS_ERROR_PERCENT": round(
                                    abs(float(prediction) - row["TARGET"]) / row["TARGET"] * 100, 2
                                ),
                            })

        if not predictions:
            raise CommandError("No predictions generated. Check customer coverage or --min-train.")

        grouped = defaultdict(list)
        for row in predictions:
            grouped[(row["ROUTE"], row["FEATURE_SET"], row["MODEL"])].append(row)
        summary = []
        for (route, feature_set, model), selected in sorted(grouped.items()):
            summary.append({
                "ROUTE": route,
                "CUSTOMER_RULE": "NIK_ONLY" if route == "UPH" else "ALL_EXCEPT_NIK_FAN",
                "FEATURE_SET": feature_set,
                "MODEL": model,
                **calculate_metrics(selected),
                "TEST_SEASONS": len({r["TEST_SEASON"] for r in selected}),
            })

        # Overall policy score is calculated only on rows with a prediction.
        for feature_set in FEATURE_SETS:
            for model in MODELS:
                selected = [r for r in predictions
                            if r["FEATURE_SET"] == feature_set and r["MODEL"] == model]
                summary.append({
                    "ROUTE": "OVERALL_POLICY",
                    "CUSTOMER_RULE": "NIK=UPH; FAN=EXCLUDED; OTHERS=CMT",
                    "FEATURE_SET": feature_set,
                    "MODEL": model,
                    **calculate_metrics(selected),
                    "TEST_SEASONS": len({r["TEST_SEASON"] for r in selected}),
                })

        write_rows(
            report_dir / "Sewing_IE_Customer_Routed_Backtest_Summary.csv",
            ["ROUTE", "CUSTOMER_RULE", "FEATURE_SET", "MODEL", "N",
             "MAE_SECONDS", "MAPE_PERCENT", "WITHIN_15_PERCENT",
             "WITHIN_25_PERCENT", "BIAS_SECONDS", "TEST_SEASONS"],
            summary,
        )
        write_rows(
            report_dir / "Sewing_IE_Customer_Routed_Backtest_Detail.csv",
            ["TEST_SEASON", "ROUTE", "FEATURE_SET", "MODEL", "TRAIN_ROWS",
             "FACTORY_STYLE", "CUSTOMER", "SELECTED_INPUT", "SELECTED_VALUE",
             "CMT", "UPH", "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE",
             "ACTUAL_IE_SECONDS", "PREDICTED_IE_SECONDS", "ERROR_SECONDS",
             "ABS_ERROR_PERCENT"],
            predictions,
        )
        write_rows(
            report_dir / "Sewing_IE_Customer_Routed_Backtest_Coverage.csv",
            ["TEST_SEASON", "ROUTE", "CUSTOMER_RULE", "TARGET_ROWS",
             "PREDICTABLE_ROWS", "MISSING_SELECTED_INPUT_ROWS", "COVERAGE_PERCENT"],
            coverage,
        )
        write_rows(
            report_dir / "Sewing_IE_Customer_Routed_Backtest_Skipped.csv",
            ["TEST_SEASON", "ROUTE", "TRAIN_ROWS", "TEST_ROWS", "REASON"],
            skipped,
        )

        self.stdout.write(self.style.SUCCESS("=== CUSTOMER-ROUTED SEWING IE BACKTEST ==="))
        self.stdout.write("Rule: NIK uses UPH; FAN is excluded; all other customers use CMT.")
        self.stdout.write(f"Generated predictions: {len(predictions):,}")
        self.stdout.write("Validation: earlier seasons only; test Factory Styles excluded from training.")
        self.stdout.write("Missing selected input is not replaced with the other metric.")
        self.stdout.write("CSV only; no database writes.")
        self.stdout.write("Reports: Sewing_IE_Customer_Routed_Backtest_{Summary,Detail,Coverage,Skipped}.csv")
