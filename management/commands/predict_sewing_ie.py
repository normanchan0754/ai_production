import csv
import math
import re
from pathlib import Path


from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


SEASON_PHASE = {"SP": 1, "SU": 2, "FA": 3, "HO": 4}
UPH_CUSTOMERS = {"NIK"}
EXCLUDED_CUSTOMERS = {"FAN", "UNKNOWN", "MULTIPLE"}
UNKNOWN_TYPES = {"", "TBA", "MULTIPLE", "N/A", "NA", "未分類", "未指定"}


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
    return year, SEASON_PHASE[phase], phase


def clean_type(value):
    value = clean(value)
    return "UNKNOWN" if value.upper() in UNKNOWN_TYPES else value


def read_dataset(path):
    if not path.exists():
        raise CommandError(
            f"找不到 {path}。請先執行 build_sewing_ie_training_dataset。"
        )
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def make_features(rows):
    import pandas as pd

    records = []
    for row in rows:
        metric = row["SELECTED_VALUE"]
        item = {
            "METRIC_VALUE": metric,
            "LOG_METRIC_VALUE": math.log1p(metric),
            "SEASON_YEAR": row["SEASON_YEAR"],
            "SEASON_PHASE": row["SEASON_PHASE"],
            "CUSTOMER": row["CUSTOMER"],
            "STYLE_FTY_TYPE": row["STYLE_FTY_TYPE"],
            "STYLE_FTY_ERP_TYPE": row["STYLE_FTY_ERP_TYPE"],
            "CUSTOMER_STYLE_FTY": row["CUSTOMER"] + "|" + row["STYLE_FTY_TYPE"],
            "CUSTOMER_STYLE_ERP": row["CUSTOMER"] + "|" + row["STYLE_FTY_ERP_TYPE"],
        }
        records.append(item)
    return pd.DataFrame(records)


class Command(BaseCommand):
    help = (
        "Predict Sewing IE seconds for a new style using the customer-routed "
        "UPH/CMT model. Read-only; does not write to the database."
    )

    def add_arguments(self, parser):
        parser.add_argument("--customer", required=True, help="Customer, e.g. NIK or TNF.")
        parser.add_argument("--season", required=True, help="Target season, e.g. FA27.")
        parser.add_argument("--factory-style", default="", help="Optional factory style key to exclude from training.")
        parser.add_argument("--style-fty-type", default="", help="STYLE_FTY category.")
        parser.add_argument("--style-fty-erp-type", default="", help="STYLE_FTY_ERP category.")
        parser.add_argument("--cmt", type=float, default=None, help="CMT input; required for non-NIK customers.")
        parser.add_argument("--uph", type=float, default=None, help="Sewing UPH input; required for NIK.")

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
                "需要 scikit-learn、pandas、numpy。請執行："
                "python -m pip install scikit-learn"
            ) from exc

        customer = clean(options["customer"]).upper()
        season_text = clean(options["season"]).upper()
        target_season = parse_season(season_text)
        if not target_season:
            raise CommandError("Season 格式錯誤，請使用 SP26、SU26、FA27 或 HO27。")
        if customer in EXCLUDED_CUSTOMERS:
            raise CommandError("FAN / 未知或衝突 CUSTOMER 暫不提供預測。")

        route = "UPH" if customer in UPH_CUSTOMERS else "CMT"
        selected_value = number(options["uph"] if route == "UPH" else options["cmt"])
        if selected_value is None or selected_value <= 0:
            required_name = "UPH" if route == "UPH" else "CMT"
            raise CommandError(f"{customer} 必須提供有效的 {required_name} 正數；不會改用另一個指標。")

        factory_style = clean(options["factory_style"]).upper()
        style_fty_type = clean_type(options["style_fty_type"])
        style_erp_type = clean_type(options["style_fty_erp_type"])

        report_dir = Path(settings.BASE_DIR) / "reports"
        raw_rows = read_dataset(report_dir / "Sewing_IE_Training_Dataset.csv")
        training = []
        for raw in raw_rows:
            season = parse_season(raw.get("SEASON"))
            target = number(raw.get("TARGET_IE_SECONDS"))
            style = clean(raw.get("FACTORY_STYLE")).upper()
            row_customer = clean(raw.get("CUSTOMER")).upper() or "UNKNOWN"
            metric = number(raw.get(route))
            if not season or season >= target_season or target is None or target <= 0:
                continue
            if not style or (factory_style and style == factory_style):
                continue
            if route == "UPH":
                if row_customer != "NIK":
                    continue
            else:
                if row_customer in UPH_CUSTOMERS or row_customer in EXCLUDED_CUSTOMERS:
                    continue
            if metric is None or metric <= 0:
                continue
            training.append({
                "SEASON_YEAR": season[0],
                "SEASON_PHASE": season[2],
                "CUSTOMER": row_customer,
                "SELECTED_VALUE": metric,
                "TARGET": target,
                "STYLE_FTY_TYPE": clean_type(raw.get("STYLE_FTY_TYPE")),
                "STYLE_FTY_ERP_TYPE": clean_type(raw.get("STYLE_FTY_ERP_TYPE")),
            })

        minimum = 35
        if len(training) < minimum:
            raise CommandError(
                f"可用訓練資料只有 {len(training)} 筆，少於最低要求 {minimum} 筆；"
                "目前不輸出預測，避免結果不可靠。"
            )

        input_row = {
            "SEASON_YEAR": target_season[0],
            "SEASON_PHASE": target_season[2],
            "CUSTOMER": customer,
            "SELECTED_VALUE": selected_value,
            "STYLE_FTY_TYPE": style_fty_type,
            "STYLE_FTY_ERP_TYPE": style_erp_type,
        }

        categorical = [
            "SEASON_PHASE", "CUSTOMER", "STYLE_FTY_TYPE",
            "STYLE_FTY_ERP_TYPE", "CUSTOMER_STYLE_FTY", "CUSTOMER_STYLE_ERP",
        ]
        numeric = ["METRIC_VALUE", "LOG_METRIC_VALUE", "SEASON_YEAR"]
        preprocess = ColumnTransformer([
            ("num", Pipeline([
                ("imputer", SimpleImputer(strategy="median", add_indicator=True)),
            ]), numeric),
            ("cat", Pipeline([
                ("imputer", SimpleImputer(strategy="constant", fill_value="UNKNOWN")),
                ("onehot", OneHotEncoder(handle_unknown="ignore")),
            ]), categorical),
        ])

        if route == "UPH":
            model_name = "RANDOM_FOREST"
            estimator = RandomForestRegressor(
                n_estimators=300, min_samples_leaf=2,
                max_features=0.9, random_state=42, n_jobs=-1,
            )
        else:
            model_name = "EXTRA_TREES"
            estimator = ExtraTreesRegressor(
                n_estimators=300, min_samples_leaf=2,
                max_features=0.9, random_state=42, n_jobs=-1,
            )

        pipeline = Pipeline([("preprocess", preprocess), ("model", estimator)])
        x_train = make_features(training)
        x_input = make_features([input_row])
        y_train = np.log1p([row["TARGET"] for row in training])
        pipeline.fit(x_train, y_train)
        prediction = max(1.0, float(np.expm1(pipeline.predict(x_input)[0])))

        training_metric_values = [row["SELECTED_VALUE"] for row in training]
        training_metric_min = min(training_metric_values)
        training_metric_max = max(training_metric_values)
        training_metric_median = float(np.median(training_metric_values))
        input_outside_training_range = not (
            training_metric_min <= selected_value <= training_metric_max
        )

        self.stdout.write(self.style.SUCCESS("=== NEW STYLE SEWING IE PREDICTION ==="))
        self.stdout.write(f"CUSTOMER: {customer}")
        self.stdout.write(f"SEASON: {season_text}")
        self.stdout.write(f"ROUTE: {route} ({'NIK uses UPH' if route == 'UPH' else 'other customers use CMT'})")
        self.stdout.write(f"MODEL: {model_name} / CATEGORY_INTERACTION")
        self.stdout.write(f"INPUT: {route}={selected_value:g}")
        self.stdout.write(f"STYLE_FTY: {style_fty_type}")
        self.stdout.write(f"STYLE_FTY_ERP: {style_erp_type}")
        self.stdout.write(f"TRAINING_ROWS: {len(training):,} (earlier seasons only)")
        self.stdout.write(
            f"TRAINING_{route}_RANGE: {training_metric_min:g} - {training_metric_max:g} "
            f"(median {training_metric_median:g})"
        )
        if input_outside_training_range:
            self.stdout.write(self.style.WARNING(
                f"WARNING: INPUT_{route}={selected_value:g} is outside the earlier-season "
                f"training range ({training_metric_min:g} - {training_metric_max:g}); "
                "prediction is extrapolation and may be unreliable."
            ))
        if factory_style:
            self.stdout.write(f"EXCLUDED_FACTORY_STYLE: {factory_style}")
        self.stdout.write(self.style.SUCCESS(f"PREDICTED_SEWING_IE: {prediction:.1f} seconds"))
        self.stdout.write(f"PREDICTED_SEWING_IE_HOURS: {prediction / 3600:.4f} hours")
        self.stdout.write(
            self.style.WARNING(
                "注意：這是模型點估計，尚未加入經校準的個別款式誤差區間；"
                "STYLE_FTY / STYLE_FTY_ERP 未提供時會以 UNKNOWN 處理。"
            )
        )
        self.stdout.write("Read-only: no database writes.")
