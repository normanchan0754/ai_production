import csv
import re
from collections import defaultdict
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


START_DATE = "2025-01-01"


def clean(value):
    return str(value or "").strip()


def season_rank(value):
    """
    Season format: SS25 / FW25.
    Higher year wins across all season prefixes; within the same year FW wins over other seasons.
    Unknown formats rank below recognized seasons.
    """
    season = clean(value).upper()
    match = re.search(r"(SS|FW)(\d{2})$", season)
    if not match:
        return (-1, -1)
    season_type, year = match.groups()
    return (int(year), 1 if season_type == "FW" else 0)


class Command(BaseCommand):
    help = (
        "Audit DialyFob.ftystyle_text -> Style_fty.style_text matching, "
        "selecting the latest Season. Read-only."
    )

    def handle(self, *args, **options):
        try:
            daily_model = apps.get_model("pki", "DialyFob")
            style_model = apps.get_model("pki", "Style_fty")
        except LookupError as exc:
            raise CommandError(
                "Cannot find pki.DialyFob or pki.Style_fty."
            ) from exc

        # Build Style_fty candidates by style number (no PO_erp lookup).
        style_candidates = defaultdict(list)
        style_qs = style_model.objects.values(
            "season_text__name",
            "style_text",
            "style_type_text__name",
            "basestyle_text",
            "Similar_text",
            "series_text",
            "proctype_text",
            "fabric_int",
            "schcode_text",
        )
        for row in style_qs.iterator(chunk_size=3000):
            style_no = clean(row["style_text"]).upper()
            if style_no:
                style_candidates[style_no].append(row)

        # One candidate per factory-style key from the historical production data.
        daily_keys = set()
        daily_qs = daily_model.objects.filter(
            prod_date__gte=START_DATE,
            qty_int__gt=0,
        ).values("fty_text", "group_text", "style_text", "ftystyle_text")
        for row in daily_qs.iterator(chunk_size=3000):
            factory_style = clean(row["ftystyle_text"]).upper()
            if factory_style:
                daily_keys.add((
                    clean(row["fty_text"]).upper(),
                    clean(row["group_text"]).upper(),
                    clean(row["style_text"]).upper(),
                    factory_style,
                ))

        output = []
        for factory, group, style, factory_style in sorted(daily_keys):
            candidates = style_candidates.get(factory_style, [])
            if not candidates:
                output.append({
                    "factory": factory,
                    "group": group,
                    "style": style,
                    "ftystyle": factory_style,
                    "match_status": "NO_MATCH",
                    "season": "",
                    "style_type": "",
                    "candidate_count": 0,
                    "same_latest_season_type_count": 0,
                })
                continue

            latest_rank = max(season_rank(row["season_text__name"]) for row in candidates)
            latest = [
                row for row in candidates
                if season_rank(row["season_text__name"]) == latest_rank
            ]
            seasons = sorted({
                clean(row["season_text__name"]).upper()
                for row in latest if clean(row["season_text__name"])
            })
            categories = sorted({
                clean(row["style_type_text__name"])
                for row in latest if clean(row["style_type_text__name"])
            })
            # A tie within the selected latest season is not silently guessed.
            status = (
                "UNIQUE" if len(categories) == 1
                else "MISSING_TYPE" if len(categories) == 0
                else "CONFLICT"
            )
            output.append({
                "factory": factory,
                "group": group,
                "style": style,
                "ftystyle": factory_style,
                "match_status": status,
                "season": " | ".join(seasons),
                "style_type": " | ".join(categories),
                "candidate_count": len(candidates),
                "same_latest_season_type_count": len(latest),
            })

        out_dir = Path(settings.BASE_DIR) / "reports"
        out_dir.mkdir(parents=True, exist_ok=True)
        detail_path = out_dir / "dailyfob_ftystyle_season_match_audit.csv"
        summary_path = out_dir / "dailyfob_ftystyle_season_match_summary.csv"

        fields = [
            "FACTORY", "GROUP", "STYLE", "FTYSTYLE", "MATCH_STATUS",
            "SELECTED_SEASON", "STYLE_TYPE_TEXT", "ALL_SEASON_CANDIDATE_COUNT",
            "SELECTED_SEASON_ROW_COUNT",
        ]
        with detail_path.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=fields)
            writer.writeheader()
            for row in output:
                writer.writerow({
                    "FACTORY": row["factory"],
                    "GROUP": row["group"],
                    "STYLE": row["style"],
                    "FTYSTYLE": row["ftystyle"],
                    "MATCH_STATUS": row["match_status"],
                    "SELECTED_SEASON": row["season"],
                    "STYLE_TYPE_TEXT": row["style_type"],
                    "ALL_SEASON_CANDIDATE_COUNT": row["candidate_count"],
                    "SELECTED_SEASON_ROW_COUNT": row["same_latest_season_type_count"],
                })

        counts = defaultdict(int)
        for row in output:
            counts[row["match_status"]] += 1
        with summary_path.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.writer(file)
            writer.writerow(["METRIC", "KEY_COUNT", "PERCENT"])
            writer.writerow(["DIALYFOB_FACTORY_GROUP_STYLE_FTYSTYLE_KEYS", len(output), 100])
            for status in ("UNIQUE", "NO_MATCH", "MISSING_TYPE", "CONFLICT"):
                count = counts[status]
                pct = round(count / len(output) * 100, 1) if output else 0
                writer.writerow([status, count, pct])

        self.stdout.write(self.style.SUCCESS("=== FTYSTYLE -> STYLE_FTY SEASON AUDIT ==="))
        self.stdout.write("Read-only; PO_erp is not queried.")
        self.stdout.write(f"Distinct DialyFob factory/group/style/ftystyle keys: {len(output):,}")
        for status in ("UNIQUE", "NO_MATCH", "MISSING_TYPE", "CONFLICT"):
            count = counts[status]
            pct = round(count / len(output) * 100, 1) if output else 0
            self.stdout.write(f"{status}: {count:,} ({pct}%)")
        self.stdout.write("Season rule: latest 2-digit year across all season prefixes; FW takes priority within the same year.")
        self.stdout.write(f"Detail CSV: {detail_path}")
        self.stdout.write(f"Summary CSV: {summary_path}")
        self.stdout.write(self.style.SUCCESS("Completed. No database records were changed."))
