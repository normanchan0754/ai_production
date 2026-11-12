import csv
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


INPUT_FILE = "Sewing_IE_Training_Dataset.csv"
OUTPUT_FILE = "TNF_Style_Classification.csv"

FIELDS = [
    "SEASON",
    "FACTORY_STYLE",
    "RAW_STYLES",
    "STYLE_FTY_TYPE",
    "STYLE_FTY_ERP_TYPE",
    "CMT",
    "TARGET_IE_SECONDS",
    "TARGET_IE_HOURS",
    "TARGET_IE_QTY",
    "PRODUCTION_QTY",
    "PRODUCTION_RECORDS",
    "FACTORIES",
    "GROUPS",
]


class Command(BaseCommand):
    help = (
        "Export all TNF styles from the DialyFob-based training dataset, "
        "with style types, CMT and actual Sewing IE for manual classification."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output-dir",
            default=str(Path(settings.BASE_DIR) / "reports"),
            help="Output directory for the TNF classification CSV.",
        )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        input_path = report_dir / INPUT_FILE
        if not input_path.exists():
            raise CommandError(
                f"Missing {input_path}. Run "
                "'python manage.py build_sewing_ie_training_dataset' first."
            )

        rows = []
        with input_path.open("r", newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                if (row.get("CUSTOMER") or "").strip().upper() != "TNF":
                    continue

                ie_seconds = (row.get("TARGET_IE_SECONDS") or "").strip()
                try:
                    ie_hours = f"{float(ie_seconds) / 3600:.4f}" if ie_seconds else ""
                except (TypeError, ValueError):
                    ie_hours = ""

                rows.append({
                    **row,
                    "TARGET_IE_HOURS": ie_hours,
                })

        rows.sort(key=lambda row: (
            (row.get("SEASON") or "").upper(),
            (row.get("FACTORY_STYLE") or "").upper(),
        ))

        output_dir = Path(options["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / OUTPUT_FILE
        with output_path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)

        unique_styles = len({
            (row.get("FACTORY_STYLE") or "").strip().upper()
            for row in rows
            if (row.get("FACTORY_STYLE") or "").strip()
        })
        with_ie = sum(bool((row.get("TARGET_IE_SECONDS") or "").strip()) for row in rows)
        with_cmt = sum(bool((row.get("CMT") or "").strip()) for row in rows)

        self.stdout.write(self.style.SUCCESS(
            f"Created {output_path.name}: {len(rows):,} season/style rows."
        ))
        self.stdout.write(f"Unique Factory Styles: {unique_styles:,}")
        self.stdout.write(f"Rows with CMT: {with_cmt:,}")
        self.stdout.write(f"Rows with Sewing IE: {with_ie:,}")
        self.stdout.write(
            "STYLE_FTY_TYPE and STYLE_FTY_ERP_TYPE are kept in separate columns. "
            "Blank CMT/IE values remain blank. No database records are changed."
        )
