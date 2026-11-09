import csv
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import OuterRef, Subquery


class Command(BaseCommand):
    help = (
        "Export FA27 Polist styles with positive sewing IE and FA27 Style_fty attributes "
        "to CSV."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            default="",
            help=(
                "Optional CSV output path. Relative paths are resolved "
                "from BASE_DIR."
            ),
        )

    def handle(self, *args, **options):
        # Resolve models from Django's app registry.
        try:
            Polist = apps.get_model("pki", "Polist")
            Style_FOBIE = apps.get_model("pki", "Style_FOBIE")
            Style_fty = apps.get_model("pki", "Style_fty")
        except LookupError as exc:
            raise CommandError(
                "Cannot find pki.Polist or pki.Style_FOBIE. "
                "Check that the pki app is installed and both models exist."
            ) from exc

        # Unique style numbers found in FA27 orders.
        fa27_styles = (
            Polist.objects
            .filter(sea_text="FA27")
            .exclude(style_text__isnull=True)
            .exclude(style_text="")
            .values("style_text")
            .distinct()
        )
        polist_style_count = fa27_styles.count()

        # FA27 style attributes come from the current FA27 Style_fty record.
        # Style_fty is unique by season + style, so each style remains one row.
        style_info = Style_fty.objects.filter(
            season_text__name="FA27",
            style_text=OuterRef("style_text"),
        )

        # Match by season + style number; ie_float is sewing IE (seconds).
        queryset = (
            Style_FOBIE.objects
            .filter(
                season_text__name="FA27",
                ie_float__gt=0,
                style_text__in=Subquery(fa27_styles),
            )
            .values(
                "style_text",
                "ie_float",
                "fctie_float",
                "fob_float",
            )
            .annotate(
                factory_text=Subquery(style_info.values("factoryname_text__name")[:1]),
                customer_text=Subquery(style_info.values("customer_text__name")[:1]),
                style_type_text=Subquery(style_info.values("style_type_text__name")[:1]),
                basestyle_text=Subquery(style_info.values("basestyle_text")[:1]),
                series_text=Subquery(style_info.values("series_text")[:1]),
                similar_text=Subquery(style_info.values("Similar_text")[:1]),
            )
            .order_by("style_text")
        )

        # Save under the ai_production reports folder by default.
        if options["output"]:
            output_path = Path(options["output"]).expanduser()
            if not output_path.is_absolute():
                output_path = Path(settings.BASE_DIR) / output_path
        else:
            output_path = (
                Path(settings.BASE_DIR)
                / "ai_production"
                / "reports"
                / "FA27_Style_IE_List.csv"
            )

        output_path.parent.mkdir(parents=True, exist_ok=True)

        fieldnames = [
            "style_text",
            "ie_float",
            "fctie_float",
            "fob_float",
            "factory_text",
            "customer_text",
            "style_type_text",
            "basestyle_text",
            "series_text",
            "similar_text",
        ]

        row_count = 0
        with output_path.open("w", newline="", encoding="utf-8-sig") as csvfile:
            writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
            writer.writeheader()

            for row in queryset.iterator(chunk_size=2000):
                writer.writerow(row)
                row_count += 1

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("FA27 CSV export completed."))
        self.stdout.write(f"Polist FA27 unique styles : {polist_style_count:,}")
        self.stdout.write(f"Styles with IE > 0        : {row_count:,}")
        self.stdout.write(f"Output file               : {output_path}")
