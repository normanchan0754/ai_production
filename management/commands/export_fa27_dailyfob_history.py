import csv
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q


START_DATE = "2025-01-01"
INPUT_FILE = (
    Path(settings.BASE_DIR)
    / "ai_production"
    / "reports"
    / "FA27_Style_IE_List.csv"
)

OUTPUT_FIELDS = [
    "MATCH_FIELD",
    "FACTORY",
    "GROUP",
    "STYLE",
    "FTYSTYLE",
    "MPO",
    "PROD_DATE",
    "QTY",
    "WIE_SECONDS",
    "WKHOUR_VALUE",
    "HOUR_INT",
    "DAYHOUR_VALUE",
    "SEWING_WORKERS",
]


class Command(BaseCommand):
    help = (
        "Export FA27-matched DialyFob production history for analysis. "
        "Read-only; does not modify database records."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--start-date",
            default=START_DATE,
            help="Earliest production date, YYYY-MM-DD.",
        )
        parser.add_argument(
            "--output",
            default=str(
                Path(settings.BASE_DIR)
                / "ai_production"
                / "reports"
                / "FA27_DialyFob_History.csv"
            ),
            help="Output CSV path.",
        )

    def handle(self, *args, **options):
        if not INPUT_FILE.exists():
            raise CommandError(f"FA27 style list not found: {INPUT_FILE}")

        styles = set()
        with INPUT_FILE.open("r", newline="", encoding="utf-8-sig") as file:
            for row in csv.DictReader(file):
                style = (row.get("style_text") or "").strip()
                if style:
                    styles.add(style)

        if not styles:
            raise CommandError("No style_text values found in FA27 style list.")

        try:
            model = apps.get_model("pki", "DialyFob")
        except LookupError as exc:
            raise CommandError("Cannot find pki.DialyFob.") from exc

        qs = (
            model.objects.filter(
                prod_date__gte=options["start_date"],
                qty_int__gt=0,
            )
            .filter(
                Q(style_text__in=styles)
                | Q(ftystyle_text__in=styles)
            )
            .values_list(
                "fty_text",
                "group_text",
                "style_text",
                "ftystyle_text",
                "mpo_text",
                "prod_date",
                "qty_int",
                "wkie_float",
                "wkhour_float",
                "hour_int",
                "dayhour_float",
                "sewingworker_int",
            )
            .order_by("fty_text", "group_text", "style_text", "prod_date")
        )

        output = Path(options["output"])
        output.parent.mkdir(parents=True, exist_ok=True)

        count = 0
        style_matches = set()
        ftystyle_matches = set()

        with output.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=OUTPUT_FIELDS)
            writer.writeheader()

            for row in qs.iterator(chunk_size=3000):
                (
                    factory, group, style, ftystyle, mpo, prod_date,
                    qty, wie, wkhour, hour_int, dayhour, workers,
                ) = row

                style_hit = (style or "").strip() in styles
                ftystyle_hit = (ftystyle or "").strip() in styles

                if style_hit:
                    match_field = "STYLE_TEXT"
                    style_matches.add((factory, group, style))
                else:
                    match_field = "FTYSTYLE_TEXT"
                if ftystyle_hit:
                    ftystyle_matches.add((factory, group, ftystyle))

                writer.writerow({
                    "MATCH_FIELD": (
                        "STYLE_TEXT+FTYSTYLE_TEXT"
                        if style_hit and ftystyle_hit
                        else match_field
                    ),
                    "FACTORY": factory or "",
                    "GROUP": group or "",
                    "STYLE": style or "",
                    "FTYSTYLE": ftystyle or "",
                    "MPO": mpo or "",
                    "PROD_DATE": prod_date.isoformat() if prod_date else "",
                    "QTY": qty or 0,
                    "WIE_SECONDS": wie or 0,
                    "WKHOUR_VALUE": wkhour or 0,
                    "HOUR_INT": hour_int or 0,
                    "DAYHOUR_VALUE": dayhour or 0,
                    "SEWING_WORKERS": workers or 0,
                })
                count += 1

        self.stdout.write(self.style.SUCCESS("FA27 DialyFob history export completed."))
        self.stdout.write(f"FA27 styles in input: {len(styles):,}")
        self.stdout.write(f"Matched history rows: {count:,}")
        self.stdout.write(f"Distinct FACTORY/GROUP/STYLE matches: {len(style_matches):,}")
        self.stdout.write(f"Distinct FACTORY/GROUP/FTYSTYLE matches: {len(ftystyle_matches):,}")
        self.stdout.write(f"Start date: {options['start_date']}")
        self.stdout.write(f"Output: {output}")
        self.stdout.write("Database: READ ONLY")
