import csv
import re
from collections import defaultdict
from itertools import combinations
from pathlib import Path
from statistics import median

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


START_DATE = "2025-01-01"
MIN_VALID_DAYS_PER_STAGE = 3


def clean(value):
    return str(value or "").strip()


def norm(value):
    return clean(value).upper()


def season_rank(value):
    match = re.search(r"(HO|FA|SU|SP)(\d{2})$", norm(value))
    if not match:
        return None
    season_type, year = match.groups()
    priority = {"SP": 1, "SU": 2, "FA": 3, "HO": 4}
    return int(year), priority[season_type]


def is_undetermined_type(value):
    return norm(value) in {"", "TBA", "UNDECIDED", "未定", "未定議", "未定议"}


def split_style_refs(value):
    # Style references in the master may contain several slash/comma-separated IDs.
    return {
        norm(token)
        for token in re.split(r"[/,;|]+", clean(value))
        if norm(token)
    }


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def stage_for_day(day_number):
    if day_number <= 3:
        return "D01-03"
    if day_number <= 10:
        return "D04-10"
    if day_number <= 20:
        return "D11-20"
    return "D21+"


class Command(BaseCommand):
    help = (
        "Audit BASESTYLE and SIMILAR style relationships against historical "
        "IE performance. Read-only; no database records are changed."
    )

    def handle(self, *args, **options):
        try:
            daily_model = apps.get_model("pki", "DialyFob")
            style_model = apps.get_model("pki", "Style_fty")
        except LookupError as exc:
            raise CommandError(
                "Cannot find pki.DialyFob or pki.Style_fty."
            ) from exc

        # ------------------------------------------------------------
        # 1. Resolve the latest informative Style_fty row per FTYSTYLE.
        #    Same approved join rule as the feature dataset command.
        # ------------------------------------------------------------
        candidates = defaultdict(list)
        style_qs = style_model.objects.values(
            "season_text__name",
            "style_text",
            "customer_text__name",
            "style_type_text__name",
            "basestyle_text",
            "Similar_text",
            "series_text",
        )
        for row in style_qs.iterator(chunk_size=3000):
            style_no = norm(row.get("style_text"))
            if not style_no:
                continue
            candidates[style_no].append({
                "SEASON": clean(row.get("season_text__name")),
                "CUSTOMER": clean(row.get("customer_text__name")),
                "STYLE_TYPE": clean(row.get("style_type_text__name")),
                "BASESTYLE": clean(row.get("basestyle_text")),
                "SIMILAR": clean(row.get("Similar_text")),
                "SERIES": clean(row.get("series_text")),
            })

        features = {}
        for style_no, rows in candidates.items():
            eligible = []
            for row in rows:
                rank = season_rank(row["SEASON"])
                if rank is not None and not is_undetermined_type(row["STYLE_TYPE"]):
                    eligible.append((rank, row))
            if not eligible:
                continue

            latest_rank = max(rank for rank, _ in eligible)
            latest_rows = [row for rank, row in eligible if rank == latest_rank]
            selected = {}
            for field in ("CUSTOMER", "STYLE_TYPE", "BASESTYLE", "SIMILAR", "SERIES"):
                values = {clean(row[field]) for row in latest_rows}
                selected[field] = values.pop() if len(values) == 1 else ""

            # Do not select an arbitrary row when latest-season records conflict.
            if len(latest_rows) > 1 and any(
                len({clean(row[field]) for row in latest_rows}) > 1
                for field in ("CUSTOMER", "STYLE_TYPE", "BASESTYLE", "SIMILAR", "SERIES")
            ):
                continue

            selected["SEASON"] = clean(latest_rows[0]["SEASON"])
            features[style_no] = selected

        # ------------------------------------------------------------
        # 2. Build style relationships within each factory.
        #    BASESTYLE: exact same normalized base-family value.
        #    SIMILAR: explicit reference tokens; exact ID match only.
        # ------------------------------------------------------------
        factory_styles = defaultdict(dict)
        for style_no, feature in features.items():
            factory_styles_key = style_no
            factory_styles[factory_styles_key] = feature

        # The factory dimension comes from DailyFob; Style_fty itself is
        # deliberately not joined by factoryname_text.
        daily_qs = daily_model.objects.filter(
            prod_date__gte=START_DATE,
            qty_int__gt=0,
        ).values(
            "fty_text", "group_text", "ftystyle_text", "prod_date",
            "qty_int", "wkie_float", "wkhour_float",
        )

        # Daily grain: FACTORY + GROUP + FTYSTYLE + PROD_DATE.
        daily = defaultdict(lambda: {
            "QTY": 0.0, "IE_QTY": 0.0, "HOURS": 0.0, "SOURCE_ROWS": 0,
        })
        observed_factory_styles = defaultdict(set)
        for row in daily_qs.iterator(chunk_size=5000):
            factory = norm(row.get("fty_text"))
            group = norm(row.get("group_text"))
            style_no = norm(row.get("ftystyle_text"))
            prod_date = row.get("prod_date")
            if not all((factory, group, style_no, prod_date)):
                continue

            try:
                qty = float(row.get("qty_int") or 0)
                wie = float(row.get("wkie_float") or 0)
                hours = float(row.get("wkhour_float") or 0)
            except (TypeError, ValueError):
                continue
            if qty <= 0:
                continue

            key = (factory, group, style_no, prod_date)
            item = daily[key]
            item["QTY"] += qty
            item["SOURCE_ROWS"] += 1
            if wie > 0 and hours > 0:
                item["IE_QTY"] += qty * wie
                item["HOURS"] += hours
            observed_factory_styles[factory].add(style_no)

        # ------------------------------------------------------------
        # 3. Create production learning-stage IE profiles per style.
        #    Learning day counts every positive-QTY production date;
        #    only valid IE dates contribute to the IE numerator/denominator.
        # ------------------------------------------------------------
        curve_dates = defaultdict(list)
        for (factory, group, style_no, prod_date), item in daily.items():
            curve_dates[(factory, group, style_no)].append((prod_date, item))

        style_stage = {}
        for curve_key, date_items in curve_dates.items():
            date_items.sort(key=lambda pair: pair[0])
            stage_totals = defaultdict(lambda: {
                "IE_QTY": 0.0, "HOURS": 0.0, "QTY": 0.0,
                "VALID_DAYS": 0, "PRODUCTION_DAYS": 0,
            })
            for day_number, (_, item) in enumerate(date_items, start=1):
                stage = stage_for_day(day_number)
                total = stage_totals[stage]
                total["QTY"] += item["QTY"]
                total["PRODUCTION_DAYS"] += 1
                if item["HOURS"] > 0 and item["IE_QTY"] > 0:
                    total["IE_QTY"] += item["IE_QTY"]
                    total["HOURS"] += item["HOURS"]
                    total["VALID_DAYS"] += 1

            for stage, total in stage_totals.items():
                if total["HOURS"] <= 0:
                    continue
                style_stage[curve_key + (stage,)] = {
                    "IE_PERCENT": total["IE_QTY"] / total["HOURS"] * 100,
                    "VALID_DAYS": total["VALID_DAYS"],
                    "PRODUCTION_DAYS": total["PRODUCTION_DAYS"],
                    "QTY": total["QTY"],
                    "HOURS": total["HOURS"],
                }

        # Pair registry keyed by factory + relationship type + sorted IDs.
        pair_registry = {}
        unmatched_similar = []

        for factory, style_set in observed_factory_styles.items():
            # BASESTYLE groups: compare styles that share the same exact
            # normalized BASESTYLE_TEXT value.
            base_families = defaultdict(list)
            for style_no in sorted(style_set):
                feature = features.get(style_no)
                if not feature:
                    continue
                base_value = norm(feature.get("BASESTYLE"))
                if base_value:
                    base_families[base_value].append(style_no)

            for base_value, members in base_families.items():
                members = sorted(set(members))
                for left, right in combinations(members, 2):
                    key = (factory, "BASESTYLE", left, right)
                    pair_registry[key] = {
                        "FACTORY": factory,
                        "RELATION_TYPE": "BASESTYLE",
                        "STYLE_A": left,
                        "STYLE_B": right,
                        "REFERENCE_VALUE": base_value,
                        "CUSTOMER_A": clean(features[left].get("CUSTOMER")),
                        "CUSTOMER_B": clean(features[right].get("CUSTOMER")),
                        "CUSTOMER_MATCH": (
                            "YES" if norm(features[left].get("CUSTOMER"))
                            == norm(features[right].get("CUSTOMER")) else "NO"
                        ),
                        "MATCH_STATUS": "MATCHED",
                    }

            # SIMILAR references: only count exact factory-style ID matches.
            for source_style in sorted(style_set):
                feature = features.get(source_style)
                if not feature:
                    continue
                for target_style in split_style_refs(feature.get("SIMILAR")):
                    if target_style == source_style:
                        continue
                    if target_style not in style_set:
                        unmatched_similar.append({
                            "FACTORY": factory,
                            "SOURCE_STYLE": source_style,
                            "REFERENCE_STYLE": target_style,
                            "MATCH_STATUS": "TARGET_NOT_FOUND_IN_FACTORY_HISTORY",
                        })
                        continue

                    left, right = sorted((source_style, target_style))
                    key = (factory, "SIMILAR", left, right)
                    pair_registry[key] = {
                        "FACTORY": factory,
                        "RELATION_TYPE": "SIMILAR",
                        "STYLE_A": left,
                        "STYLE_B": right,
                        "REFERENCE_VALUE": target_style,
                        "CUSTOMER_A": clean(features[left].get("CUSTOMER")),
                        "CUSTOMER_B": clean(features[right].get("CUSTOMER")),
                        "CUSTOMER_MATCH": (
                            "YES" if norm(features[left].get("CUSTOMER"))
                            == norm(features[right].get("CUSTOMER")) else "NO"
                        ),
                        "MATCH_STATUS": "MATCHED",
                    }

        # ------------------------------------------------------------
        # 4. Compare paired styles only within the same FACTORY + GROUP
        #    and same learning stage. Require >=3 valid IE production days
        #    for each style in that stage.
        # ------------------------------------------------------------
        comparisons = []
        for pair in pair_registry.values():
            factory = pair["FACTORY"]
            style_a = pair["STYLE_A"]
            style_b = pair["STYLE_B"]

            groups_a = {
                group for fty, group, style_no in curve_dates
                if fty == factory and style_no == style_a
            }
            groups_b = {
                group for fty, group, style_no in curve_dates
                if fty == factory and style_no == style_b
            }
            common_groups = sorted(groups_a & groups_b)

            for group in common_groups:
                stages_a = {
                    key[3] for key in style_stage
                    if key[0] == factory and key[1] == group and key[2] == style_a
                }
                stages_b = {
                    key[3] for key in style_stage
                    if key[0] == factory and key[1] == group and key[2] == style_b
                }
                for stage in sorted(stages_a & stages_b):
                    a = style_stage[(factory, group, style_a, stage)]
                    b = style_stage[(factory, group, style_b, stage)]
                    if min(a["VALID_DAYS"], b["VALID_DAYS"]) < MIN_VALID_DAYS_PER_STAGE:
                        continue

                    delta = b["IE_PERCENT"] - a["IE_PERCENT"]
                    comparisons.append({
                        "FACTORY": factory,
                        "GROUP": group,
                        "RELATION_TYPE": pair["RELATION_TYPE"],
                        "STYLE_A": style_a,
                        "STYLE_B": style_b,
                        "LEARNING_STAGE": stage,
                        "CUSTOMER_MATCH": pair["CUSTOMER_MATCH"],
                        "IE_A_PERCENT": round(a["IE_PERCENT"], 3),
                        "IE_B_PERCENT": round(b["IE_PERCENT"], 3),
                        "DELTA_B_MINUS_A_PP": round(delta, 3),
                        "ABS_DELTA_PP": round(abs(delta), 3),
                        "VALID_DAYS_A": a["VALID_DAYS"],
                        "VALID_DAYS_B": b["VALID_DAYS"],
                        "QTY_A": round(a["QTY"], 1),
                        "QTY_B": round(b["QTY"], 1),
                        "HOURS_A": round(a["HOURS"], 2),
                        "HOURS_B": round(b["HOURS"], 2),
                    })

        # ------------------------------------------------------------
        # 5. Summaries by relation type and customer-match status.
        # ------------------------------------------------------------
        summary_rows = []
        relation_types = ("BASESTYLE", "SIMILAR")
        for relation in relation_types:
            relation_pairs = [
                row for row in pair_registry.values()
                if row["RELATION_TYPE"] == relation
            ]
            relation_comparisons = [
                row for row in comparisons
                if row["RELATION_TYPE"] == relation
            ]
            for customer_match in ("ALL", "YES", "NO"):
                subset = (
                    relation_comparisons if customer_match == "ALL"
                    else [
                        row for row in relation_comparisons
                        if row["CUSTOMER_MATCH"] == customer_match
                    ]
                )
                abs_values = [row["ABS_DELTA_PP"] for row in subset]
                summary_rows.append({
                    "RELATION_TYPE": relation,
                    "CUSTOMER_MATCH": customer_match,
                    "PAIR_COUNT": len(relation_pairs) if customer_match == "ALL" else len({
                        (row["FACTORY"], row["STYLE_A"], row["STYLE_B"])
                        for row in relation_pairs
                        if row["CUSTOMER_MATCH"] == customer_match
                    }),
                    "COMPARABLE_PAIR_STAGE_COUNT": len(subset),
                    "MEDIAN_ABS_IE_DIFFERENCE_PP": (
                        round(median(abs_values), 3) if abs_values else ""
                    ),
                    "WITHIN_3PP_PCT": (
                        round(sum(value <= 3 for value in abs_values) / len(abs_values) * 100, 2)
                        if abs_values else ""
                    ),
                    "WITHIN_5PP_PCT": (
                        round(sum(value <= 5 for value in abs_values) / len(abs_values) * 100, 2)
                        if abs_values else ""
                    ),
                    "WITHIN_10PP_PCT": (
                        round(sum(value <= 10 for value in abs_values) / len(abs_values) * 100, 2)
                        if abs_values else ""
                    ),
                })

        report_dir = Path(settings.BASE_DIR) / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)

        pair_path = report_dir / "dailyfob_style_similarity_pairs.csv"
        comparison_path = report_dir / "dailyfob_style_similarity_ie_comparison.csv"
        summary_path = report_dir / "dailyfob_style_similarity_summary.csv"
        unmatched_path = report_dir / "dailyfob_style_similarity_unmatched_refs.csv"

        pair_fields = [
            "FACTORY", "RELATION_TYPE", "STYLE_A", "STYLE_B",
            "REFERENCE_VALUE", "CUSTOMER_A", "CUSTOMER_B",
            "CUSTOMER_MATCH", "MATCH_STATUS",
        ]
        comparison_fields = [
            "FACTORY", "GROUP", "RELATION_TYPE", "STYLE_A", "STYLE_B",
            "LEARNING_STAGE", "CUSTOMER_MATCH", "IE_A_PERCENT",
            "IE_B_PERCENT", "DELTA_B_MINUS_A_PP", "ABS_DELTA_PP",
            "VALID_DAYS_A", "VALID_DAYS_B", "QTY_A", "QTY_B",
            "HOURS_A", "HOURS_B",
        ]
        summary_fields = [
            "RELATION_TYPE", "CUSTOMER_MATCH", "PAIR_COUNT",
            "COMPARABLE_PAIR_STAGE_COUNT", "MEDIAN_ABS_IE_DIFFERENCE_PP",
            "WITHIN_3PP_PCT", "WITHIN_5PP_PCT", "WITHIN_10PP_PCT",
        ]

        pair_rows = sorted(
            pair_registry.values(),
            key=lambda row: (
                row["FACTORY"], row["RELATION_TYPE"],
                row["STYLE_A"], row["STYLE_B"],
            ),
        )
        comparisons.sort(key=lambda row: (
            row["FACTORY"], row["GROUP"], row["RELATION_TYPE"],
            row["STYLE_A"], row["STYLE_B"], row["LEARNING_STAGE"],
        ))
        unmatched_similar.sort(key=lambda row: (
            row["FACTORY"], row["SOURCE_STYLE"], row["REFERENCE_STYLE"],
        ))

        write_csv(pair_path, pair_fields, pair_rows)
        write_csv(comparison_path, comparison_fields, comparisons)
        write_csv(summary_path, summary_fields, summary_rows)
        write_csv(
            unmatched_path,
            ["FACTORY", "SOURCE_STYLE", "REFERENCE_STYLE", "MATCH_STATUS"],
            unmatched_similar,
        )

        self.stdout.write(self.style.SUCCESS("=== STYLE SIMILARITY IE AUDIT V1 ==="))
        self.stdout.write("Read-only: no database records were changed.")
        self.stdout.write(f"Start date: {START_DATE}")
        self.stdout.write(
            "IE formula: SUM(QTY * WIE) / SUM(valid sewing hours) * 100; "
            "valid rows require WIE > 0 and sewing hours > 0."
        )
        self.stdout.write(
            f"Learning-stage comparison requires at least "
            f"{MIN_VALID_DAYS_PER_STAGE} valid production dates per style."
        )
        self.stdout.write(f"Resolved style feature records: {len(features):,}")
        self.stdout.write(f"Factory style pairs: {len(pair_rows):,}")
        self.stdout.write(f"Comparable pair-stage rows: {len(comparisons):,}")
        self.stdout.write(f"Unmatched SIMILAR references: {len(unmatched_similar):,}")
        for path in (pair_path, comparison_path, summary_path, unmatched_path):
            self.stdout.write(f"Output: {path}")
        self.stdout.write(self.style.SUCCESS("Completed."))
