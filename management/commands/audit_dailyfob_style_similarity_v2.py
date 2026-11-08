import csv
from collections import defaultdict
from pathlib import Path
from statistics import median

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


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


def pair_key(row):
    a, b = sorted((row["STYLE_A"].strip().upper(), row["STYLE_B"].strip().upper()))
    return row["FACTORY"].strip().upper(), row["RELATION_TYPE"].strip().upper(), a, b


def pct(part, total):
    return round(part / total * 100, 2) if total else ""


def connected_components(factory, edges):
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        if parent[x] != x:
            parent[x] = find(parent[x])
        return parent[x]

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for a, b in edges:
        union(a, b)

    groups = defaultdict(list)
    for style in parent:
        groups[find(style)].append(style)

    return {
        style: f"{factory}:{min(members)}"
        for members in groups.values()
        for style in members
    }


class Command(BaseCommand):
    help = (
        "Analyze style-similarity relationship overlap and family-level IE "
        "dispersion from V1 CSV reports. Read-only; no database writes."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        pair_rows = read_csv(report_dir / "dailyfob_style_similarity_pairs.csv")
        comparison_rows = read_csv(
            report_dir / "dailyfob_style_similarity_ie_comparison.csv"
        )

        # Keep one canonical row per factory / relation / unordered style pair.
        pairs = {}
        for row in pair_rows:
            pairs[pair_key(row)] = row

        # Map SIMILAR edges to graph components. This avoids treating repeated
        # references to the same connected style family as independent families.
        similar_edges = defaultdict(list)
        for key, row in pairs.items():
            factory, relation, style_a, style_b = key
            if relation == "SIMILAR":
                similar_edges[factory].append((style_a, style_b))

        similar_component = {}
        for factory, edges in similar_edges.items():
            for style, component_id in connected_components(factory, edges).items():
                similar_component[(factory, style)] = component_id

        # Pair-level overlap: a style pair can be declared by both fields.
        pair_types = defaultdict(set)
        for factory, relation, style_a, style_b in pairs:
            pair_types[(factory, style_a, style_b)].add(relation)

        overlap_rows = []
        for (factory, style_a, style_b), relations in sorted(pair_types.items()):
            overlap_rows.append({
                "FACTORY": factory,
                "STYLE_A": style_a,
                "STYLE_B": style_b,
                "BASESTYLE": "YES" if "BASESTYLE" in relations else "NO",
                "SIMILAR": "YES" if "SIMILAR" in relations else "NO",
                "RELATION_OVERLAP": "BOTH" if len(relations) == 2 else next(iter(relations)),
            })

        # Join pair metadata onto the IE comparison rows.
        family_values = defaultdict(dict)
        relation_stage_values = defaultdict(list)
        customer_stage_values = defaultdict(list)
        comparison_pair_keys = set()

        for row in comparison_rows:
            key = pair_key(row)
            pair = pairs.get(key)
            if not pair:
                continue

            factory, relation, style_a, style_b = key
            stage = row["LEARNING_STAGE"]
            customer = row["CUSTOMER_MATCH"]
            abs_delta = float(row["ABS_DELTA_PP"])
            comparison_pair_keys.add(key)

            relation_stage_values[(relation, stage)].append(abs_delta)
            customer_stage_values[(relation, customer, stage)].append(abs_delta)

            if relation == "BASESTYLE":
                family_id = pair.get("REFERENCE_VALUE", "").strip().upper()
            else:
                family_id = similar_component.get((factory, style_a), "")
                if not family_id:
                    family_id = similar_component.get((factory, style_b), "")
            if not family_id:
                continue

            # Each style is stored once per family / factory / group / stage.
            group_key = (
                factory, row["GROUP"].strip().upper(), relation, family_id, stage
            )
            for style, ie_field, days_field in (
                (style_a, "IE_A_PERCENT", "VALID_DAYS_A"),
                (style_b, "IE_B_PERCENT", "VALID_DAYS_B"),
            ):
                item_key = (group_key, style)
                candidate = {
                    "IE": float(row[ie_field]),
                    "VALID_DAYS": int(float(row[days_field])),
                    "CUSTOMER_MATCH": customer,
                }
                previous = family_values[item_key]
                if not previous or candidate["VALID_DAYS"] > previous["VALID_DAYS"]:
                    family_values[item_key] = candidate

        # Relation-stage metrics use pair-stage rows, but report the actual
        # number of unique pairs separately from the row count.
        summary_rows = []
        for relation in ("BASESTYLE", "SIMILAR"):
            for stage in ("D01-03", "D04-10", "D11-20", "D21+"):
                values = relation_stage_values.get((relation, stage), [])
                summary_rows.append({
                    "RELATION_TYPE": relation,
                    "LEARNING_STAGE": stage,
                    "PAIR_STAGE_COUNT": len(values),
                    "MEDIAN_ABS_IE_DIFFERENCE_PP": round(median(values), 3) if values else "",
                    "WITHIN_3PP_PCT": pct(sum(v <= 3 for v in values), len(values)),
                    "WITHIN_5PP_PCT": pct(sum(v <= 5 for v in values), len(values)),
                    "WITHIN_10PP_PCT": pct(sum(v <= 10 for v in values), len(values)),
                })

        customer_rows = []
        for relation in ("BASESTYLE", "SIMILAR"):
            for customer in ("YES", "NO"):
                for stage in ("D01-03", "D04-10", "D11-20", "D21+"):
                    values = customer_stage_values.get((relation, customer, stage), [])
                    customer_rows.append({
                        "RELATION_TYPE": relation,
                        "CUSTOMER_MATCH": customer,
                        "LEARNING_STAGE": stage,
                        "PAIR_STAGE_COUNT": len(values),
                        "MEDIAN_ABS_IE_DIFFERENCE_PP": round(median(values), 3) if values else "",
                        "WITHIN_5PP_PCT": pct(sum(v <= 5 for v in values), len(values)),
                        "WITHIN_10PP_PCT": pct(sum(v <= 10 for v in values), len(values)),
                    })

        # Family-level dispersion: one IE observation per distinct style,
        # rather than counting every pairwise combination as a new sample.
        family_groups = defaultdict(list)
        for (group_key, style), value in family_values.items():
            family_groups[group_key].append((style, value))

        family_rows = []
        for (factory, group, relation, family_id, stage), members in sorted(family_groups.items()):
            if len(members) < 2:
                continue
            ies = [value["IE"] for _, value in members]
            center = median(ies)
            deviations = [abs(value - center) for value in ies]
            family_rows.append({
                "FACTORY": factory,
                "GROUP": group,
                "RELATION_TYPE": relation,
                "FAMILY_ID": family_id,
                "LEARNING_STAGE": stage,
                "STYLE_COUNT": len(members),
                "FAMILY_MEDIAN_IE_PERCENT": round(center, 3),
                "MEDIAN_ABS_DEVIATION_PP": round(median(deviations), 3),
                "MAX_MIN_RANGE_PP": round(max(ies) - min(ies), 3),
            })

        family_summary_rows = []
        for relation in ("BASESTYLE", "SIMILAR"):
            for stage in ("D01-03", "D04-10", "D11-20", "D21+"):
                values = [
                    row["MEDIAN_ABS_DEVIATION_PP"]
                    for row in family_rows
                    if row["RELATION_TYPE"] == relation
                    and row["LEARNING_STAGE"] == stage
                ]
                family_summary_rows.append({
                    "RELATION_TYPE": relation,
                    "LEARNING_STAGE": stage,
                    "FAMILY_GROUP_STAGE_COUNT": len(values),
                    "MEDIAN_FAMILY_ABS_DEVIATION_PP": round(median(values), 3) if values else "",
                })

        overlap_path = report_dir / "dailyfob_style_similarity_v2_pair_overlap.csv"
        summary_path = report_dir / "dailyfob_style_similarity_v2_stage_summary.csv"
        customer_path = report_dir / "dailyfob_style_similarity_v2_customer_stage.csv"
        family_path = report_dir / "dailyfob_style_similarity_v2_family_stage.csv"
        family_summary_path = report_dir / "dailyfob_style_similarity_v2_family_summary.csv"

        write_csv(overlap_path, [
            "FACTORY", "STYLE_A", "STYLE_B", "BASESTYLE", "SIMILAR", "RELATION_OVERLAP"
        ], overlap_rows)
        write_csv(summary_path, [
            "RELATION_TYPE", "LEARNING_STAGE", "PAIR_STAGE_COUNT",
            "MEDIAN_ABS_IE_DIFFERENCE_PP", "WITHIN_3PP_PCT",
            "WITHIN_5PP_PCT", "WITHIN_10PP_PCT",
        ], summary_rows)
        write_csv(customer_path, [
            "RELATION_TYPE", "CUSTOMER_MATCH", "LEARNING_STAGE",
            "PAIR_STAGE_COUNT", "MEDIAN_ABS_IE_DIFFERENCE_PP",
            "WITHIN_5PP_PCT", "WITHIN_10PP_PCT",
        ], customer_rows)
        write_csv(family_path, [
            "FACTORY", "GROUP", "RELATION_TYPE", "FAMILY_ID", "LEARNING_STAGE",
            "STYLE_COUNT", "FAMILY_MEDIAN_IE_PERCENT",
            "MEDIAN_ABS_DEVIATION_PP", "MAX_MIN_RANGE_PP",
        ], family_rows)
        write_csv(family_summary_path, [
            "RELATION_TYPE", "LEARNING_STAGE", "FAMILY_GROUP_STAGE_COUNT",
            "MEDIAN_FAMILY_ABS_DEVIATION_PP",
        ], family_summary_rows)

        both_count = sum(row["RELATION_OVERLAP"] == "BOTH" for row in overlap_rows)
        self.stdout.write(self.style.SUCCESS("=== STYLE SIMILARITY AUDIT V2 ==="))
        self.stdout.write("Read-only: no database records were changed.")
        self.stdout.write(f"Unique factory style pairs: {len(overlap_rows):,}")
        self.stdout.write(f"Pairs declared by both BASESTYLE and SIMILAR: {both_count:,}")
        self.stdout.write(f"Comparable V1 pair-stage rows joined: {len(comparison_pair_keys):,} unique pairs")
        self.stdout.write(f"Family/group/stage rows: {len(family_rows):,}")
        for path in (
            overlap_path, summary_path, customer_path, family_path, family_summary_path
        ):
            self.stdout.write(f"Output: {path}")
        self.stdout.write(self.style.SUCCESS("Completed."))
