import csv
from collections import defaultdict
from pathlib import Path
from statistics import median

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


STAGES = ("D01-03", "D04-10", "D11-20", "D21+")
RELATIONS = ("BASESTYLE", "SIMILAR")
MIN_FAMILY_PEERS = 2


def read_csv(path):
    if not path.exists():
        raise CommandError(f"Required input file not found: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def norm(value):
    return (value or "").strip().upper()


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def valid_reference(value):
    value = norm(value)
    return value not in ("", "(空白)", "NONE", "NULL", "N/A", "NAN")


def pair_key(row):
    a, b = sorted((norm(row["STYLE_A"]), norm(row["STYLE_B"])))
    return norm(row["FACTORY"]), norm(row["RELATION_TYPE"]), a, b


def connected_components(edges):
    parent = {}

    def find(item):
        parent.setdefault(item, item)
        if parent[item] != item:
            parent[item] = find(parent[item])
        return parent[item]

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for a, b in edges:
        union(a, b)

    members = defaultdict(list)
    for item in parent:
        members[find(item)].append(item)

    result = {}
    for values in members.values():
        family_id = min(values)
        for item in values:
            result[item] = family_id
    return result


def mae(errors):
    return round(sum(errors) / len(errors), 4) if errors else ""


def pct(part, total):
    return round(part / total * 100, 2) if total else ""


class Command(BaseCommand):
    help = (
        "Validate whether BASESTYLE / SIMILAR families predict held-out style IE "
        "better than a GROUP-stage median. Read-only; no database writes."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--min-family-peers",
            type=int,
            default=MIN_FAMILY_PEERS,
            help="Minimum other styles required inside a family to predict a held-out style.",
        )

    def handle(self, *args, **options):
        min_family_peers = options["min_family_peers"]
        if min_family_peers < 1:
            raise CommandError("--min-family-peers must be at least 1")

        report_dir = Path(settings.BASE_DIR) / "reports"
        pair_rows = read_csv(report_dir / "dailyfob_style_similarity_pairs.csv")
        comparison_rows = read_csv(
            report_dir / "dailyfob_style_similarity_ie_comparison.csv"
        )

        # One canonical metadata row per factory / relation / unordered pair.
        pairs = {}
        for row in pair_rows:
            key = pair_key(row)
            pairs[key] = row

        # Build connected SIMILAR families independently within each factory.
        similar_edges = defaultdict(list)
        for key in pairs:
            factory, relation, style_a, style_b = key
            if relation == "SIMILAR":
                similar_edges[factory].append((style_a, style_b))

        similar_family = {}
        for factory, edges in similar_edges.items():
            for style, root in connected_components(edges).items():
                similar_family[(factory, style)] = f"{factory}:{root}"

        # Resolve each eligible pair to a family. BASESTYLE comparisons are
        # restricted to same-customer pairs to avoid cross-customer transfer.
        pair_family = {}
        excluded_customer_pairs = 0
        missing_family_pairs = 0
        for key, row in pairs.items():
            factory, relation, style_a, style_b = key
            if relation not in RELATIONS:
                continue
            if norm(row.get("CUSTOMER_MATCH")) != "YES":
                excluded_customer_pairs += 1
                continue

            if relation == "BASESTYLE":
                reference = row.get("REFERENCE_VALUE", "")
                if not valid_reference(reference):
                    missing_family_pairs += 1
                    continue
                family_id = norm(reference)
            else:
                family_id = similar_family.get((factory, style_a), "")
                if not family_id:
                    family_id = similar_family.get((factory, style_b), "")
                if not family_id:
                    missing_family_pairs += 1
                    continue
            pair_family[key] = family_id

        # Build one IE value per style / factory / group / relation / family /
        # learning stage. Repeated pair rows do not become repeated samples.
        family_styles = defaultdict(dict)
        for row in comparison_rows:
            key = pair_key(row)
            family_id = pair_family.get(key)
            if not family_id:
                continue
            factory, relation, style_a, style_b = key
            group = norm(row.get("GROUP"))
            stage = norm(row.get("LEARNING_STAGE"))
            if stage not in STAGES:
                continue

            for style, ie_col, days_col in (
                (style_a, "IE_A_PERCENT", "VALID_DAYS_A"),
                (style_b, "IE_B_PERCENT", "VALID_DAYS_B"),
            ):
                ie = number(row.get(ie_col))
                days = number(row.get(days_col))
                if ie is None or days is None:
                    continue
                group_key = (factory, group, relation, family_id, stage)
                old = family_styles[group_key].get(style)
                candidate = {"IE": ie, "VALID_DAYS": int(days)}
                if old is None or candidate["VALID_DAYS"] > old["VALID_DAYS"]:
                    family_styles[group_key][style] = candidate

        # Baseline universe contains each distinct eligible style only once
        # per factory / group / relation / stage.
        baseline_styles = defaultdict(dict)
        for (factory, group, relation, family_id, stage), styles in family_styles.items():
            base_key = (factory, group, relation, stage)
            for style, item in styles.items():
                old = baseline_styles[base_key].get(style)
                if old is None or item["VALID_DAYS"] > old["VALID_DAYS"]:
                    baseline_styles[base_key][style] = item

        prediction_rows = []
        summary_errors = defaultdict(lambda: {"family": [], "baseline": [], "wins": 0,
                                                "families": set(), "peers": []})
        for family_key, styles in sorted(family_styles.items()):
            factory, group, relation, family_id, stage = family_key
            if len(styles) < min_family_peers + 1:
                continue

            base_key = (factory, group, relation, stage)
            all_styles = baseline_styles[base_key]
            for target_style, target in sorted(styles.items()):
                family_peers = [
                    item["IE"] for style, item in styles.items()
                    if style != target_style
                ]
                if len(family_peers) < min_family_peers:
                    continue

                baseline_peers = [
                    item["IE"] for style, item in all_styles.items()
                    if style != target_style
                ]
                if len(baseline_peers) < min_family_peers:
                    continue

                family_prediction = median(family_peers)
                baseline_prediction = median(baseline_peers)
                family_error = abs(target["IE"] - family_prediction)
                baseline_error = abs(target["IE"] - baseline_prediction)
                prediction_rows.append({
                    "FACTORY": factory,
                    "GROUP": group,
                    "RELATION_TYPE": relation,
                    "FAMILY_ID": family_id,
                    "LEARNING_STAGE": stage,
                    "TARGET_STYLE": target_style,
                    "ACTUAL_IE_PERCENT": round(target["IE"], 4),
                    "FAMILY_PEER_COUNT": len(family_peers),
                    "FAMILY_PREDICTED_IE_PERCENT": round(family_prediction, 4),
                    "FAMILY_ABS_ERROR_PP": round(family_error, 4),
                    "GROUP_PEER_COUNT": len(baseline_peers),
                    "GROUP_PREDICTED_IE_PERCENT": round(baseline_prediction, 4),
                    "GROUP_ABS_ERROR_PP": round(baseline_error, 4),
                    "FAMILY_BEATS_GROUP": "YES" if family_error < baseline_error else (
                        "TIE" if family_error == baseline_error else "NO"
                    ),
                })

                for bucket in (
                    (relation, stage),
                    (relation, "ALL"),
                ):
                    stats = summary_errors[bucket]
                    stats["family"].append(family_error)
                    stats["baseline"].append(baseline_error)
                    stats["wins"] += int(family_error < baseline_error)
                    stats["families"].add((factory, group, family_id))
                    stats["peers"].append(len(family_peers))

        summary_rows = []
        for relation in RELATIONS:
            for stage in (*STAGES, "ALL"):
                stats = summary_errors[(relation, stage)]
                family_errors = stats["family"]
                baseline_errors = stats["baseline"]
                count = len(family_errors)
                family_mae = mae(family_errors)
                baseline_mae = mae(baseline_errors)
                improvement = (
                    round(baseline_mae - family_mae, 4)
                    if count else ""
                )
                relative = (
                    round(improvement / baseline_mae * 100, 2)
                    if count and baseline_mae else ""
                )
                summary_rows.append({
                    "RELATION_TYPE": relation,
                    "LEARNING_STAGE": stage,
                    "HELD_OUT_STYLE_COUNT": count,
                    "FAMILY_COUNT": len(stats["families"]),
                    "FAMILY_MAE_PP": family_mae,
                    "GROUP_BASELINE_MAE_PP": baseline_mae,
                    "MAE_IMPROVEMENT_PP": improvement,
                    "MAE_IMPROVEMENT_PCT": relative,
                    "FAMILY_BEATS_GROUP_PCT": pct(stats["wins"], count),
                    "MEDIAN_FAMILY_PEER_COUNT": (
                        median(stats["peers"]) if stats["peers"] else ""
                    ),
                })

        prediction_path = report_dir / "dailyfob_style_similarity_v3_predictions.csv"
        summary_path = report_dir / "dailyfob_style_similarity_v3_summary.csv"
        coverage_path = report_dir / "dailyfob_style_similarity_v3_coverage.csv"

        write_csv(prediction_path, [
            "FACTORY", "GROUP", "RELATION_TYPE", "FAMILY_ID", "LEARNING_STAGE",
            "TARGET_STYLE", "ACTUAL_IE_PERCENT", "FAMILY_PEER_COUNT",
            "FAMILY_PREDICTED_IE_PERCENT", "FAMILY_ABS_ERROR_PP",
            "GROUP_PEER_COUNT", "GROUP_PREDICTED_IE_PERCENT",
            "GROUP_ABS_ERROR_PP", "FAMILY_BEATS_GROUP",
        ], prediction_rows)
        write_csv(summary_path, [
            "RELATION_TYPE", "LEARNING_STAGE", "HELD_OUT_STYLE_COUNT",
            "FAMILY_COUNT", "FAMILY_MAE_PP", "GROUP_BASELINE_MAE_PP",
            "MAE_IMPROVEMENT_PP", "MAE_IMPROVEMENT_PCT",
            "FAMILY_BEATS_GROUP_PCT", "MEDIAN_FAMILY_PEER_COUNT",
        ], summary_rows)

        coverage_rows = []
        for relation in RELATIONS:
            eligible_families = [
                (key, styles) for key, styles in family_styles.items()
                if key[2] == relation
            ]
            for minimum in (2, 3, 4):
                coverage_rows.append({
                    "RELATION_TYPE": relation,
                    "MINIMUM_TOTAL_STYLES_IN_FAMILY": minimum,
                    "FAMILY_GROUP_STAGE_COUNT": sum(
                        len(styles) >= minimum for _, styles in eligible_families
                    ),
                    "DISTINCT_FACTORY_GROUP_FAMILY_COUNT": len({
                        (key[0], key[1], key[3])
                        for key, styles in eligible_families
                        if len(styles) >= minimum
                    }),
                    "POTENTIAL_HELD_OUT_STYLE_COUNT": sum(
                        len(styles) for _, styles in eligible_families
                        if len(styles) >= minimum
                    ),
                })
        coverage_rows.extend([
            {
                "RELATION_TYPE": "AUDIT",
                "MINIMUM_TOTAL_STYLES_IN_FAMILY": "",
                "FAMILY_GROUP_STAGE_COUNT": "",
                "DISTINCT_FACTORY_GROUP_FAMILY_COUNT": "",
                "POTENTIAL_HELD_OUT_STYLE_COUNT": "",
                "EXCLUDED_CUSTOMER_MISMATCH_PAIRS": excluded_customer_pairs,
                "PAIRS_WITHOUT_FAMILY_ID": missing_family_pairs,
                "COMPARISON_ROWS": len(comparison_rows),
                "PREDICTION_ROWS": len(prediction_rows),
                "MIN_FAMILY_PEERS_USED": min_family_peers,
            }
        ])

        write_csv(coverage_path, [
            "RELATION_TYPE", "MINIMUM_TOTAL_STYLES_IN_FAMILY",
            "FAMILY_GROUP_STAGE_COUNT", "DISTINCT_FACTORY_GROUP_FAMILY_COUNT",
            "POTENTIAL_HELD_OUT_STYLE_COUNT", "EXCLUDED_CUSTOMER_MISMATCH_PAIRS",
            "PAIRS_WITHOUT_FAMILY_ID", "COMPARISON_ROWS", "PREDICTION_ROWS",
            "MIN_FAMILY_PEERS_USED",
        ], coverage_rows)

        self.stdout.write(self.style.SUCCESS("=== STYLE SIMILARITY VALIDATION V3 ==="))
        self.stdout.write("Read-only: no database records were changed.")
        self.stdout.write(f"Eligible family/group/stage keys: {len(family_styles):,}")
        self.stdout.write(f"Held-out predictions: {len(prediction_rows):,}")
        self.stdout.write(f"Excluded customer-mismatch pairs: {excluded_customer_pairs:,}")
        self.stdout.write(f"Pairs without a usable family ID: {missing_family_pairs:,}")
        self.stdout.write(f"Minimum family peers: {min_family_peers}")
        for path in (prediction_path, summary_path, coverage_path):
            self.stdout.write(f"Output: {path}")
        self.stdout.write(self.style.SUCCESS("Completed."))
