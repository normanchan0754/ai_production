import csv
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean, median

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


BINS = [
    (0.00, 0.50, "0.00-0.49"),
    (0.50, 0.75, "0.50-0.74"),
    (0.75, 1.00, "0.75-0.99"),
    (1.00, 1.25, "1.00-1.24"),
    (1.25, 1.50, "1.25-1.49"),
    (1.50, 2.00, "1.50-1.99"),
    (2.00, float("inf"), "2.00+"),
]


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def uph_bin(value):
    for lower, upper, label in BINS:
        if lower <= value < upper:
            return label
    return "OUT_OF_BINS"


def percentile(values, p):
    values = sorted(values)
    if not values:
        return None
    position = (len(values) - 1) * p
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return values[lower]
    return values[lower] + (values[upper] - values[lower]) * (position - lower)


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


class Command(BaseCommand):
    help = (
        "Analyze NIK UPH ranges against actual Sewing IE. "
        "Read-only; uses the style-level training CSV and does not write to the database."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--input",
            default=str(Path(settings.BASE_DIR) / "reports" / "Sewing_IE_Training_Dataset.csv"),
            help="Input training dataset CSV.",
        )
        parser.add_argument(
            "--output-dir",
            default=str(Path(settings.BASE_DIR) / "reports"),
            help="Output directory for analysis CSV files.",
        )

    def handle(self, *args, **options):
        input_path = Path(options["input"])
        output_dir = Path(options["output_dir"])
        if not input_path.exists():
            raise CommandError(
                f"找不到 {input_path}。請先執行 build_sewing_ie_training_dataset。"
            )

        rows = []
        with input_path.open("r", newline="", encoding="utf-8-sig") as handle:
            for raw in csv.DictReader(handle):
                if str(raw.get("CUSTOMER", "")).strip().upper() != "NIK":
                    continue
                uph = number(raw.get("UPH"))
                ie = number(raw.get("TARGET_IE_SECONDS"))
                if uph is None or uph <= 0 or ie is None or ie <= 0:
                    continue
                rows.append({
                    "SEASON": str(raw.get("SEASON", "")).strip(),
                    "FACTORY_STYLE": str(raw.get("FACTORY_STYLE", "")).strip(),
                    "UPH": uph,
                    "UPH_RANGE": uph_bin(uph),
                    "SEWING_IE_SECONDS": ie,
                    "SEWING_IE_HOURS": ie / 3600,
                    "STYLE_FTY_TYPE": str(raw.get("STYLE_FTY_TYPE", "")).strip(),
                    "STYLE_FTY_ERP_TYPE": str(raw.get("STYLE_FTY_ERP_TYPE", "")).strip(),
                })

        if not rows:
            raise CommandError("Training dataset 中沒有可用的 NIK UPH + Sewing IE 資料。")

        output_dir.mkdir(parents=True, exist_ok=True)
        detail_fields = [
            "SEASON", "FACTORY_STYLE", "UPH", "UPH_RANGE",
            "SEWING_IE_SECONDS", "SEWING_IE_HOURS",
            "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE",
        ]
        write_csv(
            output_dir / "Sewing_IE_UPH_Distribution_Detail.csv",
            detail_fields,
            sorted(rows, key=lambda row: (row["UPH"], row["SEASON"], row["FACTORY_STYLE"])),
        )

        buckets = defaultdict(list)
        for row in rows:
            buckets[row["UPH_RANGE"]].append(row)

        summary = []
        for _, _, label in BINS:
            items = buckets.get(label, [])
            uphs = [row["UPH"] for row in items]
            ies = [row["SEWING_IE_SECONDS"] for row in items]
            summary.append({
                "UPH_RANGE": label,
                "STYLE_COUNT": len(items),
                "MIN_UPH": min(uphs) if uphs else None,
                "MAX_UPH": max(uphs) if uphs else None,
                "AVG_UPH": mean(uphs) if uphs else None,
                "MEDIAN_UPH": median(uphs) if uphs else None,
                "AVG_SEWING_IE_SECONDS": mean(ies) if ies else None,
                "MEDIAN_SEWING_IE_SECONDS": median(ies) if ies else None,
                "P10_SEWING_IE_SECONDS": percentile(ies, 0.10),
                "P90_SEWING_IE_SECONDS": percentile(ies, 0.90),
                "MIN_SEWING_IE_SECONDS": min(ies) if ies else None,
                "MAX_SEWING_IE_SECONDS": max(ies) if ies else None,
            })

        write_csv(
            output_dir / "Sewing_IE_UPH_Distribution_Summary.csv",
            [
                "UPH_RANGE", "STYLE_COUNT", "MIN_UPH", "MAX_UPH",
                "AVG_UPH", "MEDIAN_UPH", "AVG_SEWING_IE_SECONDS",
                "MEDIAN_SEWING_IE_SECONDS", "P10_SEWING_IE_SECONDS",
                "P90_SEWING_IE_SECONDS", "MIN_SEWING_IE_SECONDS",
                "MAX_SEWING_IE_SECONDS",
            ],
            summary,
        )

        uphs = [row["UPH"] for row in rows]
        ies = [row["SEWING_IE_SECONDS"] for row in rows]
        self.stdout.write(self.style.SUCCESS("=== NIK UPH / SEWING IE DISTRIBUTION ==="))
        self.stdout.write(f"STYLE_COUNT: {len(rows):,}")
        self.stdout.write(
            f"UPH_MIN / MEDIAN / MAX: {min(uphs):.4f} / {median(uphs):.4f} / {max(uphs):.4f}"
        )
        self.stdout.write(
            f"UPH_P10 / P25 / P75 / P90: "
            f"{percentile(uphs, 0.10):.4f} / {percentile(uphs, 0.25):.4f} / "
            f"{percentile(uphs, 0.75):.4f} / {percentile(uphs, 0.90):.4f}"
        )
        self.stdout.write(
            f"SEWING_IE_SECONDS_MIN / MEDIAN / MAX: "
            f"{min(ies):.1f} / {median(ies):.1f} / {max(ies):.1f}"
        )
        self.stdout.write("Created Sewing_IE_UPH_Distribution_Detail.csv")
        self.stdout.write("Created Sewing_IE_UPH_Distribution_Summary.csv")
        self.stdout.write("Read-only: no database writes.")
