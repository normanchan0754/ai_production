import csv
import random
from collections import defaultdict
from itertools import chain
from pathlib import Path
from statistics import mean, median

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


START_DATE = "2025-01-01"
STAGES = ("D01-03", "D04-10", "D11-20", "D21+")
RELATIONS = ("BASESTYLE", "SIMILAR")
MIN_VALID_DAYS_PER_STAGE = 3
DEFAULT_MIN_FAMILY_PEERS = 2
DEFAULT_MIN_GROUP_PEERS = 5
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
    return result if result == result and abs(result) != float("inf") else None


def read_csv(path):
    if not path.exists():
        raise CommandError(f"Required input file not found: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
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


def valid_reference(value):
    return norm(value) not in {"", "(空白)", "NONE", "NULL", "N/A", "NAN"}


def connected_components(edges):
    parent = {}

    def find(item):
        parent.setdefault(item, item)
        if parent[item] != item:
            parent[item] = find(parent[item])
        return parent[item]

    def union(left, right):
        root_left = find(left)
        root_right = find(right)
        if root_left != root_right:
            parent[max(root_left, root_right)] = min(root_left, root_right)

    for left, right in edges:
        union(left, right)

    result = {}
    for item in parent:
        result[item] = find(item)
    return result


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


def bootstrap_style_improvement(rows, iterations, seed):
    # Each STYLE is one resampling cluster. All its factories, GROUPs,
    # relations and learning stages remain together in each bootstrap draw.
    errors_by_style = defaultdict(list)
    for row in rows:
        errors_by_style[row["TARGET_STYLE"]].append(
            row["GROUP_ABS_ERROR_PP"] - row["FAMILY_ABS_ERROR_PP"]
        )

    style_improvements = {
        style: mean(values)
        for style, values in errors_by_style.items()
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


def summarize(rows, iterations, seed):
    if not rows:
        return {
            "HELD_OUT_PREDICTION_COUNT": 0,
            "DISTINCT_TARGET_STYLE_COUNT": 0,
            "FAMILY_COUNT": 0,
            "FAMILY_MAE_PP": "",
            "GROUP_BASELINE_MAE_PP": "",
            "MAE_IMPROVEMENT_PP": "",
            "MAE_IMPROVEMENT_PCT": "",
            "FAMILY_BEATS_GROUP_PCT": "",
            "STYLE_BALANCED_FAMILY_MAE_PP": "",
            "STYLE_BALANCED_GROUP_MAE_PP": "",
            "STYLE_BALANCED_MAE_IMPROVEMENT_PP": "",
            "BOOTSTRAP_95CI_LOW_PP": "",
            "BOOTSTRAP_95CI_HIGH_PP": "",
            "BOOTSTRAP_STYLE_CLUSTERS": 0,
            "IMPROVEMENT_SIGNAL": "NO_PREDICTIONS",
            "MEDIAN_FAMILY_PEER_COUNT": "",
            "MEDIAN_GROUP_PEER_COUNT": "",
        }

    family_errors = [row["FAMILY_ABS_ERROR_PP"] for row in rows]
    group_errors = [row["GROUP_ABS_ERROR_PP"] for row in rows]
    row_improvement = mean(
        row["GROUP_ABS_ERROR_PP"] - row["FAMILY_ABS_ERROR_PP"]
        for row in rows
    )
    family_mae = mean(family_errors)
    group_mae = mean(group_errors)

    errors_by_style = defaultdict(lambda: {"family": [], "group": []})
    for row in rows:
        item = errors_by_style[row["TARGET_STYLE"]]
        item["family"].append(row["FAMILY_ABS_ERROR_PP"])
        item["group"].append(row["GROUP_ABS_ERROR_PP"])

    style_family_mae = {
        style: mean(values["family"])
        for style, values in errors_by_style.items()
    }
    style_group_mae = {
        style: mean(values["group"])
        for style, values in errors_by_style.items()
    }
    style_balanced_family_mae = mean(style_family_mae.values())
    style_balanced_group_mae = mean(style_group_mae.values())
    style_balanced_improvement = (
        style_balanced_group_mae - style_balanced_family_mae
    )

    ci_low, ci_high, cluster_count = bootstrap_style_improvement(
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

    baseline_mae_improvement_pct = (
        row_improvement / group_mae * 100 if group_mae else ""
    )
    beats_pct = (
        sum(row["FAMILY_ABS_ERROR_PP"] < row["GROUP_ABS_ERROR_PP"] for row in rows)
        / len(rows) * 100
    )

    return {
        "HELD_OUT_PREDICTION_COUNT": len(rows),
        "DISTINCT_TARGET_STYLE_COUNT": len(errors_by_style),
        "FAMILY_COUNT": len({
            (row["FACTORY"], row["GROUP"], row["FAMILY_ID"])
            for row in rows
        }),
        "FAMILY_MAE_PP": round(family_mae, 4),
        "GROUP_BASELINE_MAE_PP": round(group_mae, 4),
        "MAE_IMPROVEMENT_PP": round(row_improvement, 4),
        "MAE_IMPROVEMENT_PCT": (
            round(baseline_mae_improvement_pct, 2)
            if baseline_mae_improvement_pct != "" else ""
        ),
        "FAMILY_BEATS_GROUP_PCT": round(beats_pct, 2),
        "STYLE_BALANCED_FAMILY_MAE_PP": round(style_balanced_family_mae, 4),
        "STYLE_BALANCED_GROUP_MAE_PP": round(style_balanced_group_mae, 4),
        "STYLE_BALANCED_MAE_IMPROVEMENT_PP": round(style_balanced_improvement, 4),
        "BOOTSTRAP_95CI_LOW_PP": ci_low,
        "BOOTSTRAP_95CI_HIGH_PP": ci_high,
        "BOOTSTRAP_STYLE_CLUSTERS": cluster_count,
        "IMPROVEMENT_SIGNAL": signal,
        "MEDIAN_FAMILY_PEER_COUNT": round(median(
            row["FAMILY_PEER_COUNT"] for row in rows
        ), 2),
        "MEDIAN_GROUP_PEER_COUNT": round(median(
            row["GROUP_PEER_COUNT"] for row in rows
        ), 2),
    }


class Command(BaseCommand):
    help = (
        "Validate BASESTYLE / SIMILAR predictions against the full eligible "
        "FACTORY + GROUP + learning-stage style universe. Read-only; no DB writes."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--min-family-peers",
            type=int,
            default=DEFAULT_MIN_FAMILY_PEERS,
            help="Minimum other styles required in the same family (default: 2).",
        )
        parser.add_argument(
            "--min-group-peers",
            type=int,
            default=DEFAULT_MIN_GROUP_PEERS,
            help="Minimum other styles required for the full GROUP baseline (default: 5).",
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

        report_dir = Path(settings.BASE_DIR) / "reports"
        pair_rows = read_csv(
            report_dir / "dailyfob_style_similarity_pairs.csv"
        )

        try:
            daily_model = apps.get_model("pki", "DialyFob")
        except LookupError as exc:
            raise CommandError("Cannot find pki.DialyFob.") from exc

        # ------------------------------------------------------------
        # 1. Build customer-consistent style families from the V1 pair file.
        #    Use only same-customer links. SIMILAR components must not be
        #    joined through a customer-mismatch edge.
        # ------------------------------------------------------------
        basestyle_members = defaultdict(set)
        similar_edges = defaultdict(list)
        excluded_customer_mismatch_pairs = 0
        invalid_family_pairs = 0
        seen_pair_keys = set()

        for row in pair_rows:
            factory = norm(row.get("FACTORY"))
            relation = norm(row.get("RELATION_TYPE"))
            style_a = norm(row.get("STYLE_A"))
            style_b = norm(row.get("STYLE_B"))
            if relation not in RELATIONS or not factory or not style_a or not style_b:
                continue

            pair_key = (factory, relation, *sorted((style_a, style_b)))
            if pair_key in seen_pair_keys:
                continue
            seen_pair_keys.add(pair_key)

            if norm(row.get("CUSTOMER_MATCH")) != "YES":
                excluded_customer_mismatch_pairs += 1
                continue

            if relation == "BASESTYLE":
                base_value = norm(row.get("REFERENCE_VALUE"))
                if not valid_reference(base_value):
                    invalid_family_pairs += 1
                    continue
                basestyle_members[(factory, base_value)].update((style_a, style_b))
            else:
                similar_edges[factory].append((style_a, style_b))

        # (factory, style) -> [(relation, family_id), ...]
        families_by_style = defaultdict(list)
        basestyle_family_count = 0
        for (factory, base_value), members in basestyle_members.items():
            family_id = base_value
            basestyle_family_count += 1
            for style in members:
                families_by_style[(factory, style)].append(
                    ("BASESTYLE", family_id)
                )

        similar_family_count = 0
        for factory, edges in similar_edges.items():
            components = connected_components(edges)
            component_members = defaultdict(set)
            for style, root in components.items():
                component_members[root].add(style)

            for root, members in component_members.items():
                if len(members) < 2:
                    continue
                family_id = f"{factory}:{root}"
                similar_family_count += 1
                for style in members:
                    families_by_style[(factory, style)].append(
                        ("SIMILAR", family_id)
                    )

        # ------------------------------------------------------------
        # 2. Read DialyFob and build exact daily IE aggregates using
        #    FTYSTYLE_TEXT, matching the style key used by V1 family pairs.
        #    Do not use the separate learning-curve CSV's STYLE_TEXT field.
        # ------------------------------------------------------------
        queryset = daily_model.objects.filter(
            prod_date__gte=START_DATE,
            qty_int__gt=0,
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
            "QTY": 0.0,
            "IE_NUMERATOR": 0.0,
            "HOURS": 0.0,
            "SOURCE_ROWS": 0,
        })
        source_rows = 0
        invalid_ie_source_rows = 0

        for row in queryset.iterator(chunk_size=5000):
            source_rows += 1
            factory = norm(row.get("fty_text"))
            group = norm(row.get("group_text"))
            style = norm(row.get("ftystyle_text"))
            prod_date = row.get("prod_date")
            if not factory or not group or not style or not prod_date:
                continue

            qty = number(row.get("qty_int")) or 0.0
            wie = number(row.get("wkie_float")) or 0.0
            hours = number(row.get("wkhour_float")) or 0.0
            if qty <= 0:
                continue

            key = (factory, group, style, prod_date)
            item = daily[key]
            item["QTY"] += qty
            item["SOURCE_ROWS"] += 1

            if wie > 0 and hours > 0:
                item["IE_NUMERATOR"] += qty * wie
                item["HOURS"] += hours
            else:
                invalid_ie_source_rows += 1

        # ------------------------------------------------------------
        # 3. Derive IE by FACTORY + GROUP + FTYSTYLE + learning stage.
        #    LEARNING_DAY counts every positive-QTY production date.
        #    IE uses only rows with WIE > 0 and HOURS > 0.
        #    A style-stage is eligible with at least 3 valid IE dates.
        # ------------------------------------------------------------
        curves = defaultdict(list)
        for (factory, group, style, prod_date), item in daily.items():
            curves[(factory, group, style)].append((prod_date, item))

        style_stage = {}
        for (factory, group, style), date_items in curves.items():
            date_items.sort(key=lambda item: item[0])
            stage_totals = defaultdict(lambda: {
                "IE_NUMERATOR": 0.0,
                "HOURS": 0.0,
                "VALID_DAYS": 0,
                "PRODUCTION_DAYS": 0,
            })

            for learning_day, (_, daily_item) in enumerate(date_items, start=1):
                stage = stage_for_day(learning_day)
                total = stage_totals[stage]
                total["PRODUCTION_DAYS"] += 1
                if daily_item["HOURS"] > 0 and daily_item["IE_NUMERATOR"] > 0:
                    total["IE_NUMERATOR"] += daily_item["IE_NUMERATOR"]
                    total["HOURS"] += daily_item["HOURS"]
                    total["VALID_DAYS"] += 1

            for stage, total in stage_totals.items():
                if (
                    total["VALID_DAYS"] < MIN_VALID_DAYS_PER_STAGE
                    or total["HOURS"] <= 0
                ):
                    continue
                style_stage[(factory, group, style, stage)] = {
                    "IE_PERCENT": total["IE_NUMERATOR"] / total["HOURS"] * 100,
                    "VALID_DAYS": total["VALID_DAYS"],
                    "PRODUCTION_DAYS": total["PRODUCTION_DAYS"],
                    "HOURS": total["HOURS"],
                }

        # Full GROUP baseline universe: every eligible FTYSTYLE in the same
        # FACTORY + GROUP + stage, regardless of family-pair membership.
        baseline_styles = defaultdict(dict)
        family_styles = defaultdict(dict)
        for (factory, group, style, stage), value in style_stage.items():
            baseline_styles[(factory, group, stage)][style] = value
            for relation, family_id in families_by_style.get((factory, style), []):
                family_key = (factory, group, relation, family_id, stage)
                family_styles[family_key][style] = value

        # ------------------------------------------------------------
        # 4. Leave-one-style-out predictions:
        #    FAMILY = median of other styles in the same family/GROUP/stage.
        #    GROUP = median of all other eligible styles in the full
        #            FACTORY/GROUP/stage universe.
        # ------------------------------------------------------------
        prediction_rows = []
        exclusion_counts = defaultdict(int)
        summary_buckets = defaultdict(list)

        for family_key, family_data in sorted(family_styles.items()):
            factory, group, relation, family_id, stage = family_key
            if len(family_data) < min_family_peers + 1:
                exclusion_counts[(relation, stage, "FAMILY_TOO_SMALL")] += len(family_data)
                continue

            all_group_styles = baseline_styles.get((factory, group, stage), {})
            for target_style, target in sorted(family_data.items()):
                family_peers = [
                    item["IE_PERCENT"]
                    for style, item in family_data.items()
                    if style != target_style
                ]
                group_peers = [
                    item["IE_PERCENT"]
                    for style, item in all_group_styles.items()
                    if style != target_style
                ]

                if len(family_peers) < min_family_peers:
                    exclusion_counts[(relation, stage, "FAMILY_PEERS_BELOW_MIN")] += 1
                    continue
                if len(group_peers) < min_group_peers:
                    exclusion_counts[(relation, stage, "GROUP_PEERS_BELOW_MIN")] += 1
                    continue

                family_prediction = median(family_peers)
                group_prediction = median(group_peers)
                family_error = abs(target["IE_PERCENT"] - family_prediction)
                group_error = abs(target["IE_PERCENT"] - group_prediction)

                record = {
                    "FACTORY": factory,
                    "GROUP": group,
                    "RELATION_TYPE": relation,
                    "FAMILY_ID": family_id,
                    "LEARNING_STAGE": stage,
                    "TARGET_STYLE": target_style,
                    "ACTUAL_IE_PERCENT": round(target["IE_PERCENT"], 4),
                    "TARGET_VALID_DAYS": target["VALID_DAYS"],
                    "FAMILY_PEER_COUNT": len(family_peers),
                    "FAMILY_PREDICTED_IE_PERCENT": round(family_prediction, 4),
                    "FAMILY_ABS_ERROR_PP": round(family_error, 4),
                    "GROUP_PEER_COUNT": len(group_peers),
                    "GROUP_PREDICTED_IE_PERCENT": round(group_prediction, 4),
                    "GROUP_ABS_ERROR_PP": round(group_error, 4),
                    "MAE_IMPROVEMENT_PP": round(group_error - family_error, 4),
                    "FAMILY_BEATS_GROUP": (
                        "YES" if family_error < group_error
                        else "TIE" if family_error == group_error
                        else "NO"
                    ),
                }
                prediction_rows.append(record)
                summary_buckets[(relation, stage)].append(record)
                summary_buckets[(relation, "ALL")].append(record)

        # ------------------------------------------------------------
        # 5. Summaries with row-weighted metrics and STYLE-balanced metrics.
        #    CI is the paired mean improvement under STYLE-cluster bootstrap.
        # ------------------------------------------------------------
        summary_rows = []
        for relation in RELATIONS:
            for stage in (*STAGES, "ALL"):
                rows = summary_buckets[(relation, stage)]
                stats = summarize(rows, bootstrap_iterations, random_seed)
                summary_rows.append({
                    "RELATION_TYPE": relation,
                    "LEARNING_STAGE": stage,
                    **stats,
                })

        # ------------------------------------------------------------
        # 6. Coverage and audit output, including the full GROUP universe.
        # ------------------------------------------------------------
        coverage_rows = []
        for relation in RELATIONS:
            for stage in (*STAGES, "ALL"):
                rows = summary_buckets[(relation, stage)]
                group_keys = {
                    (key[0], key[1], key[2])
                    for key in baseline_styles
                    if key[2] == stage or stage == "ALL"
                }
                group_style_count = sum(
                    len(styles)
                    for key, styles in baseline_styles.items()
                    if key[2] == stage or stage == "ALL"
                )
                family_keys = {
                    (key[0], key[1], key[3], key[4])
                    for key in family_styles
                    if key[2] == relation and (key[4] == stage or stage == "ALL")
                }
                coverage_rows.append({
                    "RELATION_TYPE": relation,
                    "LEARNING_STAGE": stage,
                    "FULL_GROUP_STAGE_KEY_COUNT": len(group_keys),
                    "FULL_GROUP_STYLE_STAGE_COUNT": group_style_count,
                    "FAMILY_GROUP_STAGE_KEY_COUNT": len(family_keys),
                    "PREDICTION_ROW_COUNT": len(rows),
                    "DISTINCT_TARGET_STYLE_COUNT": len({
                        row["TARGET_STYLE"] for row in rows
                    }),
                    "MIN_FAMILY_PEERS": min_family_peers,
                    "MIN_GROUP_PEERS": min_group_peers,
                })

        audit_row = {
            "RELATION_TYPE": "AUDIT",
            "LEARNING_STAGE": "ALL",
            "SOURCE_DIALYFOB_ROWS": source_rows,
            "DAILY_FACTORY_GROUP_STYLE_DATE_ROWS": len(daily),
            "ELIGIBLE_STYLE_STAGE_ROWS": len(style_stage),
            "FULL_GROUP_STAGE_KEYS": len(baseline_styles),
            "BASESTYLE_FAMILY_COUNT": basestyle_family_count,
            "SIMILAR_COMPONENT_COUNT": similar_family_count,
            "CUSTOMER_MISMATCH_PAIRS_EXCLUDED": excluded_customer_mismatch_pairs,
            "INVALID_FAMILY_PAIRS": invalid_family_pairs,
            "INVALID_IE_SOURCE_ROWS": invalid_ie_source_rows,
            "PREDICTION_ROWS": len(prediction_rows),
            "MIN_VALID_DAYS_PER_STAGE": MIN_VALID_DAYS_PER_STAGE,
            "MIN_FAMILY_PEERS": min_family_peers,
            "MIN_GROUP_PEERS": min_group_peers,
            "BOOTSTRAP_ITERATIONS": bootstrap_iterations,
            "RANDOM_SEED": random_seed,
            "BASELINE_SOURCE": "DialyFob ORM, FTYSTYLE_TEXT, full eligible FACTORY+GROUP+stage universe",
        }
        for (relation, stage, reason), count in sorted(exclusion_counts.items()):
            audit_row[f"EXCLUDED_{relation}_{stage}_{reason}"] = count
        coverage_rows.append(audit_row)

        prediction_path = report_dir / "dailyfob_style_similarity_v3_1_predictions.csv"
        summary_path = report_dir / "dailyfob_style_similarity_v3_1_summary.csv"
        coverage_path = report_dir / "dailyfob_style_similarity_v3_1_coverage.csv"

        prediction_fields = [
            "FACTORY", "GROUP", "RELATION_TYPE", "FAMILY_ID", "LEARNING_STAGE",
            "TARGET_STYLE", "ACTUAL_IE_PERCENT", "TARGET_VALID_DAYS",
            "FAMILY_PEER_COUNT", "FAMILY_PREDICTED_IE_PERCENT",
            "FAMILY_ABS_ERROR_PP", "GROUP_PEER_COUNT",
            "GROUP_PREDICTED_IE_PERCENT", "GROUP_ABS_ERROR_PP",
            "MAE_IMPROVEMENT_PP", "FAMILY_BEATS_GROUP",
        ]
        summary_fields = [
            "RELATION_TYPE", "LEARNING_STAGE",
            "HELD_OUT_PREDICTION_COUNT", "DISTINCT_TARGET_STYLE_COUNT",
            "FAMILY_COUNT", "FAMILY_MAE_PP", "GROUP_BASELINE_MAE_PP",
            "MAE_IMPROVEMENT_PP", "MAE_IMPROVEMENT_PCT",
            "FAMILY_BEATS_GROUP_PCT",
            "STYLE_BALANCED_FAMILY_MAE_PP",
            "STYLE_BALANCED_GROUP_MAE_PP",
            "STYLE_BALANCED_MAE_IMPROVEMENT_PP",
            "BOOTSTRAP_95CI_LOW_PP", "BOOTSTRAP_95CI_HIGH_PP",
            "BOOTSTRAP_STYLE_CLUSTERS", "IMPROVEMENT_SIGNAL",
            "MEDIAN_FAMILY_PEER_COUNT", "MEDIAN_GROUP_PEER_COUNT",
        ]
        coverage_fields = sorted({
            field for row in coverage_rows for field in row
        })

        write_csv(prediction_path, prediction_fields, prediction_rows)
        write_csv(summary_path, summary_fields, summary_rows)
        write_csv(coverage_path, coverage_fields, coverage_rows)

        self.stdout.write(self.style.SUCCESS(
            "=== STYLE SIMILARITY VALIDATION V3.1 ==="
        ))
        self.stdout.write("Read-only: no database records were changed.")
        self.stdout.write(
            "GROUP baseline: all eligible styles in FACTORY + GROUP + learning stage."
        )
        self.stdout.write(
            "Style key: DialyFob.ftystyle_text (aligned with V1 family pair keys)."
        )
        self.stdout.write(
            f"Source DialyFob rows: {source_rows:,}; daily curve rows: {len(daily):,}"
        )
        self.stdout.write(
            f"Eligible style-stage rows: {len(style_stage):,}; "
            f"full GROUP-stage keys: {len(baseline_styles):,}"
        )
        self.stdout.write(
            f"BASESTYLE families: {basestyle_family_count:,}; "
            f"SIMILAR components: {similar_family_count:,}"
        )
        self.stdout.write(
            f"Predictions: {len(prediction_rows):,}; "
            f"excluded customer-mismatch pairs: {excluded_customer_mismatch_pairs:,}"
        )
        self.stdout.write(
            f"Minimum family peers: {min_family_peers}; "
            f"minimum GROUP peers: {min_group_peers}"
        )
        self.stdout.write(
            f"STYLE-cluster bootstrap iterations: {bootstrap_iterations}; "
            f"seed: {random_seed}"
        )
        for output_path in (prediction_path, summary_path, coverage_path):
            self.stdout.write(f"Output: {output_path}")
        self.stdout.write(self.style.SUCCESS("Completed."))
