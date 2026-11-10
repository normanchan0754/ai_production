from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction


class Command(BaseCommand):
    help = (
        "Update DialyFob.season_text from PO_erp using MPO. "
        "Dry-run by default; pass --apply to write changes."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Actually update DialyFob records. Without this option, only report counts.",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=3000,
            help="Number of DialyFob records to bulk-update per batch (default: 3000).",
        )

    def handle(self, *args, **options):
        batch_size = options["batch_size"]
        apply_changes = options["apply"]

        if batch_size < 1:
            raise CommandError("--batch-size must be greater than 0.")

        try:
            DialyFob = apps.get_model("pki", "DialyFob")
            PO_erp = apps.get_model("pki", "PO_erp")
        except LookupError as exc:
            raise CommandError(
                "Cannot find pki.DialyFob or pki.PO_erp. "
                "Check that the pki app is installed."
            ) from exc

        # MPO -> Season. PO_erp may contain many detail rows for one MPO;
        # distinct() removes repeated MPO/Season pairs.
        season_by_mpo = {}
        po_rows = (
            PO_erp.objects
            .exclude(mpo_text__isnull=True)
            .exclude(mpo_text="")
            .exclude(season_text__isnull=True)
            .exclude(season_text="")
            .values_list("mpo_text", "season_text")
            .distinct()
            .iterator(chunk_size=5000)
        )

        for mpo, season in po_rows:
            mpo = (mpo or "").strip()
            season = (season or "").strip()
            if mpo and season:
                season_by_mpo[mpo] = season

        self.stdout.write(f"PO_erp MPO/Season mappings: {len(season_by_mpo):,}")

        updated_count = 0
        unmatched_count = 0
        pending = []

        queryset = (
            DialyFob.objects
            .only("id", "mpo_text", "season_text")
            .order_by("id")
        )

        def flush(batch):
            if not batch:
                return 0
            if apply_changes:
                DialyFob.objects.bulk_update(
                    batch,
                    ["season_text"],
                    batch_size=batch_size,
                )
            return len(batch)

        if apply_changes:
            with transaction.atomic():
                for record in queryset.iterator(chunk_size=batch_size):
                    mpo = (record.mpo_text or "").strip()
                    season = season_by_mpo.get(mpo)

                    if not mpo or not season:
                        unmatched_count += 1
                        continue

                    # Always overwrite the existing season_text when MPO matches.
                    record.season_text = season
                    pending.append(record)

                    if len(pending) >= batch_size:
                        updated_count += flush(pending)
                        pending.clear()

                updated_count += flush(pending)
        else:
            for record in queryset.iterator(chunk_size=batch_size):
                mpo = (record.mpo_text or "").strip()
                season = season_by_mpo.get(mpo)

                if not mpo or not season:
                    unmatched_count += 1
                else:
                    updated_count += 1

        mode = "APPLY" if apply_changes else "DRY RUN"
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(f"=== DIALYFOB SEASON UPDATE: {mode} ==="))
        self.stdout.write(f"Matched records: {updated_count:,}")
        self.stdout.write(f"Unmatched / empty MPO records: {unmatched_count:,}")

        if not apply_changes:
            self.stdout.write(
                self.style.WARNING(
                    "No database records were changed. Run with --apply to overwrite season_text."
                )
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Updated DialyFob.season_text on {updated_count:,} records."
                )
            )
