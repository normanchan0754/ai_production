import csv
from collections import defaultdict
from pathlib import Path
from statistics import median

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


MIN_STAGE_STYLES = 3
MIN_SLICE_STYLES = 5
SHRINKAGE_PRIOR_STYLES = 10


def read_csv(path):
    if not path.exists():
        raise CommandError(f"Missing input file: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def clean(value):
    return str(value or "").strip()


def shrink_to_parent(raw_value, style_count, parent_value):
    weight = style_count / (style_count + SHRINKAGE_PRIOR_STYLES)
    adjusted = parent_value + (raw_value - parent_value) * weight
    return weight, adjusted


def make_output(level, factory, group, customer, category, stage,
                style_count, observation_count, raw_delta, parent_delta,
                parent_level):
    weight, adjusted = shrink_to_parent(
        raw_delta, style_count, parent_delta
    )
    return {
        "LEVEL": level,
        "FACTORY": factory,
        "GROUP": group,
        "CUSTOMER_TEXT": customer,
        "CATEGORY": category,
        "LEARNING_STAGE": stage,
        "STYLE_COUNT": style_count,
        "OBSERVATION_COUNT": observation_count,
        "RAW_DELTA_IE_PP": round(raw_delta, 3),
        "PARENT_LEVEL": parent_level,
        "PARENT_DELTA_IE_PP": round(parent_delta, 3),
        "SHRINKAGE_WEIGHT": round(weight, 4),
        "ADJUSTED_DELTA_IE_PP": round(adjusted, 3),
        "IE_EFFICIENCY_ADJUSTMENT_PP": round(1 + adjusted / 100, 5),
    }


class Command(BaseCommand):
    help = (
        "Build hierarchical, shrinkage-adjusted GROUP capability factors "
        "from matched historical IE comparisons."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        source_path = report_dir / "dailyfob_group_customer_category_stage_detail.csv"
        source = read_csv(source_path)

        groups = defaultdict(list)
        stages = defaultdict(list)
        slices = defaultdict(list)

        for row in source:
            factory = clean(row.get("FACTORY"))
            group = clean(row.get("GROUP"))
            style = clean(row.get("STYLE"))
            customer = clean(row.get("CUSTOMER_TEXT"))
            category = clean(row.get("CATEGORY"))
            stage = clean(row.get("LEARNING_STAGE"))

            try:
                delta = float(row.get("DELTA_IE_PP"))
                hours = float(row.get("VALID_IE_HOURS") or 0)
            except (TypeError, ValueError):
                continue

            if not all((factory, group, style, customer, category, stage)):
                continue
            if hours <= 0:
                continue

            item = {
                "style": style,
                "customer": customer,
                "category": category,
                "stage": stage,
                "delta": delta,
            }
            group_key = (factory, group)
            groups[group_key].append(item)
            stages[group_key + (stage,)].append(item)
            slices[group_key + (customer, category, stage)].append(item)

        if not groups:
            raise CommandError("No valid matched GROUP comparison rows found.")

        overall_rows = []
        stage_rows = []
        slice_rows = []
        overall_parent = {}
        stage_parent = {}

        # LEVEL 1: GROUP baseline, balanced across eligible learning stages.
        for (factory, group), items in sorted(groups.items()):
            stage_values = []
            for stage in sorted({item["stage"] for item in items}):
                stage_items = [
                    item for item in items if item["stage"] == stage
                ]
                style_count = len({item["style"] for item in stage_items})
                if style_count >= MIN_STAGE_STYLES:
                    stage_values.append(median(
                        item["delta"] for item in stage_items
                    ))

            if not stage_values:
                continue

            style_count = len({item["style"] for item in items})
            raw = median(stage_values)
            weight, adjusted = shrink_to_parent(raw, style_count, 0.0)
            overall_parent[(factory, group)] = adjusted

            overall_rows.append({
                "LEVEL": "GROUP",
                "FACTORY": factory,
                "GROUP": group,
                "STYLE_COUNT": style_count,
                "OBSERVATION_COUNT": len(items),
                "ELIGIBLE_STAGE_COUNT": len(stage_values),
                "RAW_DELTA_IE_PP": round(raw, 3),
                "PARENT_LEVEL": "ZERO_BASELINE",
                "PARENT_DELTA_IE_PP": 0.0,
                "SHRINKAGE_WEIGHT": round(weight, 4),
                "ADJUSTED_DELTA_IE_PP": round(adjusted, 3),
                "IE_EFFICIENCY_ADJUSTMENT_PP": round(1 + adjusted / 100, 5),
            })

        # LEVEL 2: GROUP x LEARNING STAGE, partially pooled to GROUP baseline.
        for (factory, group, stage), items in sorted(stages.items()):
            style_count = len({item["style"] for item in items})
            if style_count < MIN_STAGE_STYLES:
                continue

            parent = overall_parent.get((factory, group))
            if parent is None:
                continue

            raw = median(item["delta"] for item in items)
            row = make_output(
                "GROUP_STAGE", factory, group, "", "", stage,
                style_count, len(items), raw, parent, "GROUP",
            )
            stage_rows.append(row)
            stage_parent[(factory, group, stage)] = (
                row["ADJUSTED_DELTA_IE_PP"] / 1.0
            )

        # LEVEL 3: GROUP x CUSTOMER x CATEGORY x STAGE.
        # Pool to the matching GROUP_STAGE estimate; fallback to GROUP.
        for (factory, group, customer, category, stage), items in sorted(slices.items()):
            style_count = len({item["style"] for item in items})
            if style_count < MIN_SLICE_STYLES:
                continue

            group_key = (factory, group)
            parent = stage_parent.get(
                group_key + (stage,), overall_parent.get(group_key)
            )
            if parent is None:
                continue
            parent_level = (
                "GROUP_STAGE"
                if group_key + (stage,) in stage_parent
                else "GROUP"
            )

            raw = median(item["delta"] for item in items)
            slice_rows.append(make_output(
                "GROUP_CUSTOMER_CATEGORY_STAGE",
                factory, group, customer, category, stage,
                style_count, len(items), raw, parent, parent_level,
            ))

        overall_fields = [
            "LEVEL", "FACTORY", "GROUP", "STYLE_COUNT",
            "OBSERVATION_COUNT", "ELIGIBLE_STAGE_COUNT",
            "RAW_DELTA_IE_PP", "PARENT_LEVEL", "PARENT_DELTA_IE_PP",
            "SHRINKAGE_WEIGHT", "ADJUSTED_DELTA_IE_PP",
            "IE_EFFICIENCY_ADJUSTMENT_PP",
        ]
        detail_fields = [
            "LEVEL", "FACTORY", "GROUP", "CUSTOMER_TEXT", "CATEGORY",
            "LEARNING_STAGE", "STYLE_COUNT", "OBSERVATION_COUNT",
            "RAW_DELTA_IE_PP", "PARENT_LEVEL", "PARENT_DELTA_IE_PP",
            "SHRINKAGE_WEIGHT", "ADJUSTED_DELTA_IE_PP",
            "IE_EFFICIENCY_ADJUSTMENT_PP",
        ]

        overall_rows.sort(key=lambda x: (x["FACTORY"], x["GROUP"]))
        stage_rows.sort(key=lambda x: (
            x["FACTORY"], x["GROUP"], x["LEARNING_STAGE"]
        ))
        slice_rows.sort(key=lambda x: (
            x["FACTORY"], x["GROUP"], x["CUSTOMER_TEXT"],
            x["CATEGORY"], x["LEARNING_STAGE"]
        ))

        paths = [
            report_dir / "dailyfob_group_capability_factor_overall.csv",
            report_dir / "dailyfob_group_capability_factor_by_stage.csv",
            report_dir / "dailyfob_group_capability_factor_by_slice.csv",
        ]
        write_csv(paths[0], overall_fields, overall_rows)
        write_csv(paths[1], detail_fields, stage_rows)
        write_csv(paths[2], detail_fields, slice_rows)

        self.stdout.write(self.style.SUCCESS("=== GROUP CAPABILITY FACTOR V3 ==="))
        self.stdout.write("Read-only analysis; source database records are not changed.")
        self.stdout.write(f"Input rows: {len(source):,}")
        self.stdout.write(f"GROUP factors: {len(overall_rows):,}")
        self.stdout.write(f"GROUP/STAGE factors: {len(stage_rows):,}")
        self.stdout.write(f"GROUP/CUSTOMER/CATEGORY/STAGE factors: {len(slice_rows):,}")
        self.stdout.write(
            f"Shrinkage prior: {SHRINKAGE_PRIOR_STYLES} STYLE-equivalents; "
            "small samples are pulled toward the parent estimate."
        )
        self.stdout.write("Output is an additive IE percentage-point adjustment, not a capacity multiplier.")
        for path in paths:
            self.stdout.write(f"Output: {path}")
        self.stdout.write(self.style.SUCCESS("Completed."))
