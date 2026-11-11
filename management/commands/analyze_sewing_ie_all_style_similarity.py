import csv
import math
import re
from collections import defaultdict
from pathlib import Path
from statistics import median

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


SEASON_PHASE = {"SP": 1, "SU": 2, "FA": 3, "HO": 4}
TOP_K_VALUES = (3, 5, 10)


def clean(value):
    return str(value or "").strip()


def positive(value):
    try:
        result = float(value)
        return result if math.isfinite(result) and result > 0 else None
    except (TypeError, ValueError):
        return None


def season_key(value):
    match = re.fullmatch(r"(SP|SU|FA|HO)(\d{2,4})", clean(value).upper())
    if not match:
        return None
    phase, year = match.groups()
    year = int(year)
    return (year + 2000 if year < 100 else year, SEASON_PHASE[phase])


def norm_type(value):
    value = clean(value)
    aliases = {
        "防水Goretex": "防水",
        "防水GORETEX": "防水",
        "防水 Goretex": "防水",
        "羽绒": "羽絨",
        "仿绒": "仿絨",
    }
    return aliases.get(value, value)


def read_rows(path):
    if not path.exists():
        raise CommandError(f"Missing required CSV: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def write_rows(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def type_values(row):
    return {
        value for value in (row["STYLE_FTY_TYPE"], row["STYLE_FTY_ERP_TYPE"])
        if value
    }


def type_match(test, candidate):
    left, right = type_values(test), type_values(candidate)
    return bool(left and right and left.intersection(right))


def metric_distance(test, candidate):
    distances = [
        abs(math.log(test[field] / candidate[field]))
        for field in ("CMT", "UPH")
        if test[field] is not None and candidate[field] is not None
    ]
    # Missing overlap is deliberately less preferred than a measurable match.
    return sum(distances) / len(distances) if distances else 2.0


def summarize(pairs):
    if not pairs:
        return {
            "N": 0, "MAE_SECONDS": "", "MAPE_PERCENT": "",
            "WITHIN_15_PERCENT": "", "WITHIN_25_PERCENT": "",
            "BIAS_SECONDS": "",
        }
    errors = [pred - actual for actual, pred in pairs]
    ape = [abs(error) / actual * 100 for (actual, _), error in zip(pairs, errors)]
    return {
        "N": len(pairs),
        "MAE_SECONDS": round(sum(abs(x) for x in errors) / len(errors), 2),
        "MAPE_PERCENT": round(sum(ape) / len(ape), 2),
        "WITHIN_15_PERCENT": round(sum(x <= 15 for x in ape) / len(ape) * 100, 2),
        "WITHIN_25_PERCENT": round(sum(x <= 25 for x in ape) / len(ape) * 100, 2),
        "BIAS_SECONDS": round(sum(errors) / len(errors), 2),
    }


class Command(BaseCommand):
    help = (
        "Backtest similar-style IE prediction across all style types and customers. "
        "Uses earlier-season unseen-style candidates and reads CSV only."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        dataset = read_rows(report_dir / "Sewing_IE_Training_Dataset.csv")
        backtest = read_rows(report_dir / "Sewing_IE_Paired_Feature_Ablation_Detail.csv")

        history = []
        for raw in dataset:
            sk = season_key(raw.get("SEASON"))
            style = clean(raw.get("FACTORY_STYLE")).upper()
            target = positive(raw.get("TARGET_IE_SECONDS"))
            if sk is None or not style or target is None:
                continue
            cmt, uph = positive(raw.get("CMT")), positive(raw.get("UPH"))
            if cmt is None and uph is None:
                continue
            history.append({
                "SEASON": clean(raw.get("SEASON")).upper(),
                "SEASON_KEY": sk,
                "FACTORY_STYLE": style,
                "CUSTOMER": clean(raw.get("CUSTOMER")),
                "CMT": cmt,
                "UPH": uph,
                "STYLE_FTY_TYPE": norm_type(raw.get("STYLE_FTY_TYPE")),
                "STYLE_FTY_ERP_TYPE": norm_type(raw.get("STYLE_FTY_ERP_TYPE")),
                "TARGET_IE_SECONDS": target,
            })

        # Fixed test cohort: same styles used by the BOTH_INPUTS Random Forest.
        tests_by_key = {}
        for raw in backtest:
            if (
                clean(raw.get("FEATURE_SET")) != "BOTH_INPUTS"
                or clean(raw.get("MODEL")) != "RANDOM_FOREST"
            ):
                continue
            sk = season_key(raw.get("TEST_SEASON"))
            style = clean(raw.get("FACTORY_STYLE")).upper()
            actual = positive(raw.get("ACTUAL_IE_SECONDS"))
            rf = positive(raw.get("PREDICTED_IE_SECONDS"))
            if sk is None or not style or actual is None or rf is None:
                continue
            key = (sk, style)
            tests_by_key[key] = {
                "TEST_SEASON": clean(raw.get("TEST_SEASON")).upper(),
                "SEASON_KEY": sk,
                "FACTORY_STYLE": style,
                "CUSTOMER": clean(raw.get("CUSTOMER")),
                "CMT": positive(raw.get("CMT")),
                "UPH": positive(raw.get("UPH")),
                "STYLE_FTY_TYPE": norm_type(raw.get("STYLE_FTY_TYPE")),
                "STYLE_FTY_ERP_TYPE": norm_type(raw.get("STYLE_FTY_ERP_TYPE")),
                "ACTUAL": actual,
                "RF": rf,
            }
        tests = list(tests_by_key.values())
        if not tests:
            raise CommandError(
                "No BOTH_INPUTS / RANDOM_FOREST test rows found. "
                "Run backtest_sewing_ie_feature_ablation first."
            )

        strategies = (
            "ALL_METRIC",
            "SAME_CUSTOMER",
            "SAME_TYPE",
            "SAME_CUSTOMER_TYPE",
            "CURRENT_COMBINED",
        )
        detail = []
        summary = []

        # Group metrics by dimensions to reveal where each strategy works or fails.
        def segment_values(test):
            values = [
                ("OVERALL", "ALL"),
                ("TEST_SEASON", test["TEST_SEASON"]),
                ("CUSTOMER", test["CUSTOMER"] or "UNKNOWN"),
            ]
            for field in ("STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE"):
                values.append((field, test[field] or "UNKNOWN"))
            return values

        predictions = defaultdict(list)
        for test in tests:
            eligible = [
                row for row in history
                if row["FACTORY_STYLE"] != test["FACTORY_STYLE"]
                and row["SEASON_KEY"] < test["SEASON_KEY"]
            ]
            # Keep only the latest earlier-season record for each historical style.
            latest = {}
            for row in eligible:
                previous = latest.get(row["FACTORY_STYLE"])
                if previous is None or row["SEASON_KEY"] > previous["SEASON_KEY"]:
                    latest[row["FACTORY_STYLE"]] = row
            candidates = list(latest.values())

            same_customer = [
                row for row in candidates
                if test["CUSTOMER"] and row["CUSTOMER"] == test["CUSTOMER"]
            ]
            same_type = [row for row in candidates if type_match(test, row)]
            same_customer_type = [
                row for row in same_customer if type_match(test, row)
            ]

            def rank(rows, current_combined=False):
                def score(row):
                    value = metric_distance(test, row)
                    if current_combined:
                        value += 0 if row["CUSTOMER"] == test["CUSTOMER"] else 1.25
                        value += 0 if row["STYLE_FTY_TYPE"] == test["STYLE_FTY_TYPE"] else 0.5
                        value += 0 if row["STYLE_FTY_ERP_TYPE"] == test["STYLE_FTY_ERP_TYPE"] else 0.5
                    return value
                # Same tie-break for every strategy: latest eligible season first.
                return sorted(
                    rows,
                    key=lambda row: (
                        score(row),
                        -row["SEASON_KEY"][0],
                        -row["SEASON_KEY"][1],
                        row["FACTORY_STYLE"],
                    ),
                )

            ranked = {
                "ALL_METRIC": rank(candidates),
                "SAME_CUSTOMER": rank(same_customer),
                "SAME_TYPE": rank(same_type),
                "SAME_CUSTOMER_TYPE": rank(same_customer_type),
                "CURRENT_COMBINED": rank(candidates, current_combined=True),
            }

            for strategy in strategies:
                ordered = ranked[strategy]
                for k in TOP_K_VALUES:
                    selected = ordered[:k]
                    prediction = (
                        median(row["TARGET_IE_SECONDS"] for row in selected)
                        if selected else None
                    )
                    row_detail = {
                        "TEST_SEASON": test["TEST_SEASON"],
                        "FACTORY_STYLE": test["FACTORY_STYLE"],
                        "CUSTOMER": test["CUSTOMER"],
                        "STYLE_FTY_TYPE": test["STYLE_FTY_TYPE"],
                        "STYLE_FTY_ERP_TYPE": test["STYLE_FTY_ERP_TYPE"],
                        "CMT": test["CMT"] if test["CMT"] is not None else "",
                        "UPH": test["UPH"] if test["UPH"] is not None else "",
                        "ACTUAL_IE_SECONDS": round(test["ACTUAL"], 2),
                        "RF_PREDICTION_SECONDS": round(test["RF"], 2),
                        "RF_ABS_ERROR_PERCENT": round(
                            abs(test["RF"] - test["ACTUAL"]) / test["ACTUAL"] * 100, 2
                        ),
                        "STRATEGY": strategy,
                        "TOP_K": k,
                        "CANDIDATES_IN_SCOPE": len(ordered),
                        "SELECTED_NEIGHBOURS": len(selected),
                        "SIMILAR_IE_MEDIAN_SECONDS": (
                            round(prediction, 2) if prediction is not None else ""
                        ),
                        "SIMILAR_ABS_ERROR_PERCENT": (
                            round(abs(prediction - test["ACTUAL"]) / test["ACTUAL"] * 100, 2)
                            if prediction is not None else ""
                        ),
                        "NEIGHBOURS": " ; ".join(
                            f'{row["FACTORY_STYLE"]}/{row["SEASON"]}/'
                            f'{row["CUSTOMER"]}/IE={row["TARGET_IE_SECONDS"]:.1f}'
                            for row in selected
                        ),
                    }
                    detail.append(row_detail)
                    for group_by, group_value in segment_values(test):
                        predictions[(strategy, k, group_by, group_value)].append(
                            (test["ACTUAL"], prediction)
                        )

        rf_pairs = [(test["ACTUAL"], test["RF"]) for test in tests]
        summary.append({
            "METHOD": "RANDOM_FOREST_BOTH_INPUTS",
            "GROUP_BY": "OVERALL",
            "GROUP_VALUE": "ALL",
            "COVERAGE_PERCENT": 100.0,
            **summarize(rf_pairs),
        })
        rf_segments = defaultdict(list)
        for test in tests:
            for group_by, group_value in segment_values(test):
                rf_segments[(group_by, group_value)].append(
                    (test["ACTUAL"], test["RF"])
                )
        for (group_by, group_value), pairs in rf_segments.items():
            if group_by == "OVERALL":
                continue
            summary.append({
                "METHOD": "RANDOM_FOREST_BOTH_INPUTS",
                "GROUP_BY": group_by,
                "GROUP_VALUE": group_value,
                "COVERAGE_PERCENT": 100.0,
                **summarize(pairs),
            })

        for key, pairs in predictions.items():
            strategy, k, group_by, group_value = key
            valid = [(actual, pred) for actual, pred in pairs if pred is not None]
            coverage = len(valid) / len(pairs) * 100 if pairs else 0
            summary.append({
                "METHOD": f"{strategy}_TOP_{k}",
                "GROUP_BY": group_by,
                "GROUP_VALUE": group_value,
                "COVERAGE_PERCENT": round(coverage, 2),
                **summarize(valid),
            })

        summary.sort(key=lambda row: (
            row["GROUP_BY"] != "OVERALL",
            row["GROUP_BY"],
            row["GROUP_VALUE"],
            row["METHOD"],
        ))

        summary_path = report_dir / "Sewing_IE_All_Style_Similarity_Backtest_Summary.csv"
        detail_path = report_dir / "Sewing_IE_All_Style_Similarity_Backtest_Detail.csv"
        write_rows(
            summary_path,
            ["METHOD", "GROUP_BY", "GROUP_VALUE", "COVERAGE_PERCENT", "N",
             "MAE_SECONDS", "MAPE_PERCENT", "WITHIN_15_PERCENT",
             "WITHIN_25_PERCENT", "BIAS_SECONDS"],
            summary,
        )
        write_rows(
            detail_path,
            ["TEST_SEASON", "FACTORY_STYLE", "CUSTOMER", "STYLE_FTY_TYPE",
             "STYLE_FTY_ERP_TYPE", "CMT", "UPH", "ACTUAL_IE_SECONDS",
             "RF_PREDICTION_SECONDS", "RF_ABS_ERROR_PERCENT", "STRATEGY",
             "TOP_K", "CANDIDATES_IN_SCOPE", "SELECTED_NEIGHBOURS",
             "SIMILAR_IE_MEDIAN_SECONDS", "SIMILAR_ABS_ERROR_PERCENT", "NEIGHBOURS"],
            detail,
        )

        self.stdout.write(self.style.SUCCESS("=== ALL STYLE SIMILARITY BACKTEST ==="))
        self.stdout.write(f"Fixed test cases: {len(tests):,}")
        self.stdout.write(f"Historical style rows with target + CMT/UPH: {len(history):,}")
        self.stdout.write(f"Detail rows: {len(detail):,}")
        self.stdout.write(f"Summary: {summary_path.name}")
        self.stdout.write(f"Detail: {detail_path.name}")
        self.stdout.write("Earlier seasons only; same Factory Style excluded; CSV only; no database writes.")
