
import csv
from collections import defaultdict
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand


START_DATE = "2025-01-01"


def new_stat():
    return {
        "rows": 0,
        "qty": 0,
        "styles": set(),
        "days": defaultdict(lambda: {"earned": 0.0, "hours": 0.0}),
        "valid_ie_rows": 0,
        "valid_ie_qty": 0,
        "earned": 0.0,
        "ie_hours": 0.0,
    }


def percentile(values, p):
    """Linear-interpolated percentile."""
    values = sorted(values)

    if not values:
        return 0.0

    if len(values) == 1:
        return values[0]

    position = (len(values) - 1) * p
    lower = int(position)
    upper = min(lower + 1, len(values) - 1)
    weight = position - lower

    return values[lower] * (1 - weight) + values[upper] * weight


def add_record(stat, prod_date, style, qty, wie, hours):
    stat["rows"] += 1
    stat["qty"] += qty

    if style and style != "0":
        stat["styles"].add(style)

    # IE efficiency only uses positive IE and positive hours.
    if wie > 0 and hours > 0:
        earned = qty * wie

        stat["valid_ie_rows"] += 1
        stat["valid_ie_qty"] += qty
        stat["earned"] += earned
        stat["ie_hours"] += hours

        stat["days"][prod_date]["earned"] += earned
        stat["days"][prod_date]["hours"] += hours


def daily_efficiencies(stat):
    result = []

    for daily in stat["days"].values():
        if daily["hours"] > 0:
            result.append(
                daily["earned"] / daily["hours"] * 100
            )

    return result


def make_metrics(stat):
    daily_values = daily_efficiencies(stat)

    weighted_eff = (
        stat["earned"] / stat["ie_hours"] * 100
        if stat["ie_hours"] > 0 else 0
    )

    return {
        "rows": stat["rows"],
        "styles": len(stat["styles"]),
        "days": len(daily_values),
        "qty": stat["qty"],
        "valid_ie_rows": stat["valid_ie_rows"],
        "valid_ie_qty": stat["valid_ie_qty"],
        "ie_hours": round(stat["ie_hours"], 2),
        "weighted_ie": round(weighted_eff, 2),
        "daily_median": round(percentile(daily_values, 0.50), 2),
        "daily_p25": round(percentile(daily_values, 0.25), 2),
        "daily_p75": round(percentile(daily_values, 0.75), 2),
    }


class Command(BaseCommand):
    help = (
        "Read-only GROUP and GROUP x STYLE IE analysis "
        "from DialyFob, 2025 onwards."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output-dir",
            default=str(Path(settings.BASE_DIR) / "ai_production_reports"),
            help="Directory for the two CSV reports.",
        )

    def handle(self, *args, **options):
        model = apps.get_model("pki", "DialyFob")

        qs = (
            model.objects
            .filter(
                prod_date__gte=START_DATE,
                qty_int__gt=0,
            )
            .values_list(
                "fty_text",
                "group_text",
                "prod_date",
                "style_text",
                "qty_int",
                "wkie_float",
                "wkhour_float",
            )
            .order_by()
        )

        group_stats = defaultdict(new_stat)
        style_stats = defaultdict(new_stat)

        total_rows = 0
        valid_ie_rows = 0

        for (
            factory,
            group,
            prod_date,
            style,
            qty,
            wie,
            hours,
        ) in qs.iterator(chunk_size=5000):

            total_rows += 1

            factory = (factory or "").strip()
            group = (group or "").strip()
            style = (style or "").strip()

            qty = int(qty or 0)
            wie = float(wie or 0)
            hours = float(hours or 0)

            group_key = (factory, group)

            add_record(
                group_stats[group_key],
                prod_date,
                style,
                qty,
                wie,
                hours,
            )

            # Exclude blank/zero style identifiers from the
            # GROUP x STYLE comparison.
            if style and style != "0":
                style_key = (factory, group, style)

                add_record(
                    style_stats[style_key],
                    prod_date,
                    style,
                    qty,
                    wie,
                    hours,
                )

            if wie > 0 and hours > 0:
                valid_ie_rows += 1

        output_dir = Path(options["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)

        group_file = output_dir / "dailyfob_group_ie_profile.csv"
        style_file = output_dir / "dailyfob_group_style_ie_matrix.csv"

        columns = [
            "FACTORY",
            "GROUP",
            "ROWS",
            "STYLES",
            "VALID_IE_DAYS",
            "TOTAL_QTY",
            "VALID_IE_ROWS",
            "VALID_IE_QTY",
            "VALID_IE_HOURS",
            "WEIGHTED_IE_PERCENT",
            "DAILY_IE_MEDIAN_PERCENT",
            "DAILY_IE_P25_PERCENT",
            "DAILY_IE_P75_PERCENT",
        ]

        def write_report(path, records):
            with path.open(
                "w",
                newline="",
                encoding="utf-8-sig",
            ) as f:
                writer = csv.DictWriter(f, fieldnames=columns)
                writer.writeheader()

                for keys, stat in records:
                    factory, group = keys[:2]
                    metrics = make_metrics(stat)

                    writer.writerow({
                        "FACTORY": factory,
                        "GROUP": group,
                        "ROWS": metrics["rows"],
                        "STYLES": metrics["styles"],
                        "VALID_IE_DAYS": metrics["days"],
                        "TOTAL_QTY": metrics["qty"],
                        "VALID_IE_ROWS": metrics["valid_ie_rows"],
                        "VALID_IE_QTY": metrics["valid_ie_qty"],
                        "VALID_IE_HOURS": metrics["ie_hours"],
                        "WEIGHTED_IE_PERCENT": metrics["weighted_ie"],
                        "DAILY_IE_MEDIAN_PERCENT": metrics["daily_median"],
                        "DAILY_IE_P25_PERCENT": metrics["daily_p25"],
                        "DAILY_IE_P75_PERCENT": metrics["daily_p75"],
                    })

        group_records = sorted(group_stats.items())
        style_records = sorted(style_stats.items())

        write_report(group_file, group_records)
        write_report(style_file, style_records)

        self.stdout.write("")
        self.stdout.write("=== DIALYFOB GROUP IE ANALYSIS ===")
        self.stdout.write(f"Source: pki.DialyFob")
        self.stdout.write(
            f"Filter: prod_date >= {START_DATE}, qty_int > 0"
        )
        self.stdout.write("Database: READ ONLY")
        self.stdout.write("")
        self.stdout.write(f"Source rows:       {total_rows:,}")
        self.stdout.write(f"Valid IE rows:     {valid_ie_rows:,}")
        self.stdout.write(f"GROUP combinations: {len(group_stats):,}")
        self.stdout.write(f"GROUP x STYLE combinations: {len(style_stats):,}")
        self.stdout.write("")
        self.stdout.write("Reports created:")
        self.stdout.write(str(group_file))
        self.stdout.write(str(style_file))
        self.stdout.write("")
        self.stdout.write(
            "IE efficiency = SUM(QTY * WIE) / SUM(HOURS) * 100"
        )
        self.stdout.write(
            "Daily percentiles are calculated from daily aggregated IE."
        )
