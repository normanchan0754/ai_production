import csv
from collections import defaultdict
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
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def clean(value):
    return str(value or "").strip()


def num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def confidence(style_count, observations):
    if style_count >= 10 and observations >= 25:
        return "MEDIUM"
    if style_count >= 5 and observations >= 10:
        return "LOW-MEDIUM"
    return "LOW"


class Command(BaseCommand):
    help = (
        "Apply existing historical GROUP capability and learning-curve "
        "statistics to FA27 styles. Does not query production tables."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        styles = read_csv(report_dir / "FA27_Style_IE_List.csv")
        overall = read_csv(report_dir / "dailyfob_group_capability_factor_overall.csv")
        by_stage = read_csv(report_dir / "dailyfob_group_capability_factor_by_stage.csv")
        by_slice = read_csv(report_dir / "dailyfob_group_capability_factor_by_slice.csv")
        learning = read_csv(
            report_dir / "dailyfob_group_learning_curve_paired_summary_ALLHISTORY_V2.csv"
        )

        # The FA27 IE list intentionally contains one row per style.
        # TBA styles are excluded; all remaining styles are compared with
        # every historical factory/GROUP combination (A, B, C, LNN_A, etc.).
        group_keys = sorted({
            (clean(r.get("FACTORY")), clean(r.get("GROUP")))
            for r in overall
            if clean(r.get("FACTORY")) and clean(r.get("GROUP"))
        })
        if not group_keys:
            raise CommandError("No historical factory/GROUP capability rows found.")

        overall_map = {
            (clean(r["FACTORY"]), clean(r["GROUP"])): r
            for r in overall
        }
        stage_map = {
            (clean(r["FACTORY"]), clean(r["GROUP"]), clean(r["LEARNING_STAGE"])): r
            for r in by_stage
        }
        slice_map = {
            (
                clean(r["FACTORY"]), clean(r["GROUP"]),
                clean(r["CUSTOMER_TEXT"]), clean(r["CATEGORY"]),
                clean(r["LEARNING_STAGE"]),
            ): r
            for r in by_slice
        }
        learning_map = {
            (
                clean(r["FACTORY"]), clean(r["GROUP"]),
                clean(r["LEARNING_STAGE"]),
            ): r
            for r in learning
        }

        capability_rows = []
        learning_rows = []
        skipped_tba = 0
        skipped_no_ie = 0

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
                skipped_no_ie += 1
                continue

            for hist_factory, group in group_keys:
                parent = overall_map.get((hist_factory, group), {})
                for stage in CAPABILITY_STAGES:
                    specific = slice_map.get((
                        hist_factory, group, customer, category, stage
                    ))
                    group_stage = stage_map.get((hist_factory, group, stage))

                    # Use the most specific supported historical estimate.
                    # Slice rows require at least five historical styles.
                    if specific:
                        delta = num(specific.get("IE_EFFICIENCY_ADJUSTMENT_PP"))
                        if delta is None:
                            delta = num(specific.get("ADJUSTED_DELTA_IE_PP"))
                        level = "GROUP_CUSTOMER_CATEGORY_STAGE"
                        n_styles = int(num(specific.get("STYLE_COUNT")) or 0)
                        observations = int(num(specific.get("OBSERVATION_COUNT")) or 0)
                    elif group_stage:
                        delta = num(group_stage.get("IE_EFFICIENCY_ADJUSTMENT_PP"))
                        if delta is None:
                            delta = num(group_stage.get("ADJUSTED_DELTA_IE_PP"))
                        level = "GROUP_STAGE"
                        n_styles = int(num(group_stage.get("STYLE_COUNT")) or 0)
                        observations = int(num(group_stage.get("OBSERVATION_COUNT")) or 0)
                    else:
                        delta = num(parent.get("IE_EFFICIENCY_ADJUSTMENT_PP"))
                        if delta is None:
                            delta = num(parent.get("ADJUSTED_DELTA_IE_PP"))
                        level = "GROUP_OVERALL"
                        n_styles = int(num(parent.get("STYLE_COUNT")) or 0)
                        observations = int(num(parent.get("OBSERVATION_COUNT")) or 0)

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
                        "REFERENCE_LEVEL": level if delta is not None else "NO_HISTORY",
                        "HISTORICAL_STYLE_COUNT": n_styles,
                        "OBSERVATION_COUNT": observations,
                        "CONFIDENCE": confidence(n_styles, observations),
                        "NOTE": (
                            "Relative efficiency percentage-point adjustment; "
                            "not an absolute efficiency forecast."
                        ),
                    })

                # Paired learning curve is a separate statistic. Its stage
                # definitions start at D03-05, so do not relabel it as D01-03.
                for lc_stage in LEARNING_STAGES:
                    lc = learning_map.get((hist_factory, group, lc_stage))
                    if not lc:
                        continue
                    learning_rows.append({
                        "STYLE": style_name,
                        "TARGET_FACTORY": target_factory,
                        "CUSTOMER": customer,
                        "CATEGORY": category,
                        "HISTORICAL_FACTORY": hist_factory,
                        "GROUP": group,
                        "LEARNING_STAGE": lc_stage,
                        "PAIRED_STYLE_COUNT": lc.get("PAIRED_STYLE_COUNT", ""),
                        "RELATIVE_LEARNING_PP": lc.get("MEDIAN_RELATIVE_LEARNING_PP", ""),
                        "POSITIVE_STYLE_PCT": lc.get("POSITIVE_STYLE_PCT", ""),
                        "BOOTSTRAP_95CI_LOW_PP": lc.get("BOOTSTRAP_95CI_LOW_PP", ""),
                        "BOOTSTRAP_95CI_HIGH_PP": lc.get("BOOTSTRAP_95CI_HIGH_PP", ""),
                        "CONFIDENCE": confidence(
                            int(num(lc.get("PAIRED_STYLE_COUNT")) or 0),
                            int(num(lc.get("PAIRED_STYLE_COUNT")) or 0),
                        ),
                    })

        capability_fields = [
            "STYLE", "TARGET_FACTORY", "CUSTOMER", "CATEGORY",
            "IE_SECONDS", "IE_HOURS", "HISTORICAL_FACTORY", "GROUP",
            "CAPABILITY_STAGE", "CAPABILITY_ADJUSTMENT_PP", "REFERENCE_LEVEL",
            "HISTORICAL_STYLE_COUNT", "OBSERVATION_COUNT", "CONFIDENCE", "NOTE",
        ]
        learning_fields = [
            "STYLE", "TARGET_FACTORY", "CUSTOMER", "CATEGORY",
            "HISTORICAL_FACTORY", "GROUP", "LEARNING_STAGE",
            "PAIRED_STYLE_COUNT", "RELATIVE_LEARNING_PP", "POSITIVE_STYLE_PCT",
            "BOOTSTRAP_95CI_LOW_PP", "BOOTSTRAP_95CI_HIGH_PP", "CONFIDENCE",
        ]

        capability_rows.sort(key=lambda r: (
            r["STYLE"], r["HISTORICAL_FACTORY"], r["GROUP"], r["CAPABILITY_STAGE"]
        ))
        learning_rows.sort(key=lambda r: (
            r["STYLE"], r["HISTORICAL_FACTORY"], r["GROUP"], r["LEARNING_STAGE"]
        ))

        capability_path = report_dir / "FA27_GROUP_Capability_Prediction.csv"
        learning_path = report_dir / "FA27_GROUP_Learning_Curve_Prediction.csv"
        write_csv(capability_path, capability_fields, capability_rows)
        write_csv(learning_path, learning_fields, learning_rows)

        eligible_styles = len({
            r["STYLE"] for r in capability_rows
        })
        self.stdout.write(self.style.SUCCESS("=== FA27 GROUP PREDICTION COMPLETED ==="))
        self.stdout.write("Read-only CSV calculation; historical database is not queried or changed.")
        self.stdout.write(f"FA27 source styles: {len(styles):,}")
        self.stdout.write(f"Styles predicted: {eligible_styles:,}")
        self.stdout.write(f"TBA styles skipped: {skipped_tba:,}")
        self.stdout.write(f"Styles skipped (missing/invalid IE): {skipped_no_ie:,}")
        self.stdout.write(f"Historical factory/GROUP combinations: {len(group_keys):,}")
        self.stdout.write(f"Capability rows: {len(capability_rows):,}")
        self.stdout.write(f"Learning-curve rows: {len(learning_rows):,}")
        self.stdout.write("Capability values are relative percentage-point adjustments, not absolute efficiency.")
        self.stdout.write(f"Output: {capability_path}")
        self.stdout.write(f"Output: {learning_path}")
