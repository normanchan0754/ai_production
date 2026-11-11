import csv
import math
import re
from collections import defaultdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


PHASE = {"SP": 1, "SU": 2, "FA": 3, "HO": 4}
MIN_HISTORY = 20
MIN_COVERAGE = 90.0
FALLBACK_METHOD = "RANDOM_FOREST"


def clean(value):
    return str(value or "").strip()


def season_key(value):
    match = re.fullmatch(r"(SP|SU|FA|HO)(\d{2,4})", clean(value).upper())
    if not match:
        return None
    phase, year = match.groups()
    year = int(year)
    return (year + 2000 if year < 100 else year, PHASE[phase])


def positive(value):
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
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


def error_stats(pairs):
    if not pairs:
        return None
    errors = [pred - actual for actual, pred in pairs]
    ape = [abs(error) / actual * 100 for (actual, _), error in zip(pairs, errors)]
    return {
        "n": len(pairs),
        "mae": sum(abs(error) for error in errors) / len(errors),
        "within15": sum(value <= 15 for value in ape) / len(ape) * 100,
    }


def group_keys(row):
    scenario = row["SCENARIO"]
    customer = row["CUSTOMER"] or "UNKNOWN"
    fty = row["STYLE_FTY_TYPE"] or "UNKNOWN"
    erp = row["STYLE_FTY_ERP_TYPE"] or "UNKNOWN"
    return [
        ("SCENARIO_CUSTOMER_FTY_ERP", scenario, customer, fty, erp),
        ("SCENARIO_CUSTOMER_FTY", scenario, customer, fty),
        ("SCENARIO_FTY_ERP", scenario, fty, erp),
        ("SCENARIO_CUSTOMER", scenario, customer),
        ("SCENARIO_FTY", scenario, fty),
        ("SCENARIO", scenario),
        ("OVERALL",),
    ]


class Command(BaseCommand):
    help = (
        "Chronological adaptive selector for Sewing IE predictions. "
        "Chooses among RF and similar-style methods using earlier validation seasons only; CSV only."
    )

    def add_arguments(self, parser):
        parser.add_argument("--min-history", type=int, default=MIN_HISTORY)
        parser.add_argument("--min-coverage", type=float, default=MIN_COVERAGE)
        parser.add_argument(
            "--min-improvement",
            type=float,
            default=10.0,
            help="Required historical MAE improvement over RF before switching (default: 10%%).",
        )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        backtest = read_csv(report_dir / "Sewing_IE_Prediction_Backtest_Detail.csv")
        similar = read_csv(report_dir / "Sewing_IE_All_Customer_Similarity_Backtest_Detail.csv")

        cases = {}
        for raw in backtest:
            if clean(raw.get("MODEL")).upper() != FALLBACK_METHOD:
                continue
            scenario = clean(raw.get("SCENARIO")).upper()
            sk = season_key(raw.get("TEST_SEASON"))
            style = clean(raw.get("FACTORY_STYLE")).upper()
            actual = positive(raw.get("ACTUAL_IE_SECONDS"))
            prediction = positive(raw.get("PREDICTED_IE_SECONDS"))
            if scenario not in {"BOTH", "CMT_ONLY", "UPH_ONLY"} or sk is None or not style or actual is None or prediction is None:
                continue
            key = (scenario, sk, style)
            cases[key] = {
                "TEST_SEASON": clean(raw.get("TEST_SEASON")).upper(),
                "SEASON_KEY": sk,
                "SCENARIO": scenario,
                "FACTORY_STYLE": style,
                "CUSTOMER": clean(raw.get("CUSTOMER")),
                "STYLE_FTY_TYPE": clean(raw.get("STYLE_FTY_TYPE")),
                "STYLE_FTY_ERP_TYPE": clean(raw.get("STYLE_FTY_ERP_TYPE")),
                "ACTUAL": actual,
                "PREDICTIONS": {FALLBACK_METHOD: prediction},
            }

        for raw in similar:
            scenario = clean(raw.get("SCENARIO")).upper()
            sk = season_key(raw.get("TEST_SEASON"))
            style = clean(raw.get("FACTORY_STYLE")).upper()
            actual = positive(raw.get("ACTUAL_IE_SECONDS"))
            prediction = positive(raw.get("SIMILAR_IE_MEDIAN_SECONDS"))
            strategy = clean(raw.get("STRATEGY")).upper()
            top_k = clean(raw.get("TOP_K"))
            if sk is None or not style or actual is None or prediction is None:
                continue
            key = (scenario, sk, style)
            case = cases.get(key)
            if not case:
                continue
            method = f"{strategy}_TOP_{top_k}"
            case["PREDICTIONS"][method] = prediction

        ordered = sorted(cases.values(), key=lambda row: (row["SEASON_KEY"], row["SCENARIO"], row["FACTORY_STYLE"]))
        if not ordered:
            raise CommandError("No matching test cases found in the two backtest detail CSV files.")

        min_history = max(5, int(options["min_history"]))
        min_coverage = max(50.0, min(100.0, float(options["min_coverage"])))
        min_improvement = max(0.0, min(50.0, float(options["min_improvement"])))
        output = []
        selection_audit = []

        # For each test season, calibrate method choice only on strictly earlier test seasons.
        for case in ordered:
            chosen = FALLBACK_METHOD
            chosen_scope = "FALLBACK_NO_HISTORY"
            chosen_n = 0
            chosen_mae = None
            chosen_coverage = 0.0

            for scope in group_keys(case):
                pool = [
                    prior for prior in ordered
                    if prior["SEASON_KEY"] < case["SEASON_KEY"]
                    and prior["FACTORY_STYLE"] != case["FACTORY_STYLE"]
                    and scope in group_keys(prior)
                ]
                # Candidate methods must meet minimum sample and coverage on this scope.
                method_scores = []
                methods = sorted({m for prior in pool for m in prior["PREDICTIONS"]})
                rf_rows = [
                    prior for prior in pool
                    if FALLBACK_METHOD in prior["PREDICTIONS"]
                ]
                rf_stats = error_stats([
                    (prior["ACTUAL"], prior["PREDICTIONS"][FALLBACK_METHOD])
                    for prior in rf_rows
                ])
                for method in methods:
                    # Compare every candidate against RF on exactly the same
                    # historical rows; never rank methods on different subsets.
                    common_rows = [
                        prior for prior in rf_rows
                        if method in prior["PREDICTIONS"]
                    ]
                    coverage = len(common_rows) / len(pool) * 100 if pool else 0
                    stats = error_stats([
                        (prior["ACTUAL"], prior["PREDICTIONS"][method])
                        for prior in common_rows
                    ])
                    paired_rf_stats = error_stats([
                        (prior["ACTUAL"], prior["PREDICTIONS"][FALLBACK_METHOD])
                        for prior in common_rows
                    ])
                    if (
                        method != FALLBACK_METHOD
                        and stats and paired_rf_stats
                        and stats["n"] >= min_history
                        and coverage >= min_coverage
                        # Only switch away from RF when the candidate has a
                        # material historical MAE gain and no meaningful loss
                        # in the within-15% rate.
                        and stats["mae"] <= paired_rf_stats["mae"] * (1 - min_improvement / 100)
                        and stats["within15"] >= paired_rf_stats["within15"] - 2.0
                    ):
                        method_scores.append((
                            stats["mae"], -stats["within15"], method, stats, coverage
                        ))
                if method_scores:
                    method_scores.sort(key=lambda item: (item[0], item[1], item[2]))
                    _, _, chosen, stats, chosen_coverage = method_scores[0]
                    chosen_scope = "|".join(str(value) for value in scope)
                    chosen_n = stats["n"]
                    chosen_mae = round(stats["mae"], 2)
                    break

            prediction = case["PREDICTIONS"].get(chosen)
            if prediction is None:
                chosen = FALLBACK_METHOD
                prediction = case["PREDICTIONS"][FALLBACK_METHOD]
                chosen_scope = "FALLBACK_METHOD_UNAVAILABLE"
            error = prediction - case["ACTUAL"]
            output.append({
                "TEST_SEASON": case["TEST_SEASON"],
                "SCENARIO": case["SCENARIO"],
                "FACTORY_STYLE": case["FACTORY_STYLE"],
                "CUSTOMER": case["CUSTOMER"],
                "STYLE_FTY_TYPE": case["STYLE_FTY_TYPE"],
                "STYLE_FTY_ERP_TYPE": case["STYLE_FTY_ERP_TYPE"],
                "ACTUAL_IE_SECONDS": round(case["ACTUAL"], 2),
                "RF_PREDICTION_SECONDS": round(case["PREDICTIONS"][FALLBACK_METHOD], 2),
                "RF_ABS_ERROR_PERCENT": round(
                    abs(case["PREDICTIONS"][FALLBACK_METHOD] - case["ACTUAL"]) / case["ACTUAL"] * 100, 2
                ),
                "SELECTED_METHOD": chosen,
                "SELECTION_SCOPE": chosen_scope,
                "CALIBRATION_N": chosen_n,
                "CALIBRATION_MAE_SECONDS": chosen_mae if chosen_mae is not None else "",
                "CALIBRATION_COVERAGE_PERCENT": round(chosen_coverage, 2),
                "PREDICTED_IE_SECONDS": round(prediction, 2),
                "ERROR_SECONDS": round(error, 2),
                "ABS_ERROR_PERCENT": round(abs(error) / case["ACTUAL"] * 100, 2),
            })
            selection_audit.append({
                "TEST_SEASON": case["TEST_SEASON"],
                "SCENARIO": case["SCENARIO"],
                "SELECTED_METHOD": chosen,
                "SELECTION_SCOPE": chosen_scope,
                "CALIBRATION_N": chosen_n,
                "CALIBRATION_MAE_SECONDS": chosen_mae if chosen_mae is not None else "",
                "CALIBRATION_COVERAGE_PERCENT": round(chosen_coverage, 2),
            })

        summary = []
        def add_summary(label, value, rows):
            adaptive_pairs = [(r["ACTUAL_IE_SECONDS"], r["PREDICTED_IE_SECONDS"]) for r in rows]
            rf_pairs = [(r["ACTUAL_IE_SECONDS"], r["RF_PREDICTION_SECONDS"]) for r in rows]
            for method, pairs in (("ADAPTIVE", adaptive_pairs), ("RANDOM_FOREST", rf_pairs)):
                stats = error_stats(pairs)
                if stats:
                    summary.append({
                        "METHOD": method,
                        "GROUP_BY": label,
                        "GROUP_VALUE": value,
                        "N": stats["n"],
                        "MAE_SECONDS": round(stats["mae"], 2),
                        "WITHIN_15_PERCENT": round(stats["within15"], 2),
                        "METHODS": (
                            " | ".join(sorted({r["SELECTED_METHOD"] for r in rows}))
                            if method == "ADAPTIVE" else FALLBACK_METHOD
                        ),
                    })

        add_summary("OVERALL", "ALL", output)
        for field, label in (("SCENARIO", "SCENARIO"), ("CUSTOMER", "CUSTOMER"),
                             ("STYLE_FTY_TYPE", "STYLE_FTY_TYPE"),
                             ("STYLE_FTY_ERP_TYPE", "STYLE_FTY_ERP_TYPE")):
            buckets = defaultdict(list)
            for row in output:
                buckets[row[field] or "UNKNOWN"].append(row)
            for value, rows in buckets.items():
                add_summary(label, value, rows)

        write_csv(report_dir / "Sewing_IE_Adaptive_Prediction_Detail.csv", list(output[0]), output)
        write_csv(report_dir / "Sewing_IE_Adaptive_Prediction_Summary.csv",
                  ["METHOD", "GROUP_BY", "GROUP_VALUE", "N", "MAE_SECONDS", "WITHIN_15_PERCENT", "METHODS"], summary)
        write_csv(report_dir / "Sewing_IE_Adaptive_Prediction_Selection_Audit.csv",
                  list(selection_audit[0]), selection_audit)

        self.stdout.write(self.style.SUCCESS("=== ADAPTIVE SEWING IE BACKTEST ==="))
        self.stdout.write(f"Matched test cases: {len(output):,}")
        self.stdout.write(f"Minimum prior validation samples: {min_history}; minimum method coverage: {min_coverage:.1f}%; "
            f"minimum MAE gain over RF: {min_improvement:.1f}%")
        self.stdout.write("Selection uses strictly earlier test seasons only; no future-season leakage.")
        self.stdout.write("Reports: Sewing_IE_Adaptive_Prediction_Summary.csv, Sewing_IE_Adaptive_Prediction_Detail.csv, Sewing_IE_Adaptive_Prediction_Selection_Audit.csv")
        self.stdout.write("CSV only; no database writes.")
