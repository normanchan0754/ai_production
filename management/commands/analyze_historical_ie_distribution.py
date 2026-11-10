import csv
from collections import defaultdict
from pathlib import Path
from statistics import median

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q


PERCENTILES = (20, 40, 60, 80)


def clean(value):
    return str(value or "").strip()


def percentile(values, percent):
    """Linearly interpolated percentile, equivalent to inclusive quantiles."""
    ordered = sorted(values)
    if not ordered:
        return 0.0
    position = (len(ordered) - 1) * percent / 100
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def get_ie_band(ie_seconds, cuts):
    p20, p40, p60, p80 = cuts
    if ie_seconds <= p20:
        return "IE1"
    if ie_seconds <= p40:
        return "IE2"
    if ie_seconds <= p60:
        return "IE3"
    if ie_seconds <= p80:
        return "IE4"
    return "IE5"


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


class Command(BaseCommand):
    help = (
        "Analyze historical sewing IE distribution and assign five IE bands. "
        "Read-only database operation; exports CSV reports."
    )

    def handle(self, *args, **options):
        DialyFob = apps.get_model("pki", "DialyFob")

        self.stdout.write("Loading historical DialyFob IE records...")

        # Learning identity is consistent with the D01 learning-curve command.
        # wkie_float is hours per piece; convert to seconds for IE classification.
        # Use all seasons, positive quantities, and exclude MPO values ending in S.
        mpo_eligible = Q(mpo_text__isnull=True) | ~Q(mpo_text__iendswith="S")
        queryset = (
            DialyFob.objects
            .filter(qty_int__gt=0, wkie_float__gt=0)
            .filter(mpo_eligible)
            .values_list(
                "season_text",
                "CSTNAME",
                "fty_text",
                "group_text",
                "ftystyle_text",
                "prod_date",
                "wkie_float",
            )
            .order_by("prod_date")
        )

        # Keep one IE value per FACTORY + GROUP + FTYSTYLE.
        # Median prevents frequently produced styles from receiving extra weight.
        identity_data = defaultdict(lambda: {
            "ie_seconds": [],
            "seasons": set(),
            "customers": set(),
            "first_date": None,
            "source_rows": 0,
        })

        source_rows = 0
        for row in queryset.iterator(chunk_size=5000):
            season, customer, factory, group, ftystyle, prod_date, wkie = row

            factory = clean(factory).upper()
            group = clean(group).upper()
            ftystyle = clean(ftystyle).upper()

            if not all((factory, group, ftystyle)):
                continue

            try:
                ie_hours = float(wkie or 0)
            except (TypeError, ValueError):
                continue

            if ie_hours <= 0:
                continue

            key = (factory, group, ftystyle)
            item = identity_data[key]
            item["ie_seconds"].append(ie_hours * 3600)
            item["source_rows"] += 1
            if season:
                item["seasons"].add(clean(season).upper())
            if customer:
                item["customers"].add(clean(customer).upper())
            if prod_date and (
                item["first_date"] is None or prod_date < item["first_date"]
            ):
                item["first_date"] = prod_date
            source_rows += 1

        if not identity_data:
            raise CommandError(
                "No eligible historical IE records found. "
                "Check DialyFob.wkie_float and MPO filters."
            )

        # One median IE per learning identity; no production-volume weighting.
        style_rows = []
        for (factory, group, ftystyle), item in identity_data.items():
            style_rows.append({
                "FACTORY": factory,
                "GROUP": group,
                "FTYSTYLE": ftystyle,
                "IE_SECONDS": median(item["ie_seconds"]),
                "SEASONS": ";".join(sorted(item["seasons"])),
                "CUSTOMERS": ";".join(sorted(item["customers"])),
                "LEARNING_START_DATE": item["first_date"] or "",
                "SOURCE_ROWS": item["source_rows"],
            })

        ie_values = [row["IE_SECONDS"] for row in style_rows]
        cuts = [percentile(ie_values, p) for p in PERCENTILES]

        for row in style_rows:
            row["IE_BAND"] = get_ie_band(row["IE_SECONDS"], cuts)
            row["IE_SECONDS"] = round(row["IE_SECONDS"], 2)

        style_rows.sort(key=lambda row: (
            row["FACTORY"], row["GROUP"], row["FTYSTYLE"]
        ))

        band_summary = []
        for band in ("IE1", "IE2", "IE3", "IE4", "IE5"):
            values = [
                row["IE_SECONDS"] for row in style_rows
                if row["IE_BAND"] == band
            ]
            band_summary.append({
                "IE_BAND": band,
                "STYLE_IDENTITIES": len(values),
                "MIN_IE_SECONDS": min(values) if values else "",
                "MEDIAN_IE_SECONDS": round(median(values), 2) if values else "",
                "MAX_IE_SECONDS": max(values) if values else "",
            })

        report_dir = Path(settings.BASE_DIR) / "reports"
        detail_file = report_dir / "Historical_IE_Distribution.csv"
        summary_file = report_dir / "Historical_IE_Band_Summary.csv"

        write_csv(
            detail_file,
            [
                "FACTORY", "GROUP", "FTYSTYLE", "IE_SECONDS", "IE_BAND",
                "SEASONS", "CUSTOMERS", "LEARNING_START_DATE", "SOURCE_ROWS",
            ],
            style_rows,
        )
        write_csv(
            summary_file,
            [
                "IE_BAND", "STYLE_IDENTITIES", "MIN_IE_SECONDS",
                "MEDIAN_IE_SECONDS", "MAX_IE_SECONDS",
            ],
            band_summary,
        )

        self.stdout.write(self.style.SUCCESS(
            "=== HISTORICAL IE DISTRIBUTION COMPLETED ==="
        ))
        self.stdout.write(f"Eligible source rows: {source_rows:,}")
        self.stdout.write(f"Unique learning identities: {len(style_rows):,}")
        for p, value in zip(PERCENTILES, cuts):
            self.stdout.write(f"P{p}: {value:.2f} seconds")
        self.stdout.write("")
        for row in band_summary:
            self.stdout.write(
                f"{row['IE_BAND']}: {row['STYLE_IDENTITIES']:,} styles; "
                f"IE {row['MIN_IE_SECONDS']} - {row['MAX_IE_SECONDS']} sec"
            )
        self.stdout.write(f"Detail CSV: {detail_file}")
        self.stdout.write(f"Summary CSV: {summary_file}")
        self.stdout.write(
            "IE source: DialyFob.wkie_float (hours per piece) x 3600. "
            "All seasons included; MPO ending in S excluded."
        )
        self.stdout.write(
            "One median IE per FACTORY + GROUP + FTYSTYLE was used "
            "to calculate percentile boundaries."
        )
        self.stdout.write(
            "Production database was read only; no records were changed."
        )
