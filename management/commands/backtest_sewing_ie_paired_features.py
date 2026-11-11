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
CMT_LIMIT = 130.0
CATEGORICAL = [
    "CUSTOMER", "SEASON_PHASE", "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE",
]
SCENARIOS = {
    "BOTH_INPUTS": ["CMT", "UPH"],
    "CMT_ONLY_ABLATION": ["CMT"],
    "UPH_ONLY_ABLATION": ["UPH"],
}


def clean(value):
    return str(value or "").strip()


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def parse_season(value):
    match = re.fullmatch(r"(SP|SU|FA|HO)(\\d{2,4})", clean(value).upper())
    if not match:
        return None
    phase, year_text = match.groups()
    year = int(year_text)
    if year < 100:
        year += 2000
    return year, SEASON_PHASE[phase], phase


def category(value):
    value = clean(value)
    if value.upper() in {"", "TBA", "MULTIPLE", "N/A", "NA", "未分類", "未指定"}:
        return "UNKNOWN"
    return value


def read_rows(path):
    if not path.exists():
        raise CommandError(f"Missing {path}. Run build_sewing_ie_training_dataset first.")
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        source = list(csv.DictReader(file))

    rows = []
    for raw in source:
        season = parse_season(raw.get("SEASON"))
        target = number(raw.get("TARGET_IE_SECONDS"))
        cmt = number(raw.get("CMT"))
        uph = number(raw.get("UPH"))
        if season is None or target is None or target <= 0:
            continue
        if cmt is None or cmt <= 0 or uph is None or uph <= 0:
            continue
        style = clean(raw.get("FACTORY_STYLE")).upper()
        if not style:
            continue
        rows.append({
            "SEASON": clean(raw.get("SEASON")).upper(),
            "SEASON_KEY": (season[0], season[1]),
            "SEASON_YEAR": season[0],
            "SEASON_PHASE": season[2],
            "FACTORY_STYLE": style,
            "CUSTOMER": category(raw.get("CUSTOMER")),
            "STYLE_FTY_TYPE": category(raw.get("STYLE_FTY_TYPE")),
            "STYLE_FTY_ERP_TYPE": category(raw.get("STYLE_FTY_ERP_TYPE")),
            "CMT": cmt,
            "UPH": uph,
            "TARGET_IE_SECONDS": target,
        })
    return rows


def metrics(actual, predicted):
    errors = [p - a for a, p in zip(actual, predicted)]
    ape = [abs(e) / a * 100 for a, e in zip(actual, errors) if a > 0]
    return {
        "TEST_STYLES": len(actual),
        "MAE_SECONDS": round(sum(abs(e) for e in errors) / len(errors), 2),
        "MAPE_PERCENT": round(sum(ape) / len(ape), 2) if ape else "",
        "WITHIN_15_PERCENT": round(sum(v <= 15 for v in ape) / len(ape) * 100, 2) if ape else "",
        "WITHIN_25_PERCENT": round(sum(v <= 25 for v in ape) / len(ape) * 100, 2) if ape else "",
        "BIAS_SECONDS": round(sum(errors) / len(errors), 2),
    }


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


class Command(BaseCommand):
    help = (
        "Paired ablation backtest: compares CMT+UPH, CMT-only and UPH-only "
        "on exactly the same unseen-style test rows. CSV only; no DB writes."
    )

    def add_arguments(self, parser):
        parser.add_argument("--min-train", type=int, default=40)
        parser.add_argument(
            "--models", default="extra_trees,random_forest",
            help="Comma-separated: extra_trees,random_forest",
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
        rows = read_rows(report_dir / INPUT_FILE)
        if not rows:
            raise CommandError("No usable rows with both CMT and UPH and Sewing IE.")

        requested = [x.strip().lower() for x in options["models"].split(",") if x.strip()]
        allowed = {"extra_trees", "random_forest"}
        if not requested or set(requested) - allowed:
            raise CommandError("Models must be extra_trees and/or random_forest.")

        estimators = {}
        if "extra_trees" in requested:
            estimators["EXTRA_TREES"] = ExtraTreesRegressor(
                n_estimators=350, min_samples_leaf=2, max_features=0.9,
                random_state=42, n_jobs=-1,
            )
        if "random_forest" in requested:
            estimators["RANDOM_FOREST"] = RandomForestRegressor(
                n_estimators=350, min_samples_leaf=2, max_features=0.9,
                random_state=42, n_jobs=-1,
            )

        summary = []
        detail = []
        min_train = max(10, options["min_train"])
        seasons = sorted({r["SEASON_KEY"] for r in rows})

        for target_season in seasons:
            test_all = [r for r in rows if r["SEASON_KEY"] == target_season]
            test_styles = {r["FACTORY_STYLE"] for r in test_all}
            train = [
                r for r in rows
                if r["SEASON_KEY"] < target_season
                and r["FACTORY_STYLE"] not in test_styles
            ]
            if len(train) < min_train or not test_all:
                continue

            x_fields = CATEGORICAL + ["SEASON_YEAR", "CMT", "UPH"]
            x_train_all = pd.DataFrame([
                {k: r[k] for k in x_fields} for r in train
            ])
            y_train = np.log1p([r["TARGET_IE_SECONDS"] for r in train])
            actual = [r["TARGET_IE_SECONDS"] for r in test_all]
            season_label = test_all[0]["SEASON"]

            for scenario, metric_fields in SCENARIOS.items():
                feature_fields = CATEGORICAL + ["SEASON_YEAR"] + metric_fields
                numeric_fields = ["SEASON_YEAR"] + metric_fields
                preprocess = ColumnTransformer([
                    ("numeric", Pipeline([
                        ("imputer", SimpleImputer(strategy="median", add_indicator=True)),
                    ]), numeric_fields),
                    ("categorical", Pipeline([
                        ("imputer", SimpleImputer(strategy="constant", fill_value="UNKNOWN")),
                        ("onehot", OneHotEncoder(handle_unknown="ignore")),
                    ]), CATEGORICAL),
                ])
                x_train = x_train_all[feature_fields]
                x_test = pd.DataFrame([
                    {k: r[k] for k in feature_fields} for r in test_all
                ])

                for model_name, estimator in estimators.items():
                    pipeline = Pipeline([
                        ("preprocess", preprocess),
                        ("model", estimator),
                    ])
                    pipeline.fit(x_train, y_train)
                    predicted = np.maximum(1.0, np.expm1(pipeline.predict(x_test))).tolist()

                    for segment, selector in (
                        ("OVERALL", lambda r: True),
                        ("CMT_LE_130", lambda r: r["CMT"] <= CMT_LIMIT),
                        ("CMT_GT_130", lambda r: r["CMT"] > CMT_LIMIT),
                        ("WATERPROOF", lambda r: "防水" in r["STYLE_FTY_TYPE"] or "防水" in r["STYLE_FTY_ERP_TYPE"] or "GORETEX" in r["STYLE_FTY_ERP_TYPE"].upper()),
                    ):
                        indices = [i for i, r in enumerate(test_all) if selector(r)]
                        if not indices:
                            continue
                        stats = metrics(
                            [actual[i] for i in indices],
                            [predicted[i] for i in indices],
                        )
                        summary.append({
                            "TEST_SEASON": season_label,
                            "SCENARIO": scenario,
                            "MODEL": model_name,
                            "SEGMENT": segment,
                            **stats,
                        })

                    for row, prediction in zip(test_all, predicted):
                        detail.append({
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

        if not detail:
            raise CommandError(
                "No paired test results. Check the data range or lower --min-train."
            )

        summary_path = report_dir / "Sewing_IE_Paired_Feature_Summary.csv"
        detail_path = report_dir / "Sewing_IE_Paired_Feature_Detail.csv"
        write_csv(
            summary_path,
            ["TEST_SEASON", "SCENARIO", "MODEL", "SEGMENT", "TEST_STYLES",
             "MAE_SECONDS", "MAPE_PERCENT", "WITHIN_15_PERCENT",
             "WITHIN_25_PERCENT", "BIAS_SECONDS"],
            summary,
        )
        write_csv(
            detail_path,
            ["TEST_SEASON", "SCENARIO", "MODEL", "FACTORY_STYLE", "CUSTOMER",
             "CMT", "UPH", "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE",
             "ACTUAL_IE_SECONDS", "PREDICTED_IE_SECONDS", "ERROR_SECONDS",
             "ABS_ERROR_PERCENT"],
            detail,
        )
        self.stdout.write(self.style.SUCCESS("=== PAIRED FEATURE ABLATION ==="))
        self.stdout.write(f"Styles with both CMT and UPH: {len(rows):,}")
        self.stdout.write("All three scenarios use the same training rows and test styles per season.")
        self.stdout.write(f"Summary: {summary_path.name}")
        self.stdout.write(f"Detail: {detail_path.name}")
        self.stdout.write("CSV only; no database writes.")
