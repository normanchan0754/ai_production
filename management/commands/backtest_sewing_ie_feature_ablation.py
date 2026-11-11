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
NUMERIC_ALL = ["CMT", "UPH", "SEASON_YEAR"]
FEATURE_SETS = {
    "BOTH_INPUTS": NUMERIC_ALL + CATEGORICAL_FEATURES,
    "WITHOUT_CMT": ["UPH", "SEASON_YEAR"] + CATEGORICAL_FEATURES,
    "WITHOUT_UPH": ["CMT", "SEASON_YEAR"] + CATEGORICAL_FEATURES,
    "CMT_ONLY": ["CMT"] + CATEGORICAL_FEATURES,
    "UPH_ONLY": ["UPH"] + CATEGORICAL_FEATURES,
    "NO_METRIC": ["SEASON_YEAR"] + CATEGORICAL_FEATURES,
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
    return (year, SEASON_PHASE[phase], phase)


def usable_category(value):
    value = clean(value)
    if value.upper() in {"", "TBA", "MULTIPLE", "N/A", "NA", "未分類", "未指定"}:
        return "UNKNOWN"
    return value


def read_dataset(path):
    if not path.exists():
        raise CommandError(f"Missing required dataset: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def prepare_rows(raw_rows):
    rows = []
    for raw in raw_rows:
        season = parse_season(raw.get("SEASON"))
        target = number(raw.get("TARGET_IE_SECONDS"))
        if season is None or target is None or target <= 0:
            continue
        cmt = number(raw.get("CMT"))
        uph = number(raw.get("UPH"))
        cmt = cmt if cmt is not None and cmt > 0 else None
        uph = uph if uph is not None and uph > 0 else None
        if cmt is None and uph is None:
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
            "TARGET_IE_SECONDS": target,
            "CMT": cmt,
            "UPH": uph,
            "CUSTOMER": usable_category(raw.get("CUSTOMER")),
            "STYLE_FTY_TYPE": usable_category(raw.get("STYLE_FTY_TYPE")),
            "STYLE_FTY_ERP_TYPE": usable_category(raw.get("STYLE_FTY_ERP_TYPE")),
        })
    return rows


def calculate_metrics(actual, predicted):
    errors = [p - a for a, p in zip(actual, predicted)]
    absolute = [abs(error) for error in errors]
    ape = [abs(error) / a * 100 for a, error in zip(actual, errors) if a > 0]
    return {
        "TEST_STYLES": len(actual),
        "MAE_SECONDS": round(sum(absolute) / len(absolute), 2),
        "MEDIAN_AE_SECONDS": round(median(absolute), 2),
        "MAPE_PERCENT": round(sum(ape) / len(ape), 2) if ape else "",
        "WITHIN_10_PERCENT": round(sum(x <= 10 for x in ape) / len(ape) * 100, 2) if ape else "",
        "WITHIN_15_PERCENT": round(sum(x <= 15 for x in ape) / len(ape) * 100, 2) if ape else "",
        "WITHIN_20_PERCENT": round(sum(x <= 20 for x in ape) / len(ape) * 100, 2) if ape else "",
        "WITHIN_25_PERCENT": round(sum(x <= 25 for x in ape) / len(ape) * 100, 2) if ape else "",
        "BIAS_SECONDS": round(sum(errors) / len(errors), 2),
    }


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


class Command(BaseCommand):
    help = (
        "Paired CMT/UPH feature ablation on the same BOTH-input unseen-style test cohort. "
        "Reads CSV only and does not write to the database."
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
        rows = prepare_rows(read_dataset(report_dir / INPUT_FILE))
        if not rows:
            raise CommandError("No usable rows with Sewing IE targets and CMT/UPH.")

        model_names = [x.strip().lower() for x in options["models"].split(",") if x.strip()]
        allowed = {"extra_trees", "random_forest"}
        unknown = set(model_names) - allowed
        if unknown:
            raise CommandError("Unsupported model(s): " + ", ".join(sorted(unknown)))

        seasons = sorted({row["SEASON_KEY"] for row in rows})
        min_train = max(10, options["min_train"])
        summary_rows = []
        detail_rows = []

        for target_season in seasons:
            season_rows = [r for r in rows if r["SEASON_KEY"] == target_season]
            test = [r for r in season_rows if r["CMT"] is not None and r["UPH"] is not None]
            if not test:
                continue

            test_styles = {r["FACTORY_STYLE"] for r in season_rows}
            train = [
                r for r in rows
                if r["SEASON_KEY"] < target_season
                and r["FACTORY_STYLE"] not in test_styles
            ]
            if len(train) < min_train:
                continue

            season_label = season_rows[0]["SEASON"]
            actual = [r["TARGET_IE_SECONDS"] for r in test]
            baseline = [median(r["TARGET_IE_SECONDS"] for r in train)] * len(test)
            summary_rows.append({
                "TEST_SEASON": season_label,
                "FEATURE_SET": "TRAIN_MEDIAN_BASELINE",
                "MODEL": "TRAIN_MEDIAN_BASELINE",
                "TRAIN_STYLES": len(train),
                **calculate_metrics(actual, baseline),
            })
            for row, prediction in zip(test, baseline):
                detail_rows.append({
                    "TEST_SEASON": season_label,
                    "FEATURE_SET": "TRAIN_MEDIAN_BASELINE",
                    "MODEL": "TRAIN_MEDIAN_BASELINE",
                    "FACTORY_STYLE": row["FACTORY_STYLE"],
                    "CUSTOMER": row["CUSTOMER"],
                    "CMT": row["CMT"],
                    "UPH": row["UPH"],
                    "STYLE_FTY_TYPE": row["STYLE_FTY_TYPE"],
                    "STYLE_FTY_ERP_TYPE": row["STYLE_FTY_ERP_TYPE"],
                    "ACTUAL_IE_SECONDS": round(row["TARGET_IE_SECONDS"], 2),
                    "PREDICTED_IE_SECONDS": round(prediction, 2),
                    "ERROR_SECONDS": round(prediction - row["TARGET_IE_SECONDS"], 2),
                    "ABS_ERROR_PERCENT": round(abs(prediction - row["TARGET_IE_SECONDS"]) / row["TARGET_IE_SECONDS"] * 100, 2),
                })

            for feature_set, features in FEATURE_SETS.items():
                numeric = [f for f in features if f in NUMERIC_ALL]
                categorical = [f for f in features if f in CATEGORICAL_FEATURES]
                preprocessor = ColumnTransformer([
                    ("numeric", Pipeline([
                        ("imputer", SimpleImputer(strategy="median", add_indicator=True)),
                    ]), numeric),
                    ("categorical", Pipeline([
                        ("imputer", SimpleImputer(strategy="constant", fill_value="UNKNOWN")),
                        ("onehot", OneHotEncoder(handle_unknown="ignore")),
                    ]), categorical),
                ])
                x_train = pd.DataFrame([{f: r[f] for f in features} for r in train])
                x_test = pd.DataFrame([{f: r[f] for f in features} for r in test])
                y_train = np.log1p([r["TARGET_IE_SECONDS"] for r in train])

                for model_name in model_names:
                    if model_name == "extra_trees":
                        estimator = ExtraTreesRegressor(
                            n_estimators=350, min_samples_leaf=2,
                            max_features=0.9, random_state=42, n_jobs=-1,
                        )
                        label = "EXTRA_TREES"
                    else:
                        estimator = RandomForestRegressor(
                            n_estimators=350, min_samples_leaf=2,
                            max_features=0.9, random_state=42, n_jobs=-1,
                        )
                        label = "RANDOM_FOREST"

                    pipeline = Pipeline([
                        ("preprocess", preprocessor),
                        ("model", estimator),
                    ])
                    pipeline.fit(x_train, y_train)
                    predicted = np.maximum(np.expm1(pipeline.predict(x_test)), 1.0).tolist()
                    summary_rows.append({
                        "TEST_SEASON": season_label,
                        "FEATURE_SET": feature_set,
                        "MODEL": label,
                        "TRAIN_STYLES": len(train),
                        **calculate_metrics(actual, predicted),
                    })
                    for row, prediction in zip(test, predicted):
                        detail_rows.append({
                            "TEST_SEASON": season_label,
                            "FEATURE_SET": feature_set,
                            "MODEL": label,
                            "FACTORY_STYLE": row["FACTORY_STYLE"],
                            "CUSTOMER": row["CUSTOMER"],
                            "CMT": row["CMT"],
                            "UPH": row["UPH"],
                            "STYLE_FTY_TYPE": row["STYLE_FTY_TYPE"],
                            "STYLE_FTY_ERP_TYPE": row["STYLE_FTY_ERP_TYPE"],
                            "ACTUAL_IE_SECONDS": round(row["TARGET_IE_SECONDS"], 2),
                            "PREDICTED_IE_SECONDS": round(prediction, 2),
                            "ERROR_SECONDS": round(prediction - row["TARGET_IE_SECONDS"], 2),
                            "ABS_ERROR_PERCENT": round(abs(prediction - row["TARGET_IE_SECONDS"]) / row["TARGET_IE_SECONDS"] * 100, 2),
                        })

        if not summary_rows:
            raise CommandError(
                "No test seasons met the training minimum and had BOTH CMT and UPH."
            )

        summary_path = report_dir / "Sewing_IE_Paired_Feature_Ablation_Summary.csv"
        detail_path = report_dir / "Sewing_IE_Paired_Feature_Ablation_Detail.csv"
        summary_fields = [
            "TEST_SEASON", "FEATURE_SET", "MODEL", "TRAIN_STYLES", "TEST_STYLES",
            "MAE_SECONDS", "MEDIAN_AE_SECONDS", "MAPE_PERCENT",
            "WITHIN_10_PERCENT", "WITHIN_15_PERCENT", "WITHIN_20_PERCENT",
            "WITHIN_25_PERCENT", "BIAS_SECONDS",
        ]
        detail_fields = [
            "TEST_SEASON", "FEATURE_SET", "MODEL", "FACTORY_STYLE", "CUSTOMER",
            "CMT", "UPH", "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE",
            "ACTUAL_IE_SECONDS", "PREDICTED_IE_SECONDS", "ERROR_SECONDS",
            "ABS_ERROR_PERCENT",
        ]
        write_csv(summary_path, summary_fields, summary_rows)
        write_csv(detail_path, detail_fields, detail_rows)

        self.stdout.write(self.style.SUCCESS("=== PAIRED CMT / UPH FEATURE ABLATION ==="))
        self.stdout.write(
            "Every feature set uses the same earlier-season training rows and the "
            "same BOTH-input test styles within each target season."
        )
        self.stdout.write(
            "Test styles are excluded from training; test rows always have both CMT and UPH."
        )
        self.stdout.write(f"Usable training rows: {len(rows):,}")
        self.stdout.write(f"Summary: {summary_path.name}")
        self.stdout.write(f"Detail: {detail_path.name}")
        self.stdout.write("CSV only; no database writes.")
