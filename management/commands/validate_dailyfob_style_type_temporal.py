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


START_DATE = date(2025, 1, 1)
STAGES = ("D01-03", "D04-10", "D11-20", "D21+")
MIN_VALID_DAYS_PER_STAGE = 3
DEFAULT_MIN_GROUP_PEERS = 5
DEFAULT_MIN_CATEGORY_PEERS = 3
DEFAULT_BOOTSTRAP_ITERATIONS = 1000
DEFAULT_RANDOM_SEED = 20261109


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
    return int(year), {"SP": 1, "SU": 2, "FA": 3, "HO": 4}[season_type]


def is_undetermined(value):
    return norm(value) in {"", "TBA", "UNDECIDED", "未定", "未定議", "未定议"}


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
    ordered = sorted(values)
    if not ordered:
        return ""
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


def load_style_types(style_model):
    """
    Use the latest informative Style_fty season.
    Join is DialyFob.ftystyle_text -> Style_fty.style_text.
    factoryname_text is not a join key. Conflicting latest-season feature
    rows are excluded rather than selecting an arbitrary row.
    """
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
    ambiguous = 0
    no_informative = 0
    for style_no, rows in candidates.items():
        eligible = []
        for row in rows:
            rank = season_rank(row["SEASON"])
            if rank is not None and not is_undetermined(row["STYLE_TYPE"]):
                eligible.append((rank, row))
        if not eligible:
            no_informative += 1
            continue

        latest_rank = max(rank for rank, _ in eligible)
        latest_rows = [row for rank, row in eligible if rank == latest_rank]
        check_fields = ("CUSTOMER", "STYLE_TYPE", "BASESTYLE", "SIMILAR", "SERIES")
        if len(latest_rows) > 1 and any(
            len({clean(row[field]) for row in latest_rows}) > 1
            for field in check_fields
        ):
            ambiguous += 1
            continue

        features[style_no] = {
            "STYLE_TYPE": clean(latest_rows[0]["STYLE_TYPE"]),
            "SEASON": clean(latest_rows[0]["SEASON"]),
        }
    return features, ambiguous, no_informative


def build_stage_profile(date_items, cutoff=None):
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
        if total["VALID_DAYS"] >= MIN_VALID_DAYS_PER_STAGE and total["HOURS"] > 0:
            result[stage] = {
                "IE_PERCENT": total["IE_NUMERATOR"] / total["HOURS"] * 100,
                "VALID_DAYS": total["VALID_DAYS"],
                "LATEST_DATE": total["LATEST_DATE"],
            }
    return result


def bootstrap_style_improvement(rows, error_field, iterations, seed):
    by_style = defaultdict(list)
    for row in rows:
        by_style[row["TARGET_STYLE"]].append(
            row["GROUP_ABS_ERROR_PP"] - row[error_field]
        )
    style_values = {key: mean(values) for key, values in by_style.items()}
    styles = sorted(style_values)
    if len(styles) < 2 or iterations <= 0:
        return "", "", len(styles)
    rng = random.Random(seed)
    samples = [
        mean(style_values[rng.choice(styles)] for _ in range(len(styles)))
        for _ in range(iterations)
    ]
    return (
        round(percentile(samples, 0.025), 4),
        round(percentile(samples, 0.975), 4),
        len(styles),
    )


def summarize(rows, model_name, error_field, iterations, seed):
    if not rows:
        return {
            "MODEL_NAME": model_name,
            "PREDICTION_COUNT": 0,
            "DISTINCT_TARGET_STYLE_COUNT": 0,
            "MAE_PP": "",
            "GROUP_BASELINE_MAE_PP": "",
            "IMPROVEMENT_VS_GROUP_PP": "",
            "STYLE_BALANCED_MAE_PP": "",
            "STYLE_BALANCED_GROUP_MAE_PP": "",
            "STYLE_BALANCED_IMPROVEMENT_PP": "",
            "BOOTSTRAP_95CI_LOW_PP": "",
            "BOOTSTRAP_95CI_HIGH_PP": "",
            "BOOTSTRAP_STYLE_CLUSTERS": 0,
        }

    by_style = defaultdict(lambda: {"model": [], "group": []})
    for row in rows:
        by_style[row["TARGET_STYLE"]]["model"].append(row[error_field])
        by_style[row["TARGET_STYLE"]]["group"].append(row["GROUP_ABS_ERROR_PP"])
    model_style_mae = [mean(value["model"]) for value in by_style.values()]
    group_style_mae = [mean(value["group"]) for value in by_style.values()]
    ci_low, ci_high, clusters = bootstrap_style_improvement(
        rows, error_field, iterations, seed
    )
    return {
        "MODEL_NAME": model_name,
        "PREDICTION_COUNT": len(rows),
        "DISTINCT_TARGET_STYLE_COUNT": len(by_style),
        "MAE_PP": round(mean(row[error_field] for row in rows), 4),
        "GROUP_BASELINE_MAE_PP": round(
            mean(row["GROUP_ABS_ERROR_PP"] for row in rows), 4
        ),
        "IMPROVEMENT_VS_GROUP_PP": round(
            mean(row["GROUP_ABS_ERROR_PP"] for row in rows)
            - mean(row[error_field] for row in rows), 4
        ),
        "STYLE_BALANCED_MAE_PP": round(mean(model_style_mae), 4),
        "STYLE_BALANCED_GROUP_MAE_PP": round(mean(group_style_mae), 4),
        "STYLE_BALANCED_IMPROVEMENT_PP": round(
            mean(group_style_mae) - mean(model_style_mae), 4
        ),
        "BOOTSTRAP_95CI_LOW_PP": ci_low,
        "BOOTSTRAP_95CI_HIGH_PP": ci_high,
        "BOOTSTRAP_STYLE_CLUSTERS": clusters,
    }


class Command(BaseCommand):
    help = (
        "Isolated forward-in-time comparison of GROUP baseline versus "
        "GROUP + STYLE TYPE. Read-only; no CUSTOMER or BASESTYLE layer."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--min-group-peers", type=int, default=DEFAULT_MIN_GROUP_PEERS,
            help="Minimum prior GROUP peer styles (default: 5).",
        )
        parser.add_argument(
            "--min-category-peers", type=int, default=DEFAULT_MIN_CATEGORY_PEERS,
            help="Minimum prior same STYLE TYPE peer styles (default: 3).",
        )
        parser.add_argument(
            "--bootstrap-iterations", type=int, default=DEFAULT_BOOTSTRAP_ITERATIONS,
            help="STYLE-cluster bootstrap iterations (default: 1000).",
        )
        parser.add_argument(
            "--random-seed", type=int, default=DEFAULT_RANDOM_SEED,
        )
        parser.add_argument(
            "--report-suffix", type=str, default="",
            help="Optional suffix to preserve repeated runs, e.g. cp3.",
        )

    def handle(self, *args, **options):
        min_group = options["min_group_peers"]
        min_category = options["min_category_peers"]
        iterations = options["bootstrap_iterations"]
        seed = options["random_seed"]
        suffix = clean(options["report_suffix"]).strip("_-")
        if min_group < 1 or min_category < 1:
            raise CommandError("Peer minimums must be at least 1.")
        if iterations < 0:
            raise CommandError("--bootstrap-iterations cannot be negative.")
        if suffix and not re.fullmatch(r"[A-Za-z0-9_-]+", suffix):
            raise CommandError("--report-suffix may contain only letters, numbers, _ and -.")

        try:
            daily_model = apps.get_model("pki", "DialyFob")
            style_model = apps.get_model("pki", "Style_fty")
        except LookupError as exc:
            raise CommandError("Cannot find pki.DialyFob or pki.Style_fty.") from exc

        features, ambiguous_count, no_informative_count = load_style_types(style_model)

        queryset = daily_model.objects.filter(
            qty_int__gt=0,
            prod_date__isnull=False,
        ).values(
            "fty_text", "group_text", "ftystyle_text", "prod_date",
            "qty_int", "wkie_float", "wkhour_float",
        ).order_by("prod_date")

        daily = defaultdict(lambda: {
            "IE_NUMERATOR": 0.0, "HOURS": 0.0, "QTY": 0.0,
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
            if wie > 0 and hours > 0:
                item["IE_NUMERATOR"] += qty * wie
                item["HOURS"] += hours
            else:
                invalid_ie_rows += 1

        curves = defaultdict(list)
        curves_by_group = defaultdict(dict)
        for (factory, group, style, prod_date), item in daily.items():
            curves[(factory, group, style)].append((prod_date, item))
        for (factory, group, style), date_items in curves.items():
            date_items.sort(key=lambda item: item[0])
            curves_by_group[(factory, group)][style] = date_items

        predictions = []
        summary_buckets = defaultdict(list)
        coverage = defaultdict(lambda: {
            "TARGET_CURVES": 0,
            "TARGET_CURVES_WITH_ACTUAL_STAGE": 0,
            "GROUP_BASELINE_COVERAGE": 0,
            "CATEGORY_DIRECT_COVERAGE": 0,
            "CATEGORY_FALLBACK_COUNT": 0,
        })
        exclusions = defaultdict(int)
        target_curves = 0

        for (factory, group, target_style), target_dates in sorted(curves.items()):
            target_start = target_dates[0][0]
            if target_start < START_DATE:
                continue
            target_curves += 1
            quarter = quarter_for_date(target_start)
            target_type = norm(features.get(target_style, {}).get("STYLE_TYPE"))
            actual_profile = build_stage_profile(target_dates)
            group_styles = curves_by_group.get((factory, group), {})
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
                cover = coverage[(quarter, stage)]
                cover["TARGET_CURVES"] += 1
                if stage not in actual_profile:
                    continue
                cover["TARGET_CURVES_WITH_ACTUAL_STAGE"] += 1

                group_peers = {}
                for peer_style in group_styles:
                    if peer_style == target_style:
                        continue
                    profile = prior_profile(peer_style)
                    if stage in profile:
                        group_peers[peer_style] = profile[stage]["IE_PERCENT"]

                if len(group_peers) < min_group:
                    exclusions["GROUP_PRIOR_PEERS_BELOW_MIN"] += 1
                    continue

                group_prediction = median(group_peers.values())
                category_peers = {}
                if target_type and not is_undetermined(target_type):
                    for peer_style, peer_ie in group_peers.items():
                        peer_type = norm(features.get(peer_style, {}).get("STYLE_TYPE"))
                        if peer_type == target_type:
                            category_peers[peer_style] = peer_ie

                direct_category = len(category_peers) >= min_category
                if direct_category:
                    category_prediction = median(category_peers.values())
                    category_source = "GROUP_STYLE_TYPE"
                    cover["CATEGORY_DIRECT_COVERAGE"] += 1
                else:
                    category_prediction = group_prediction
                    category_source = "GROUP_FALLBACK"
                    cover["CATEGORY_FALLBACK_COUNT"] += 1
                    exclusions["CATEGORY_PRIOR_PEERS_BELOW_MIN_OR_MISSING"] += 1

                actual_ie = actual_profile[stage]["IE_PERCENT"]
                latest_peer_date = max(
                    prior_profile(peer_style)[stage]["LATEST_DATE"]
                    for peer_style in group_peers
                )
                if latest_peer_date >= target_start:
                    raise CommandError(
                        "Look-ahead check failed: peer production date is not "
                        "strictly earlier than target first production date."
                    )

                row = {
                    "FACTORY": factory,
                    "GROUP": group,
                    "TARGET_STYLE": target_style,
                    "TARGET_STYLE_TYPE": target_type,
                    "MASTER_SEASON": features.get(target_style, {}).get("SEASON", ""),
                    "TARGET_FIRST_PROD_DATE": target_start.isoformat(),
                    "TARGET_START_QUARTER": quarter,
                    "LEARNING_STAGE": stage,
                    "ACTUAL_IE_PERCENT": round(actual_ie, 4),
                    "TARGET_VALID_DAYS": actual_profile[stage]["VALID_DAYS"],
                    "GROUP_PEER_COUNT": len(group_peers),
                    "GROUP_PREDICTED_IE_PERCENT": round(group_prediction, 4),
                    "GROUP_ABS_ERROR_PP": round(abs(actual_ie - group_prediction), 4),
                    "CATEGORY_PEER_COUNT": len(category_peers),
                    "CATEGORY_PREDICTED_IE_PERCENT": round(category_prediction, 4),
                    "CATEGORY_ABS_ERROR_PP": round(abs(actual_ie - category_prediction), 4),
                    "CATEGORY_MODEL_SOURCE": category_source,
                    "GROUP_LATEST_HISTORY_DATE": latest_peer_date.isoformat(),
                    "NO_LOOKAHEAD_CHECK": "PASS",
                }
                predictions.append(row)
                summary_buckets[(stage, "ALL")].append(row)
                summary_buckets[("ALL", "ALL")].append(row)
                summary_buckets[(stage, quarter)].append(row)
                summary_buckets[("ALL", quarter)].append(row)
                cover["GROUP_BASELINE_COVERAGE"] += 1

        summary_rows = []
        periods = sorted({period for _, period in summary_buckets if period != "ALL"})
        summary_keys = [("ALL", "ALL")]
        summary_keys.extend((stage, "ALL") for stage in STAGES)
        summary_keys.extend(("ALL", period) for period in periods)
        summary_keys.extend((stage, period) for period in periods for stage in STAGES)

        for stage, period in summary_keys:
            rows = summary_buckets[(stage, period)]
            if not rows:
                continue
            summary_rows.append({
                "SAMPLE_SCOPE": "FULL_GROUP_BASELINE_SAMPLE",
                "LEARNING_STAGE": stage,
                "TARGET_START_QUARTER": period,
                **summarize(rows, "GROUP", "GROUP_ABS_ERROR_PP", iterations, seed),
            })
            summary_rows.append({
                "SAMPLE_SCOPE": "FULL_GROUP_BASELINE_SAMPLE",
                "LEARNING_STAGE": stage,
                "TARGET_START_QUARTER": period,
                **summarize(rows, "GROUP_STYLE_TYPE_WITH_FALLBACK",
                            "CATEGORY_ABS_ERROR_PP", iterations, seed),
            })
            direct_rows = [
                row for row in rows if row["CATEGORY_MODEL_SOURCE"] == "GROUP_STYLE_TYPE"
            ]
            if direct_rows:
                summary_rows.append({
                    "SAMPLE_SCOPE": "STYLE_TYPE_DIRECT_ONLY",
                    "LEARNING_STAGE": stage,
                    "TARGET_START_QUARTER": period,
                    **summarize(direct_rows, "GROUP_STYLE_TYPE_DIRECT",
                                "CATEGORY_ABS_ERROR_PP", iterations, seed),
                })

        coverage_rows = []
        for (quarter, stage), item in sorted(coverage.items()):
            coverage_rows.append({
                "TARGET_START_QUARTER": quarter,
                "LEARNING_STAGE": stage,
                **{
                    key: value for key, value in item.items()
                },
            })

        suffix_text = f"_{suffix}" if suffix else ""
        report_dir = Path(settings.BASE_DIR) / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        prediction_path = report_dir / f"dailyfob_style_type_temporal_predictions{suffix_text}.csv"
        summary_path = report_dir / f"dailyfob_style_type_temporal_summary{suffix_text}.csv"
        coverage_path = report_dir / f"dailyfob_style_type_temporal_coverage{suffix_text}.csv"

        prediction_fields = [
            "FACTORY", "GROUP", "TARGET_STYLE", "TARGET_STYLE_TYPE",
            "MASTER_SEASON", "TARGET_FIRST_PROD_DATE", "TARGET_START_QUARTER",
            "LEARNING_STAGE", "ACTUAL_IE_PERCENT", "TARGET_VALID_DAYS",
            "GROUP_PEER_COUNT", "GROUP_PREDICTED_IE_PERCENT", "GROUP_ABS_ERROR_PP",
            "CATEGORY_PEER_COUNT", "CATEGORY_PREDICTED_IE_PERCENT",
            "CATEGORY_ABS_ERROR_PP", "CATEGORY_MODEL_SOURCE",
            "GROUP_LATEST_HISTORY_DATE", "NO_LOOKAHEAD_CHECK",
        ]
        summary_fields = [
            "SAMPLE_SCOPE", "LEARNING_STAGE", "TARGET_START_QUARTER",
            "MODEL_NAME", "PREDICTION_COUNT", "DISTINCT_TARGET_STYLE_COUNT",
            "MAE_PP", "GROUP_BASELINE_MAE_PP", "IMPROVEMENT_VS_GROUP_PP",
            "STYLE_BALANCED_MAE_PP", "STYLE_BALANCED_GROUP_MAE_PP",
            "STYLE_BALANCED_IMPROVEMENT_PP", "BOOTSTRAP_95CI_LOW_PP",
            "BOOTSTRAP_95CI_HIGH_PP", "BOOTSTRAP_STYLE_CLUSTERS",
        ]
        coverage_fields = [
            "TARGET_START_QUARTER", "LEARNING_STAGE", "TARGET_CURVES",
            "TARGET_CURVES_WITH_ACTUAL_STAGE", "GROUP_BASELINE_COVERAGE",
            "CATEGORY_DIRECT_COVERAGE", "CATEGORY_FALLBACK_COUNT",
        ]
        write_csv(prediction_path, prediction_fields, predictions)
        write_csv(summary_path, summary_fields, summary_rows)
        write_csv(coverage_path, coverage_fields, coverage_rows)

        self.stdout.write(self.style.SUCCESS("=== STYLE TYPE TEMPORAL VALIDATION ==="))
        self.stdout.write("Read-only: no database records were changed.")
        self.stdout.write("M0: FACTORY + GROUP + learning stage; median prior peer IE.")
        self.stdout.write(
            "M1: FACTORY + GROUP + STYLE TYPE + learning stage; "
            "median prior same-category peer IE."
        )
        self.stdout.write("Join: DialyFob.ftystyle_text -> Style_fty.style_text.")
        self.stdout.write(
            "IE: SUM(QTY * WIE) / SUM(actual sewing hours) * 100; "
            "only WIE > 0 and HOURS > 0."
        )
        self.stdout.write(
            "Learning day: ordinal positive-QTY production date; "
            "minimum 3 valid IE days per evaluated stage."
        )
        self.stdout.write(
            f"Source rows: {source_rows:,}; invalid IE rows: {invalid_ie_rows:,}; "
            f"blank dimension rows: {blank_dimension_rows:,}"
        )
        self.stdout.write(
            f"Style types loaded: {len(features):,}; ambiguous master styles: "
            f"{ambiguous_count:,}; no informative season: {no_informative_count:,}"
        )
        self.stdout.write(f"Target curves since {START_DATE}: {target_curves:,}")
        self.stdout.write(f"Predictions: {len(predictions):,}")
        self.stdout.write(f"Exclusions: {dict(exclusions)}")
        self.stdout.write(f"Predictions CSV: {prediction_path}")
        self.stdout.write(f"Summary CSV: {summary_path}")
        self.stdout.write(f"Coverage CSV: {coverage_path}")
        self.stdout.write(
            "Temporal caveat: Style_fty has no effective-dated history; "
            "features use the current latest informative season."
        )
        self.stdout.write(self.style.SUCCESS("Completed."))
