
import csv
from collections import defaultdict
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


START_DATE = "2025-01-01"

OUTPUT_FIELDS = [
    "FACTORY",
    "GROUP",
    "STYLE",
    "MPO",
    "PROD_DATE",
    "LEARNING_DAY",
    "DAILY_QTY",
    "CUMULATIVE_QTY",
    "VALID_IE_QTY",
    "DAILY_IE_HOURS",
    "DAILY_IE_PERCENT",
    "CUMULATIVE_IE_PERCENT",
    "VALID_IE_ROWS",
]


def new_daily_record():
    return {
        "qty": 0,
        "valid_qty": 0,
        "ie_numerator": 0.0,
        "hours": 0.0,
        "valid_rows": 0,
    }


def export_curve(path, daily_data, key_names):
    rows = []

    for key, dates in daily_data.items():
        cumulative_qty = 0
        cumulative_numerator = 0.0
        cumulative_hours = 0.0

        for learning_day, prod_date in enumerate(sorted(dates), start=1):
            item = dates[prod_date]

            cumulative_qty += item["qty"]
            cumulative_numerator += item["ie_numerator"]
            cumulative_hours += item["hours"]

            daily_ie = (
                item["ie_numerator"] / item["hours"] * 100
                if item["hours"] > 0 else None
            )

            cumulative_ie = (
                cumulative_numerator / cumulative_hours * 100
                if cumulative_hours > 0 else None
            )

            record = dict(zip(key_names, key))
            record.update({
                "PROD_DATE": prod_date,
                "LEARNING_DAY": learning_day,
                "DAILY_QTY": item["qty"],
                "CUMULATIVE_QTY": cumulative_qty,
                "VALID_IE_QTY": item["valid_qty"],
                "DAILY_IE_HOURS": round(item["hours"], 2),
                "DAILY_IE_PERCENT": (
                    round(daily_ie, 2) if daily_ie is not None else ""
                ),
                "CUMULATIVE_IE_PERCENT": (
                    round(cumulative_ie, 2)
                    if cumulative_ie is not None else ""
                ),
                "VALID_IE_ROWS": item["valid_rows"],
            })
            rows.append(record)

    rows.sort(
        key=lambda r: tuple(r[name] for name in key_names)
        + (r["PROD_DATE"],)
    )

    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    return len(rows)


class Command(BaseCommand):
    help = "Analyze DialyFob learning curves. Read-only; exports CSV files."

    def handle(self, *args, **options):
        try:
            model = apps.get_model("pki", "DialyFob")
        except LookupError as exc:
            raise CommandError("Cannot find pki.DialyFob.") from exc

        qs = model.objects.filter(
            prod_date__gte=START_DATE,
            qty_int__gt=0,
        ).values(
            "fty_text",
            "group_text",
            "style_text",
            "mpo_text",
            "prod_date",
            "qty_int",
            "wkie_float",
            "wkhour_float",
        ).order_by("prod_date")

        pooled = defaultdict(lambda: defaultdict(new_daily_record))
        batch = defaultdict(lambda: defaultdict(new_daily_record))

        source_rows = 0
        invalid_ie_rows = 0

        for row in qs.iterator(chunk_size=3000):
            source_rows += 1

            factory = str(row["fty_text"] or "").strip().upper()
            group = str(row["group_text"] or "").strip().upper()
            style = str(row["style_text"] or "").strip().upper()
            mpo = str(row["mpo_text"] or "").strip().upper()
            prod_date = row["prod_date"]
            qty = row["qty_int"] or 0
            ie = float(row["wkie_float"] or 0)
            hours = float(row["wkhour_float"] or 0)

            if not factory or not group or not style or not prod_date:
                continue

            # Pooled curve: all MPOs for the same factory/GROUP/STYLE.
            pooled_key = (factory, group, style)
            pooled_day = pooled[pooled_key][prod_date]
            pooled_day["qty"] += qty

            # IE efficiency only uses records with positive IE and hours.
            if ie > 0 and hours > 0:
                earned_ie = qty * ie

                pooled_day["valid_qty"] += qty
                pooled_day["ie_numerator"] += earned_ie
                pooled_day["hours"] += hours
                pooled_day["valid_rows"] += 1
            else:
                invalid_ie_rows += 1

            # Batch curve: isolate each MPO. Blank MPO is not a batch key.
            if mpo:
                batch_key = (factory, group, style, mpo)
                batch_day = batch[batch_key][prod_date]
                batch_day["qty"] += qty

                if ie > 0 and hours > 0:
                    batch_day["valid_qty"] += qty
                    batch_day["ie_numerator"] += qty * ie
                    batch_day["hours"] += hours
                    batch_day["valid_rows"] += 1

        output_dir = Path(settings.BASE_DIR) / "reports"
        output_dir.mkdir(parents=True, exist_ok=True)

        pooled_path = output_dir / "dailyfob_learning_curve_style.csv"
        batch_path = output_dir / "dailyfob_learning_curve_mpo.csv"

        pooled_rows = export_curve(
            pooled_path,
            pooled,
            ("FACTORY", "GROUP", "STYLE"),
        )
        batch_rows = export_curve(
            batch_path,
            batch,
            ("FACTORY", "GROUP", "STYLE", "MPO"),
        )

        self.stdout.write(self.style.SUCCESS(
            "=== DIALYFOB LEARNING CURVE ANALYSIS ==="
        ))
        self.stdout.write(f"Filter: prod_date >= {START_DATE}, qty_int > 0")
        self.stdout.write(f"Source rows: {source_rows:,}")
        self.stdout.write(f"Rows excluded from IE calculation: {invalid_ie_rows:,}")
        self.stdout.write(f"GROUP + STYLE daily records: {pooled_rows:,}")
        self.stdout.write(f"GROUP + STYLE + MPO daily records: {batch_rows:,}")
        self.stdout.write(f"POOLED CSV: {pooled_path}")
        self.stdout.write(f"MPO CSV: {batch_path}")
        self.stdout.write(self.style.SUCCESS(
            "Completed. Read-only; no database records were changed."
        ))
