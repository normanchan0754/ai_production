import csv
import math
import re
from pathlib import Path
from statistics import median

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


DATASET_FILE = "Sewing_IE_Training_Dataset.csv"
BACKTEST_FILE = "Sewing_IE_Paired_Feature_Ablation_Detail.csv"
SEASON_PHASE = {"SP": 1, "SU": 2, "FA": 3, "HO": 4}
TOP_K_VALUES = (3, 5, 10)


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
    return (year, SEASON_PHASE[phase])


def read_csv(path):
    if not path.exists():
        raise CommandError(f"Missing required CSV: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def normalize_type(value):
    value = clean(value)
    aliases = {
        "防水Goretex": "防水",
        "防水GORETEX": "防水",
        "防水 Goretex": "防水",
        "羽绒": "羽絨",
        "仿绒": "仿絨",
    }
    return aliases.get(value, value or "UNKNOWN")


def is_waterproof(row):
    return (
        normalize_type(row.get("STYLE_FTY_TYPE")) == "防水"
        or normalize_type(row.get("STYLE_FTY_ERP_TYPE")) == "防水"
    )


def positive_number(value):
    value = number(value)
    return value if value is not None and value > 0 else None


def similarity_score(test, candidate):
    # Relative/log distance compares proportional differences rather than raw units.
    numeric_distances = []
    for field in ("CMT", "UPH"):
        left = test[field]
        right = candidate[field]
        if left is not None and right is not None:
            numeric_distances.append(abs(math.log(left / right)))

    numeric_distance = (
        sum(numeric_distances) / len(numeric_distances)
        if numeric_distances else 2.0
    )
    customer_penalty = 0.0 if test["CUSTOMER"] == candidate["CUSTOMER"] else 1.25
    fty_penalty = (
        0.0 if test["STYLE_FTY_TYPE"] == candidate["STYLE_FTY_TYPE"] else 0.5
    )
    erp_penalty = (
        0.0 if test["STYLE_FTY_ERP_TYPE"] == candidate["STYLE_FTY_ERP_TYPE"] else 0.5
    )
    return numeric_distance + customer_penalty + fty_penalty + erp_penalty


def summarize(actual, predicted):
    errors = [p - a for a, p in zip(actual, predicted)]
    ape = [abs(e) / a * 100 for a, e in zip(actual, errors) if a > 0]
    return {
        "TEST_STYLES": len(actual),
        "MAE_SECONDS": round(sum(abs(e) for e in errors) / len(errors), 2),
        "MAPE_PERCENT": round(sum(ape) / len(ape), 2) if ape else "",
        "WITHIN_15_PERCENT": round(
            sum(x <= 15 for x in ape) / len(ape) * 100, 2
        ) if ape else "",
        "WITHIN_25_PERCENT": round(
            sum(x <= 25 for x in ape) / len(ape) * 100, 2
        ) if ape else "",
        "BIAS_SECONDS": round(sum(errors) / len(errors), 2),
    }


class Command(BaseCommand):
    help = (
        "Find earlier-season similar styles for waterproof unseen-style test cases. "
        "Reads CSV only and does not write to the database."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--top-k", default="3,5,10",
            help="Comma-separated neighbour counts (default: 3,5,10).",
        )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        dataset = read_csv(report_dir / DATASET_FILE)
        backtest = read_csv(report_dir / BACKTEST_FILE)

        # Build historical style rows with a valid Sewing IE target.
        historical = []
        for raw in dataset:
            season_key = parse_season(raw.get("SEASON"))
            style = clean(raw.get("FACTORY_STYLE")).upper()
            target = positive_number(raw.get("TARGET_IE_SECONDS"))
            if season_key is None or not style or target is None:
                continue
            cmt = positive_number(raw.get("CMT"))
            uph = positive_number(raw.get("UPH"))
            if cmt is None and uph is None:
                continue
            historical.append({
                "SEASON": clean(raw.get("SEASON")).upper(),
                "SEASON_KEY": season_key,
                "FACTORY_STYLE": style,
                "CUSTOMER": clean(raw.get("CUSTOMER")) or "UNKNOWN",
                "CMT": cmt,
                "UPH": uph,
                "STYLE_FTY_TYPE": normalize_type(raw.get("STYLE_FTY_TYPE")),
                "STYLE_FTY_ERP_TYPE": normalize_type(raw.get("STYLE_FTY_ERP_TYPE")),
                "TARGET_IE_SECONDS": target,
                "RAW_STYLE": clean(raw.get("RAW_STYLES")),
            })

        # Keep all seasons here. For each test season below, choose the latest
        # eligible historical row per Factory Style; a later future row must not
        # hide an earlier valid history row.
        historical_rows = historical

        # Use the same waterproof test cohort as the paired feature-ablation RF result.
        tests = []
        for raw in backtest:
            if (
                clean(raw.get("FEATURE_SET")) != "BOTH_INPUTS"
                or clean(raw.get("MODEL")) != "RANDOM_FOREST"
                or not is_waterproof(raw)
            ):
                continue
            season_key = parse_season(raw.get("TEST_SEASON"))
            actual = positive_number(raw.get("ACTUAL_IE_SECONDS"))
            predicted = positive_number(raw.get("PREDICTED_IE_SECONDS"))
            style = clean(raw.get("FACTORY_STYLE")).upper()
            if season_key is None or actual is None or predicted is None or not style:
                continue
            tests.append({
                "TEST_SEASON": clean(raw.get("TEST_SEASON")).upper(),
                "SEASON_KEY": season_key,
                "FACTORY_STYLE": style,
                "CUSTOMER": clean(raw.get("CUSTOMER")) or "UNKNOWN",
                "CMT": positive_number(raw.get("CMT")),
                "UPH": positive_number(raw.get("UPH")),
                "STYLE_FTY_TYPE": normalize_type(raw.get("STYLE_FTY_TYPE")),
                "STYLE_FTY_ERP_TYPE": normalize_type(raw.get("STYLE_FTY_ERP_TYPE")),
                "ACTUAL_IE_SECONDS": actual,
                "RF_PREDICTION": predicted,
            })

        if not tests:
            raise CommandError(
                "No waterproof BOTH_INPUTS / RANDOM_FOREST test rows found. "
                "Run backtest_sewing_ie_feature_ablation first."
            )

        try:
            top_k_values = sorted({
                int(value.strip()) for value in options["top_k"].split(",")
                if value.strip()
            })
        except ValueError as exc:
            raise CommandError("--top-k must contain comma-separated integers.") from exc
        if not top_k_values or any(value < 1 for value in top_k_values):
            raise CommandError("--top-k values must be positive integers.")

        detail_rows = []
        predictions_by_k = {k: [] for k in top_k_values}
        actual_values = [row["ACTUAL_IE_SECONDS"] for row in tests]
        rf_predictions = [row["RF_PREDICTION"] for row in tests]
        candidate_counts = []

        for test in tests:
            # No same-style or same/future-season records are allowed as neighbours.
            eligible_history = [
                row for row in historical_rows
                if row["FACTORY_STYLE"] != test["FACTORY_STYLE"]
                and row["SEASON_KEY"] < test["SEASON_KEY"]
            ]
            latest_by_style = {}
            for row in eligible_history:
                previous = latest_by_style.get(row["FACTORY_STYLE"])
                if previous is None or row["SEASON_KEY"] > previous["SEASON_KEY"]:
                    latest_by_style[row["FACTORY_STYLE"]] = row
            candidates = list(latest_by_style.values())
            ranked = sorted(
                candidates,
                key=lambda row: (
                    similarity_score(test, row),
                    row["SEASON_KEY"],
                ),
            )
            same_customer = sum(
                row["CUSTOMER"] == test["CUSTOMER"] for row in candidates
            )
            same_customer_waterproof = sum(
                row["CUSTOMER"] == test["CUSTOMER"]
                and (
                    row["STYLE_FTY_TYPE"] == "防水"
                    or row["STYLE_FTY_ERP_TYPE"] == "防水"
                )
                for row in candidates
            )
            candidate_counts.append(len(candidates))

            base = {
                "TEST_SEASON": test["TEST_SEASON"],
                "FACTORY_STYLE": test["FACTORY_STYLE"],
                "CUSTOMER": test["CUSTOMER"],
                "CMT": test["CMT"] if test["CMT"] is not None else "",
                "UPH": test["UPH"] if test["UPH"] is not None else "",
                "STYLE_FTY_TYPE": test["STYLE_FTY_TYPE"],
                "STYLE_FTY_ERP_TYPE": test["STYLE_FTY_ERP_TYPE"],
                "ACTUAL_IE_SECONDS": round(test["ACTUAL_IE_SECONDS"], 2),
                "RF_PREDICTION_SECONDS": round(test["RF_PREDICTION"], 2),
                "RF_ABS_ERROR_PERCENT": round(
                    abs(test["RF_PREDICTION"] - test["ACTUAL_IE_SECONDS"])
                    / test["ACTUAL_IE_SECONDS"] * 100, 2
                ),
                "EARLIER_STYLE_CANDIDATES": len(candidates),
                "SAME_CUSTOMER_CANDIDATES": same_customer,
                "SAME_CUSTOMER_WATERPROOF_CANDIDATES": same_customer_waterproof,
            }

            for k in top_k_values:
                selected = ranked[:k]
                prediction = median(
                    row["TARGET_IE_SECONDS"] for row in selected
                ) if selected else None
                predictions_by_k[k].append(prediction)
                selected_text = " ; ".join(
                    f'{row["FACTORY_STYLE"]}/{row["SEASON"]}/'
                    f'{row["CUSTOMER"]}/IE={row["TARGET_IE_SECONDS"]:.1f}/'
                    f'SCORE={similarity_score(test, row):.3f}'
                    for row in selected
                )
                detail_rows.append({
                    **base,
                    "TOP_K": k,
                    "NEIGHBOUR_COUNT": len(selected),
                    "SIMILAR_STYLE_IE_MEDIAN_SECONDS": (
                        round(prediction, 2) if prediction is not None else ""
                    ),
                    "SIMILAR_STYLE_ABS_ERROR_PERCENT": (
                        round(
                            abs(prediction - test["ACTUAL_IE_SECONDS"])
                            / test["ACTUAL_IE_SECONDS"] * 100, 2
                        ) if prediction is not None else ""
                    ),
                    "NEIGHBOURS": selected_text,
                })

        summary_rows = [{
            "METHOD": "RANDOM_FOREST_BOTH_INPUTS",
            **summarize(actual_values, rf_predictions),
        }]
        for k in top_k_values:
            valid = [
                (actual, prediction)
                for actual, prediction in zip(actual_values, predictions_by_k[k])
                if prediction is not None
            ]
            if valid:
                summary_rows.append({
                    "METHOD": f"SIMILAR_STYLE_TOP_{k}_MEDIAN",
                    **summarize(
                        [item[0] for item in valid],
                        [item[1] for item in valid],
                    ),
                })

        summary_path = report_dir / "Sewing_IE_Waterproof_Similar_Style_Summary.csv"
        detail_path = report_dir / "Sewing_IE_Waterproof_Similar_Style_Detail.csv"
        write_csv(
            summary_path,
            ["METHOD", "TEST_STYLES", "MAE_SECONDS", "MAPE_PERCENT",
             "WITHIN_15_PERCENT", "WITHIN_25_PERCENT", "BIAS_SECONDS"],
            summary_rows,
        )
        write_csv(
            detail_path,
            ["TEST_SEASON", "FACTORY_STYLE", "CUSTOMER", "CMT", "UPH",
             "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE", "ACTUAL_IE_SECONDS",
             "RF_PREDICTION_SECONDS", "RF_ABS_ERROR_PERCENT",
             "EARLIER_STYLE_CANDIDATES", "SAME_CUSTOMER_CANDIDATES",
             "SAME_CUSTOMER_WATERPROOF_CANDIDATES", "TOP_K", "NEIGHBOUR_COUNT",
             "SIMILAR_STYLE_IE_MEDIAN_SECONDS", "SIMILAR_STYLE_ABS_ERROR_PERCENT",
             "NEIGHBOURS"],
            detail_rows,
        )

        self.stdout.write(self.style.SUCCESS("=== WATERPROOF SIMILAR-STYLE ANALYSIS ==="))
        self.stdout.write(f"Waterproof test rows: {len(tests):,}")
        historical_styles = {row["FACTORY_STYLE"] for row in historical_rows}
        self.stdout.write(f"Historical Factory Styles available: {len(historical_styles):,}")
        self.stdout.write(
            f"Average earlier-style candidate pool: "
            f"{sum(candidate_counts) / len(candidate_counts):.1f}"
        )
        self.stdout.write(f"Summary: {summary_path.name}")
        self.stdout.write(f"Detail: {detail_path.name}")
        self.stdout.write("Historical candidates are earlier-season only; same Factory Style excluded.")
        self.stdout.write("CSV only; no database writes.")
