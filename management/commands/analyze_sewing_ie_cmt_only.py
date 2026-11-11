import csv
import math
from collections import defaultdict
from pathlib import Path
from statistics import median

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


INPUT_FILE = "Sewing_IE_Prediction_Backtest_Detail.csv"
MODELS = ("RANDOM_FOREST", "EXTRA_TREES")
GROUP_FIELDS = (
    ("TEST_SEASON", "TEST_SEASON"),
    ("CUSTOMER", "CUSTOMER"),
    ("STYLE_FTY_TYPE", "STYLE_FTY_TYPE"),
    ("STYLE_FTY_ERP_TYPE", "STYLE_FTY_ERP_TYPE"),
)


def clean(value):
    return str(value or "").strip()


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def read_csv(path):
    if not path.exists():
        raise CommandError(f"Missing required CSV: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def percentile(values, fraction):
    ordered = sorted(values)
    if not ordered:
        return None
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def error_metrics(rows):
    if not rows:
        return None
    errors = [row["PREDICTED_IE_SECONDS"] - row["ACTUAL_IE_SECONDS"] for row in rows]
    absolute = [abs(value) for value in errors]
    ape = [value / row["ACTUAL_IE_SECONDS"] * 100
           for value, row in zip(absolute, rows)]
    return {
        "N": len(rows),
        "MAE_SECONDS": sum(absolute) / len(absolute),
        "MEDIAN_AE_SECONDS": median(absolute),
        "MAPE_PERCENT": sum(ape) / len(ape),
        "WITHIN_10_PERCENT": sum(value <= 10 for value in ape) / len(ape) * 100,
        "WITHIN_15_PERCENT": sum(value <= 15 for value in ape) / len(ape) * 100,
        "WITHIN_20_PERCENT": sum(value <= 20 for value in ape) / len(ape) * 100,
        "WITHIN_25_PERCENT": sum(value <= 25 for value in ape) / len(ape) * 100,
        "BIAS_SECONDS": sum(errors) / len(errors),
        "UNDER_PREDICT_COUNT": sum(value < 0 for value in errors),
        "OVER_PREDICT_COUNT": sum(value > 0 for value in errors),
        "AVG_CMT": sum(row["CMT"] for row in rows) / len(rows),
        "MEDIAN_CMT": median(row["CMT"] for row in rows),
        "AVG_ACTUAL_IE_SECONDS": sum(row["ACTUAL_IE_SECONDS"] for row in rows) / len(rows),
    }


def cmt_band(value, q1, q2, q3):
    if value <= q1:
        return "Q1_LOW"
    if value <= q2:
        return "Q2"
    if value <= q3:
        return "Q3"
    return "Q4_HIGH"


def category(value):
    return clean(value) or "UNKNOWN"


class Command(BaseCommand):
    help = (
        "Diagnose CMT-only Sewing IE prediction errors by customer, style types, "
        "season and CMT bands. Reads backtest CSV only; no database writes."
    )

    def add_arguments(self, parser):
        parser.add_argument("--min-group-n", type=int, default=10)
        parser.add_argument("--top", type=int, default=100)

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        source = read_csv(report_dir / INPUT_FILE)
        rows = []

        for raw in source:
            if clean(raw.get("SCENARIO")).upper() != "CMT_ONLY":
                continue
            model = clean(raw.get("MODEL")).upper()
            if model not in MODELS:
                continue
            cmt = number(raw.get("CMT"))
            uph = number(raw.get("UPH"))
            actual = number(raw.get("ACTUAL_IE_SECONDS"))
            predicted = number(raw.get("PREDICTED_IE_SECONDS"))
            if cmt is None or cmt <= 0 or (uph is not None and uph > 0):
                continue
            if actual is None or actual <= 0 or predicted is None or predicted <= 0:
                continue
            rows.append({
                "TEST_SEASON": category(raw.get("TEST_SEASON")),
                "MODEL": model,
                "FACTORY_STYLE": clean(raw.get("FACTORY_STYLE")).upper(),
                "CUSTOMER": category(raw.get("CUSTOMER")),
                "STYLE_FTY_TYPE": category(raw.get("STYLE_FTY_TYPE")),
                "STYLE_FTY_ERP_TYPE": category(raw.get("STYLE_FTY_ERP_TYPE")),
                "CMT": cmt,
                "ACTUAL_IE_SECONDS": actual,
                "PREDICTED_IE_SECONDS": predicted,
            })

        if not rows:
            raise CommandError("No valid CMT_ONLY rows found in the backtest detail CSV.")

        # Calculate CMT cutoffs once per test case, not once per model row.
        unique_test_cases = {
            (row["TEST_SEASON"], row["FACTORY_STYLE"]): row["CMT"]
            for row in rows
        }
        cmt_values = list(unique_test_cases.values())
        q1, q2, q3 = (percentile(cmt_values, value) for value in (0.25, 0.50, 0.75))
        for row in rows:
            row["CMT_BAND"] = cmt_band(row["CMT"], q1, q2, q3)
            error = row["PREDICTED_IE_SECONDS"] - row["ACTUAL_IE_SECONDS"]
            row["ERROR_SECONDS"] = error
            row["ABS_ERROR_SECONDS"] = abs(error)
            row["ABS_ERROR_PERCENT"] = abs(error) / row["ACTUAL_IE_SECONDS"] * 100
            row["ERROR_DIRECTION"] = (
                "UNDER_PREDICT" if error < 0 else
                "OVER_PREDICT" if error > 0 else "EXACT"
            )

        min_group_n = max(2, int(options["min_group_n"]))
        summary = []

        def add_group(group_by, group_value, group_rows):
            for model in MODELS:
                selected = [row for row in group_rows if row["MODEL"] == model]
                stats = error_metrics(selected)
                if not stats or stats["N"] < min_group_n:
                    continue
                summary.append({
                    "GROUP_BY": group_by,
                    "GROUP_VALUE": group_value,
                    "MODEL": model,
                    **{key: round(value, 2) if isinstance(value, float) else value
                       for key, value in stats.items()},
                    "CMT_MIN": round(min(row["CMT"] for row in selected), 3),
                    "CMT_MAX": round(max(row["CMT"] for row in selected), 3),
                })

        add_group("OVERALL", "ALL", rows)
        for field, label in GROUP_FIELDS:
            buckets = defaultdict(list)
            for row in rows:
                buckets[row[field]].append(row)
            for value, selected in sorted(buckets.items()):
                add_group(label, value, selected)

        buckets = defaultdict(list)
        for row in rows:
            buckets[row["CMT_BAND"]].append(row)
        for value in ("Q1_LOW", "Q2", "Q3", "Q4_HIGH"):
            add_group("CMT_BAND", value, buckets[value])

        combinations = (
            ("CUSTOMER_STYLE_FTY_TYPE", ("CUSTOMER", "STYLE_FTY_TYPE")),
            ("CUSTOMER_STYLE_FTY_ERP_TYPE", ("CUSTOMER", "STYLE_FTY_ERP_TYPE")),
            ("STYLE_FTY_TYPE_CMT_BAND", ("STYLE_FTY_TYPE", "CMT_BAND")),
            ("STYLE_FTY_ERP_TYPE_CMT_BAND", ("STYLE_FTY_ERP_TYPE", "CMT_BAND")),
        )
        for label, fields in combinations:
            grouped = defaultdict(list)
            for row in rows:
                key = tuple(row[field] for field in fields)
                grouped[key].append(row)
            for key, selected in sorted(grouped.items()):
                if len(selected) < min_group_n * len(MODELS):
                    continue
                add_group(label, " | ".join(key), selected)

        worst = []
        top_n = max(10, int(options["top"]))
        for model in MODELS:
            selected = sorted(
                (row for row in rows if row["MODEL"] == model),
                key=lambda row: row["ABS_ERROR_PERCENT"],
                reverse=True,
            )[:top_n]
            for rank, row in enumerate(selected, 1):
                worst.append({"RANK": rank, **row})

        band_summary = []
        for band in ("Q1_LOW", "Q2", "Q3", "Q4_HIGH"):
            selected = [row for row in rows if row["CMT_BAND"] == band]
            if not selected:
                continue
            band_summary.append({
                "CMT_BAND": band,
                "CMT_MIN": round(min(row["CMT"] for row in selected), 3),
                "CMT_MAX": round(max(row["CMT"] for row in selected), 3),
                "N_TEST_ROWS": len(selected),
                "Q1_BOUNDARY": round(q1, 3),
                "Q2_BOUNDARY": round(q2, 3),
                "Q3_BOUNDARY": round(q3, 3),
            })

        write_csv(
            report_dir / "Sewing_IE_CMT_Only_Diagnostic_Summary.csv",
            ["GROUP_BY", "GROUP_VALUE", "MODEL", "N", "MAE_SECONDS",
             "MEDIAN_AE_SECONDS", "MAPE_PERCENT", "WITHIN_10_PERCENT",
             "WITHIN_15_PERCENT", "WITHIN_20_PERCENT", "WITHIN_25_PERCENT",
             "BIAS_SECONDS", "UNDER_PREDICT_COUNT", "OVER_PREDICT_COUNT",
             "AVG_CMT", "MEDIAN_CMT", "AVG_ACTUAL_IE_SECONDS", "CMT_MIN", "CMT_MAX"],
            summary,
        )
        write_csv(
            report_dir / "Sewing_IE_CMT_Only_Diagnostic_Worst_Errors.csv",
            ["RANK", "TEST_SEASON", "MODEL", "FACTORY_STYLE", "CUSTOMER",
             "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE", "CMT", "CMT_BAND",
             "ACTUAL_IE_SECONDS", "PREDICTED_IE_SECONDS", "ERROR_SECONDS",
             "ABS_ERROR_SECONDS", "ABS_ERROR_PERCENT", "ERROR_DIRECTION"],
            worst,
        )
        write_csv(
            report_dir / "Sewing_IE_CMT_Only_Diagnostic_CMT_Bands.csv",
            ["CMT_BAND", "CMT_MIN", "CMT_MAX", "N_TEST_ROWS",
             "Q1_BOUNDARY", "Q2_BOUNDARY", "Q3_BOUNDARY"],
            band_summary,
        )

        self.stdout.write(self.style.SUCCESS("=== CMT-ONLY SEWING IE DIAGNOSTIC ==="))
        self.stdout.write(f"Valid test rows: {len(rows):,}")
        self.stdout.write(f"Random Forest rows: {sum(row['MODEL'] == 'RANDOM_FOREST' for row in rows):,}")
        self.stdout.write(f"Extra Trees rows: {sum(row['MODEL'] == 'EXTRA_TREES' for row in rows):,}")
        self.stdout.write(
            f"CMT quartiles: Q1={q1:.3f}, median={q2:.3f}, Q3={q3:.3f}"
        )
        self.stdout.write(
            f"Minimum group sample: {min_group_n}; worst cases per model: {top_n}"
        )
        self.stdout.write("Reports:")
        self.stdout.write(" - Sewing_IE_CMT_Only_Diagnostic_Summary.csv")
        self.stdout.write(" - Sewing_IE_CMT_Only_Diagnostic_Worst_Errors.csv")
        self.stdout.write(" - Sewing_IE_CMT_Only_Diagnostic_CMT_Bands.csv")
        self.stdout.write("CSV only; no database writes.")
