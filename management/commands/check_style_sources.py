from collections import Counter, defaultdict

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    """Read-only diagnostic for Style_fty_ERP and Style_fty."""

    help = "Check style master matching, duplicate keys, missing matches and classifications."

    def handle(self, *args, **options):
        try:
            erp_model = apps.get_model("pki", "Style_fty_ERP")
            style_model = apps.get_model("pki", "Style_fty")
        except LookupError as exc:
            raise CommandError(
                "Cannot find pki.Style_fty_ERP or pki.Style_fty. "
                "Confirm that the PKI model modules are loaded by Django."
            ) from exc

        # ERP season_text is a text field; Style_fty season_text is a Season FK.
        erp_rows = erp_model.objects.values(
            "season_text", "style_text", "style_type_text"
        ).iterator()
        style_rows = style_model.objects.values(
            "season_text__name", "style_text", "style_type_text__name"
        ).iterator()

        erp_by_key = defaultdict(list)
        style_by_key = defaultdict(list)
        erp_missing_key = 0
        style_missing_key = 0
        erp_category_rows = Counter()
        style_category_rows = Counter()

        for row in erp_rows:
            season = self._clean(row["season_text"])
            style = self._clean(row["style_text"])
            category = self._clean(row["style_type_text"]) or "(空白)"
            erp_category_rows[category] += 1
            if not season or not style:
                erp_missing_key += 1
                continue
            erp_by_key[(season, style)].append(category)

        for row in style_rows:
            season = self._clean(row["season_text__name"])
            style = self._clean(row["style_text"])
            category = self._clean(row["style_type_text__name"]) or "(空白)"
            style_category_rows[category] += 1
            if not season or not style:
                style_missing_key += 1
                continue
            style_by_key[(season, style)].append(category)

        erp_keys = set(erp_by_key)
        style_keys = set(style_by_key)
        matched_keys = erp_keys & style_keys
        erp_only = erp_keys - style_keys
        style_only = style_keys - erp_keys

        erp_duplicates = {k: v for k, v in erp_by_key.items() if len(v) > 1}
        style_duplicates = {k: v for k, v in style_by_key.items() if len(v) > 1}

        category_differences = []
        for key in sorted(matched_keys):
            erp_categories = sorted({v for v in erp_by_key[key] if v != "(空白)"})
            style_categories = sorted({v for v in style_by_key[key] if v != "(空白)"})
            if erp_categories and style_categories and set(erp_categories) != set(style_categories):
                category_differences.append((key, erp_categories, style_categories))

        self.stdout.write(self.style.SUCCESS("=== STYLE SOURCE CHECK (READ ONLY) ==="))
        self.stdout.write("Matching key: season_text + style_text")
        self.stdout.write("")
        self.stdout.write("[Record counts]")
        self.stdout.write(f"Style_fty_ERP rows: {sum(erp_category_rows.values()):,}")
        self.stdout.write(f"Style_fty rows:     {sum(style_category_rows.values()):,}")
        self.stdout.write("")
        self.stdout.write("[Key coverage]")
        self.stdout.write(f"ERP distinct keys:       {len(erp_keys):,}")
        self.stdout.write(f"Style_fty distinct keys: {len(style_keys):,}")
        self.stdout.write(f"Matched keys:            {len(matched_keys):,}")
        self.stdout.write(f"ERP only keys:           {len(erp_only):,}")
        self.stdout.write(f"Style_fty only keys:     {len(style_only):,}")
        self.stdout.write(f"ERP rows missing key:    {erp_missing_key:,}")
        self.stdout.write(f"Style rows missing key:  {style_missing_key:,}")
        self.stdout.write("")
        self.stdout.write("[Duplicate keys]")
        self.stdout.write(f"ERP duplicate keys:       {len(erp_duplicates):,}")
        self.stdout.write(f"Style_fty duplicate keys: {len(style_duplicates):,}")
        self.stdout.write("")
        self.stdout.write("[ERP main category distribution]")
        for category, count in erp_category_rows.most_common():
            self.stdout.write(f"{category}: {count:,}")
        self.stdout.write("")
        self.stdout.write("[Style_fty subtype distribution]")
        for category, count in style_category_rows.most_common():
            self.stdout.write(f"{category}: {count:,}")

        self.stdout.write("")
        self.stdout.write("[Sample ERP duplicate keys]")
        self._write_samples(erp_duplicates)
        self.stdout.write("")
        self.stdout.write("[Sample Style_fty duplicate keys]")
        self._write_samples(style_duplicates)
        self.stdout.write("")
        self.stdout.write("[Sample ERP keys without Style_fty match]")
        self._write_key_samples(erp_only)
        self.stdout.write("")
        self.stdout.write("[Sample Style_fty keys without ERP match]")
        self._write_key_samples(style_only)
        self.stdout.write("")
        self.stdout.write("[Sample differences between ERP category and detailed subtype]")
        if not category_differences:
            self.stdout.write("None found.")
        else:
            for (season, style), erp_types, style_types in category_differences[:20]:
                self.stdout.write(
                    f"{season} | {style} | ERP main category={erp_types} | Style_fty subtype={style_types}"
                )

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(
            "Completed. This command only reads data; no database records were changed."
        ))

    @staticmethod
    def _clean(value):
        return str(value).strip() if value is not None else ""

    def _write_samples(self, mapping, limit=20):
        if not mapping:
            self.stdout.write("None found.")
            return
        for (season, style), values in sorted(mapping.items())[:limit]:
            self.stdout.write(
                f"{season} | {style} | rows={len(values)} | categories={sorted(set(values))}"
            )

    def _write_key_samples(self, keys, limit=20):
        if not keys:
            self.stdout.write("None found.")
            return
        for season, style in sorted(keys)[:limit]:
            self.stdout.write(f"{season} | {style}")
