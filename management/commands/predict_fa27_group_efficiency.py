import csv
from collections import defaultdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


CAPABILITY_STAGES = ("D01-03", "D04-10", "D11-20", "D21+")
LEARNING_STAGES = ("D03-05", "D06-10", "D11-20", "D21+")
REFERENCE_SEASON = "FA26"


def read_csv(path):
    if not path.exists():
        raise CommandError(f"Missing input file: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def clean(value):
    return str(value or "").strip()


def num(value):
    try:
        result = float(value)
        return result if result == result else None
    except (TypeError, ValueError):
        return None


def aggregate(rows, key_fields, style_field=None):
    """Weighted aggregation: SUM(IE_HOURS) / SUM(LABOR_HOURS)."""
    result = {}
    for row in rows:
        key = tuple(clean(row.get(field)) for field in key_fields)
        item = result.setdefault(key, {
            "qty": 0.0,
            "ie_hours": 0.0,
            "labor_hours": 0.0,
            "observations": 0,
            "styles": set(),
        })
        item["qty"] += num(row.get("QTY")) or 0.0
        item["ie_hours"] += num(row.get("IE_HOURS")) or 0.0
        item["labor_hours"] += num(row.get("LABOR_HOURS")) or 0.0
        item["observations"] += int(num(row.get("OBSERVATIONS")) or 0)
        if style_field:
            style = clean(row.get(style_field))
            if style:
                item["styles"].add(style)

    for item in result.values():
        item["efficiency"] = (
            item["ie_hours"] / item["labor_hours"] * 100
            if item["labor_hours"] > 0 else None
        )
    return result


def confidence(style_count, observations):
    """Confidence based on independent historical styles and observations."""
    if style_count >= 10 and observations >= 25:
        return "HIGH"
    if style_count >= 5 and observations >= 10:
        return "MEDIUM"
    if style_count >= 2 and observations >= 4:
        return "LOW-MEDIUM"
    return "LOW"


def downgrade_confidence(value):
    """ALL-season fallback is less comparable to the FA27 target season."""
    return {
        "HIGH": "MEDIUM",
        "MEDIUM": "LOW-MEDIUM",
        "LOW-MEDIUM": "LOW",
        "LOW": "LOW",
    }.get(value, value)


def build_learning_style_counts(capability_rows):
    """Count distinct historical styles by season/customer/factory/GROUP."""
    styles_by_key = defaultdict(set)
    for row in capability_rows:
        style = clean(row.get("STYLE"))
        if not style:
            continue
        key = (
            clean(row.get("SEASON")),
            clean(row.get("CUSTOMER")),
            clean(row.get("FACTORY")),
            clean(row.get("GROUP")),
        )
        styles_by_key[key].add(style)

    # Also create an all-customer count for GROUP-level learning references.
    result = {}
    for key, styles in styles_by_key.items():
        result[key] = len(styles)
        season, customer, factory, group = key
        all_customer_key = (season, "", factory, group)
        result[all_customer_key] = result.get(all_customer_key, 0) + 0
        # Union is needed because one style may appear under multiple customers.
        all_customer_styles = styles_by_key.setdefault(all_customer_key, set())
        all_customer_styles.update(styles)

    for key, styles in styles_by_key.items():
        result[key] = len(styles)
    return result


def learning_style_count(index, season, customer, factory, group):
    return index.get((season, customer, factory, group), 0)


def choose_capability_reference(index, customer, category, factory, group, stage):
    # First prefer FA26 (same season as FA27), then use all seasons.
    # Within each season, use the most relevant customer/category match.
    levels = (
        ("CUSTOMER_CATEGORY_GROUP_STAGE", customer, category),
        ("CATEGORY_GROUP_STAGE", "", category),
        ("CUSTOMER_GROUP_STAGE", customer, ""),
        ("GROUP_STAGE", "", ""),
    )
    for season in (REFERENCE_SEASON, "ALL"):
        for level, match_customer, match_category in levels:
            key = (season, match_customer, factory, group, match_category, stage)
            row = index.get(key)
            if row and row["efficiency"] is not None:
                return row, level, season
    return None, "NO_HISTORY", ""


def choose_learning_reference(index, customer, factory, group, stage):
    for season in (REFERENCE_SEASON, "ALL"):
        for level, match_customer in (
            ("CUSTOMER_GROUP_STAGE", customer),
            ("GROUP_STAGE", ""),
        ):
            key = (season, match_customer, factory, group, stage)
            row = index.get(key)
            if row and row["efficiency"] is not None:
                return row, level, season
    return None, "NO_HISTORY", ""


class Command(BaseCommand):
    help = (
        "Predict FA27 style/GROUP efficiency using seasonal customer and "
        "learning-curve CSV reports. Reads CSV only; does not query or modify "
        "the production database."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        styles = read_csv(report_dir / "FA27_Style_IE_List.csv")
        capability_source = read_csv(
            report_dir / "Season_Group_Style_Capability.csv"
        )
        learning_source = read_csv(
            report_dir / "Season_Group_Learning_Curve.csv"
        )

        required_cap = {
            "SEASON", "CUSTOMER", "FACTORY", "GROUP", "STYLE",
            "STYLE_TYPE", "STAGE", "QTY", "IE_HOURS", "LABOR_HOURS",
            "OBSERVATIONS",
        }
        if capability_source and not required_cap.issubset(capability_source[0]):
            missing = sorted(required_cap - set(capability_source[0]))
            raise CommandError(
                "Season_Group_Style_Capability.csv missing columns: "
                + ", ".join(missing)
            )

        required_learning = {
            "SEASON", "CUSTOMER", "FACTORY", "GROUP", "LEARNING_STAGE",
            "QTY", "IE_HOURS", "LABOR_HOURS", "OBSERVATIONS",
        }
        if learning_source and not required_learning.issubset(learning_source[0]):
            missing = sorted(required_learning - set(learning_source[0]))
            raise CommandError(
                "Season_Group_Learning_Curve.csv missing columns: "
                + ", ".join(missing)
            )

        capability_rows_all = capability_source + [
            dict(row, SEASON="ALL") for row in capability_source
        ]
        learning_rows_all = learning_source + [
            dict(row, SEASON="ALL") for row in learning_source
        ]

        capability_index = aggregate(
            capability_rows_all,
            ("SEASON", "CUSTOMER", "FACTORY", "GROUP", "STYLE_TYPE", "STAGE"),
            style_field="STYLE",
        )
        # Build fallback aggregates from the same source rows. Empty customer
        # means all customers; empty category means all style categories.
        for fields in (
            ("SEASON", "FACTORY", "GROUP", "STYLE_TYPE", "STAGE"),
            ("SEASON", "CUSTOMER", "FACTORY", "GROUP", "STAGE"),
            ("SEASON", "FACTORY", "GROUP", "STAGE"),
        ):
            partial = aggregate(capability_rows_all, fields, style_field="STYLE")
            for key, value in partial.items():
                if len(fields) == 5 and fields[1] == "FACTORY":
                    full_key = (key[0], "", key[1], key[2], key[3], key[4])
                elif len(fields) == 5:
                    full_key = (key[0], key[1], key[2], key[3], "", key[4])
                else:
                    full_key = (key[0], "", key[1], key[2], "", key[3])
                capability_index[full_key] = value

        learning_index = aggregate(
            learning_rows_all,
            ("SEASON", "CUSTOMER", "FACTORY", "GROUP", "LEARNING_STAGE"),
        )
        learning_style_counts = build_learning_style_counts(
            capability_rows_all
        )
        learning_all_customers = aggregate(
            learning_rows_all,
            ("SEASON", "FACTORY", "GROUP", "LEARNING_STAGE"),
        )
        for key, value in learning_all_customers.items():
            learning_index[(key[0], "", key[1], key[2], key[3])] = value

        group_keys = sorted({
            (clean(row.get("FACTORY")), clean(row.get("GROUP")))
            for row in capability_source
            if clean(row.get("FACTORY")) and clean(row.get("GROUP"))
        })
        if not group_keys:
            raise CommandError(
                "No historical factory/GROUP combinations found in "
                "Season_Group_Style_Capability.csv"
            )

        capability_rows = []
        learning_rows = []
        eligible_styles = set()
        skipped_tba = 0
        skipped_invalid_ie = 0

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

            eligible_styles.add(style_name)
            pcs_per_100_labor_hours = None

            for hist_factory, group in group_keys:
                for stage in CAPABILITY_STAGES:
                    ref, level, ref_season = choose_capability_reference(
                        capability_index, customer, category,
                        hist_factory, group, stage,
                    )
                    efficiency = ref["efficiency"] if ref else None
                    if efficiency is not None:
                        pcs_per_100_labor_hours = (
                            efficiency / 100 * 360000 / ie_seconds
                        )
                    capability_rows.append({
                        "STYLE": style_name,
                        "TARGET_FACTORY": target_factory,
                        "CUSTOMER": customer,
                        "CATEGORY": category,
                        "IE_SECONDS": round(ie_seconds, 2),
                        "HISTORICAL_FACTORY": hist_factory,
                        "GROUP": group,
                        "CAPABILITY_STAGE": stage,
                        "REFERENCE_SEASON": ref_season,
                        "REFERENCE_LEVEL": level,
                        "REFERENCE_EFFICIENCY_PCT": (
                            round(efficiency, 3) if efficiency is not None else ""
                        ),
                        "EST_PCS_PER_100_LABOR_HOURS": (
                            round(efficiency / 100 * 360000 / ie_seconds, 2)
                            if efficiency is not None else ""
                        ),
                        "HISTORICAL_STYLE_COUNT": (
                            len(ref["styles"]) if ref else 0
                        ),
                        "OBSERVATION_COUNT": (
                            ref["observations"] if ref else 0
                        ),
                        "HISTORICAL_QTY": round(ref["qty"], 2) if ref else 0,
                        "CONFIDENCE": (
                            downgrade_confidence(
                                confidence(
                                    len(ref["styles"]), ref["observations"]
                                )
                            )
                            if ref and ref_season == "ALL"
                            else (
                                confidence(
                                    len(ref["styles"]), ref["observations"]
                                )
                                if ref else "NO_HISTORY"
                            )
                        ),
                        "NOTE": (
                            "Weighted historical efficiency = SUM(IE_HOURS) / "
                            "SUM(LABOR_HOURS) * 100. PCS estimate assumes the "
                            "FA27 IE_SECONDS supplied in the style list."
                        ),
                    })

                # Learning curve by stage, matched to customer where possible.
                learning_refs = {}
                for stage in LEARNING_STAGES:
                    ref, level, ref_season = choose_learning_reference(
                        learning_index, customer, hist_factory, group, stage
                    )
                    learning_refs[stage] = (ref, level, ref_season)

                base_ref, base_level, base_season = learning_refs["D03-05"]
                base_eff = base_ref["efficiency"] if base_ref else None

                for stage in LEARNING_STAGES:
                    ref, level, ref_season = learning_refs[stage]
                    eff = ref["efficiency"] if ref else None
                    learning_rows.append({
                        "STYLE": style_name,
                        "CUSTOMER": customer,
                        "CATEGORY": category,
                        "HISTORICAL_FACTORY": hist_factory,
                        "GROUP": group,
                        "LEARNING_STAGE": stage,
                        "REFERENCE_SEASON": ref_season,
                        "REFERENCE_LEVEL": level,
                        "REFERENCE_EFFICIENCY_PCT": (
                            round(eff, 3) if eff is not None else ""
                        ),
                        "LEARNING_DELTA_PP_VS_D03_05": (
                            round(eff - base_eff, 3)
                            if eff is not None and base_eff is not None else ""
                        ),
                        "HISTORICAL_QTY": round(ref["qty"], 2) if ref else 0,
                        "HISTORICAL_STYLE_COUNT": (
                            learning_style_count(
                                learning_style_counts, ref_season,
                                customer if level == "CUSTOMER_GROUP_STAGE" else "",
                                hist_factory, group,
                            )
                            if ref else 0
                        ),
                        "OBSERVATION_COUNT": ref["observations"] if ref else 0,
                        "CONFIDENCE": (
                            downgrade_confidence(
                                confidence(
                                    learning_style_count(
                                        learning_style_counts, ref_season,
                                        customer if level == "CUSTOMER_GROUP_STAGE" else "",
                                        hist_factory, group,
                                    ),
                                    ref["observations"],
                                )
                            )
                            if ref and ref_season == "ALL"
                            else (
                                confidence(
                                    learning_style_count(
                                        learning_style_counts, ref_season,
                                        customer if level == "CUSTOMER_GROUP_STAGE" else "",
                                        hist_factory, group,
                                    ),
                                    ref["observations"],
                                )
                                if ref else "NO_HISTORY"
                            )
                        ),
                        "NOTE": (
                            "Historical GROUP learning reference; stage deltas "
                            "are relative to D03-05 and are not a guarantee for "
                            "an individual style."
                        ),
                    })

        if not capability_rows:
            raise CommandError(
                "No FA27 styles qualified. Check target factory and positive IE."
            )

        capability_fields = [
            "STYLE", "TARGET_FACTORY", "CUSTOMER", "CATEGORY", "IE_SECONDS",
            "HISTORICAL_FACTORY", "GROUP", "CAPABILITY_STAGE",
            "REFERENCE_SEASON", "REFERENCE_LEVEL", "REFERENCE_EFFICIENCY_PCT",
            "EST_PCS_PER_100_LABOR_HOURS", "HISTORICAL_STYLE_COUNT",
            "OBSERVATION_COUNT", "HISTORICAL_QTY", "CONFIDENCE", "NOTE",
        ]
        learning_fields = [
            "STYLE", "CUSTOMER", "CATEGORY", "HISTORICAL_FACTORY", "GROUP",
            "LEARNING_STAGE", "REFERENCE_SEASON", "REFERENCE_LEVEL",
            "REFERENCE_EFFICIENCY_PCT", "LEARNING_DELTA_PP_VS_D03_05",
            "HISTORICAL_QTY", "HISTORICAL_STYLE_COUNT",
            "OBSERVATION_COUNT", "CONFIDENCE", "NOTE",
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

        self.stdout.write(self.style.SUCCESS(
            "=== FA27 SEASONAL GROUP PREDICTION COMPLETED ==="
        ))
        self.stdout.write(
            "CSV-only calculation; production database was not queried or changed."
        )
        self.stdout.write("Reference season priority: FA26, then all available seasons.")
        self.stdout.write(f"FA27 source rows: {len(styles):,}")
        self.stdout.write(f"Eligible styles: {len(eligible_styles):,}")
        self.stdout.write(f"TBA styles skipped: {skipped_tba:,}")
        self.stdout.write(f"Invalid/missing IE styles skipped: {skipped_invalid_ie:,}")
        self.stdout.write(f"Historical factory/GROUP combinations: {len(group_keys):,}")
        self.stdout.write(f"Capability rows written: {len(capability_rows):,}")
        self.stdout.write(f"Learning-curve rows written: {len(learning_rows):,}")
        self.stdout.write(f"Capability CSV: {capability_path}")
        self.stdout.write(f"Learning-curve CSV: {learning_path}")
