import csv
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


CAPABILITY_STAGES = ("D01-03", "D04-10", "D11-20", "D21+")
LEARNING_STAGES = ("D03-05", "D06-10", "D11-20", "D21+")


def read_csv(path):
    if not path.exists():
        raise CommandError(f"Missing input file: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def clean(value):
    return str(value or "").strip()


def num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def count(value):
    return int(num(value) or 0)


def confidence(style_count, observations):
    if style_count >= 10 and observations >= 25:
        return "MEDIUM"
    if style_count >= 5 and observations >= 10:
        return "LOW-MEDIUM"
    return "LOW"


class Command(BaseCommand):
    help = (
        "Apply existing historical GROUP capability and learning-curve "
        "statistics to FA27 styles. Reads CSV files only; does not query "
        "or modify production database records."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"

        styles = read_csv(report_dir / "FA27_Style_IE_List.csv")
        overall = read_csv(
            report_dir / "dailyfob_group_capability_factor_overall.csv"
        )
        by_stage = read_csv(
            report_dir / "dailyfob_group_capability_factor_by_stage.csv"
        )
        by_slice = read_csv(
            report_dir / "dailyfob_group_capability_factor_by_slice.csv"
        )
        learning = read_csv(
            report_dir / "dailyfob_group_learning_curve_paired_summary_ALLHISTORY_V2.csv"
        )

        # Compare every non-TBA FA27 style with every historical factory/GROUP.
        # Do not restrict the comparison to the style's current target factory.
        group_keys = sorted({
            (clean(row.get("FACTORY")), clean(row.get("GROUP")))
            for row in overall
            if clean(row.get("FACTORY")) and clean(row.get("GROUP"))
        })
        if not group_keys:
            raise CommandError(
                "No historical factory/GROUP combinations found in "
                "dailyfob_group_capability_factor_overall.csv"
            )

        overall_map = {
            (clean(row.get("FACTORY")), clean(row.get("GROUP"))): row
            for row in overall
        }
        stage_map = {
            (
                clean(row.get("FACTORY")),
                clean(row.get("GROUP")),
                clean(row.get("LEARNING_STAGE")),
            ): row
            for row in by_stage
        }
        slice_map = {
            (
                clean(row.get("FACTORY")),
                clean(row.get("GROUP")),
                clean(row.get("CUSTOMER_TEXT")),
                clean(row.get("CATEGORY")),
                clean(row.get("LEARNING_STAGE")),
            ): row
            for row in by_slice
        }
        learning_map = {
            (
                clean(row.get("FACTORY")),
                clean(row.get("GROUP")),
                clean(row.get("LEARNING_STAGE")),
            ): row
            for row in learning
        }

        capability_rows = []
        learning_rows = []
        skipped_tba = 0
        skipped_invalid_ie = 0
        eligible_style_names = set()

        for style in styles:
            style_name = clean(style.get("style_text"))
            target_factory = clean(style.get("factory_text"))
            customer = clean(style.get("customer_text"))
            category = clean(style.get("style_type_text"))
            ie_seconds = num(style.get("ie_float"))

            if target_factory.upper() == "TBA":
                skipped_tba += 1
                continue
            if not style_name or ie_seconds is None or ie_seconds <= 0:
                skipped_invalid_ie += 1
                continue

            eligible_style_names.add(style_name)

            for hist_factory, group in group_keys:
                parent = overall_map.get((hist_factory, group), {})

                for stage in CAPABILITY_STAGES:
                    specific = slice_map.get(
                        (hist_factory, group, customer, category, stage)
                    )
                    group_stage = stage_map.get(
                        (hist_factory, group, stage)
                    )

                    # Hierarchy:
                    # customer + category + stage -> group + stage -> group overall.
                    if specific:
                        source = specific
                        level = "GROUP_CUSTOMER_CATEGORY_STAGE"
                    elif group_stage:
                        source = group_stage
                        level = "GROUP_STAGE"
                    else:
                        source = parent
                        level = "GROUP_OVERALL"

                    delta = num(source.get("IE_EFFICIENCY_ADJUSTMENT_PP"))
                    if delta is None:
                        delta = num(source.get("ADJUSTED_DELTA_IE_PP"))

                    n_styles = count(source.get("STYLE_COUNT"))
                    observations = count(source.get("OBSERVATION_COUNT"))

                    capability_rows.append({
                        "STYLE": style_name,
                        "TARGET_FACTORY": target_factory,
                        "CUSTOMER": customer,
                        "CATEGORY": category,
                        "IE_SECONDS": round(ie_seconds, 2),
                        "IE_HOURS": round(ie_seconds / 3600, 6),
                        "HISTORICAL_FACTORY": hist_factory,
                        "GROUP": group,
                        "CAPABILITY_STAGE": stage,
                        "CAPABILITY_ADJUSTMENT_PP": (
                            round(delta, 3) if delta is not None else ""
                        ),
                        "REFERENCE_LEVEL": (
                            level if delta is not None else "NO_HISTORY"
                        ),
                        "HISTORICAL_STYLE_COUNT": n_styles,
                        "OBSERVATION_COUNT": observations,
                        "CONFIDENCE": confidence(n_styles, observations),
                        "NOTE": (
                            "Relative IE-efficiency adjustment in percentage "
                            "points; not an absolute efficiency or quantity forecast."
                        ),
                    })

        # Learning curve is a GROUP-level historical reference, not a
        # style-specific prediction. Write each historical GROUP/stage once.
        # This avoids copying identical GROUP learning statistics to every FA27 style.
        for hist_factory, group in group_keys:
            for stage in LEARNING_STAGES:
                row = learning_map.get((hist_factory, group, stage))
                if not row:
                    continue

                paired_styles = count(row.get("PAIRED_STYLE_COUNT"))
                learning_rows.append({
                    "HISTORICAL_FACTORY": hist_factory,
                    "GROUP": group,
                    "LEARNING_STAGE": stage,
                    "PAIRED_STYLE_COUNT": paired_styles,
                    "RELATIVE_LEARNING_PP": row.get(
                        "MEDIAN_RELATIVE_LEARNING_PP", ""
                    ),
                    "POSITIVE_STYLE_PCT": row.get("POSITIVE_STYLE_PCT", ""),
                    "BOOTSTRAP_95CI_LOW_PP": row.get(
                        "BOOTSTRAP_95CI_LOW_PP", ""
                    ),
                    "BOOTSTRAP_95CI_HIGH_PP": row.get(
                        "BOOTSTRAP_95CI_HIGH_PP", ""
                    ),
                    "CONFIDENCE": confidence(paired_styles, paired_styles),
                    "NOTE": (
                        "Historical GROUP learning-curve reference; "
                        "not a style-specific learning-curve prediction."
                    ),
                })

        if not capability_rows:
            raise CommandError(
                "Capability result is empty. Check FA27_Style_IE_List.csv "
                "for non-TBA styles with valid positive ie_float values."
            )

        capability_fields = [
            "STYLE", "TARGET_FACTORY", "CUSTOMER", "CATEGORY",
            "IE_SECONDS", "IE_HOURS", "HISTORICAL_FACTORY", "GROUP",
            "CAPABILITY_STAGE", "CAPABILITY_ADJUSTMENT_PP", "REFERENCE_LEVEL",
            "HISTORICAL_STYLE_COUNT", "OBSERVATION_COUNT", "CONFIDENCE", "NOTE",
        ]
        learning_fields = [
            "HISTORICAL_FACTORY", "GROUP", "LEARNING_STAGE",
            "PAIRED_STYLE_COUNT", "RELATIVE_LEARNING_PP", "POSITIVE_STYLE_PCT",
            "BOOTSTRAP_95CI_LOW_PP", "BOOTSTRAP_95CI_HIGH_PP",
            "CONFIDENCE", "NOTE",
        ]

        capability_rows.sort(key=lambda row: (
            row["STYLE"],
            row["HISTORICAL_FACTORY"],
            row["GROUP"],
            row["CAPABILITY_STAGE"],
        ))
        learning_rows.sort(key=lambda row: (
            row["HISTORICAL_FACTORY"],
            row["GROUP"],
            row["LEARNING_STAGE"],
        ))

        capability_path = report_dir / "FA27_GROUP_Capability_Prediction.csv"
        learning_path = report_dir / "FA27_GROUP_Learning_Curve_Prediction.csv"

        write_csv(capability_path, capability_fields, capability_rows)
        write_csv(learning_path, learning_fields, learning_rows)

        self.stdout.write(self.style.SUCCESS(
            "=== FA27 GROUP PREDICTION COMPLETED ==="
        ))
        self.stdout.write(
            "CSV-only calculation; production database was not queried or changed."
        )
        self.stdout.write(f"FA27 source rows: {len(styles):,}")
        self.stdout.write(f"Eligible styles: {len(eligible_style_names):,}")
        self.stdout.write(f"TBA styles skipped: {skipped_tba:,}")
        self.stdout.write(f"Invalid/missing IE styles skipped: {skipped_invalid_ie:,}")
        self.stdout.write(
            f"Historical factory/GROUP combinations: {len(group_keys):,}"
        )
        self.stdout.write(f"Capability rows written: {len(capability_rows):,}")
        self.stdout.write(
            f"GROUP learning-curve reference rows written: {len(learning_rows):,}"
        )
        self.stdout.write(f"Capability CSV: {capability_path}")
        self.stdout.write(f"Learning-curve CSV: {learning_path}")
