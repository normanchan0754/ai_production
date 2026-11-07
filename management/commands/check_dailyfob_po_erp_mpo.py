from collections import Counter, defaultdict

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    """
    Read-only diagnostic for DialyFob -> PO_erp matching by MPO only.

    This tests whether style_text differences explain the low MPO+STYLE
    match rate. No SQL JOIN and no database writes are performed.
    """

    help = "Check DialyFob against PO_erp by MPO only and diagnose STYLE mismatches."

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

        # PO_erp index by MPO. Preserve style/factory/season sets so we can
        # inspect one-to-many relationships without multiplying DialyFob.
        po_by_mpo = defaultdict(lambda: {
            "rows": 0,
            "styles": set(),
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
                continue
            if not style:
                po_blank_style_rows += 1

            info = po_by_mpo[mpo]
            info["rows"] += 1
            if style:
                info["styles"].add(style)
            factory = clean(row["ftyname_text"])
            season = clean(row["season_text"])
            if factory:
                info["factories"].add(factory)
            if season:
                info["seasons"].add(season)

        dialy_by_mpo = defaultdict(lambda: {
            "rows": 0,
            "styles": set(),
            "style_rows": Counter(),
            "qty": 0,
            "hours": 0.0,
        })
        dialy_rows = 0
        dialy_blank_mpo_rows = 0
        dialy_blank_style_rows = 0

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
                continue
            if not style:
                dialy_blank_style_rows += 1

            info = dialy_by_mpo[mpo]
            info["rows"] += 1
            info["qty"] += qty
            info["hours"] += hours
            if style:
                info["styles"].add(style)
                info["style_rows"][style] += 1

        dialy_mpos = set(dialy_by_mpo)
        po_mpos = set(po_by_mpo)
        matched_mpos = dialy_mpos & po_mpos
        unmatched_mpos = dialy_mpos - po_mpos

        matched_rows = sum(dialy_by_mpo[m]["rows"] for m in matched_mpos)
        unmatched_rows = sum(dialy_by_mpo[m]["rows"] for m in unmatched_mpos)
        matched_qty = sum(dialy_by_mpo[m]["qty"] for m in matched_mpos)
        unmatched_qty = sum(dialy_by_mpo[m]["qty"] for m in unmatched_mpos)
        matched_hours = sum(dialy_by_mpo[m]["hours"] for m in matched_mpos)
        unmatched_hours = sum(dialy_by_mpo[m]["hours"] for m in unmatched_mpos)

        exact_style_mpos = set()
        partial_style_mpos = set()
        no_style_overlap_mpos = set()
        exact_style_keys = 0
        style_mismatch_keys = 0
        style_mismatch_rows = 0
        style_mismatch_qty = 0
        style_mismatch_hours = 0.0

        for mpo in matched_mpos:
            d = dialy_by_mpo[mpo]
            p = po_by_mpo[mpo]
            overlap = d["styles"] & p["styles"]
            if overlap:
                exact_style_mpos.add(mpo)
                if d["styles"] - p["styles"]:
                    partial_style_mpos.add(mpo)
            else:
                no_style_overlap_mpos.add(mpo)

            for style in d["styles"]:
                if style in p["styles"]:
                    exact_style_keys += 1
                else:
                    style_mismatch_keys += 1
                    style_mismatch_rows += d["style_rows"][style]
                    # Qty/hours are not broken down by style in this loop;
                    # these totals are calculated in the per-style pass below.

        mismatch_qty = 0
        mismatch_hours = 0.0
        # Re-read DialyFob once to calculate unmatched-style production impact
        # without relying on any join.
        for row in dialy_model.objects.values(
            "mpo_text", "style_text", "qty_int", "wkhour_float"
        ).iterator(chunk_size=2000):
            mpo = clean(row["mpo_text"])
            style = clean(row["style_text"])
            if mpo and style and mpo in po_by_mpo and style not in po_by_mpo[mpo]["styles"]:
                mismatch_qty += row["qty_int"] or 0
                mismatch_hours += row["wkhour_float"] or 0.0

        multi_style_mpos = [
            mpo for mpo in matched_mpos if len(po_by_mpo[mpo]["styles"]) > 1
        ]
        multi_factory_mpos = [
            mpo for mpo in matched_mpos if len(po_by_mpo[mpo]["factories"]) > 1
        ]
        multi_season_mpos = [
            mpo for mpo in matched_mpos if len(po_by_mpo[mpo]["seasons"]) > 1
        ]

        self.stdout.write(self.style.SUCCESS(
            "=== DIALYFOB -> PO_ERP MPO-ONLY CHECK (READ ONLY) ==="
        ))
        self.stdout.write("Primary matching key: normalized MPO only")
        self.stdout.write("STYLE is compared separately; it is not used to establish MPO match.")

        self.stdout.write("\n[Source counts]")
        self.stdout.write(f"DialyFob rows:                  {dialy_rows:,}")
        self.stdout.write(f"PO_erp rows:                    {po_rows:,}")
        self.stdout.write(f"DialyFob blank MPO rows:        {dialy_blank_mpo_rows:,}")
        self.stdout.write(f"DialyFob blank STYLE rows:      {dialy_blank_style_rows:,}")
        self.stdout.write(f"PO_erp blank MPO rows:          {po_blank_mpo_rows:,}")
        self.stdout.write(f"PO_erp blank STYLE rows:        {po_blank_style_rows:,}")

        self.stdout.write("\n[MPO-only matching]")
        self.stdout.write(f"Distinct DialyFob MPO:          {len(dialy_mpos):,}")
        self.stdout.write(f"Distinct PO_erp MPO:            {len(po_mpos):,}")
        self.stdout.write(f"Matched MPO:                    {len(matched_mpos):,}")
        self.stdout.write(f"Unmatched MPO:                  {len(unmatched_mpos):,}")
        self.stdout.write(f"Matched DialyFob rows:          {matched_rows:,}")
        self.stdout.write(f"Unmatched DialyFob rows:        {unmatched_rows:,}")
        self.stdout.write(f"Matched production qty:         {matched_qty:,}")
        self.stdout.write(f"Unmatched production qty:       {unmatched_qty:,}")
        self.stdout.write(f"Matched sewing man-hours:       {matched_hours:,.2f}")
        self.stdout.write(f"Unmatched sewing man-hours:     {unmatched_hours:,.2f}")

        self.stdout.write("\n[STYLE comparison inside matched MPO]")
        self.stdout.write(f"MPO with at least one exact STYLE: {len(exact_style_mpos):,}")
        self.stdout.write(f"MPO with partial STYLE overlap:    {len(partial_style_mpos):,}")
        self.stdout.write(f"MPO with no STYLE overlap:         {len(no_style_overlap_mpos):,}")
        self.stdout.write(f"Exact DialyFob MPO+STYLE keys:     {exact_style_keys:,}")
        self.stdout.write(f"Unmatched DialyFob STYLE keys:     {style_mismatch_keys:,}")
        self.stdout.write(f"Rows with MPO match / STYLE miss:  {style_mismatch_rows:,}")
        self.stdout.write(f"QTY with MPO match / STYLE miss:   {mismatch_qty:,}")
        self.stdout.write(f"Hours with MPO match / STYLE miss: {mismatch_hours:,.2f}")

        self.stdout.write("\n[PO_erp multiplicity by MPO]")
        self.stdout.write(f"Matched MPO with >1 PO STYLE:    {len(multi_style_mpos):,}")
        self.stdout.write(f"Matched MPO with >1 factory:     {len(multi_factory_mpos):,}")
        self.stdout.write(f"Matched MPO with >1 season:      {len(multi_season_mpos):,}")

        if no_style_overlap_mpos:
            self.stdout.write("\n[Top 30 MPO matched but with no STYLE overlap]")
            ranked = sorted(
                no_style_overlap_mpos,
                key=lambda m: (
                    dialy_by_mpo[m]["qty"],
                    dialy_by_mpo[m]["rows"],
                ),
                reverse=True,
            )[:30]
            for mpo in ranked:
                d = dialy_by_mpo[mpo]
                p = po_by_mpo[mpo]
                self.stdout.write(
                    f"MPO={mpo} | Dialy STYLE={','.join(sorted(d['styles']))[:160]} | "
                    f"PO STYLE={','.join(sorted(p['styles']))[:160]} | "
                    f"Dialy rows={d['rows']} | QTY={d['qty']:,} | "
                    f"PO rows={p['rows']}"
                )

        if unmatched_mpos:
            self.stdout.write("\n[Top 30 unmatched DialyFob MPO]")
            ranked = sorted(
                unmatched_mpos,
                key=lambda m: (
                    dialy_by_mpo[m]["qty"],
                    dialy_by_mpo[m]["rows"],
                ),
                reverse=True,
            )[:30]
            for mpo in ranked:
                d = dialy_by_mpo[mpo]
                self.stdout.write(
                    f"MPO={mpo} | STYLE={','.join(sorted(d['styles']))[:160]} | "
                    f"Dialy rows={d['rows']} | QTY={d['qty']:,}"
                )

        self.stdout.write(self.style.SUCCESS(
            "\nCompleted. No database records were changed."
        ))
