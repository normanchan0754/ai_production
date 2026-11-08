import csv
import re
from collections import defaultdict
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


START_DATE = "2025-01-01"

# Deliberately excluded: proctype_text, fabric_int, schcode_text.
FEATURE_FIELDS = (
    "BASESTYLE_TEXT",
    "SIMILAR_TEXT",
    "SERIES_TEXT",
    "STYLE_TYPE_TEXT",
    "CUSTOMER_TEXT",
)


def clean(value):
    if value is None:
        return ""
    return str(value).strip()


def season_rank(value):
    season = clean(value).upper()
    match = re.search(r"(HO|FA|SU|SP)(\d{2})$", season)
    if not match:
        return None
    season_type, year = match.groups()
    priority = {"SP": 1, "SU": 2, "FA": 3, "HO": 4}
    return int(year), priority[season_type]


def is_undetermined_type(value):
    value = clean(value).upper()
    return value in {"", "TBA", "UNDECIDED", "未定", "未定議", "未定议"}


def unique_value(rows, field):
    values = {clean(row.get(field)) for row in rows}
    return values.pop() if len(values) == 1 else ""


class Command(BaseCommand):
    help = (
        "Build a read-only DailyFob style feature dataset using Series first, "
        "falling back to Style Type when Series is blank."
    )

    def handle(self, *args, **options):
        try:
            daily_model = apps.get_model("pki", "DialyFob")
            style_model = apps.get_model("pki", "Style_fty")
        except LookupError as exc:
            raise CommandError(
                "Cannot find pki.DialyFob or pki.Style_fty."
            ) from exc

        # Style_fty.factoryname_text is intentionally NOT used as a join key.
        # The approved mapping is DialyFob.ftystyle_text -> Style_fty.style_text.
        style_candidates = defaultdict(list)
        style_qs = style_model.objects.values(
            "season_text__name",
            "style_text",
            "customer_text__name",
            "style_type_text__name",
            "basestyle_text",
            "Similar_text",
            "series_text",
        )
        for source_row in style_qs.iterator(chunk_size=3000):
            style_no = clean(source_row.get("style_text")).upper()
            if style_no:
                style_candidates[style_no].append({
                    "SEASON": clean(source_row.get("season_text__name")),
                    "CUSTOMER_TEXT": clean(source_row.get("customer_text__name")),
                    "STYLE_TYPE_TEXT": clean(source_row.get("style_type_text__name")),
                    "BASESTYLE_TEXT": clean(source_row.get("basestyle_text")),
                    "SIMILAR_TEXT": clean(source_row.get("Similar_text")),
                    "SERIES_TEXT": clean(source_row.get("series_text")),
                })

        daily_keys = set()
        daily_qs = daily_model.objects.filter(
            prod_date__gte=START_DATE,
            qty_int__gt=0,
        ).values("fty_text", "group_text", "style_text", "ftystyle_text")

        for row in daily_qs.iterator(chunk_size=3000):
            daily_keys.add((
                clean(row.get("fty_text")).upper(),
                clean(row.get("group_text")).upper(),
                clean(row.get("style_text")).upper(),
                clean(row.get("ftystyle_text")).upper(),
            ))

        output = []
        status_counts = defaultdict(int)

        for factory, group, style, factory_style in sorted(daily_keys):
            candidates = style_candidates.get(factory_style, []) if factory_style else []

            base = {
                "FACTORY": factory,
                "GROUP": group,
                "STYLE": style,
                "FTYSTYLE": factory_style,
                "MATCH_STATUS": "",
                "SELECTED_SEASON": "",
                "ALL_SEASON_CANDIDATE_COUNT": len(candidates),
                "SELECTED_SEASON_ROW_COUNT": 0,
            }
            base.update({field: "" for field in FEATURE_FIELDS})
            base["STYLE_GROUP"] = ""
            base["STYLE_GROUP_SOURCE"] = ""

            if not factory_style:
                base["MATCH_STATUS"] = "MISSING_FTYSTYLE"
            elif not candidates:
                base["MATCH_STATUS"] = "NO_MATCH"
            else:
                eligible = []
                for candidate in candidates:
                    rank = season_rank(candidate["SEASON"])
                    if rank is not None and not is_undetermined_type(
                        candidate["STYLE_TYPE_TEXT"]
                    ):
                        eligible.append((rank, candidate))

                if not eligible:
                    base["MATCH_STATUS"] = "MISSING_TYPE"
                else:
                    latest_rank = max(rank for rank, _ in eligible)
                    latest_rows = [
                        row for rank, row in eligible if rank == latest_rank
                    ]
                    base["SELECTED_SEASON"] = unique_value(latest_rows, "SEASON")
                    base["SELECTED_SEASON_ROW_COUNT"] = len(latest_rows)

                    # A field is populated only if every selected latest-season
                    # row agrees. No arbitrary row is selected.
                    for field in FEATURE_FIELDS:
                        base[field] = unique_value(latest_rows, field)

                    series_values = {clean(row["SERIES_TEXT"]) for row in latest_rows}
                    type_values = {
                        clean(row["STYLE_TYPE_TEXT"]) for row in latest_rows
                    }

                    if len(series_values) == 1 and len(type_values) == 1:
                        series_value = next(iter(series_values))
                        type_value = next(iter(type_values))
                        if series_value:
                            base["STYLE_GROUP"] = series_value
                            base["STYLE_GROUP_SOURCE"] = "SERIES"
                        else:
                            base["STYLE_GROUP"] = type_value
                            base["STYLE_GROUP_SOURCE"] = "STYLE_TYPE"

                    if len(latest_rows) == 1:
                        base["MATCH_STATUS"] = "UNIQUE"
                    elif all(
                        len({clean(row.get(field)) for row in latest_rows}) == 1
                        for field in FEATURE_FIELDS
                    ):
                        base["MATCH_STATUS"] = "MULTI_ROW_CONSISTENT"
                    else:
                        base["MATCH_STATUS"] = "AMBIGUOUS_LATEST_ROWS"

            status_counts[base["MATCH_STATUS"]] += 1
            output.append(base)

        report_dir = Path(settings.BASE_DIR) / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)

        detail_path = report_dir / "dailyfob_style_feature_dataset.csv"
        summary_path = report_dir / "dailyfob_style_feature_dataset_summary.csv"

        fields = [
            "FACTORY", "GROUP", "STYLE", "FTYSTYLE", "MATCH_STATUS",
            "SELECTED_SEASON", "ALL_SEASON_CANDIDATE_COUNT",
            "SELECTED_SEASON_ROW_COUNT",
            *FEATURE_FIELDS,
            "STYLE_GROUP", "STYLE_GROUP_SOURCE",
        ]
        with detail_path.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=fields)
            writer.writeheader()
            writer.writerows(output)

        summary_rows = []
        total = len(output)
        summary_rows.append({
            "METRIC": "TOTAL_DIALYFOB_FACTORY_GROUP_STYLE_FTYSTYLE_KEYS",
            "KEY_COUNT": total,
            "NON_BLANK_COUNT": total,
            "BLANK_COUNT": 0,
            "COVERAGE_PCT": 100.0 if total else 0.0,
            "UNIQUE_VALUE_COUNT": "",
        })

        for status in (
            "UNIQUE", "MULTI_ROW_CONSISTENT", "AMBIGUOUS_LATEST_ROWS",
            "NO_MATCH", "MISSING_TYPE", "MISSING_FTYSTYLE",
        ):
            count = status_counts[status]
            summary_rows.append({
                "METRIC": f"STATUS_{status}",
                "KEY_COUNT": count,
                "NON_BLANK_COUNT": count,
                "BLANK_COUNT": total - count,
                "COVERAGE_PCT": round(count / total * 100, 2) if total else 0,
                "UNIQUE_VALUE_COUNT": "",
            })

        for field in (*FEATURE_FIELDS, "STYLE_GROUP", "STYLE_GROUP_SOURCE"):
            values = [clean(row.get(field)) for row in output]
            non_blank = [value for value in values if value != ""]
            summary_rows.append({
                "METRIC": f"FEATURE_{field}",
                "KEY_COUNT": total,
                "NON_BLANK_COUNT": len(non_blank),
                "BLANK_COUNT": total - len(non_blank),
                "COVERAGE_PCT": round(
                    len(non_blank) / total * 100, 2
                ) if total else 0,
                "UNIQUE_VALUE_COUNT": len(set(non_blank)),
            })

        with summary_path.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(
                file,
                fieldnames=[
                    "METRIC", "KEY_COUNT", "NON_BLANK_COUNT",
                    "BLANK_COUNT", "COVERAGE_PCT", "UNIQUE_VALUE_COUNT",
                ],
            )
            writer.writeheader()
            writer.writerows(summary_rows)

        self.stdout.write(self.style.SUCCESS("=== DAILYFOB STYLE FEATURE DATASET ==="))
        self.stdout.write("Read-only: no database records were changed.")
        self.stdout.write("Join: DialyFob.ftystyle_text -> Style_fty.style_text.")
        self.stdout.write("Style_fty.factoryname_text is not used for matching.")
        self.stdout.write(
            "Style grouping: SERIES_TEXT when present; otherwise STYLE_TYPE_TEXT."
        )
        self.stdout.write(
            "Ignored fields: proctype_text, fabric_int, schcode_text."
        )
        self.stdout.write(
            "Season rule: latest two-digit year; within year HO > FA > SU > SP; "
            "TBA/blank categories are skipped."
        )
        self.stdout.write(f"DailyFob keys: {total:,}")
        for status in (
            "UNIQUE", "MULTI_ROW_CONSISTENT", "AMBIGUOUS_LATEST_ROWS",
            "NO_MATCH", "MISSING_TYPE", "MISSING_FTYSTYLE",
        ):
            self.stdout.write(f"{status}: {status_counts[status]:,}")
        self.stdout.write(f"Detail CSV: {detail_path}")
        self.stdout.write(f"Summary CSV: {summary_path}")
        self.stdout.write(self.style.SUCCESS("Completed."))
