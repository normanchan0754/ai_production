from collections import defaultdict

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Read-only diagnosis of style-only matches, season differences and duplicate ERP rows."

    def handle(self, *args, **options):
        try:
            erp_model = apps.get_model("pki", "Style_fty_ERP")
            style_model = apps.get_model("pki", "Style_fty")
        except LookupError as exc:
            raise CommandError("Required PKI style models are not loaded.") from exc

        erp_rows = list(erp_model.objects.values(
            "id", "season_text", "style_text", "factoryname_text",
            "ftyarea_text", "customer_text", "style_type_text",
            "ftystyle_text", "basestyle_text"
        ).iterator())

        style_rows = list(style_model.objects.values(
            "id", "season_text__name", "style_text", "factoryname_text__name",
            "customer_text__name", "style_type_text__name",
            "basestyle_text", "Similar_text"
        ).iterator())

        def clean(value):
            return str(value).strip() if value is not None else ""

        erp_by_style = defaultdict(list)
        style_by_style = defaultdict(list)
        erp_by_key = defaultdict(list)
        style_by_key = defaultdict(list)

        for row in erp_rows:
            season = clean(row["season_text"])
            style = clean(row["style_text"])
            if style:
                erp_by_style[style].append(row)
            if season and style:
                erp_by_key[(season, style)].append(row)

        for row in style_rows:
            season = clean(row["season_text__name"])
            style = clean(row["style_text"])
            if style:
                style_by_style[style].append(row)
            if season and style:
                style_by_key[(season, style)].append(row)

        erp_styles = set(erp_by_style)
        style_styles = set(style_by_style)
        same_style = erp_styles & style_styles
        same_key = set(erp_by_key) & set(style_by_key)
        same_key_styles = {style for season, style in same_key}

        # Count exact style-number matches where season values do not match.
        season_mismatch_styles = []
        for style in sorted(same_style):
            erp_seasons = sorted({clean(r["season_text"]) for r in erp_by_style[style]})
            style_seasons = sorted({clean(r["season_text__name"]) for r in style_by_style[style]})
            common_seasons = set(erp_seasons) & set(style_seasons)
            if not common_seasons:
                season_mismatch_styles.append((style, erp_seasons, style_seasons))

        erp_dups = {k: v for k, v in erp_by_key.items() if len(v) > 1}
        style_dups = {k: v for k, v in style_by_key.items() if len(v) > 1}

        self.stdout.write(self.style.SUCCESS("=== STYLE KEY DIAGNOSIS (READ ONLY) ==="))
        self.stdout.write("")
        self.stdout.write("[Match comparison]")
        self.stdout.write(f"ERP distinct style numbers:       {len(erp_styles):,}")
        self.stdout.write(f"Style_fty distinct style numbers: {len(style_styles):,}")
        self.stdout.write(f"Same style number (any season):   {len(same_style):,}")
        self.stdout.write(f"Same season + style key:          {len(same_key):,}")
        self.stdout.write(f"Additional style-number matches:  {len(same_style - same_key_styles):,}")
        self.stdout.write(f"Style numbers with no common season: {len(season_mismatch_styles):,}")
        self.stdout.write("")
        self.stdout.write("[Sample same style number but no common season]")
        if not season_mismatch_styles:
            self.stdout.write("None found.")
        else:
            for style, erp_seasons, style_seasons in season_mismatch_styles[:50]:
                self.stdout.write(
                    f"{style} | ERP seasons={erp_seasons} | Style_fty seasons={style_seasons}"
                )

        self.stdout.write("")
        self.stdout.write("[ERP duplicate-key details]")
        if not erp_dups:
            self.stdout.write("None found.")
        else:
            for (season, style), rows in sorted(erp_dups.items())[:50]:
                self.stdout.write(f"KEY: {season} | {style} | rows={len(rows)}")
                for row in rows:
                    self.stdout.write(
                        "  "
                        f"id={row['id']} | factory={row['factoryname_text']} | "
                        f"area={row['ftyarea_text']} | customer={row['customer_text']} | "
                        f"category={row['style_type_text']} | "
                        f"factory_style={row['ftystyle_text']} | base={row['basestyle_text']}"
                    )

        self.stdout.write("")
        self.stdout.write("[Style_fty duplicate-key details]")
        if not style_dups:
            self.stdout.write("None found.")
        else:
            for (season, style), rows in sorted(style_dups.items())[:20]:
                self.stdout.write(f"KEY: {season} | {style} | rows={len(rows)}")
                for row in rows:
                    self.stdout.write(
                        "  "
                        f"id={row['id']} | factory={row['factoryname_text__name']} | "
                        f"customer={row['customer_text__name']} | "
                        f"subtype={row['style_type_text__name']} | "
                        f"base={row['basestyle_text']} | similar={row['Similar_text']}"
                    )

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(
            "Completed. Read-only query; no database records were changed."
        ))
