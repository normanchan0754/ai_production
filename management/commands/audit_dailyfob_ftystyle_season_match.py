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


def is_undetermined_type(value):
    value = clean(value).strip().upper()
    return value in {"", "TBA", "UNDECIDED", "未定", "未定議", "未定议"}


def season_rank(value):
    """
    Season priority:
      1. Latest two-digit year wins.
      2. Within the same year: HO > FA > SU > SP.
      3. Blank/TBA/unrecognized seasons are skipped, so the previous
         recognized season is used when the newest entry is undecided.
    """
    season = clean(value).upper()
    match = re.search(r"(HO|FA|SU|SP)(\d{2})$", season)
    if not match:
        return None
    season_type, year = match.groups()
    priority = {"SP": 1, "SU": 2, "FA": 3, "HO": 4}
    return (int(year), priority[season_type])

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
            "customer_text__name",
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
                    "customer": "",
                    "candidate_count": 0,
                    "same_latest_season_type_count": 0,
                })
                continue

            # Ignore undecided categories (TBA/blank) before selecting the
            # latest season, allowing fallback to the previous informative season.
            ranked_candidates = [
                (season_rank(row["season_text__name"]), row)
                for row in candidates
                if not is_undetermined_type(row["style_type_text__name"])
            ]
            ranked_candidates = [
                (rank, row) for rank, row in ranked_candidates if rank is not None
            ]
            if not ranked_candidates:
                output.append({
                    "factory": factory, "group": group, "style": style,
                    "ftystyle": factory_style, "match_status": "MISSING_TYPE",
                    "season": "", "style_type": "", "customer": "", "candidate_count": len(candidates),
                    "same_latest_season_type_count": 0,
                })
                continue

            latest_rank = max(rank for rank, row in ranked_candidates)
            latest = [
                row for rank, row in ranked_candidates if rank == latest_rank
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
                "customer": clean(latest[0]["customer_text__name"]) if len(latest) == 1 else "",
                "candidate_count": len(candidates),
                "same_latest_season_type_count": len(latest),
            })

        out_dir = Path(settings.BASE_DIR) / "reports"
        out_dir.mkdir(parents=True, exist_ok=True)
        detail_path = out_dir / "dailyfob_ftystyle_season_match_audit.csv"
        summary_path = out_dir / "dailyfob_ftystyle_season_match_summary.csv"

        fields = [
            "FACTORY", "GROUP", "STYLE", "FTYSTYLE", "MATCH_STATUS",
            "SELECTED_SEASON", "STYLE_TYPE_TEXT", "CUSTOMER_TEXT", "ALL_SEASON_CANDIDATE_COUNT",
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
                    "CUSTOMER_TEXT": row["customer"],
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
            for status in ("UNIQUE", "NO_MATCH", "MISSING_TYPE", "MISSING_SEASON", "CONFLICT"):
                count = counts[status]
                pct = round(count / len(output) * 100, 1) if output else 0
                writer.writerow([status, count, pct])

        self.stdout.write(self.style.SUCCESS("=== FTYSTYLE -> STYLE_FTY SEASON AUDIT ==="))
        self.stdout.write("Read-only; PO_erp is not queried.")
        self.stdout.write(f"Distinct DialyFob factory/group/style/ftystyle keys: {len(output):,}")
        for status in ("UNIQUE", "NO_MATCH", "MISSING_TYPE", "MISSING_SEASON", "CONFLICT"):
            count = counts[status]
            pct = round(count / len(output) * 100, 1) if output else 0
            self.stdout.write(f"{status}: {count:,} ({pct}%)")
        self.stdout.write("Season rule: latest 2-digit year; within year HO > FA > SU > SP; skip TBA/blank/unrecognized seasons and fall back to previous recognized season.")
        self.stdout.write(f"Detail CSV: {detail_path}")
        self.stdout.write(f"Summary CSV: {summary_path}")
        self.stdout.write(self.style.SUCCESS("Completed. No database records were changed."))
