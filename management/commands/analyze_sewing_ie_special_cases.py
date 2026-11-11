import csv
import math
import re
from collections import defaultdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


BACKTEST_FILE = "Sewing_IE_Prediction_Backtest_Detail.csv"
DATASET_FILE = "Sewing_IE_Training_Dataset.csv"
WORST_MODEL = "RANDOM_FOREST"
WORST_SCENARIO = "ANY_METRIC"
CMT_LIMIT = 130.0
SEASON_PHASE = {"SP": 1, "SU": 2, "FA": 3, "HO": 4}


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
        raise CommandError(f"Missing required report: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def season_key(value):
    match = re.fullmatch(r"(SP|SU|FA|HO)(\\d{2,4})", clean(value).upper())
    if not match:
        return None
    phase, year_text = match.groups()
    year = int(year_text)
    if year < 100:
        year += 2000
    return (year, SEASON_PHASE[phase])


def normalize_type(value):
    value = clean(value)
    aliases = {
        "仿绒": "仿絨",
        "羽绒": "羽絨",
        "防水Goretex": "防水",
        "防水羽绒": "防水羽絨",
        "其他": "其他/其它",
        "其它": "其他/其它",
    }
    return aliases.get(value, value or "UNKNOWN")


def cmt_group(value):
    if value is None:
        return "MISSING"
    return "CMT_LE_130" if value <= CMT_LIMIT else "CMT_GT_130"


def summarize(items):
    errors = [item["predicted"] - item["actual"] for item in items]
    ape = [
        abs(item["predicted"] - item["actual"]) / item["actual"] * 100
        for item in items if item["actual"] > 0
    ]
    return {
        "TEST_STYLES": len(items),
        "MAE_SECONDS": round(sum(abs(value) for value in errors) / len(errors), 2),
        "MAPE_PERCENT": round(sum(ape) / len(ape), 2) if ape else "",
        "WITHIN_15_PERCENT": round(
            sum(value <= 15 for value in ape) / len(ape) * 100, 2
        ) if ape else "",
        "WITHIN_25_PERCENT": round(
            sum(value <= 25 for value in ape) / len(ape) * 100, 2
        ) if ape else "",
        "BIAS_SECONDS": round(sum(errors) / len(errors), 2),
    }


class Command(BaseCommand):
    help = (
        "Focused CMT>130 and waterproof Sewing IE diagnostics. "
        "Reads existing CSV reports only; no database writes."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        backtest = read_csv(report_dir / BACKTEST_FILE)
        dataset = read_csv(report_dir / DATASET_FILE)

        detail = []
        for raw in backtest:
            actual = number(raw.get("ACTUAL_IE_SECONDS"))
            predicted = number(raw.get("PREDICTED_IE_SECONDS"))
            if actual is None or predicted is None or actual <= 0:
                continue
            cmt = number(raw.get("CMT"))
            uph = number(raw.get("UPH"))
            detail.append({
                "TEST_SEASON": clean(raw.get("TEST_SEASON")),
                "SCENARIO": clean(raw.get("SCENARIO")),
                "MODEL": clean(raw.get("MODEL")),
                "FACTORY_STYLE": clean(raw.get("FACTORY_STYLE")).upper(),
                "CUSTOMER": clean(raw.get("CUSTOMER")) or "UNKNOWN",
                "CMT": cmt,
                "UPH": uph,
                "STYLE_FTY_TYPE": clean(raw.get("STYLE_FTY_TYPE")) or "UNKNOWN",
                "STYLE_FTY_ERP_TYPE": clean(raw.get("STYLE_FTY_ERP_TYPE")) or "UNKNOWN",
                "actual": actual,
                "predicted": predicted,
            })

        # Segment performance: keep original source categories separate, and
        # add a normalized comparison column without overwriting source values.
        segments = defaultdict(list)
        for row in detail:
            dimensions = [
                ("CMT_RANGE", cmt_group(row["CMT"])),
                ("STYLE_FTY_TYPE", row["STYLE_FTY_TYPE"]),
                ("STYLE_FTY_ERP_TYPE", row["STYLE_FTY_ERP_TYPE"]),
                ("STYLE_TYPE_NORMALIZED", normalize_type(row["STYLE_FTY_TYPE"])),
                ("ERP_TYPE_NORMALIZED", normalize_type(row["STYLE_FTY_ERP_TYPE"])),
            ]
            for dimension, value in dimensions:
                segments[(
                    row["SCENARIO"], row["MODEL"], dimension, value
                )].append(row)

        segment_rows = []
        for (scenario, model, dimension, value), items in sorted(segments.items()):
            segment_rows.append({
                "SCENARIO": scenario,
                "MODEL": model,
                "DIMENSION": dimension,
                "GROUP_VALUE": value,
                **summarize(items),
            })

        # Historical timeline for the 100 largest percentage-error styles in
        # the selected model/scenario. Preserve every season row and source field.
        worst = [
            row for row in detail
            if row["MODEL"] == WORST_MODEL and row["SCENARIO"] == WORST_SCENARIO
        ]
        worst.sort(
            key=lambda row: abs(row["predicted"] - row["actual"]) / row["actual"],
            reverse=True,
        )
        selected = worst[:100]
        selected_by_style = {}
        for row in selected:
            selected_by_style.setdefault(row["FACTORY_STYLE"], row)

        history_by_style = defaultdict(list)
        for raw in dataset:
            style = clean(raw.get("FACTORY_STYLE")).upper()
            if style in selected_by_style:
                history_by_style[style].append(raw)

        history_rows = []
        for style, test_row in selected_by_style.items():
            test_season_key = season_key(test_row["TEST_SEASON"])
            # Only seasons strictly earlier than the test season are valid
            # historical context. Never include the target season or future
            # seasons in the history diagnostic.
            history = [
                raw for raw in history_by_style.get(style, [])
                if test_season_key is not None
                and season_key(raw.get("SEASON")) is not None
                and season_key(raw.get("SEASON")) < test_season_key
            ]
            history.sort(key=lambda raw: season_key(raw.get("SEASON")))
            for raw in history:
                history_rows.append({
                    "WORST_TEST_SEASON": test_row["TEST_SEASON"],
                    "WORST_SCENARIO": test_row["SCENARIO"],
                    "WORST_MODEL": test_row["MODEL"],
                    "WORST_TEST_ABS_ERROR_PERCENT": round(
                        abs(test_row["predicted"] - test_row["actual"])
                        / test_row["actual"] * 100, 2
                    ),
                    "TEST_ACTUAL_IE_SECONDS": round(test_row["actual"], 2),
                    "TEST_PREDICTED_IE_SECONDS": round(test_row["predicted"], 2),
                    "FACTORY_STYLE": style,
                    "HISTORY_SEASON": clean(raw.get("SEASON")),
                    "CUSTOMER": clean(raw.get("CUSTOMER")),
                    "CMT": clean(raw.get("CMT")),
                    "UPH": clean(raw.get("UPH")),
                    "INPUT_PATTERN": clean(raw.get("INPUT_PATTERN")),
                    "STYLE_FTY_TYPE": clean(raw.get("STYLE_FTY_TYPE")),
                    "STYLE_FTY_ERP_TYPE": clean(raw.get("STYLE_FTY_ERP_TYPE")),
                    "TARGET_IE_SECONDS": clean(raw.get("TARGET_IE_SECONDS")),
                    "TARGET_IE_QTY": clean(raw.get("TARGET_IE_QTY")),
                    "PRODUCTION_QTY": clean(raw.get("PRODUCTION_QTY")),
                    "PRODUCTION_RECORDS": clean(raw.get("PRODUCTION_RECORDS")),
                    "FACTORIES": clean(raw.get("FACTORIES")),
                    "GROUPS": clean(raw.get("GROUPS")),
                    "RAW_STYLES": clean(raw.get("RAW_STYLES")),
                })

        # A compact review list for styles with no historical training row
        # or only one historical season.
        history_count = defaultdict(int)
        for row in history_rows:
            history_count[row["FACTORY_STYLE"]] += 1
        review_rows = []
        for style, test_row in selected_by_style.items():
            review_rows.append({
                "TEST_SEASON": test_row["TEST_SEASON"],
                "FACTORY_STYLE": style,
                "CUSTOMER": test_row["CUSTOMER"],
                "STYLE_FTY_TYPE": test_row["STYLE_FTY_TYPE"],
                "STYLE_FTY_ERP_TYPE": test_row["STYLE_FTY_ERP_TYPE"],
                "CMT": test_row["CMT"] if test_row["CMT"] is not None else "",
                "UPH": test_row["UPH"] if test_row["UPH"] is not None else "",
                "CMT_RANGE": cmt_group(test_row["CMT"]),
                "ACTUAL_IE_SECONDS": round(test_row["actual"], 2),
                "PREDICTED_IE_SECONDS": round(test_row["predicted"], 2),
                "ABS_ERROR_PERCENT": round(
                    abs(test_row["predicted"] - test_row["actual"])
                    / test_row["actual"] * 100, 2
                ),
                "HISTORICAL_SEASON_ROWS": history_count[style],
                "HISTORY_STATUS": (
                    "NO_HISTORY_ROW" if history_count[style] == 0
                    else "ONE_SEASON_ONLY" if history_count[style] == 1
                    else "MULTI_SEASON_HISTORY"
                ),
            })

        segment_path = report_dir / "Sewing_IE_Special_Segment_Summary.csv"
        history_path = report_dir / "Sewing_IE_Special_Worst_Style_History.csv"
        review_path = report_dir / "Sewing_IE_Special_Worst_Style_Review.csv"

        write_csv(
            segment_path,
            ["SCENARIO", "MODEL", "DIMENSION", "GROUP_VALUE", "TEST_STYLES",
             "MAE_SECONDS", "MAPE_PERCENT", "WITHIN_15_PERCENT",
             "WITHIN_25_PERCENT", "BIAS_SECONDS"],
            segment_rows,
        )
        write_csv(
            history_path,
            ["WORST_TEST_SEASON", "WORST_SCENARIO", "WORST_MODEL",
             "WORST_TEST_ABS_ERROR_PERCENT", "TEST_ACTUAL_IE_SECONDS",
             "TEST_PREDICTED_IE_SECONDS", "FACTORY_STYLE", "HISTORY_SEASON",
             "CUSTOMER", "CMT", "UPH", "INPUT_PATTERN", "STYLE_FTY_TYPE",
             "STYLE_FTY_ERP_TYPE", "TARGET_IE_SECONDS", "TARGET_IE_QTY",
             "PRODUCTION_QTY", "PRODUCTION_RECORDS", "FACTORIES", "GROUPS",
             "RAW_STYLES"],
            history_rows,
        )
        write_csv(
            review_path,
            ["TEST_SEASON", "FACTORY_STYLE", "CUSTOMER", "STYLE_FTY_TYPE",
             "STYLE_FTY_ERP_TYPE", "CMT", "UPH", "CMT_RANGE",
             "ACTUAL_IE_SECONDS", "PREDICTED_IE_SECONDS", "ABS_ERROR_PERCENT",
             "HISTORICAL_SEASON_ROWS", "HISTORY_STATUS"],
            review_rows,
        )

        self.stdout.write(self.style.SUCCESS("=== SPECIAL CASE ANALYSIS ==="))
        self.stdout.write(f"Backtest rows analyzed: {len(detail):,}")
        self.stdout.write(f"High-CMT boundary: {CMT_LIMIT:g}")
        self.stdout.write(f"Segment summary: {segment_path.name}")
        self.stdout.write(f"Worst-style history: {history_path.name}")
        self.stdout.write(f"Worst-style review: {review_path.name}")
        self.stdout.write(
            "STYLE_FTY and STYLE_FTY_ERP source labels are preserved; "
            "normalized labels are additional comparison fields only."
        )
        self.stdout.write("CSV only; no database writes.")
