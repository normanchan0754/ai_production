from collections import Counter, defaultdict

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    """
    Read-only diagnostic for DialyFob -> FCS Polist matching.

    Matching key: normalized (mpo_text, style_text).
    Polist rows are restricted to bulk_text='FCS'.
    No JOIN or database write is performed.
    """

    help = "Check DialyFob matching against FCS Polist without multiplying production data."

    def handle(self, *args, **options):
        try:
            dialy_model = apps.get_model("pki", "DialyFob")
            polist_model = apps.get_model("pki", "Polist")
        except LookupError as exc:
            raise CommandError(
                "Cannot find pki.DialyFob or pki.Polist. "
                "Confirm that the PKI model modules are loaded by Django."
            ) from exc

        def clean(value):
            return str(value or "").strip()

        # Build FCS lookup in Python so duplicate Polist rows and factory
        # multiplicity can be measured without joining production quantities.
        polist_by_key = defaultdict(lambda: {
            "rows": 0,
            "factories": set(),
            "seasons": set(),
            "bulk_values": set(),
        })
        fcs_rows = 0
        fcs_blank_mpo_rows = 0
        fcs_blank_style_rows = 0

        polist_rows = polist_model.objects.filter(bulk_text="FCS").values(
            "mpo_text", "style_text", "planfty_text", "sea_text", "bulk_text"
        ).iterator()

        for row in polist_rows:
            fcs_rows += 1
            mpo = clean(row["mpo_text"])
            style = clean(row["style_text"])

            if not mpo:
                fcs_blank_mpo_rows += 1
            if not style:
                fcs_blank_style_rows += 1
            if not mpo or not style:
                continue

            info = polist_by_key[(mpo, style)]
            info["rows"] += 1
            factory = clean(row["planfty_text"])
            season = clean(row["sea_text"])
            if factory:
                info["factories"].add(factory)
            if season:
                info["seasons"].add(season)
            info["bulk_values"].add(clean(row["bulk_text"]))

        dialy_key_rows = Counter()
        dialy_key_qty = Counter()
        dialy_key_hours = Counter()
        dialy_rows = 0
        dialy_blank_mpo_rows = 0
        dialy_blank_style_rows = 0
        dialy_total_qty = 0
        dialy_total_hours = 0.0

        dialy_rows_iter = dialy_model.objects.values(
            "mpo_text", "style_text", "qty_int", "wkhour_float"
        ).iterator()

        for row in dialy_rows_iter:
            dialy_rows += 1
            mpo = clean(row["mpo_text"])
            style = clean(row["style_text"])

            if not mpo:
                dialy_blank_mpo_rows += 1
            if not style:
                dialy_blank_style_rows += 1
            if not mpo or not style:
                continue

            key = (mpo, style)
            qty = row["qty_int"] or 0
            hours = row["wkhour_float"] or 0.0

            dialy_key_rows[key] += 1
            dialy_key_qty[key] += qty
            dialy_key_hours[key] += hours
            dialy_total_qty += qty
            dialy_total_hours += hours

        dialy_keys = set(dialy_key_rows)
        matched_keys = dialy_keys & set(polist_by_key)
        unmatched_keys = dialy_keys - set(polist_by_key)

        matched_dialy_rows = sum(dialy_key_rows[key] for key in matched_keys)
        unmatched_dialy_rows = sum(dialy_key_rows[key] for key in unmatched_keys)
        matched_qty = sum(dialy_key_qty[key] for key in matched_keys)
        unmatched_qty = sum(dialy_key_qty[key] for key in unmatched_keys)
        matched_hours = sum(dialy_key_hours[key] for key in matched_keys)
        unmatched_hours = sum(dialy_key_hours[key] for key in unmatched_keys)

        multi_row_keys = [
            key for key in matched_keys if polist_by_key[key]["rows"] > 1
        ]
        multi_factory_keys = [
            key for key in matched_keys if len(polist_by_key[key]["factories"]) > 1
        ]
        multi_season_keys = [
            key for key in matched_keys if len(polist_by_key[key]["seasons"]) > 1
        ]

        # Estimate how much a direct JOIN would inflate qty/hours.
        joined_qty = sum(
            dialy_key_qty[key] * polist_by_key[key]["rows"]
            for key in matched_keys
        )
        joined_hours = sum(
            dialy_key_hours[key] * polist_by_key[key]["rows"]
            for key in matched_keys
        )

        self.stdout.write(self.style.SUCCESS("=== DIALYFOB -> FCS POLIST CHECK (READ ONLY) ==="))
        self.stdout.write("Matching key: normalized MPO + STYLE")
        self.stdout.write("Polist filter: bulk_text='FCS'")

        self.stdout.write("\n[Source counts]")
        self.stdout.write(f"DialyFob rows:                 {dialy_rows:,}")
        self.stdout.write(f"FCS Polist rows:               {fcs_rows:,}")
        self.stdout.write(f"FCS Polist rows with blank MPO:{fcs_blank_mpo_rows:>12,}")
        self.stdout.write(f"FCS Polist rows with blank STYLE:{fcs_blank_style_rows:>10,}")

        self.stdout.write("\n[DialyFob key quality]")
        self.stdout.write(f"DialyFob rows with blank MPO:  {dialy_blank_mpo_rows:,}")
        self.stdout.write(f"DialyFob rows with blank STYLE:{dialy_blank_style_rows:>10,}")
        self.stdout.write(f"Distinct DialyFob MPO+STYLE:    {len(dialy_keys):,}")

        self.stdout.write("\n[Matching]")
        self.stdout.write(f"Matched distinct keys:         {len(matched_keys):,}")
        self.stdout.write(f"Unmatched distinct keys:       {len(unmatched_keys):,}")
        self.stdout.write(f"Matched DialyFob rows:         {matched_dialy_rows:,}")
        self.stdout.write(f"Unmatched DialyFob rows:       {unmatched_dialy_rows:,}")
        self.stdout.write(f"Matched production qty:        {matched_qty:,}")
        self.stdout.write(f"Unmatched production qty:      {unmatched_qty:,}")
        self.stdout.write(f"Matched sewing man-hours:      {matched_hours:,.2f}")
        self.stdout.write(f"Unmatched sewing man-hours:    {unmatched_hours:,.2f}")

        self.stdout.write("\n[Polist multiplicity for matched keys]")
        self.stdout.write(f"Keys with >1 FCS Polist row:   {len(multi_row_keys):,}")
        self.stdout.write(f"Keys with >1 planned factory:  {len(multi_factory_keys):,}")
        self.stdout.write(f"Keys with >1 season:           {len(multi_season_keys):,}")

        self.stdout.write("\n[Direct JOIN inflation risk]")
        self.stdout.write(f"Matched qty before JOIN:       {matched_qty:,}")
        self.stdout.write(f"Matched qty after direct JOIN: {joined_qty:,}")
        self.stdout.write(f"Matched hours before JOIN:     {matched_hours:,.2f}")
        self.stdout.write(f"Matched hours after JOIN:      {joined_hours:,.2f}")

        if multi_row_keys:
            self.stdout.write("\n[Top 30 keys with multiple FCS Polist rows]")
            ranked = sorted(
                multi_row_keys,
                key=lambda key: (
                    polist_by_key[key]["rows"],
                    dialy_key_rows[key],
                    dialy_key_qty[key],
                ),
                reverse=True,
            )[:30]
            for mpo, style in ranked:
                info = polist_by_key[(mpo, style)]
                self.stdout.write(
                    f"MPO={mpo} | STYLE={style} | "
                    f"Polist rows={info['rows']} | "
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

        self.stdout.write(self.style.SUCCESS("\nCompleted. No database records were changed."))
