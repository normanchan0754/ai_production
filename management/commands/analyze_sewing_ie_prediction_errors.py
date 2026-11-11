import csv
import math
from collections import defaultdict
from pathlib import Path
from statistics import quantiles

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


INPUT_FILE = "Sewing_IE_Prediction_Backtest_Detail.csv"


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
        raise CommandError(
            f"Missing {path}. Run backtest_sewing_ie_prediction first."
        )
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def quartile_edges(values):
    values = sorted(value for value in values if value is not None)
    if len(values) < 4:
        return []
    return [values[min(len(values) - 1, math.ceil(len(values) * p) - 1)]
            for p in (0.25, 0.50, 0.75)]


def band(value, edges, prefix):
    if value is None:
        return "MISSING"
    if len(edges) != 3:
        return "ALL_VALUES"
    if value <= edges[0]:
        return f"{prefix}_Q1"
    if value <= edges[1]:
        return f"{prefix}_Q2"
    if value <= edges[2]:
        return f"{prefix}_Q3"
    return f"{prefix}_Q4"


def summarize(items):
    actual = [item["actual"] for item in items]
    errors = [item["error"] for item in items]
    ape = [abs(item["error"]) / item["actual"] * 100
           for item in items if item["actual"] > 0]
    return {
        "TEST_STYLES": len(items),
        "MAE_SECONDS": round(sum(abs(value) for value in errors) / len(items), 2),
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
        "Analyze out-of-sample Sewing IE prediction errors by customer, "
        "style type, CMT and UPH. Reads CSV only; no database writes."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        source = read_csv(report_dir / INPUT_FILE)
        if not source:
            raise CommandError("Backtest detail CSV is empty.")

        rows = []
        for raw in source:
            actual = number(raw.get("ACTUAL_IE_SECONDS"))
            predicted = number(raw.get("PREDICTED_IE_SECONDS"))
            if actual is None or predicted is None or actual <= 0:
                continue
            rows.append({
                "TEST_SEASON": clean(raw.get("TEST_SEASON")),
                "SCENARIO": clean(raw.get("SCENARIO")),
                "MODEL": clean(raw.get("MODEL")),
                "FACTORY_STYLE": clean(raw.get("FACTORY_STYLE")),
                "CUSTOMER": clean(raw.get("CUSTOMER")) or "UNKNOWN",
                "STYLE_FTY_TYPE": clean(raw.get("STYLE_FTY_TYPE")) or "UNKNOWN",
                "STYLE_FTY_ERP_TYPE": clean(raw.get("STYLE_FTY_ERP_TYPE")) or "UNKNOWN",
                "CMT": number(raw.get("CMT")),
                "UPH": number(raw.get("UPH")),
                "actual": actual,
                "predicted": predicted,
                "error": predicted - actual,
                "abs_error_percent": abs(predicted - actual) / actual * 100,
            })

        # Keep each scenario/model independent. Quartile bands are calculated
        # from that group's out-of-sample values, not arbitrary business limits.
        by_run = defaultdict(list)
        for row in rows:
            by_run[(row["SCENARIO"], row["MODEL"])].append(row)

        grouped = defaultdict(list)
        worst_rows = []
        band_rows = []
        for (scenario, model), run_rows in sorted(by_run.items()):
            cmt_edges = quartile_edges([r["CMT"] for r in run_rows])
            uph_edges = quartile_edges([r["UPH"] for r in run_rows])

            for row in run_rows:
                dimensions = (
                    ("TEST_SEASON", row["TEST_SEASON"]),
                    ("CUSTOMER", row["CUSTOMER"]),
                    ("STYLE_FTY_TYPE", row["STYLE_FTY_TYPE"]),
                    ("STYLE_FTY_ERP_TYPE", row["STYLE_FTY_ERP_TYPE"]),
                    ("CMT_BAND", band(row["CMT"], cmt_edges, "CMT")),
                    ("UPH_BAND", band(row["UPH"], uph_edges, "UPH")),
                    ("OVERALL", "ALL"),
                )
                for dimension, value in dimensions:
                    grouped[(scenario, model, dimension, value)].append(row)

            for dimension, edges, field in (
                ("CMT_BAND", cmt_edges, "CMT"),
                ("UPH_BAND", uph_edges, "UPH"),
            ):
                band_rows.append({
                    "SCENARIO": scenario,
                    "MODEL": model,
                    "DIMENSION": dimension,
                    "Q1_MAX": round(edges[0], 4) if len(edges) == 3 else "",
                    "Q2_MAX": round(edges[1], 4) if len(edges) == 3 else "",
                    "Q3_MAX": round(edges[2], 4) if len(edges) == 3 else "",
                    "NOTE": "Quartile boundaries calculated from this scenario/model test rows.",
                })

            for row in sorted(
                run_rows, key=lambda item: item["abs_error_percent"], reverse=True
            )[:100]:
                worst_rows.append({
                    "TEST_SEASON": row["TEST_SEASON"],
                    "SCENARIO": scenario,
                    "MODEL": model,
                    "FACTORY_STYLE": row["FACTORY_STYLE"],
                    "CUSTOMER": row["CUSTOMER"],
                    "CMT": row["CMT"] if row["CMT"] is not None else "",
                    "UPH": row["UPH"] if row["UPH"] is not None else "",
                    "STYLE_FTY_TYPE": row["STYLE_FTY_TYPE"],
                    "STYLE_FTY_ERP_TYPE": row["STYLE_FTY_ERP_TYPE"],
                    "ACTUAL_IE_SECONDS": round(row["actual"], 2),
                    "PREDICTED_IE_SECONDS": round(row["predicted"], 2),
                    "ERROR_SECONDS": round(row["error"], 2),
                    "ABS_ERROR_PERCENT": round(row["abs_error_percent"], 2),
                })

        summary_rows = []
        for (scenario, model, dimension, value), items in sorted(grouped.items()):
            summary_rows.append({
                "SCENARIO": scenario,
                "MODEL": model,
                "DIMENSION": dimension,
                "GROUP_VALUE": value,
                **summarize(items),
            })

        summary_path = report_dir / "Sewing_IE_Prediction_Error_By_Group.csv"
        worst_path = report_dir / "Sewing_IE_Prediction_Worst_Errors.csv"
        bands_path = report_dir / "Sewing_IE_Prediction_Input_Bands.csv"

        write_csv(
            summary_path,
            ["SCENARIO", "MODEL", "DIMENSION", "GROUP_VALUE", "TEST_STYLES",
             "MAE_SECONDS", "MAPE_PERCENT", "WITHIN_15_PERCENT",
             "WITHIN_25_PERCENT", "BIAS_SECONDS"],
            summary_rows,
        )
        write_csv(
            worst_path,
            ["TEST_SEASON", "SCENARIO", "MODEL", "FACTORY_STYLE", "CUSTOMER",
             "CMT", "UPH", "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE",
             "ACTUAL_IE_SECONDS", "PREDICTED_IE_SECONDS", "ERROR_SECONDS",
             "ABS_ERROR_PERCENT"],
            worst_rows,
        )
        write_csv(
            bands_path,
            ["SCENARIO", "MODEL", "DIMENSION", "Q1_MAX", "Q2_MAX", "Q3_MAX", "NOTE"],
            band_rows,
        )

        self.stdout.write(self.style.SUCCESS("=== SEWING IE ERROR ANALYSIS ==="))
        self.stdout.write(f"Out-of-sample prediction rows: {len(rows):,}")
        self.stdout.write(f"Group summary: {summary_path.name}")
        self.stdout.write(f"Worst errors: {worst_path.name}")
        self.stdout.write(f"Input quartile boundaries: {bands_path.name}")
        self.stdout.write("CSV only; no database writes.")
