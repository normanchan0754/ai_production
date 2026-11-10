import csv
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


LEARNING_STAGES = ("D03-05", "D06-10", "D11-20", "D21+")
JOIN_FIELDS = (
    "STYLE",
    "CUSTOMER",
    "CATEGORY",
    "HISTORICAL_FACTORY",
    "GROUP",
)


def read_csv(path):
    if not path.exists():
        raise CommandError(f"Missing input file: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def clean(value):
    return str(value or "").strip()


def number(value):
    try:
        result = float(value)
        return result if result == result else None
    except (TypeError, ValueError):
        return None


class Command(BaseCommand):
    help = (
        "Combine FA27 capability and learning-curve prediction CSV reports. "
        "CSV-only operation; does not query or modify the production database."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        capability_path = report_dir / "FA27_GROUP_Capability_Prediction.csv"
        learning_path = report_dir / "FA27_GROUP_Learning_Curve_Prediction.csv"
        output_path = report_dir / "FA27_GROUP_Integrated_Prediction.csv"

        capability_rows = read_csv(capability_path)
        learning_rows = read_csv(learning_path)

        if not capability_rows:
            raise CommandError("Capability prediction CSV contains no data.")
        if not learning_rows:
            raise CommandError("Learning curve prediction CSV contains no data.")

        required_capability = set(JOIN_FIELDS) | {
            "TARGET_FACTORY", "IE_SECONDS", "CAPABILITY_STAGE",
            "REFERENCE_SEASON", "REFERENCE_LEVEL",
            "REFERENCE_EFFICIENCY_PCT",
            "EST_PCS_PER_100_LABOR_HOURS",
            "HISTORICAL_STYLE_COUNT", "OBSERVATION_COUNT",
            "HISTORICAL_QTY", "CONFIDENCE",
        }
        required_learning = set(JOIN_FIELDS) | {
            "LEARNING_STAGE", "REFERENCE_SEASON", "REFERENCE_LEVEL",
            "REFERENCE_EFFICIENCY_PCT",
            "LEARNING_DELTA_PP_VS_D03_05",
            "HISTORICAL_QTY", "HISTORICAL_STYLE_COUNT",
            "OBSERVATION_COUNT", "CONFIDENCE",
        }

        missing_cap = sorted(required_capability - set(capability_rows[0]))
        missing_learning = sorted(required_learning - set(learning_rows[0]))
        if missing_cap:
            raise CommandError(
                "Capability CSV missing columns: " + ", ".join(missing_cap)
            )
        if missing_learning:
            raise CommandError(
                "Learning Curve CSV missing columns: " + ", ".join(missing_learning)
            )

        learning_index = {}
        duplicate_learning = 0
        for row in learning_rows:
            key = tuple(clean(row.get(field)) for field in JOIN_FIELDS)
            stage = clean(row.get("LEARNING_STAGE"))
            if stage not in LEARNING_STAGES:
                continue
            stage_key = key + (stage,)
            if stage_key in learning_index:
                duplicate_learning += 1
                continue
            learning_index[stage_key] = row

        if duplicate_learning:
            raise CommandError(
                f"Found {duplicate_learning} duplicate learning-curve keys; "
                "please correct the source report before merging."
            )

        output_rows = []
        missing_learning_matches = 0
        for cap in capability_rows:
            key = tuple(clean(cap.get(field)) for field in JOIN_FIELDS)
            ie_seconds = number(cap.get("IE_SECONDS"))
            row = dict(cap)

            for stage in LEARNING_STAGES:
                learning = learning_index.get(key + (stage,))
                prefix = f"LC_{stage.replace('-', '_').replace('+', 'PLUS')}"

                fields = (
                    "REFERENCE_SEASON",
                    "REFERENCE_LEVEL",
                    "REFERENCE_EFFICIENCY_PCT",
                    "LEARNING_DELTA_PP_VS_D03_05",
                    "HISTORICAL_QTY",
                    "HISTORICAL_STYLE_COUNT",
                    "OBSERVATION_COUNT",
                    "CONFIDENCE",
                )
                if learning is None:
                    missing_learning_matches += 1
                    for field in fields:
                        row[f"{prefix}_{field}"] = ""
                    row[f"{prefix}_EST_PCS_PER_100_LABOR_HOURS"] = ""
                    continue

                for field in fields:
                    row[f"{prefix}_{field}"] = learning.get(field, "")

                efficiency = number(learning.get("REFERENCE_EFFICIENCY_PCT"))
                if efficiency is not None and ie_seconds and ie_seconds > 0:
                    row[f"{prefix}_EST_PCS_PER_100_LABOR_HOURS"] = round(
                        efficiency / 100 * 360000 / ie_seconds, 2
                    )
                else:
                    row[f"{prefix}_EST_PCS_PER_100_LABOR_HOURS"] = ""

            output_rows.append(row)

        if not output_rows:
            raise CommandError("No integrated prediction rows were generated.")

        fields = list(capability_rows[0].keys())
        for stage in LEARNING_STAGES:
            prefix = f"LC_{stage.replace('-', '_').replace('+', 'PLUS')}"
            fields.extend([
                f"{prefix}_REFERENCE_SEASON",
                f"{prefix}_REFERENCE_LEVEL",
                f"{prefix}_REFERENCE_EFFICIENCY_PCT",
                f"{prefix}_LEARNING_DELTA_PP_VS_D03_05",
                f"{prefix}_HISTORICAL_QTY",
                f"{prefix}_HISTORICAL_STYLE_COUNT",
                f"{prefix}_OBSERVATION_COUNT",
                f"{prefix}_CONFIDENCE",
                f"{prefix}_EST_PCS_PER_100_LABOR_HOURS",
            ])

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(output_rows)

        self.stdout.write(self.style.SUCCESS(
            "=== FA27 INTEGRATED PREDICTION COMPLETED ==="
        ))
        self.stdout.write(f"Capability rows: {len(capability_rows):,}")
        self.stdout.write(f"Learning curve rows: {len(learning_rows):,}")
        self.stdout.write(f"Integrated rows: {len(output_rows):,}")
        self.stdout.write(f"Missing learning matches: {missing_learning_matches:,}")
        self.stdout.write(f"Output: {output_path}")
        self.stdout.write(
            "Capability stages and learning stages remain separate; "
            "their day ranges are not treated as identical."
        )
        self.stdout.write(
            "CSV-only operation; production database was not queried or changed."
        )
