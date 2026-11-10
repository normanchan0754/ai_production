import csv
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


# Combined production stages and the corresponding learning-curve stage.
STAGE_MAP = (
    ("D01-03", None),
    ("D04-10", "D06-10"),
    ("D11-20", "D11-20"),
    ("D21+", "D21+"),
)

CONFIDENCE_RANK = {
    "NO_HISTORY": -1,
    "LOW": 0,
    "LOW-MEDIUM": 1,
    "MEDIUM": 2,
    "HIGH": 3,
}


def read_csv(path):
    if not path.exists():
        raise CommandError(f"Missing input file: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def clean(value):
    return str(value or "").strip()


def number(value):
    try:
        result = float(value)
        return result if result == result else None
    except (TypeError, ValueError):
        return None


def weakest_confidence(*values):
    usable = [clean(value) for value in values if clean(value)]
    if not usable:
        return "NO_HISTORY"
    return min(usable, key=lambda value: CONFIDENCE_RANK.get(value, -1))


def make_key(row):
    return (
        clean(row.get("STYLE")),
        clean(row.get("HISTORICAL_FACTORY")),
        clean(row.get("GROUP")),
    )


class Command(BaseCommand):
    help = (
        "Combine FA27 capability baseline with historical learning-curve "
        "deltas. Reads/writes CSV only; does not access production tables."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        capability_path = report_dir / "FA27_GROUP_Capability_Prediction.csv"
        learning_path = report_dir / "FA27_GROUP_Learning_Curve_Prediction.csv"
        output_path = report_dir / "FA27_GROUP_Combined_Prediction.csv"

        capability_rows = read_csv(capability_path)
        learning_rows = read_csv(learning_path)
        if not capability_rows or not learning_rows:
            raise CommandError("One or both prediction input CSV files are empty.")

        required_capability = {
            "STYLE", "TARGET_FACTORY", "CUSTOMER", "CATEGORY", "IE_SECONDS",
            "HISTORICAL_FACTORY", "GROUP", "CAPABILITY_STAGE",
            "REFERENCE_SEASON", "REFERENCE_LEVEL",
            "REFERENCE_EFFICIENCY_PCT", "EST_PCS_PER_100_LABOR_HOURS",
            "HISTORICAL_STYLE_COUNT", "OBSERVATION_COUNT", "CONFIDENCE",
        }
        required_learning = {
            "STYLE", "CUSTOMER", "CATEGORY", "HISTORICAL_FACTORY", "GROUP",
            "LEARNING_STAGE", "REFERENCE_SEASON", "REFERENCE_LEVEL",
            "REFERENCE_EFFICIENCY_PCT", "LEARNING_DELTA_PP_VS_D03_05",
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

        # Index only the D01-03 capability row as the common efficiency baseline.
        capability_index = {}
        for row in capability_rows:
            if clean(row.get("CAPABILITY_STAGE")) != "D01-03":
                continue
            key = make_key(row)
            if key in capability_index:
                raise CommandError(
                    "Duplicate D01-03 capability key: " + " / ".join(key)
                )
            capability_index[key] = row

        learning_index = {}
        for row in learning_rows:
            key = make_key(row) + (clean(row.get("LEARNING_STAGE")),)
            if key in learning_index:
                raise CommandError(
                    "Duplicate learning-curve key: " + " / ".join(key)
                )
            learning_index[key] = row

        output_rows = []
        missing_baseline = 0
        missing_learning = 0
        for key, base in sorted(capability_index.items()):
            style, historical_factory, group = key
            base_efficiency = number(base.get("REFERENCE_EFFICIENCY_PCT"))
            ie_seconds = number(base.get("IE_SECONDS"))

            for combined_stage, learning_stage in STAGE_MAP:
                learning = (
                    learning_index.get(key + (learning_stage,))
                    if learning_stage else None
                )

                if base_efficiency is None or ie_seconds is None or ie_seconds <= 0:
                    combined_efficiency = None
                    pcs_per_100_hours = None
                    missing_baseline += 1
                else:
                    delta = (
                        number(learning.get("LEARNING_DELTA_PP_VS_D03_05"))
                        if learning_stage and learning else
                        (0.0 if learning_stage is None else None)
                    )
                    if delta is None:
                        combined_efficiency = None
                        pcs_per_100_hours = None
                        missing_learning += 1
                    else:
                        combined_efficiency = base_efficiency + delta
                        # Deliberately do not cap efficiency at 100%.
                        pcs_per_100_hours = (
                            combined_efficiency / 100 * 360000 / ie_seconds
                        )

                if learning_stage is None:
                    learning_confidence = base.get("CONFIDENCE", "")
                    learning_season = ""
                    learning_level = "BASELINE"
                    learning_style_count = ""
                    learning_observations = ""
                    learning_delta = 0.0
                elif learning:
                    learning_confidence = learning.get("CONFIDENCE", "")
                    learning_season = learning.get("REFERENCE_SEASON", "")
                    learning_level = learning.get("REFERENCE_LEVEL", "")
                    learning_style_count = learning.get("HISTORICAL_STYLE_COUNT", "")
                    learning_observations = learning.get("OBSERVATION_COUNT", "")
                    learning_delta = number(
                        learning.get("LEARNING_DELTA_PP_VS_D03_05")
                    )
                else:
                    learning_confidence = "NO_HISTORY"
                    learning_season = ""
                    learning_level = "NO_HISTORY"
                    learning_style_count = 0
                    learning_observations = 0
                    learning_delta = None

                output_rows.append({
                    "STYLE": style,
                    "TARGET_FACTORY": base.get("TARGET_FACTORY", ""),
                    "CUSTOMER": base.get("CUSTOMER", ""),
                    "CATEGORY": base.get("CATEGORY", ""),
                    "IE_SECONDS": base.get("IE_SECONDS", ""),
                    "HISTORICAL_FACTORY": historical_factory,
                    "GROUP": group,
                    "PRODUCTION_STAGE": combined_stage,
                    "CAPABILITY_BASE_STAGE": "D01-03",
                    "CAPABILITY_REFERENCE_SEASON": base.get("REFERENCE_SEASON", ""),
                    "CAPABILITY_REFERENCE_LEVEL": base.get("REFERENCE_LEVEL", ""),
                    "CAPABILITY_BASE_EFFICIENCY_PCT": (
                        round(base_efficiency, 3) if base_efficiency is not None else ""
                    ),
                    "LEARNING_REFERENCE_STAGE": learning_stage or "BASELINE",
                    "LEARNING_REFERENCE_SEASON": learning_season,
                    "LEARNING_REFERENCE_LEVEL": learning_level,
                    "LEARNING_DELTA_PP": (
                        round(learning_delta, 3) if learning_delta is not None else ""
                    ),
                    "COMBINED_EFFICIENCY_PCT": (
                        round(combined_efficiency, 3)
                        if combined_efficiency is not None else ""
                    ),
                    "EST_PCS_PER_100_LABOR_HOURS": (
                        round(pcs_per_100_hours, 2)
                        if pcs_per_100_hours is not None else ""
                    ),
                    "CAPABILITY_CONFIDENCE": base.get("CONFIDENCE", ""),
                    "LEARNING_CONFIDENCE": learning_confidence,
                    "COMBINED_CONFIDENCE": weakest_confidence(
                        base.get("CONFIDENCE", ""), learning_confidence
                    ),
                    "CAPABILITY_HISTORICAL_STYLE_COUNT": base.get(
                        "HISTORICAL_STYLE_COUNT", ""
                    ),
                    "LEARNING_HISTORICAL_STYLE_COUNT": learning_style_count,
                    "CAPABILITY_OBSERVATION_COUNT": base.get(
                        "OBSERVATION_COUNT", ""
                    ),
                    "LEARNING_OBSERVATION_COUNT": learning_observations,
                    "NOTE": (
                        "Combined efficiency = D01-03 capability baseline + "
                        "learning-curve delta versus D03-05. D01-03 uses zero "
                        "learning delta. Efficiency is not capped at 100%. "
                        "Blank estimates mean a required baseline or learning "
                        "reference is unavailable."
                    ),
                })

        fields = [
            "STYLE", "TARGET_FACTORY", "CUSTOMER", "CATEGORY", "IE_SECONDS",
            "HISTORICAL_FACTORY", "GROUP", "PRODUCTION_STAGE",
            "CAPABILITY_BASE_STAGE", "CAPABILITY_REFERENCE_SEASON",
            "CAPABILITY_REFERENCE_LEVEL", "CAPABILITY_BASE_EFFICIENCY_PCT",
            "LEARNING_REFERENCE_STAGE", "LEARNING_REFERENCE_SEASON",
            "LEARNING_REFERENCE_LEVEL", "LEARNING_DELTA_PP",
            "COMBINED_EFFICIENCY_PCT", "EST_PCS_PER_100_LABOR_HOURS",
            "CAPABILITY_CONFIDENCE", "LEARNING_CONFIDENCE",
            "COMBINED_CONFIDENCE", "CAPABILITY_HISTORICAL_STYLE_COUNT",
            "LEARNING_HISTORICAL_STYLE_COUNT", "CAPABILITY_OBSERVATION_COUNT",
            "LEARNING_OBSERVATION_COUNT", "NOTE",
        ]
        output_rows.sort(key=lambda row: (
            row["STYLE"], row["HISTORICAL_FACTORY"], row["GROUP"],
            row["PRODUCTION_STAGE"],
        ))
        write_csv(output_path, fields, output_rows)

        self.stdout.write(self.style.SUCCESS(
            "=== FA27 GROUP COMBINED PREDICTION COMPLETED ==="
        ))
        self.stdout.write(
            "CSV-only calculation; production database was not queried or changed."
        )
        self.stdout.write(f"Capability baseline combinations: {len(capability_index):,}")
        self.stdout.write(f"Learning-curve combinations: {len(learning_index):,}")
        self.stdout.write(f"Combined output rows: {len(output_rows):,}")
        self.stdout.write(f"Missing baseline rows: {missing_baseline:,}")
        self.stdout.write(f"Missing learning-reference rows: {missing_learning:,}")
        self.stdout.write(f"Output CSV: {output_path}")
