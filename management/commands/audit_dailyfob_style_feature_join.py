import csv
from collections import defaultdict
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


START_DATE = "2025-01-01"
FEATURE_FIELDS = (
    "style_type_text__name",
    "basestyle_text",
    "Similar_text",
    "series_text",
    "proctype_text",
    "fabric_int",
    "schcode_text",
)


def norm(value):
    if value is None:
        return ""
    return str(value).strip()


def distinct(values):
    return sorted({norm(value) for value in values if norm(value)})


class Command(BaseCommand):
    help = (
        "Audit DialyFob -> PO_erp -> Style_fty style-feature matching. "
        "Read-only; no source records are modified."
    )

    def handle(self, *args, **options):
        try:
            daily_model = apps.get_model("pki", "DialyFob")
            po_model = apps.get_model("pki", "PO_erp")
            style_model = apps.get_model("pki", "Style_fty")
        except LookupError as exc:
            raise CommandError(
                "Cannot find pki.DialyFob, pki.PO_erp or pki.Style_fty."
            ) from exc

        # DialyFob matching grain: actual factory + MPO + STYLE.
        daily_keys = set()
        for row in daily_model.objects.filter(
            prod_date__gte=START_DATE,
            qty_int__gt=0,
        ).values("fty_text", "mpo_text", "style_text").iterator(chunk_size=3000):
            factory = norm(row["fty_text"]).upper()
            mpo = norm(row["mpo_text"]).upper()
            style = norm(row["style_text"]).upper()
            if factory and mpo and style:
                daily_keys.add((factory, mpo, style))

        # PO_erp may contain many PO-item/size rows for one logical key.
        po_values = defaultdict(lambda: defaultdict(set))
        po_factory_candidates = defaultdict(set)
        po_row_count = defaultdict(int)

        po_qs = po_model.objects.exclude(mpo_text="").exclude(style_text="").values(
            "ftyname_text", "mpo_text", "style_text", "season_text"
        )
        for row in po_qs.iterator(chunk_size=5000):
            factory = norm(row["ftyname_text"]).upper()
            mpo = norm(row["mpo_text"]).upper()
            style = norm(row["style_text"]).upper()
            if not mpo or not style:
                continue
            key = (factory, mpo, style)
            po_values[key]["season"].add(norm(row["season_text"]))
            po_row_count[key] += 1
            po_factory_candidates[(mpo, style)].add(factory)

        # Style_fty is joined by season + STYLE. Factory is intentionally not
        # used as a join key, but conflicting feature values are reported.
        style_values = defaultdict(lambda: defaultdict(set))
        style_rows_count = defaultdict(int)
        style_qs = style_model.objects.values(
            "season_text__name", "style_text", *FEATURE_FIELDS
        )
        for row in style_qs.iterator(chunk_size=3000):
            season = norm(row["season_text__name"]).upper()
            style = norm(row["style_text"]).upper()
            if not season or not style:
                continue
            key = (season, style)
            style_rows_count[key] += 1
            for field in FEATURE_FIELDS:
                style_values[key][field].add(norm(row[field]))

        output = []
        for factory, mpo, style in sorted(daily_keys):
            po_key = (factory, mpo, style)
            seasons = distinct(po_values[po_key]["season"]) if po_key in po_values else []
            cross_factories = sorted(
                f for f in po_factory_candidates.get((mpo, style), set()) if f
            )
            if len(seasons) == 1:
                season = seasons[0].upper()
                sm_key = (season, style)
                matched_style = sm_key in style_values
                feature_values = {}
                feature_status = {}
                for field in FEATURE_FIELDS:
                    values = distinct(style_values[sm_key][field]) if matched_style else []
                    feature_values[field] = " | ".join(values)
                    feature_status[field] = (
                        "UNIQUE" if len(values) == 1
                        else "CONFLICT" if len(values) > 1
                        else "MISSING"
                    )
            else:
                season = " | ".join(seasons)
                matched_style = False
                feature_values = {field: "" for field in FEATURE_FIELDS}
                feature_status = {
                    field: ("PO_SEASON_CONFLICT" if len(seasons) > 1 else "NO_PO_MATCH")
                    for field in FEATURE_FIELDS
                }

            output.append({
                "factory": factory,
                "mpo": mpo,
                "style": style,
                "po_match": po_key in po_values,
                "po_rows": po_row_count.get(po_key, 0),
                "po_seasons": " | ".join(seasons),
                "po_season_count": len(seasons),
                "same_mpo_style_factory_count": len(cross_factories),
                "po_factory_candidates": " | ".join(cross_factories),
                "style_fty_match": matched_style,
                "style_fty_rows": style_rows_count.get((season.upper(), style), 0)
                    if len(seasons) == 1 else 0,
                "feature_values": feature_values,
                "feature_status": feature_status,
            })

        out_dir = Path(settings.BASE_DIR) / "reports"
        out_dir.mkdir(parents=True, exist_ok=True)
        detail_path = out_dir / "dailyfob_style_feature_join_audit.csv"
        summary_path = out_dir / "dailyfob_style_feature_join_summary.csv"

        headers = [
            "FACTORY", "MPO", "STYLE", "PO_MATCH", "PO_ROWS",
            "PO_SEASONS", "PO_SEASON_COUNT", "MPO_STYLE_FACTORY_COUNT",
            "PO_FACTORY_CANDIDATES", "STYLE_FTY_MATCH", "STYLE_FTY_ROWS",
        ]
        for field in FEATURE_FIELDS:
            headers.extend([
                field.upper().replace("__", "_"),
                field.upper().replace("__", "_") + "_STATUS",
            ])

        with detail_path.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=headers)
            writer.writeheader()
            for row in output:
                record = {
                    "FACTORY": row["factory"],
                    "MPO": row["mpo"],
                    "STYLE": row["style"],
                    "PO_MATCH": row["po_match"],
                    "PO_ROWS": row["po_rows"],
                    "PO_SEASONS": row["po_seasons"],
                    "PO_SEASON_COUNT": row["po_season_count"],
                    "MPO_STYLE_FACTORY_COUNT": row["same_mpo_style_factory_count"],
                    "PO_FACTORY_CANDIDATES": row["po_factory_candidates"],
                    "STYLE_FTY_MATCH": row["style_fty_match"],
                    "STYLE_FTY_ROWS": row["style_fty_rows"],
                }
                for field in FEATURE_FIELDS:
                    label = field.upper().replace("__", "_")
                    record[label] = row["feature_values"][field]
                    record[label + "_STATUS"] = row["feature_status"][field]
                writer.writerow(record)

        summary = []
        for label, predicate in (
            ("DIALYFOB_KEYS", lambda x: True),
            ("PO_EXACT_MATCH", lambda x: x["po_match"]),
            ("PO_ONE_SEASON", lambda x: x["po_season_count"] == 1),
            ("STYLE_FTY_MATCH", lambda x: x["style_fty_match"]),
            ("PO_SEASON_CONFLICT", lambda x: x["po_season_count"] > 1),
        ):
            count = sum(predicate(row) for row in output)
            summary.append((label, count, round(count / len(output) * 100, 1) if output else 0))

        feature_stats = []
        for field in FEATURE_FIELDS:
            statuses = defaultdict(int)
            for row in output:
                statuses[row["feature_status"][field]] += 1
            feature_stats.append((field, dict(statuses)))

        with summary_path.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.writer(file)
            writer.writerow(["METRIC", "KEY_COUNT", "PERCENT"])
            writer.writerows(summary)
            writer.writerow([])
            writer.writerow(["FEATURE", "STATUS_COUNTS"])
            for field, statuses in feature_stats:
                writer.writerow([field, str(statuses)])

        self.stdout.write(self.style.SUCCESS("=== STYLE FEATURE JOIN AUDIT ==="))
        self.stdout.write("Read-only; DialyFob filter: prod_date >= 2025-01-01 AND qty_int > 0")
        self.stdout.write(f"Distinct DialyFob FACTORY+MPO+STYLE keys: {len(daily_keys):,}")
        for label, count, pct in summary:
            self.stdout.write(f"{label}: {count:,} ({pct}%)")
        self.stdout.write("Feature consistency:")
        for field, statuses in feature_stats:
            self.stdout.write(f"  {field}: {statuses}")
        self.stdout.write(f"Detail CSV: {detail_path}")
        self.stdout.write(f"Summary CSV: {summary_path}")
        self.stdout.write(self.style.SUCCESS("Completed. No database records were changed."))
