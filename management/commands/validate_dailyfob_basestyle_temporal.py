import csv
import random
import re
from collections import defaultdict
from pathlib import Path
from statistics import mean, median

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


START_DATE = "2025-01-01"
STAGES = ("D01-03", "D04-10", "D11-20", "D21+")
MIN_VALID_DAYS_PER_STAGE = 3
DEFAULT_MIN_FAMILY_PEERS = 2
DEFAULT_MIN_GROUP_PEERS = 5
DEFAULT_BOOTSTRAP_ITERATIONS = 1000
DEFAULT_RANDOM_SEED = 20261109
FEATURE_FIELDS = (
    "CUSTOMER",
    "STYLE_TYPE",
    "BASESTYLE",
    "SIMILAR",
    "SERIES",
)


def clean(value):
    return str(value or "").strip()


def norm(value):
    return clean(value).upper()


def number(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if result != result or abs(result) == float("inf"):
        return None
    return result


def season_rank(value):
    match = re.search(r"(HO|FA|SU|SP)(\d{2})$", norm(value))
    if not match:
        return None
    season_type, year = match.groups()
    priority = {"SP": 1, "SU": 2, "FA": 3, "HO": 4}
    return int(year), priority[season_type]


def is_undetermined_type(value):
    return norm(value) in {
        "", "TBA", "UNDECIDED", "未定", "未定議", "未定议"
    }


def valid_reference(value):
    return norm(value) not in {
        "", "(空白)", "（空白）", "NONE", "NULL", "N/A", "NAN"
    }


def stage_for_day(day_number):
    if day_number <= 3:
        return "D01-03"
    if day_number <= 10:
        return "D04-10"
    if day_number <= 20:
        return "D11-20"
    return "D21+"


def quarter_for_date(value):
    return f"{value.year}-Q{((value.month - 1) // 3) + 1}"


def percentile(values, probability):
    if not values:
        return ""
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * probability
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def latest_style_features(style_model):
    """Use the approved latest-informative-season Style_fty mapping."""
    candidates = defaultdict(list)
    queryset = style_model.objects.values(
        "season_text__name",
        "style_text",
        "customer_text__name",
        "style_type_text__name",
        "basestyle_text",
        "Similar_text",
        "series_text",
    )

    for row in queryset.iterator(chunk_size=3000):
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
    ambiguous_count = 0
    no_informative_season_count = 0

    for style_no, rows in candidates.items():
        eligible = []
        for row in rows:
            rank = season_rank(row["SEASON"])
            if rank is not None and not is_undetermined_type(row["STYLE_TYPE"]):
                eligible.append((rank, row))

        if not eligible:
            no_informative_season_count += 1
            continue

        latest_rank = max(rank for rank, _ in eligible)
        latest_rows = [row for rank, row in eligible if rank == latest_rank]

        if len(latest_rows) > 1 and any(
            len({clean(row[field]) for row in latest_rows}) > 1
            for field in FEATURE_FIELDS
        ):
            ambiguous_count += 1
            continue

        selected = {
            field: clean(latest_rows[0][field])
            for field in FEATURE_FIELDS
        }
        selected["SEASON"] = clean(latest_rows[0]["SEASON"])
        features[style_no] = selected

    return features, ambiguous_count, no_informative_season_count


def stage_profile(date_items, cutoff=None):
    """
    Calculate a style's stage IE from production dates strictly before cutoff.
    Learning-day sequence is based only on the records available by cutoff.
    """
    totals = defaultdict(lambda: {
        "IE_NUMERATOR": 0.0,
        "HOURS": 0.0,
        "VALID_DAYS": 0,
        "PRODUCTION_DAYS": 0,
        "LATEST_DATE": None,
    })

    for learning_day, (prod_date, item) in enumerate(date_items, start=1):
        if cutoff is not None and prod_date >= cutoff:
            break

        stage = stage_for_day(learning_day)
        total = totals[stage]
        total["PRODUCTION_DAYS"] += 1
        total["LATEST_DATE"] = prod_date

        if item["HOURS"] > 0 and item["IE_NUMERATOR"] > 0:
            total["IE_NUMERATOR"] += item["IE_NUMERATOR"]
            total["HOURS"] += item["HOURS"]
            total["VALID_DAYS"] += 1

    profile = {}
    for stage, total in totals.items():
        if (
            total["VALID_DAYS"] < MIN_VALID_DAYS_PER_STAGE
            or total["HOURS"] <= 0
        ):
            continue
        profile[stage] = {
            "IE_PERCENT": total["IE_NUMERATOR"] / total["HOURS"] * 100,
            "VALID_DAYS": total["VALID_DAYS"],
            "PRODUCTION_DAYS": total["PRODUCTION_DAYS"],
            "LATEST_DATE": total["LATEST_DATE"],
        }
    return profile


def bootstrap_improvement(rows, iterations, seed):
    # Keep all GROUP and learning-stage records for a Factory + STYLE together.
    by_cluster = defaultdict(list)
    for row in rows:
        cluster = (row["FACTORY"], row["TARGET_STYLE"])
        by_cluster[cluster].append(
            row["GROUP_ABS_ERROR_PP"] - row["FAMILY_ABS_ERROR_PP"]
        )

    cluster_values = {
        cluster: mean(values)
        for cluster, values in by_cluster.items()
        if values
    }
    clusters = sorted(cluster_values)
    if len(clusters) < 2 or iterations <= 0:
        return "", "", len(clusters)

    rng = random.Random(seed)
    bootstrap_values = []
    for _ in range(iterations):
        sample = [rng.choice(clusters) for _ in range(len(clusters))]
        bootstrap_values.append(
            mean(cluster_values[cluster] for cluster in sample)
        )

    return (
        round(percentile(bootstrap_values, 0.025), 4),
        round(percentile(bootstrap_values, 0.975), 4),
        len(clusters),
    )


def summarize(rows, iterations, seed):
    if not rows:
        return {
            "PREDICTION_COUNT": 0,
            "TARGET_FACTORY_STYLE_COUNT": 0,
            "FAMILY_COUNT": 0,
            "FAMILY_MAE_PP": "",
            "GROUP_BASELINE_MAE_PP": "",
            "MAE_IMPROVEMENT_PP": "",
            "MAE_IMPROVEMENT_PCT": "",
            "STYLE_BALANCED_FAMILY_MAE_PP": "",
            "STYLE_BALANCED_GROUP_MAE_PP": "",
            "STYLE_BALANCED_MAE_IMPROVEMENT_PP": "",
            "BOOTSTRAP_95CI_LOW_PP": "",
            "BOOTSTRAP_95CI_HIGH_PP": "",
            "BOOTSTRAP_STYLE_CLUSTERS": 0,
            "IMPROVEMENT_SIGNAL": "NO_PREDICTIONS",
            "FAMILY_BEATS_GROUP_PCT": "",
            "MEDIAN_FAMILY_PEER_COUNT": "",
            "MEDIAN_GROUP_PEER_COUNT": "",
        }

    family_mae = mean(row["FAMILY_ABS_ERROR_PP"] for row in rows)
    group_mae = mean(row["GROUP_ABS_ERROR_PP"] for row in rows)
    improvement = group_mae - family_mae

    by_cluster = defaultdict(lambda: {
        "family": [],
        "group": [],
        "improvement": [],
    })
    for row in rows:
        cluster = (row["FACTORY"], row["TARGET_STYLE"])
        item = by_cluster[cluster]
        item["family"].append(row["FAMILY_ABS_ERROR_PP"])
        item["group"].append(row["GROUP_ABS_ERROR_PP"])
        item["improvement"].append(
            row["GROUP_ABS_ERROR_PP"] - row["FAMILY_ABS_ERROR_PP"]
        )

    cluster_family_mae = {
        key: mean(value["family"]) for key, value in by_cluster.items()
    }
    cluster_group_mae = {
        key: mean(value["group"]) for key, value in by_cluster.items()
    }
    style_family_mae = mean(cluster_family_mae.values())
    style_group_mae = mean(cluster_group_mae.values())
    style_improvement = style_group_mae - style_family_mae

    ci_low, ci_high, cluster_count = bootstrap_improvement(
        rows, iterations, seed
    )
    if ci_low == "" or ci_high == "":
        signal = "INSUFFICIENT_STYLE_CLUSTERS"
    elif ci_low > 0:
        signal = "FAMILY_BETTER"
    elif ci_high < 0:
        signal = "FAMILY_WORSE"
    else:
        signal = "UNCERTAIN_CI_CROSSES_ZERO"

    return {
        "PREDICTION_COUNT": len(rows),
        "TARGET_FACTORY_STYLE_COUNT": len(by_cluster),
        "FAMILY_COUNT": len({
            (
                row["FACTORY"],
                row["GROUP"],
                row["BASESTYLE"],
                row["CUSTOMER"],
            )
            for row in rows
        }),
        "FAMILY_MAE_PP": round(family_mae, 4),
        "GROUP_BASELINE_MAE_PP": round(group_mae, 4),
        "MAE_IMPROVEMENT_PP": round(improvement, 4),
        "MAE_IMPROVEMENT_PCT": (
            round(improvement / group_mae * 100, 2) if group_mae else ""
        ),
        "STYLE_BALANCED_FAMILY_MAE_PP": round(style_family_mae, 4),
        "STYLE_BALANCED_GROUP_MAE_PP": round(style_group_mae, 4),
        "STYLE_BALANCED_MAE_IMPROVEMENT_PP": round(style_improvement, 4),
        "BOOTSTRAP_95CI_LOW_PP": ci_low,
        "BOOTSTRAP_95CI_HIGH_PP": ci_high,
        "BOOTSTRAP_STYLE_CLUSTERS": cluster_count,
        "IMPROVEMENT_SIGNAL": signal,
        "FAMILY_BEATS_GROUP_PCT": round(
            sum(
                row["FAMILY_ABS_ERROR_PP"] < row["GROUP_ABS_ERROR_PP"]
                for row in rows
            ) / len(rows) * 100,
            2,
        ),
        "MEDIAN_FAMILY_PEER_COUNT": round(
            median(row["FAMILY_PEER_COUNT"] for row in rows), 2
        ),
        "MEDIAN_GROUP_PEER_COUNT": round(
            median(row["GROUP_PEER_COUNT"] for row in rows), 2
        ),
    }


class Command(BaseCommand):
    help = (
        "Forward-in-time BASESTYLE validation. All peer IE values are cut off "
        "strictly before each target curve's first production date. Read-only."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--min-family-peers",
            type=int,
            default=DEFAULT_MIN_FAMILY_PEERS,
            help="Minimum prior BASESTYLE peers required (default: 2).",
        )
        parser.add_argument(
            "--min-group-peers",
            type=int,
            default=DEFAULT_MIN_GROUP_PEERS,
            help="Minimum prior GROUP peers required (default: 5).",
        )
        parser.add_argument(
            "--bootstrap-iterations",
            type=int,
            default=DEFAULT_BOOTSTRAP_ITERATIONS,
            help="STYLE-cluster bootstrap iterations (default: 1000).",
        )
        parser.add_argument(
            "--random-seed",
            type=int,
            default=DEFAULT_RANDOM_SEED,
            help="Deterministic bootstrap seed.",
        )

    def handle(self, *args, **options):
        min_family_peers = options["min_family_peers"]
        min_group_peers = options["min_group_peers"]
        bootstrap_iterations = options["bootstrap_iterations"]
        random_seed = options["random_seed"]

        if min_family_peers < 1:
            raise CommandError("--min-family-peers must be at least 1.")
        if min_group_peers < 1:
            raise CommandError("--min-group-peers must be at least 1.")
        if bootstrap_iterations < 0:
            raise CommandError("--bootstrap-iterations cannot be negative.")

        try:
            daily_model = apps.get_model("pki", "DialyFob")
            style_model = apps.get_model("pki", "Style_fty")
        except LookupError as exc:
            raise CommandError(
                "Cannot find pki.DialyFob or pki.Style_fty."
            ) from exc

        report_dir = Path(settings.BASE_DIR) / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)

        # ------------------------------------------------------------
        # 1. Resolve BASESTYLE / CUSTOMER using the same Style_fty rule
        #    as the V1 and V3.1 validation commands.
        # ------------------------------------------------------------
        features, ambiguous_master_styles, no_informative_season = (
            latest_style_features(style_model)
        )

        # ------------------------------------------------------------
        # 2. Read all positive-QTY production history, not only 2025+.
        #    This lets older peer styles retain their true learning-day
        #    sequence when predicting styles first produced from 2025 onward.
        # ------------------------------------------------------------
        queryset = daily_model.objects.filter(
            qty_int__gt=0,
            prod_date__isnull=False,
        ).values(
            "fty_text",
            "group_text",
            "ftystyle_text",
            "prod_date",
            "qty_int",
            "wkie_float",
            "wkhour_float",
        ).order_by("prod_date")

        daily = defaultdict(lambda: {
            "IE_NUMERATOR": 0.0,
            "HOURS": 0.0,
            "SOURCE_ROWS": 0,
            "QTY": 0.0,
        })
        source_rows = 0
        invalid_ie_source_rows = 0
        blank_dimension_rows = 0

        for row in queryset.iterator(chunk_size=5000):
            source_rows += 1
            factory = norm(row.get("fty_text"))
            group = norm(row.get("group_text"))
            style = norm(row.get("ftystyle_text"))
            prod_date = row.get("prod_date")

            if not factory or not group or not style or not prod_date:
                blank_dimension_rows += 1
                continue

            qty = number(row.get("qty_int")) or 0.0
            wie = number(row.get("wkie_float")) or 0.0
            hours = number(row.get("wkhour_float")) or 0.0
            if qty <= 0:
                continue

            item = daily[(factory, group, style, prod_date)]
            item["QTY"] += qty
            item["SOURCE_ROWS"] += 1

            if wie > 0 and hours > 0:
                item["IE_NUMERATOR"] += qty * wie
                item["HOURS"] += hours
            else:
                invalid_ie_source_rows += 1

        curves = defaultdict(list)
        curves_by_group = defaultdict(dict)
        factory_styles = defaultdict(set)

        for (factory, group, style, prod_date), item in daily.items():
            curves[(factory, group, style)].append((prod_date, item))
            factory_styles[factory].add(style)

        for curve_key, date_items in curves.items():
            date_items.sort(key=lambda value: value[0])
            factory, group, style = curve_key
            curves_by_group[(factory, group)][style] = date_items

        # ------------------------------------------------------------
        # 3. Build same-factory BASESTYLE families, split by CUSTOMER.
        #    This prevents two different customers sharing a BASESTYLE
        #    text from transferring IE to one another.
        # ------------------------------------------------------------
        family_members = defaultdict(set)
        missing_feature_styles = 0
        missing_basestyle_styles = 0

        for factory, style_set in factory_styles.items():
            for style in style_set:
                feature = features.get(style)
                if not feature:
                    missing_feature_styles += 1
                    continue
                base_value = norm(feature.get("BASESTYLE"))
                if not valid_reference(base_value):
                    missing_basestyle_styles += 1
                    continue

                customer = norm(feature.get("CUSTOMER"))
                family_members[(factory, base_value, customer)].add(style)

        eligible_families = {
            key: members
            for key, members in family_members.items()
            if len(members) >= 2
        }
        family_lookup = defaultdict(list)
        for family_key, members in eligible_families.items():
            factory, base_value, customer = family_key
            for style in members:
                family_lookup[(factory, style)].append(family_key)

        # Do not guess if the same factory/style is assigned to conflicting
        # BASESTYLE + CUSTOMER families in the selected master data.
        ambiguous_family_styles = {
            key for key, values in family_lookup.items() if len(values) > 1
        }

        # ------------------------------------------------------------
        # 4. For each target curve that first appears from 2025 onward,
        #    predict each eligible stage from peer history strictly before
        #    the target's first production date.
        # ------------------------------------------------------------
        prediction_rows = []
        exclusion_counts = defaultdict(int)
        summary_buckets = defaultdict(list)
        coverage_buckets = defaultdict(lambda: {
            "TARGET_CURVES": 0,
            "TARGET_CURVES_WITH_ELIGIBLE_ACTUAL_STAGE": 0,
            "FAMILY_PEER_COVERAGE": 0,
            "GROUP_PEER_COVERAGE": 0,
            "PREDICTION_COUNT": 0,
            "TARGET_STYLES": set(),
        })

        target_curve_count = 0
        target_curve_with_features = 0
        target_first_dates = []

        for (factory, group, target_style), target_dates in sorted(curves.items()):
            target_start_date = target_dates[0][0]
            if target_start_date.strftime("%Y-%m-%d") < START_DATE:
                continue

            target_curve_count += 1
            target_first_dates.append(target_start_date)
            quarter = quarter_for_date(target_start_date)
            actual_profile = stage_profile(target_dates)

            # Coverage denominators include every target curve in the cohort,
            # including styles without a usable BASESTYLE family.
            for stage in STAGES:
                coverage = coverage_buckets[(quarter, stage)]
                coverage["TARGET_CURVES"] += 1
                if stage in actual_profile:
                    coverage["TARGET_CURVES_WITH_ELIGIBLE_ACTUAL_STAGE"] += 1

            memberships = family_lookup.get((factory, target_style), [])
            if len(memberships) != 1 or (factory, target_style) in ambiguous_family_styles:
                exclusion_counts["TARGET_NO_UNAMBIGUOUS_BASESTYLE_FAMILY"] += 1
                continue

            family_key = memberships[0]
            _, base_value, customer = family_key
            feature = features.get(target_style, {})
            target_curve_with_features += 1

            group_styles = curves_by_group.get((factory, group), {})
            family_styles = eligible_families[family_key]

            peer_profile_cache = {}
            for stage in STAGES:
                coverage_key = (quarter, stage)
                coverage = coverage_buckets[coverage_key]
                if stage not in actual_profile:
                    continue

                def get_prior_profile(peer_style):
                    cache_key = peer_style
                    if cache_key not in peer_profile_cache:
                        peer_dates = group_styles.get(peer_style, [])
                        peer_profile_cache[cache_key] = (
                            stage_profile(peer_dates, cutoff=target_start_date)
                            if peer_dates else {}
                        )
                    return peer_profile_cache[cache_key]

                family_peer_profiles = {}
                for peer_style in family_styles:
                    if peer_style == target_style:
                        continue
                    profile = get_prior_profile(peer_style)
                    if stage in profile:
                        family_peer_profiles[peer_style] = profile[stage]

                group_peer_profiles = {}
                for peer_style in group_styles:
                    if peer_style == target_style:
                        continue
                    profile = get_prior_profile(peer_style)
                    if stage in profile:
                        group_peer_profiles[peer_style] = profile[stage]

                if len(family_peer_profiles) >= min_family_peers:
                    coverage["FAMILY_PEER_COVERAGE"] += 1
                else:
                    exclusion_counts["FAMILY_PRIOR_PEERS_BELOW_MIN"] += 1

                if len(group_peer_profiles) >= min_group_peers:
                    coverage["GROUP_PEER_COVERAGE"] += 1
                else:
                    exclusion_counts["GROUP_PRIOR_PEERS_BELOW_MIN"] += 1

                if (
                    len(family_peer_profiles) < min_family_peers
                    or len(group_peer_profiles) < min_group_peers
                ):
                    continue

                family_prediction = median(
                    item["IE_PERCENT"]
                    for item in family_peer_profiles.values()
                )
                group_prediction = median(
                    item["IE_PERCENT"]
                    for item in group_peer_profiles.values()
                )
                actual_ie = actual_profile[stage]["IE_PERCENT"]
                family_error = abs(actual_ie - family_prediction)
                group_error = abs(actual_ie - group_prediction)

                latest_family_date = max(
                    item["LATEST_DATE"]
                    for item in family_peer_profiles.values()
                )
                latest_group_date = max(
                    item["LATEST_DATE"]
                    for item in group_peer_profiles.values()
                )

                # Defensive invariant: no peer production data on/after
                # the target launch date can enter either prediction.
                if (
                    latest_family_date >= target_start_date
                    or latest_group_date >= target_start_date
                ):
                    raise CommandError(
                        "Look-ahead check failed: peer production date is not "
                        "strictly earlier than target first production date."
                    )

                record = {
                    "FACTORY": factory,
                    "GROUP": group,
                    "TARGET_STYLE": target_style,
                    "BASESTYLE": base_value,
                    "CUSTOMER": customer,
                    "MASTER_SEASON": feature.get("SEASON", ""),
                    "TARGET_FIRST_PROD_DATE": target_start_date.isoformat(),
                    "TARGET_START_QUARTER": quarter,
                    "LEARNING_STAGE": stage,
                    "ACTUAL_IE_PERCENT": round(actual_ie, 4),
                    "TARGET_VALID_DAYS": actual_profile[stage]["VALID_DAYS"],
                    "FAMILY_PEER_COUNT": len(family_peer_profiles),
                    "FAMILY_PREDICTED_IE_PERCENT": round(family_prediction, 4),
                    "FAMILY_ABS_ERROR_PP": round(family_error, 4),
                    "FAMILY_LATEST_HISTORY_DATE": latest_family_date.isoformat(),
                    "GROUP_PEER_COUNT": len(group_peer_profiles),
                    "GROUP_PREDICTED_IE_PERCENT": round(group_prediction, 4),
                    "GROUP_ABS_ERROR_PP": round(group_error, 4),
                    "GROUP_LATEST_HISTORY_DATE": latest_group_date.isoformat(),
                    "MAE_IMPROVEMENT_PP": round(group_error - family_error, 4),
                    "NO_LOOKAHEAD_CHECK": "PASS",
                    "FAMILY_BEATS_GROUP": (
                        "YES" if family_error < group_error
                        else "TIE" if family_error == group_error
                        else "NO"
                    ),
                }
                prediction_rows.append(record)
                summary_buckets[(stage, "ALL")].append(record)
                summary_buckets[("ALL", "ALL")].append(record)
                summary_buckets[(stage, quarter)].append(record)
                summary_buckets[("ALL", quarter)].append(record)

                coverage["PREDICTION_COUNT"] += 1
                coverage["TARGET_STYLES"].add((factory, target_style))

        # ------------------------------------------------------------
        # 5. Build summary rows by stage and by target launch quarter.
        #    Bootstrap clusters are FACTORY + TARGET_STYLE.
        # ------------------------------------------------------------
        summary_rows = []
        report_periods = sorted({
            period
            for _, period in summary_buckets
            if period != "ALL"
        })
        summary_groups = [("ALL", "ALL")]
        summary_groups.extend((stage, "ALL") for stage in STAGES)
        summary_groups.extend(("ALL", period) for period in report_periods)
        summary_groups.extend(
            (stage, period)
            for period in report_periods
            for stage in STAGES
        )

        for stage, period in summary_groups:
            rows = summary_buckets[(stage, period)]
            stats = summarize(rows, bootstrap_iterations, random_seed)
            summary_rows.append({
                "LEARNING_STAGE": stage,
                "TARGET_START_QUARTER": period,
                **stats,
            })

        # ------------------------------------------------------------
        # 6. Coverage and source audit.
        # ------------------------------------------------------------
        coverage_rows = []
        for (quarter, stage), item in sorted(coverage_buckets.items()):
            coverage_rows.append({
                "ROW_TYPE": "QUARTER_STAGE",
                "TARGET_START_QUARTER": quarter,
                "LEARNING_STAGE": stage,
                "TARGET_CURVES": item["TARGET_CURVES"],
                "TARGET_CURVES_WITH_ELIGIBLE_ACTUAL_STAGE": item[
                    "TARGET_CURVES_WITH_ELIGIBLE_ACTUAL_STAGE"
                ],
                "FAMILY_PEER_COVERAGE": item["FAMILY_PEER_COVERAGE"],
                "GROUP_PEER_COVERAGE": item["GROUP_PEER_COVERAGE"],
                "PREDICTION_COUNT": item["PREDICTION_COUNT"],
                "DISTINCT_TARGET_FACTORY_STYLE_COUNT": len(item["TARGET_STYLES"]),
                "MIN_FAMILY_PEERS": min_family_peers,
                "MIN_GROUP_PEERS": min_group_peers,
            })

        audit = {
            "ROW_TYPE": "AUDIT",
            "TARGET_START_QUARTER": "ALL",
            "LEARNING_STAGE": "ALL",
            "SOURCE_DIALYFOB_ROWS_ALL_HISTORY": source_rows,
            "DAILY_FACTORY_GROUP_FTYSTYLE_DATE_ROWS": len(daily),
            "CURVE_COUNT_ALL_HISTORY": len(curves),
            "TARGET_CURVES_FIRST_SEEN_2025_PLUS": target_curve_count,
            "TARGET_CURVES_WITH_UNAMBIGUOUS_BASESTYLE": target_curve_with_features,
            "STYLE_FTYSTYLE_MASTER_FEATURES": len(features),
            "AMBIGUOUS_STYLE_MASTER_ROWS_SKIPPED": ambiguous_master_styles,
            "STYLE_MASTER_WITHOUT_INFORMATIVE_SEASON": no_informative_season,
            "STYLES_WITHOUT_MASTER_FEATURE": missing_feature_styles,
            "STYLES_WITHOUT_VALID_BASESTYLE": missing_basestyle_styles,
            "AMBIGUOUS_BASESTYLE_FAMILY_STYLES_EXCLUDED": len(
                ambiguous_family_styles
            ),
            "ELIGIBLE_FACTORY_BASESTYLE_CUSTOMER_FAMILIES": len(
                eligible_families
            ),
            "PREDICTION_ROWS": len(prediction_rows),
            "INVALID_IE_SOURCE_ROWS_ALL_HISTORY": invalid_ie_source_rows,
            "ROWS_WITH_BLANK_FACTORY_GROUP_OR_FTYSTYLE": blank_dimension_rows,
            "MIN_VALID_DAYS_PER_STAGE": MIN_VALID_DAYS_PER_STAGE,
            "MIN_FAMILY_PEERS": min_family_peers,
            "MIN_GROUP_PEERS": min_group_peers,
            "BOOTSTRAP_ITERATIONS": bootstrap_iterations,
            "RANDOM_SEED": random_seed,
            "TARGET_DATE_RANGE": (
                f"{min(target_first_dates).isoformat()} to "
                f"{max(target_first_dates).isoformat()}"
                if target_first_dates else ""
            ),
            "ALL_HISTORY_DATE_RANGE": (
                f"{min(key[3] for key in daily).isoformat()} to "
                f"{max(key[3] for key in daily).isoformat()}"
                if daily else ""
            ),
            "TIME_SPLIT_RULE": (
                "For each target FACTORY+GROUP+FTYSTYLE, all FAMILY and GROUP "
                "peer IE inputs use positive-QTY production dates strictly "
                "before the target's first production date in that GROUP."
            ),
            "FAMILY_METADATA_CAVEAT": (
                "BASESTYLE/CUSTOMER uses current latest-informative-season "
                "Style_fty master data; historical master versions are not available."
            ),
        }
        for reason, count in sorted(exclusion_counts.items()):
            audit[f"EXCLUDED_{reason}"] = count
        coverage_rows.append(audit)

        prediction_fields = [
            "FACTORY", "GROUP", "TARGET_STYLE", "BASESTYLE", "CUSTOMER",
            "MASTER_SEASON", "TARGET_FIRST_PROD_DATE", "TARGET_START_QUARTER",
            "LEARNING_STAGE", "ACTUAL_IE_PERCENT", "TARGET_VALID_DAYS",
            "FAMILY_PEER_COUNT", "FAMILY_PREDICTED_IE_PERCENT",
            "FAMILY_ABS_ERROR_PP", "FAMILY_LATEST_HISTORY_DATE",
            "GROUP_PEER_COUNT", "GROUP_PREDICTED_IE_PERCENT",
            "GROUP_ABS_ERROR_PP", "GROUP_LATEST_HISTORY_DATE",
            "MAE_IMPROVEMENT_PP", "NO_LOOKAHEAD_CHECK", "FAMILY_BEATS_GROUP",
        ]
        summary_fields = [
            "LEARNING_STAGE", "TARGET_START_QUARTER",
            "PREDICTION_COUNT", "TARGET_FACTORY_STYLE_COUNT", "FAMILY_COUNT",
            "FAMILY_MAE_PP", "GROUP_BASELINE_MAE_PP",
            "MAE_IMPROVEMENT_PP", "MAE_IMPROVEMENT_PCT",
            "STYLE_BALANCED_FAMILY_MAE_PP",
            "STYLE_BALANCED_GROUP_MAE_PP",
            "STYLE_BALANCED_MAE_IMPROVEMENT_PP",
            "BOOTSTRAP_95CI_LOW_PP", "BOOTSTRAP_95CI_HIGH_PP",
            "BOOTSTRAP_STYLE_CLUSTERS", "IMPROVEMENT_SIGNAL",
            "FAMILY_BEATS_GROUP_PCT",
            "MEDIAN_FAMILY_PEER_COUNT", "MEDIAN_GROUP_PEER_COUNT",
        ]
        coverage_fields = sorted({
            field for row in coverage_rows for field in row
        })

        prediction_path = report_dir / "dailyfob_basestyle_temporal_predictions.csv"
        summary_path = report_dir / "dailyfob_basestyle_temporal_summary.csv"
        coverage_path = report_dir / "dailyfob_basestyle_temporal_coverage.csv"

        write_csv(prediction_path, prediction_fields, prediction_rows)
        write_csv(summary_path, summary_fields, summary_rows)
        write_csv(coverage_path, coverage_fields, coverage_rows)

        self.stdout.write(self.style.SUCCESS(
            "=== BASESTYLE FORWARD-IN-TIME VALIDATION ==="
        ))
        self.stdout.write("Read-only: no database records were changed.")
        self.stdout.write(
            "Target curves: first production date in each FACTORY + GROUP "
            f"from {START_DATE} onward."
        )
        self.stdout.write(
            "All peer IE records are strictly earlier than each target launch date."
        )
        self.stdout.write(
            f"All-history DialyFob rows: {source_rows:,}; "
            f"daily curve rows: {len(daily):,}; curves: {len(curves):,}"
        )
        self.stdout.write(
            f"Target curves: {target_curve_count:,}; "
            f"with unambiguous BASESTYLE: {target_curve_with_features:,}"
        )
        self.stdout.write(
            f"Eligible BASESTYLE families (FACTORY + BASESTYLE + CUSTOMER): "
            f"{len(eligible_families):,}"
        )
        self.stdout.write(
            f"Predictions: {len(prediction_rows):,}; "
            f"min family peers: {min_family_peers}; "
            f"min GROUP peers: {min_group_peers}"
        )
        self.stdout.write(
            f"STYLE-cluster bootstrap: {bootstrap_iterations:,} iterations; "
            f"seed {random_seed}"
        )
        for output_path in (prediction_path, summary_path, coverage_path):
            self.stdout.write(f"Output: {output_path}")
        self.stdout.write(self.style.SUCCESS("Completed."))
