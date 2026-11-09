import csv
import random
import re
from collections import defaultdict
from datetime import date
from pathlib import Path
from statistics import mean, median

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


START_DATE = "2025-01-01"
STAGES = ("D01-03", "D04-10", "D11-20", "D21+")
MIN_VALID_DAYS_PER_STAGE = 3
DEFAULT_MIN_GROUP_PEERS = 5
DEFAULT_MIN_CUSTOMER_PEERS = 3
DEFAULT_MIN_CATEGORY_PEERS = 3
DEFAULT_MIN_BASESTYLE_PEERS = 2
DEFAULT_BOOTSTRAP_ITERATIONS = 1000
DEFAULT_RANDOM_SEED = 20261109

MODEL_NAMES = (
    "GROUP",
    "GROUP_CUSTOMER",
    "GROUP_CUSTOMER_CATEGORY",
    "GROUP_CUSTOMER_CATEGORY_BASESTYLE",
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


def is_undetermined(value):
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


def load_style_features(style_model):
    """
    Latest informative Style_fty row per STYLE.
    CUSTOMER and STYLE_TYPE always come from the same selected row.
    Style_fty.factoryname_text is intentionally not a join key.
    """
    candidates = defaultdict(list)
    queryset = style_model.objects.values(
        "season_text__name",
        "style_text",
        "customer_text__name",
        "style_type_text__name",
        "basestyle_text",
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
            "SERIES": clean(row.get("series_text")),
        })

    features = {}
    ambiguous_count = 0
    no_informative_season_count = 0

    for style_no, rows in candidates.items():
        eligible = []
        for row in rows:
            rank = season_rank(row["SEASON"])
            if rank is not None and not is_undetermined(row["STYLE_TYPE"]):
                eligible.append((rank, row))

        if not eligible:
            no_informative_season_count += 1
            continue

        latest_rank = max(rank for rank, _ in eligible)
        latest_rows = [row for rank, row in eligible if rank == latest_rank]

        # Apply the same conservative conflict rule used in the feature audit.
        fields = ("CUSTOMER", "STYLE_TYPE", "BASESTYLE", "SERIES")
        if len(latest_rows) > 1 and any(
            len({clean(row[field]) for row in latest_rows}) > 1
            for field in fields
        ):
            ambiguous_count += 1
            continue

        selected = {
            field: clean(latest_rows[0][field])
            for field in fields
        }
        selected["SEASON"] = clean(latest_rows[0]["SEASON"])
        features[style_no] = selected

    return features, ambiguous_count, no_informative_season_count


def build_stage_profile(date_items, cutoff=None):
    """
    Build the peer's learning-stage IE profile using only production dates
    strictly before cutoff. Learning-day sequence is recalculated from the
    beginning of that peer's observed curve, not from the cutoff date.
    """
    totals = defaultdict(lambda: {
        "IE_NUMERATOR": 0.0,
        "HOURS": 0.0,
        "VALID_DAYS": 0,
        "LATEST_DATE": None,
    })

    for learning_day, (prod_date, item) in enumerate(date_items, start=1):
        if cutoff is not None and prod_date >= cutoff:
            break

        stage = stage_for_day(learning_day)
        total = totals[stage]
        total["LATEST_DATE"] = prod_date

        if item["HOURS"] > 0 and item["IE_NUMERATOR"] > 0:
            total["IE_NUMERATOR"] += item["IE_NUMERATOR"]
            total["HOURS"] += item["HOURS"]
            total["VALID_DAYS"] += 1

    result = {}
    for stage, total in totals.items():
        if (
            total["VALID_DAYS"] < MIN_VALID_DAYS_PER_STAGE
            or total["HOURS"] <= 0
        ):
            continue
        result[stage] = {
            "IE_PERCENT": total["IE_NUMERATOR"] / total["HOURS"] * 100,
            "VALID_DAYS": total["VALID_DAYS"],
            "LATEST_DATE": total["LATEST_DATE"],
        }
    return result


def bootstrap_style_improvement(rows, model_error_field, iterations, seed):
    # Resample the same TARGET_STYLE as a cluster, retaining its records
    # across factories, GROUPs and learning stages.
    by_style = defaultdict(list)
    for row in rows:
        by_style[row["TARGET_STYLE"]].append(
            row["GROUP_ABS_ERROR_PP"] - row[model_error_field]
        )

    style_improvements = {
        style: mean(values)
        for style, values in by_style.items()
        if values
    }
    styles = sorted(style_improvements)
    if len(styles) < 2 or iterations <= 0:
        return "", "", len(styles)

    rng = random.Random(seed)
    samples = []
    for _ in range(iterations):
        selected = [rng.choice(styles) for _ in range(len(styles))]
        samples.append(mean(style_improvements[style] for style in selected))

    return (
        round(percentile(samples, 0.025), 4),
        round(percentile(samples, 0.975), 4),
        len(styles),
    )


def summarize_model(rows, model_name, model_error_field, model_source_field,
                    iterations, seed):
    if not rows:
        return {
            "MODEL_NAME": model_name,
            "PREDICTION_COUNT": 0,
            "DISTINCT_TARGET_STYLE_COUNT": 0,
            "MAE_PP": "",
            "GROUP_BASELINE_MAE_PP": "",
            "MAE_IMPROVEMENT_VS_GROUP_PP": "",
            "MAE_IMPROVEMENT_VS_GROUP_PCT": "",
            "STYLE_BALANCED_MAE_PP": "",
            "STYLE_BALANCED_GROUP_MAE_PP": "",
            "STYLE_BALANCED_IMPROVEMENT_PP": "",
            "BOOTSTRAP_95CI_LOW_PP": "",
            "BOOTSTRAP_95CI_HIGH_PP": "",
            "BOOTSTRAP_STYLE_CLUSTERS": 0,
            "IMPROVEMENT_SIGNAL": "NO_PREDICTIONS",
            "DIRECT_FEATURE_PREDICTION_COUNT": 0,
            "DIRECT_FEATURE_USE_PCT": "",
            "DIRECT_PEER_COUNT_MEDIAN": "",
        }

    model_mae = mean(row[model_error_field] for row in rows)
    group_mae = mean(row["GROUP_ABS_ERROR_PP"] for row in rows)

    by_style = defaultdict(lambda: {"model": [], "group": []})
    for row in rows:
        item = by_style[row["TARGET_STYLE"]]
        item["model"].append(row[model_error_field])
        item["group"].append(row["GROUP_ABS_ERROR_PP"])

    style_model_mae = {
        style: mean(values["model"])
        for style, values in by_style.items()
    }
    style_group_mae = {
        style: mean(values["group"])
        for style, values in by_style.items()
    }
    style_balanced_model_mae = mean(style_model_mae.values())
    style_balanced_group_mae = mean(style_group_mae.values())
    style_improvement = style_balanced_group_mae - style_balanced_model_mae

    ci_low, ci_high, cluster_count = bootstrap_style_improvement(
        rows, model_error_field, iterations, seed
    )

    if model_name == "GROUP":
        signal = "BASELINE"
    elif ci_low == "" or ci_high == "":
        signal = "INSUFFICIENT_STYLE_CLUSTERS"
    elif ci_low > 0:
        signal = "FEATURE_MODEL_BETTER"
    elif ci_high < 0:
        signal = "FEATURE_MODEL_WORSE"
    else:
        signal = "UNCERTAIN_CI_CROSSES_ZERO"

    direct_rows = (
        []
        if model_name == "GROUP"
        else [
            row for row in rows
            if row[model_source_field] == model_name
        ]
    )
    direct_peer_field = {
        "GROUP": "GROUP_PEER_COUNT",
        "GROUP_CUSTOMER": "CUSTOMER_PEER_COUNT",
        "GROUP_CUSTOMER_CATEGORY": "CATEGORY_PEER_COUNT",
        "GROUP_CUSTOMER_CATEGORY_BASESTYLE": "BASESTYLE_PEER_COUNT",
    }[model_name]

    return {
        "MODEL_NAME": model_name,
        "PREDICTION_COUNT": len(rows),
        "DISTINCT_TARGET_STYLE_COUNT": len(by_style),
        "MAE_PP": round(model_mae, 4),
        "GROUP_BASELINE_MAE_PP": round(group_mae, 4),
        "MAE_IMPROVEMENT_VS_GROUP_PP": round(group_mae - model_mae, 4),
        "MAE_IMPROVEMENT_VS_GROUP_PCT": (
            round((group_mae - model_mae) / group_mae * 100, 2)
            if group_mae else ""
        ),
        "STYLE_BALANCED_MAE_PP": round(style_balanced_model_mae, 4),
        "STYLE_BALANCED_GROUP_MAE_PP": round(style_balanced_group_mae, 4),
        "STYLE_BALANCED_IMPROVEMENT_PP": round(style_improvement, 4),
        "BOOTSTRAP_95CI_LOW_PP": ci_low,
        "BOOTSTRAP_95CI_HIGH_PP": ci_high,
        "BOOTSTRAP_STYLE_CLUSTERS": cluster_count,
        "IMPROVEMENT_SIGNAL": signal,
        "DIRECT_FEATURE_PREDICTION_COUNT": len(direct_rows),
        "DIRECT_FEATURE_USE_PCT": round(len(direct_rows) / len(rows) * 100, 2),
        "DIRECT_PEER_COUNT_MEDIAN": (
            round(median(row[direct_peer_field] for row in direct_rows), 2)
            if direct_rows else ""
        ),
    }


class Command(BaseCommand):
    help = (
        "Forward-in-time compare GROUP, CUSTOMER, STYLE_TYPE and BASESTYLE "
        "feature models. All peer IE data is strictly pre-target. Read-only."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--min-group-peers", type=int, default=DEFAULT_MIN_GROUP_PEERS,
            help="Minimum prior GROUP peers (default: 5).",
        )
        parser.add_argument(
            "--min-customer-peers", type=int,
            default=DEFAULT_MIN_CUSTOMER_PEERS,
            help="Minimum prior peers matching CUSTOMER (default: 3).",
        )
        parser.add_argument(
            "--min-category-peers", type=int,
            default=DEFAULT_MIN_CATEGORY_PEERS,
            help="Minimum prior peers matching CUSTOMER + STYLE_TYPE (default: 3).",
        )
        parser.add_argument(
            "--min-basestyle-peers", type=int,
            default=DEFAULT_MIN_BASESTYLE_PEERS,
            help="Minimum prior peers matching CUSTOMER + STYLE_TYPE + BASESTYLE (default: 2).",
        )
        parser.add_argument(
            "--report-suffix", type=str, default="",
            help="Optional filename suffix to preserve sensitivity runs, e.g. bp2.",
        )
        parser.add_argument(
            "--bootstrap-iterations", type=int,
            default=DEFAULT_BOOTSTRAP_ITERATIONS,
            help="STYLE-cluster bootstrap iterations (default: 1000).",
        )
        parser.add_argument(
            "--random-seed", type=int, default=DEFAULT_RANDOM_SEED,
            help="Deterministic bootstrap seed.",
        )

    def handle(self, *args, **options):
        min_group = options["min_group_peers"]
        min_customer = options["min_customer_peers"]
        min_category = options["min_category_peers"]
        min_basestyle = options["min_basestyle_peers"]
        iterations = options["bootstrap_iterations"]
        seed = options["random_seed"]
        report_suffix = clean(options["report_suffix"]).strip("_-")

        if report_suffix and not re.fullmatch(r"[A-Za-z0-9_-]+", report_suffix):
            raise CommandError("--report-suffix may contain only letters, numbers, _ and -.")

        if min_group < 1 or min_customer < 1 or min_category < 1 or min_basestyle < 1:
            raise CommandError("All peer minimums must be at least 1.")
        if iterations < 0:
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
        # 1. Style features: current latest informative season.
        #    CUSTOMER and STYLE_TYPE come from the same Style_fty row.
        # ------------------------------------------------------------
        features, ambiguous_master_count, no_informative_season_count = (
            load_style_features(style_model)
        )

        # ------------------------------------------------------------
        # 2. Build all-history daily IE curves using FTYSTYLE_TEXT.
        #    All records are read-only; no source data is modified.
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
            "QTY": 0.0,
            "SOURCE_ROWS": 0,
        })
        source_rows = 0
        invalid_ie_rows = 0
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
                invalid_ie_rows += 1

        curves = defaultdict(list)
        curves_by_group = defaultdict(dict)
        for (factory, group, style, prod_date), item in daily.items():
            curves[(factory, group, style)].append((prod_date, item))

        for curve_key, date_items in curves.items():
            date_items.sort(key=lambda item: item[0])
            factory, group, style = curve_key
            curves_by_group[(factory, group)][style] = date_items

        # ------------------------------------------------------------
        # 3. Walk forward for each target curve first produced since 2025.
        #    All four models use the same target rows with enough GROUP peers.
        # ------------------------------------------------------------
        prediction_rows = []
        summary_buckets = defaultdict(list)
        coverage = defaultdict(lambda: {
            "TARGET_CURVES": 0,
            "TARGET_CURVES_WITH_ACTUAL_STAGE": 0,
            "GROUP_BASELINE_COVERAGE": 0,
            "CUSTOMER_DIRECT_COVERAGE": 0,
            "CATEGORY_DIRECT_COVERAGE": 0,
            "BASESTYLE_DIRECT_COVERAGE": 0,
            "PREDICTION_COUNT": 0,
            "TARGET_STYLES": set(),
        })
        exclusions = defaultdict(int)
        target_curves = 0
        target_curves_with_any_stage = 0
        target_start_dates = []

        for (factory, group, target_style), target_dates in sorted(curves.items()):
            target_start = target_dates[0][0]
            if target_start.isoformat() < START_DATE:
                continue

            target_curves += 1
            target_start_dates.append(target_start)
            quarter = quarter_for_date(target_start)
            target_feature = features.get(target_style, {})
            actual_profile = build_stage_profile(target_dates)
            group_styles = curves_by_group.get((factory, group), {})

            if actual_profile:
                target_curves_with_any_stage += 1

            # Cache each peer's strictly pre-target stage profile once per target.
            peer_cache = {}

            def prior_profile(peer_style):
                if peer_style not in peer_cache:
                    peer_dates = group_styles.get(peer_style, [])
                    peer_cache[peer_style] = (
                        build_stage_profile(peer_dates, cutoff=target_start)
                        if peer_dates else {}
                    )
                return peer_cache[peer_style]

            for stage in STAGES:
                coverage_row = coverage[(quarter, stage)]
                coverage_row["TARGET_CURVES"] += 1

                if stage not in actual_profile:
                    continue

                coverage_row["TARGET_CURVES_WITH_ACTUAL_STAGE"] += 1
                group_peer_values = {}

                for peer_style in group_styles:
                    if peer_style == target_style:
                        continue
                    peer_profile = prior_profile(peer_style)
                    if stage in peer_profile:
                        group_peer_values[peer_style] = peer_profile[stage]["IE_PERCENT"]

                if len(group_peer_values) < min_group:
                    exclusions["GROUP_PRIOR_PEERS_BELOW_MIN"] += 1
                    continue

                group_prediction = median(group_peer_values.values())
                group_peer_count = len(group_peer_values)
                coverage_row["GROUP_BASELINE_COVERAGE"] += 1

                # Layer 1: same CUSTOMER within the same FACTORY + GROUP.
                customer = norm(target_feature.get("CUSTOMER"))
                category = norm(target_feature.get("STYLE_TYPE"))
                basestyle = norm(target_feature.get("BASESTYLE"))

                customer_peers = {}
                if customer:
                    for peer_style in group_peer_values:
                        peer_feature = features.get(peer_style, {})
                        if norm(peer_feature.get("CUSTOMER")) == customer:
                            customer_peers[peer_style] = group_peer_values[peer_style]

                if len(customer_peers) >= min_customer:
                    customer_prediction = median(customer_peers.values())
                    customer_source = "GROUP_CUSTOMER"
                    coverage_row["CUSTOMER_DIRECT_COVERAGE"] += 1
                else:
                    customer_prediction = group_prediction
                    customer_source = "GROUP"
                    exclusions["CUSTOMER_PRIOR_PEERS_BELOW_MIN_OR_MISSING"] += 1

                # Layer 2: same CUSTOMER + STYLE_TYPE.
                category_peers = {}
                if customer and category and not is_undetermined(category):
                    for peer_style in group_peer_values:
                        peer_feature = features.get(peer_style, {})
                        if (
                            norm(peer_feature.get("CUSTOMER")) == customer
                            and norm(peer_feature.get("STYLE_TYPE")) == category
                        ):
                            category_peers[peer_style] = group_peer_values[peer_style]

                if len(category_peers) >= min_category:
                    category_prediction = median(category_peers.values())
                    category_source = "GROUP_CUSTOMER_CATEGORY"
                    coverage_row["CATEGORY_DIRECT_COVERAGE"] += 1
                else:
                    category_prediction = customer_prediction
                    category_source = customer_source
                    exclusions["CATEGORY_PRIOR_PEERS_BELOW_MIN_OR_MISSING"] += 1

                # Layer 3: same CUSTOMER + STYLE_TYPE + BASESTYLE.
                basestyle_peers = {}
                if (
                    customer
                    and category
                    and basestyle
                    and not is_undetermined(category)
                    and valid_reference(basestyle)
                ):
                    for peer_style in group_peer_values:
                        peer_feature = features.get(peer_style, {})
                        if (
                            norm(peer_feature.get("CUSTOMER")) == customer
                            and norm(peer_feature.get("STYLE_TYPE")) == category
                            and norm(peer_feature.get("BASESTYLE")) == basestyle
                        ):
                            basestyle_peers[peer_style] = group_peer_values[peer_style]

                if len(basestyle_peers) >= min_basestyle:
                    basestyle_prediction = median(basestyle_peers.values())
                    basestyle_source = "GROUP_CUSTOMER_CATEGORY_BASESTYLE"
                    coverage_row["BASESTYLE_DIRECT_COVERAGE"] += 1
                else:
                    basestyle_prediction = category_prediction
                    basestyle_source = category_source
                    exclusions["BASESTYLE_PRIOR_PEERS_BELOW_MIN_OR_MISSING"] += 1

                actual_ie = actual_profile[stage]["IE_PERCENT"]
                group_error = abs(actual_ie - group_prediction)
                customer_error = abs(actual_ie - customer_prediction)
                category_error = abs(actual_ie - category_prediction)
                basestyle_error = abs(actual_ie - basestyle_prediction)

                latest_group_date = max(
                    prior_profile(peer_style)[stage]["LATEST_DATE"]
                    for peer_style in group_peer_values
                )
                if latest_group_date >= target_start:
                    raise CommandError(
                        "Look-ahead check failed: GROUP peer date is not "
                        "strictly earlier than target first production date."
                    )

                # Every feature-subset prediction uses only a subset of
                # group_peer_values, so the same date bound applies to all.
                prediction = {
                    "FACTORY": factory,
                    "GROUP": group,
                    "TARGET_STYLE": target_style,
                    "CUSTOMER": customer,
                    "STYLE_TYPE": category,
                    "BASESTYLE": basestyle,
                    "MASTER_SEASON": target_feature.get("SEASON", ""),
                    "TARGET_FIRST_PROD_DATE": target_start.isoformat(),
                    "TARGET_START_QUARTER": quarter,
                    "LEARNING_STAGE": stage,
                    "ACTUAL_IE_PERCENT": round(actual_ie, 4),
                    "TARGET_VALID_DAYS": actual_profile[stage]["VALID_DAYS"],
                    "GROUP_PEER_COUNT": group_peer_count,
                    "GROUP_PREDICTED_IE_PERCENT": round(group_prediction, 4),
                    "GROUP_ABS_ERROR_PP": round(group_error, 4),
                    "GROUP_MODEL_SOURCE": "GROUP",
                    "CUSTOMER_PEER_COUNT": len(customer_peers),
                    "CUSTOMER_PREDICTED_IE_PERCENT": round(customer_prediction, 4),
                    "CUSTOMER_ABS_ERROR_PP": round(customer_error, 4),
                    "CUSTOMER_MODEL_SOURCE": customer_source,
                    "CATEGORY_PEER_COUNT": len(category_peers),
                    "CATEGORY_PREDICTED_IE_PERCENT": round(category_prediction, 4),
                    "CATEGORY_ABS_ERROR_PP": round(category_error, 4),
                    "CATEGORY_MODEL_SOURCE": category_source,
                    "BASESTYLE_PEER_COUNT": len(basestyle_peers),
                    "BASESTYLE_PREDICTED_IE_PERCENT": round(basestyle_prediction, 4),
                    "BASESTYLE_ABS_ERROR_PP": round(basestyle_error, 4),
                    "BASESTYLE_MODEL_SOURCE": basestyle_source,
                    "GROUP_LATEST_HISTORY_DATE": latest_group_date.isoformat(),
                    "NO_LOOKAHEAD_CHECK": "PASS",
                }

                model_sources = {
                    "GROUP": "GROUP",
                    "GROUP_CUSTOMER": customer_source,
                    "GROUP_CUSTOMER_CATEGORY": category_source,
                    "GROUP_CUSTOMER_CATEGORY_BASESTYLE": basestyle_source,
                }
                for model_name, source in model_sources.items():
                    if model_name == "GROUP":
                        error = group_error
                    elif model_name == "GROUP_CUSTOMER":
                        error = customer_error
                    elif model_name == "GROUP_CUSTOMER_CATEGORY":
                        error = category_error
                    else:
                        error = basestyle_error
                    prediction[f"{model_name}_ABS_ERROR_PP"] = round(error, 4)

                prediction_rows.append(prediction)
                summary_buckets[(stage, "ALL")].append(prediction)
                summary_buckets[("ALL", "ALL")].append(prediction)
                summary_buckets[(stage, quarter)].append(prediction)
                summary_buckets[("ALL", quarter)].append(prediction)

                coverage_row["PREDICTION_COUNT"] += 1
                coverage_row["TARGET_STYLES"].add(target_style)

        # ------------------------------------------------------------
        # 4. Summaries: every model is scored on the exact same target rows.
        #    Higher layers fall back to the best available lower layer.
        # ------------------------------------------------------------
        summary_rows = []
        periods = sorted({
            period
            for _, period in summary_buckets
            if period != "ALL"
        })
        summary_keys = [("ALL", "ALL")]
        summary_keys.extend((stage, "ALL") for stage in STAGES)
        summary_keys.extend(("ALL", period) for period in periods)
        summary_keys.extend(
            (stage, period)
            for period in periods
            for stage in STAGES
        )

        model_error_fields = {
            "GROUP": ("GROUP_ABS_ERROR_PP", "GROUP_MODEL_SOURCE"),
            "GROUP_CUSTOMER": ("CUSTOMER_ABS_ERROR_PP", "CUSTOMER_MODEL_SOURCE"),
            "GROUP_CUSTOMER_CATEGORY": ("CATEGORY_ABS_ERROR_PP", "CATEGORY_MODEL_SOURCE"),
            "GROUP_CUSTOMER_CATEGORY_BASESTYLE": (
                "BASESTYLE_ABS_ERROR_PP", "BASESTYLE_MODEL_SOURCE"
            ),
        }

        for stage, period in summary_keys:
            rows = summary_buckets[(stage, period)]
            for model_name in MODEL_NAMES:
                error_field, source_field = model_error_fields[model_name]
                stats = summarize_model(
                    rows,
                    model_name,
                    error_field,
                    source_field,
                    iterations,
                    seed,
                )
                summary_rows.append({
                    "SAMPLE_SCOPE": "FULL_GROUP_BASELINE_SAMPLE",
                    "LEARNING_STAGE": stage,
                    "TARGET_START_QUARTER": period,
                    **stats,
                })

            # Add a separate BASESTYLE direct-only evaluation. This avoids
            # fallback rows masking the performance of actual BASESTYLE peers.
            direct_basestyle_rows = [
                row for row in rows
                if row["BASESTYLE_MODEL_SOURCE"] ==
                "GROUP_CUSTOMER_CATEGORY_BASESTYLE"
            ]
            if direct_basestyle_rows:
                stats = summarize_model(
                    direct_basestyle_rows,
                    "GROUP_CUSTOMER_CATEGORY_BASESTYLE",
                    "BASESTYLE_ABS_ERROR_PP",
                    "BASESTYLE_MODEL_SOURCE",
                    iterations,
                    seed,
                )
                summary_rows.append({
                    "SAMPLE_SCOPE": "BASESTYLE_DIRECT_ONLY",
                    "LEARNING_STAGE": stage,
                    "TARGET_START_QUARTER": period,
                    **stats,
                })

        # ------------------------------------------------------------
        # 5. Coverage and source audit.
        # ------------------------------------------------------------
        coverage_rows = []
        for (quarter, stage), item in sorted(coverage.items()):
            coverage_rows.append({
                "ROW_TYPE": "QUARTER_STAGE",
                "TARGET_START_QUARTER": quarter,
                "LEARNING_STAGE": stage,
                "TARGET_CURVES": item["TARGET_CURVES"],
                "TARGET_CURVES_WITH_ACTUAL_STAGE": item[
                    "TARGET_CURVES_WITH_ACTUAL_STAGE"
                ],
                "GROUP_BASELINE_COVERAGE": item["GROUP_BASELINE_COVERAGE"],
                "CUSTOMER_DIRECT_COVERAGE": item["CUSTOMER_DIRECT_COVERAGE"],
                "CATEGORY_DIRECT_COVERAGE": item["CATEGORY_DIRECT_COVERAGE"],
                "BASESTYLE_DIRECT_COVERAGE": item["BASESTYLE_DIRECT_COVERAGE"],
                "PREDICTION_COUNT": item["PREDICTION_COUNT"],
                "DISTINCT_TARGET_STYLE_COUNT": len(item["TARGET_STYLES"]),
                "MIN_GROUP_PEERS": min_group,
                "MIN_CUSTOMER_PEERS": min_customer,
                "MIN_CATEGORY_PEERS": min_category,
                "MIN_BASESTYLE_PEERS": min_basestyle,
            })

        audit = {
            "ROW_TYPE": "AUDIT",
            "TARGET_START_QUARTER": "ALL",
            "LEARNING_STAGE": "ALL",
            "SOURCE_DIALYFOB_ROWS_ALL_HISTORY": source_rows,
            "DAILY_FACTORY_GROUP_FTYSTYLE_DATE_ROWS": len(daily),
            "CURVE_COUNT_ALL_HISTORY": len(curves),
            "TARGET_CURVES_FIRST_SEEN_2025_PLUS": target_curves,
            "TARGET_CURVES_WITH_ANY_ELIGIBLE_ACTUAL_STAGE": (
                target_curves_with_any_stage
            ),
            "TARGET_START_DATE_RANGE": (
                f"{min(target_start_dates).isoformat()} to "
                f"{max(target_start_dates).isoformat()}"
                if target_start_dates else ""
            ),
            "ALL_HISTORY_DATE_RANGE": (
                f"{min(key[3] for key in daily).isoformat()} to "
                f"{max(key[3] for key in daily).isoformat()}"
                if daily else ""
            ),
            "STYLE_FTYSTYLE_MASTER_FEATURES": len(features),
            "AMBIGUOUS_STYLE_MASTER_ROWS_SKIPPED": ambiguous_master_count,
            "STYLE_MASTER_WITHOUT_INFORMATIVE_SEASON": no_informative_season_count,
            "PREDICTION_ROWS": len(prediction_rows),
            "INVALID_IE_SOURCE_ROWS_ALL_HISTORY": invalid_ie_rows,
            "ROWS_WITH_BLANK_FACTORY_GROUP_OR_FTYSTYLE": blank_dimension_rows,
            "MIN_VALID_DAYS_PER_STAGE": MIN_VALID_DAYS_PER_STAGE,
            "MIN_GROUP_PEERS": min_group,
            "MIN_CUSTOMER_PEERS": min_customer,
            "MIN_CATEGORY_PEERS": min_category,
            "MIN_BASESTYLE_PEERS": min_basestyle,
            "BOOTSTRAP_ITERATIONS": iterations,
            "RANDOM_SEED": seed,
            "FEATURE_RULE": (
                "M1 same CUSTOMER; M2 same CUSTOMER + Style_fty STYLE_TYPE; "
                "M3 same CUSTOMER + STYLE_TYPE + exact BASESTYLE. Each layer "
                "falls back to the previous layer if peer minimum is not met."
            ),
            "GROUP_RULE": (
                "Same FACTORY + GROUP + LEARNING_STAGE; all peer production "
                "dates strictly before target first production date."
            ),
            "FEATURE_METADATA_CAVEAT": (
                "Style_fty uses current latest informative Season; historical "
                "master versions are unavailable."
            ),
        }
        for reason, count in sorted(exclusions.items()):
            audit[f"EXCLUDED_{reason}"] = count
        coverage_rows.append(audit)

        # ------------------------------------------------------------
        # 6. Output files.
        # ------------------------------------------------------------
        prediction_fields = [
            "FACTORY", "GROUP", "TARGET_STYLE", "CUSTOMER", "STYLE_TYPE",
            "BASESTYLE", "MASTER_SEASON", "TARGET_FIRST_PROD_DATE",
            "TARGET_START_QUARTER", "LEARNING_STAGE", "ACTUAL_IE_PERCENT",
            "TARGET_VALID_DAYS", "GROUP_PEER_COUNT",
            "GROUP_PREDICTED_IE_PERCENT", "GROUP_ABS_ERROR_PP",
            "GROUP_MODEL_SOURCE", "CUSTOMER_PEER_COUNT", "CUSTOMER_PREDICTED_IE_PERCENT",
            "CUSTOMER_ABS_ERROR_PP", "CUSTOMER_MODEL_SOURCE",
            "CATEGORY_PEER_COUNT", "CATEGORY_PREDICTED_IE_PERCENT",
            "CATEGORY_ABS_ERROR_PP", "CATEGORY_MODEL_SOURCE",
            "BASESTYLE_PEER_COUNT", "BASESTYLE_PREDICTED_IE_PERCENT",
            "BASESTYLE_ABS_ERROR_PP", "BASESTYLE_MODEL_SOURCE",
            "GROUP_LATEST_HISTORY_DATE", "NO_LOOKAHEAD_CHECK",
        ]
        summary_fields = [
            "SAMPLE_SCOPE", "LEARNING_STAGE", "TARGET_START_QUARTER", "MODEL_NAME",
            "PREDICTION_COUNT", "DISTINCT_TARGET_STYLE_COUNT",
            "MAE_PP", "GROUP_BASELINE_MAE_PP",
            "MAE_IMPROVEMENT_VS_GROUP_PP", "MAE_IMPROVEMENT_VS_GROUP_PCT",
            "STYLE_BALANCED_MAE_PP", "STYLE_BALANCED_GROUP_MAE_PP",
            "STYLE_BALANCED_IMPROVEMENT_PP",
            "BOOTSTRAP_95CI_LOW_PP", "BOOTSTRAP_95CI_HIGH_PP",
            "BOOTSTRAP_STYLE_CLUSTERS", "IMPROVEMENT_SIGNAL",
            "DIRECT_FEATURE_PREDICTION_COUNT", "DIRECT_FEATURE_USE_PCT",
            "DIRECT_PEER_COUNT_MEDIAN",
        ]
        coverage_fields = sorted({
            field for row in coverage_rows for field in row
        })

        suffix = f"_{report_suffix}" if report_suffix else ""
        prediction_path = report_dir / f"dailyfob_style_features_temporal_predictions{suffix}.csv"
        summary_path = report_dir / f"dailyfob_style_features_temporal_summary{suffix}.csv"
        coverage_path = report_dir / f"dailyfob_style_features_temporal_coverage{suffix}.csv"

        write_csv(prediction_path, prediction_fields, prediction_rows)
        write_csv(summary_path, summary_fields, summary_rows)
        write_csv(coverage_path, coverage_fields, coverage_rows)

        bad_lookahead = sum(
            row["NO_LOOKAHEAD_CHECK"] != "PASS"
            for row in prediction_rows
        )
        if bad_lookahead:
            raise CommandError(
                f"Look-ahead check failed for {bad_lookahead} prediction rows."
            )

        self.stdout.write(self.style.SUCCESS(
            "=== FORWARD-IN-TIME STYLE FEATURE VALIDATION ==="
        ))
        self.stdout.write("Read-only: no database records were changed.")
        self.stdout.write(
            "All models use the same target rows and the same full GROUP baseline."
        )
        self.stdout.write(
            "Peer IE data is strictly earlier than each target's first production date."
        )
        self.stdout.write(
            f"All-history DialyFob rows: {source_rows:,}; "
            f"daily rows: {len(daily):,}; curves: {len(curves):,}"
        )
        self.stdout.write(
            f"Target curves since {START_DATE}: {target_curves:,}; "
            f"prediction rows with GROUP baseline: {len(prediction_rows):,}"
        )
        self.stdout.write(
            f"Master features: {len(features):,}; "
            f"ambiguous styles skipped: {ambiguous_master_count:,}"
        )
        self.stdout.write(
            f"Peer minimums GROUP/CUSTOMER/CATEGORY/BASESTYLE: "
            f"{min_group}/{min_customer}/{min_category}/{min_basestyle}"
        )
        self.stdout.write(
            f"STYLE-cluster bootstrap: {iterations:,} iterations; seed {seed}"
        )
        for output_path in (prediction_path, summary_path, coverage_path):
            self.stdout.write(f"Output: {output_path}")
        self.stdout.write(self.style.SUCCESS(
            "Completed. All prediction rows passed the no-look-ahead check."
        ))
