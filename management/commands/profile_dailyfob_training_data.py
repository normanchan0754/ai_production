from collections import Counter, defaultdict

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Max, Min


class Command(BaseCommand):
    """
    Read-only quality profile of DialyFob for historical production modelling.

    No PO_erp or style-master JOIN is performed. No database rows are changed.
    """

    help = "Profile DialyFob historical production data without modifying records."

    def handle(self, *args, **options):
        try:
            model = apps.get_model("pki", "DialyFob")
        except LookupError as exc:
            raise CommandError(
                "Cannot find pki.DialyFob. Confirm that PKI model modules are loaded."
            ) from exc

        # Test scope: production records from 2025-01-01 onward, with positive QTY only.
        # Zero-QTY rows are excluded from this analysis; source records are NOT deleted.
        base_qs = model.objects.filter(prod_date__gte="2025-01-01")
        zero_qty_rows = base_qs.filter(qty_int=0).count()
        qs = base_qs.filter(qty_int__gt=0)
        date_range = qs.aggregate(first_date=Min("prod_date"), last_date=Max("prod_date"))

        total_rows = 0
        qty_total = 0
        hours_total = 0.0
        sewing_ie_weighted_numerator = 0.0
        positive_sewing_hours = 0.0

        blank_factory = blank_group = blank_date = 0
        blank_style = blank_mpo = 0
        zero_qty_positive_hours = 0
        positive_qty_zero_hours = 0
        negative_qty = negative_hours = 0
        nonpositive_ie_with_output = 0

        factories = set()
        groups = set()
        styles = set()
        active_dates = set()

        # Exact candidate grain for duplicate review. This is diagnostic only:
        # it does not automatically delete or collapse any rows.
        grain_counts = Counter()
        grain_qty = Counter()
        grain_hours = Counter()
        grain_ie_values = defaultdict(set)
        grain_mpo_counts = defaultdict(set)

        # Broader style/day grain helps identify multiple MPOs contributing
        # to the same factory + GROUP + date + STYLE.
        style_day_mpos = defaultdict(set)

        fields = (
            "fty_text", "group_text", "prod_date", "mpo_text", "style_text",
            "ftystyle_text", "qty_int", "wkie_float", "wkhour_float",
        )

        for row in qs.values(*fields).iterator(chunk_size=3000):
            total_rows += 1

            factory = self._clean(row["fty_text"])
            group = self._clean(row["group_text"])
            mpo = self._clean(row["mpo_text"])
            style = self._clean(row["style_text"])
            fty_style = self._clean(row["ftystyle_text"])
            prod_date = row["prod_date"]
            qty = row["qty_int"] or 0
            ie = float(row["wkie_float"] or 0)
            hours = float(row["wkhour_float"] or 0)

            qty_total += qty
            hours_total += hours

            if hours > 0:
                sewing_ie_weighted_numerator += qty * ie
                positive_sewing_hours += hours

            blank_factory += not bool(factory)
            blank_group += not bool(group)
            blank_date += prod_date is None
            blank_style += not bool(style)
            blank_mpo += not bool(mpo)

            if factory:
                factories.add(factory)
            if group:
                groups.add(group)
            if style:
                styles.add(style)
            if prod_date:
                active_dates.add(prod_date)

            zero_qty_positive_hours += qty == 0 and hours > 0
            positive_qty_zero_hours += qty > 0 and hours == 0
            negative_qty += qty < 0
            negative_hours += hours < 0
            nonpositive_ie_with_output += qty > 0 and ie <= 0

            key = (factory, group, prod_date, mpo, style, fty_style)
            grain_counts[key] += 1
            grain_qty[key] += qty
            grain_hours[key] += hours
            grain_ie_values[key].add(ie)

            style_day_key = (factory, group, prod_date, style)
            if mpo:
                style_day_mpos[style_day_key].add(mpo)

        duplicate_keys = [key for key, count in grain_counts.items() if count > 1]
        duplicate_rows = sum(grain_counts[key] for key in duplicate_keys)
        extra_rows = sum(grain_counts[key] - 1 for key in duplicate_keys)
        multi_ie_duplicate_keys = [
            key for key in duplicate_keys if len(grain_ie_values[key]) > 1
        ]
        multi_mpo_style_days = [
            (key, len(mpos), sorted(mpos))
            for key, mpos in style_day_mpos.items() if len(mpos) > 1
        ]

        valid_efficiency = (
            sewing_ie_weighted_numerator / positive_sewing_hours * 100
            if positive_sewing_hours > 0 else None
        )

        self.stdout.write(self.style.SUCCESS(
            "=== DIALYFOB TRAINING DATA PROFILE (READ ONLY) ==="
        ))
        self.stdout.write("Source: pki.DialyFob only; no JOIN; no data changes.")
        self.stdout.write("Filter: prod_date >= 2025-01-01 AND qty_int > 0")
        self.stdout.write(f"Excluded zero-QTY rows since 2025-01-01: {zero_qty_rows:,}")
        self.stdout.write(
            f"Date range: {date_range['first_date']} to {date_range['last_date']}"
        )

        self.stdout.write("\n[Coverage]")
        self.stdout.write(f"Rows:                 {total_rows:,}")
        self.stdout.write(f"Factories:            {len(factories):,}")
        self.stdout.write(f"GROUPs:               {len(groups):,}")
        self.stdout.write(f"STYLEs:               {len(styles):,}")
        self.stdout.write(f"Production dates:     {len(active_dates):,}")
        self.stdout.write(f"Total production QTY: {qty_total:,}")
        self.stdout.write(f"Total sewing hours:   {hours_total:,.2f}")

        self.stdout.write("\n[Missing dimensions]")
        self.stdout.write(f"Blank factory rows:   {blank_factory:,}")
        self.stdout.write(f"Blank GROUP rows:     {blank_group:,}")
        self.stdout.write(f"Blank date rows:      {blank_date:,}")
        self.stdout.write(f"Blank STYLE rows:     {blank_style:,}")
        self.stdout.write(f"Blank MPO rows:       {blank_mpo:,}")

        self.stdout.write("\n[Metric quality]")
        self.stdout.write(f"Zero QTY, positive hours: {zero_qty_positive_hours:,}")
        self.stdout.write(f"Positive QTY, zero hours: {positive_qty_zero_hours:,}")
        self.stdout.write(f"Negative QTY rows:        {negative_qty:,}")
        self.stdout.write(f"Negative hour rows:       {negative_hours:,}")
        self.stdout.write(f"Positive QTY, IE <= 0:     {nonpositive_ie_with_output:,}")
        if valid_efficiency is None:
            self.stdout.write("Aggregate efficiency:     N/A (total hours <= 0)")
        else:
            self.stdout.write(
                f"Aggregate efficiency:     {valid_efficiency:.2f}% "
                "(SUM(QTY * WIE) / SUM(positive hours) * 100)"
            )

        self.stdout.write("\n[Duplicate candidate grain]")
        self.stdout.write(
            "Key: factory + GROUP + date + MPO + STYLE + factory STYLE"
        )
        self.stdout.write(f"Duplicate keys:       {len(duplicate_keys):,}")
        self.stdout.write(f"Rows in those keys:   {duplicate_rows:,}")
        self.stdout.write(f"Extra rows over one:  {extra_rows:,}")
        self.stdout.write(
            f"Duplicate keys with different WIE: {len(multi_ie_duplicate_keys):,}"
        )

        self.stdout.write("\n[Same factory/GROUP/date/STYLE across multiple MPOs]")
        self.stdout.write(
            f"Style-day keys with >1 MPO: {len(multi_mpo_style_days):,}"
        )

        if duplicate_keys:
            self.stdout.write("\n[Top 30 duplicate candidate keys]")
            ranked = sorted(
                duplicate_keys,
                key=lambda key: (grain_counts[key], grain_qty[key]),
                reverse=True,
            )[:30]
            for factory, group, prod_date, mpo, style, fty_style in ranked:
                self.stdout.write(
                    f"{factory} | {group} | {prod_date} | MPO={mpo} | "
                    f"STYLE={style} | FTY_STYLE={fty_style} | "
                    f"rows={grain_counts[(factory, group, prod_date, mpo, style, fty_style)]} | "
                    f"QTY={grain_qty[(factory, group, prod_date, mpo, style, fty_style)]} | "
                    f"HOURS={grain_hours[(factory, group, prod_date, mpo, style, fty_style)]:.2f} | "
                    f"WIE values={sorted(grain_ie_values[(factory, group, prod_date, mpo, style, fty_style)])}"
                )

        if multi_mpo_style_days:
            self.stdout.write("\n[Top 20 style-day keys with multiple MPOs]")
            ranked = sorted(
                multi_mpo_style_days,
                key=lambda item: (item[1], str(item[0][2] or ""), item[0][0], item[0][1], item[0][3]),
                reverse=True,
            )[:20]
            for (factory, group, prod_date, style), count, mpos in ranked:
                self.stdout.write(
                    f"{factory} | {group} | {prod_date} | STYLE={style} | "
                    f"MPO count={count} | MPOs={','.join(mpos[:12])}"
                )

        self.stdout.write(self.style.SUCCESS(
            "\nCompleted. Read-only; no database records were changed."
        ))

    @staticmethod
    def _clean(value):
        return str(value or "").strip().upper()
