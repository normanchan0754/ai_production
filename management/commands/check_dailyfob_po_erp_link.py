from collections import Counter, defaultdict

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    """
    Read-only diagnostic for DialyFob -> PO_erp matching.

    Matching key: normalized (mpo_text, style_text).
    Data is aggregated in Python; no JOIN and no database writes.
    """

    help = "Check DialyFob matching against PO_erp without multiplying production data."

    def handle(self, *args, **options):
        try:
            dialy_model = apps.get_model("pki", "DialyFob")
            po_model = apps.get_model("pki", "PO_erp")
        except LookupError as exc:
            raise CommandError(
                "Cannot find pki.DialyFob or pki.PO_erp. "
                "Confirm that the PKI model modules are loaded by Django."
            ) from exc

        def clean(value):
            return str(value or "").strip().upper()

        # PO_erp lookup is built in Python to expose duplicate rows,
        # factory multiplicity and season multiplicity without a SQL JOIN.
        po_by_key = defaultdict(lambda: {
            "rows": 0,
            "factories": set(),
            "seasons": set(),
        })
        po_rows = 0
        po_blank_mpo_rows = 0
        po_blank_style_rows = 0

        for row in po_model.objects.values(
            "mpo_text", "style_text", "ftyname_text", "season_text"
        ).iterator(chunk_size=2000):
            po_rows += 1
            mpo = clean(row["mpo_text"])
            style = clean(row["style_text"])

            if not mpo:
                po_blank_mpo_rows += 1
            if not style:
                po_blank_style_rows += 1
            if not mpo or not style:
                continue

            info = po_by_key[(mpo, style)]
            info["rows"] += 1

            factory = clean(row["ftyname_text"])
            season = clean(row["season_text"])
            if factory:
                info["factories"].add(factory)
            if season:
                info["seasons"].add(season)

        dialy_key_rows = Counter()
        dialy_key_qty = Counter()
        dialy_key_hours = Counter()
        dialy_rows = 0
        dialy_blank_mpo_rows = 0
        dialy_blank_style_rows = 0
        dialy_incomplete_rows = 0
        dialy_incomplete_qty = 0
        dialy_incomplete_hours = 0.0

        for row in dialy_model.objects.values(
            "mpo_text", "style_text", "qty_int", "wkhour_float"
        ).iterator(chunk_size=2000):
            dialy_rows += 1
            mpo = clean(row["mpo_text"])
            style = clean(row["style_text"])
            qty = row["qty_int"] or 0
            hours = row["wkhour_float"] or 0.0

            if not mpo:
                dialy_blank_mpo_rows += 1
            if not style:
                dialy_blank_style_rows += 1

            if not mpo or not style:
                dialy_incomplete_rows += 1
                dialy_incomplete_qty += qty
                dialy_incomplete_hours += hours
                continue

            key = (mpo, style)
            dialy_key_rows[key] += 1
            dialy_key_qty[key] += qty
            dialy_key_hours[key] += hours

        dialy_keys = set(dialy_key_rows)
        po_keys = set(po_by_key)
        matched_keys = dialy_keys & po_keys
        unmatched_keys = dialy_keys - po_keys

        matched_rows = sum(dialy_key_rows[key] for key in matched_keys)
        unmatched_rows = sum(dialy_key_rows[key] for key in unmatched_keys)
        matched_qty = sum(dialy_key_qty[key] for key in matched_keys)
        unmatched_qty = sum(dialy_key_qty[key] for key in unmatched_keys)
        matched_hours = sum(dialy_key_hours[key] for key in matched_keys)
        unmatched_hours = sum(dialy_key_hours[key] for key in unmatched_keys)

        multi_row_keys = [
            key for key in matched_keys if po_by_key[key]["rows"] > 1
        ]
        multi_factory_keys = [
            key for key in matched_keys if len(po_by_key[key]["factories"]) > 1
        ]
        multi_season_keys = [
            key for key in matched_keys if len(po_by_key[key]["seasons"]) > 1
        ]

        # Estimate the inflation that a direct one-to-many JOIN would cause.
        joined_qty = sum(
            dialy_key_qty[key] * po_by_key[key]["rows"]
            for key in matched_keys
        )
        joined_hours = sum(
            dialy_key_hours[key] * po_by_key[key]["rows"]
            for key in matched_keys
        )

        self.stdout.write(self.style.SUCCESS(
            "=== DIALYFOB -> PO_ERP LINK CHECK (READ ONLY) ==="
        ))
        self.stdout.write("Matching key: normalized MPO + STYLE (trim + uppercase)")
        self.stdout.write("Factory field: PO_erp.ftyname_text")
        self.stdout.write("Season field: PO_erp.season_text")

        self.stdout.write("\n[Source counts]")
        self.stdout.write(f"DialyFob rows:                  {dialy_rows:,}")
        self.stdout.write(f"PO_erp rows:                    {po_rows:,}")
        self.stdout.write(f"PO_erp rows with blank MPO:     {po_blank_mpo_rows:,}")
        self.stdout.write(f"PO_erp rows with blank STYLE:   {po_blank_style_rows:,}")

        self.stdout.write("\n[DialyFob key quality]")
        self.stdout.write(f"DialyFob rows with blank MPO:   {dialy_blank_mpo_rows:,}")
        self.stdout.write(f"DialyFob rows with blank STYLE: {dialy_blank_style_rows:,}")
        self.stdout.write(f"Rows missing either key:       {dialy_incomplete_rows:,}")
        self.stdout.write(f"Distinct complete MPO+STYLE:   {len(dialy_keys):,}")
        self.stdout.write(f"Complete-key production qty:   {sum(dialy_key_qty.values()):,}")
        self.stdout.write(
            f"Complete-key sewing hours:     {sum(dialy_key_hours.values()):,.2f}"
        )
        self.stdout.write(f"Incomplete-key production qty: {dialy_incomplete_qty:,}")
        self.stdout.write(
            f"Incomplete-key sewing hours:   {dialy_incomplete_hours:,.2f}"
        )

        self.stdout.write("\n[Matching]")
        self.stdout.write(f"Distinct PO_erp MPO+STYLE keys: {len(po_keys):,}")
        self.stdout.write(f"Matched distinct keys:          {len(matched_keys):,}")
        self.stdout.write(f"Unmatched distinct keys:        {len(unmatched_keys):,}")
        self.stdout.write(f"Matched DialyFob rows:          {matched_rows:,}")
        self.stdout.write(f"Unmatched DialyFob rows:        {unmatched_rows:,}")
        self.stdout.write(f"Matched production qty:         {matched_qty:,}")
        self.stdout.write(f"Unmatched production qty:       {unmatched_qty:,}")
        self.stdout.write(f"Matched sewing man-hours:       {matched_hours:,.2f}")
        self.stdout.write(f"Unmatched sewing man-hours:     {unmatched_hours:,.2f}")

        self.stdout.write("\n[PO_erp multiplicity for matched keys]")
        self.stdout.write(f"Keys with >1 PO_erp row:        {len(multi_row_keys):,}")
        self.stdout.write(f"Keys with >1 factory:           {len(multi_factory_keys):,}")
        self.stdout.write(f"Keys with >1 season:            {len(multi_season_keys):,}")

        self.stdout.write("\n[Direct JOIN inflation risk]")
        self.stdout.write(f"Matched qty before JOIN:        {matched_qty:,}")
        self.stdout.write(f"Matched qty after direct JOIN:  {joined_qty:,}")
        self.stdout.write(f"Matched hours before JOIN:      {matched_hours:,.2f}")
        self.stdout.write(f"Matched hours after direct JOIN:{joined_hours:>12,.2f}")

        if multi_row_keys:
            self.stdout.write("\n[Top 30 matched keys with multiple PO_erp rows]")
            ranked = sorted(
                multi_row_keys,
                key=lambda key: (
                    po_by_key[key]["rows"],
                    dialy_key_rows[key],
                    dialy_key_qty[key],
                ),
                reverse=True,
            )[:30]
            for mpo, style in ranked:
                info = po_by_key[(mpo, style)]
                self.stdout.write(
                    f"MPO={mpo} | STYLE={style} | "
                    f"PO rows={info['rows']} | "
                    f"Factories={','.join(sorted(info['factories'])) or '(blank)'} | "
                    f"Seasons={','.join(sorted(info['seasons'])) or '(blank)'} | "
                    f"Dialy rows={dialy_key_rows[(mpo, style)]} | "
                    f"QTY={dialy_key_qty[(mpo, style)]}"
                )

        if unmatched_keys:
            self.stdout.write("\n[Top 30 unmatched DialyFob MPO + STYLE keys]")
            ranked = sorted(
                unmatched_keys,
                key=lambda key: (dialy_key_rows[key], dialy_key_qty[key]),
                reverse=True,
            )[:30]
            for mpo, style in ranked:
                self.stdout.write(
                    f"MPO={mpo} | STYLE={style} | "
                    f"Dialy rows={dialy_key_rows[(mpo, style)]} | "
                    f"QTY={dialy_key_qty[(mpo, style)]}"
                )

        self.stdout.write(self.style.SUCCESS(
            "\nCompleted. No database records were changed."
        ))
