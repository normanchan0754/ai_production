import csv
from collections import defaultdict
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


START_DATE = "2025-01-01"
UNINFORMATIVE_TYPES = {"", "TBA", "UNDECIDED", "未定", "未定議", "未定议"}


def clean(value):
    return str(value or "").strip().upper()


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def percentile_band(value, sorted_values):
    """Q1 means lower IE and Q4 means higher IE within the same category."""
    if not sorted_values:
        return ""
    rank = sum(item <= value for item in sorted_values) / len(sorted_values)
    if rank <= 0.25:
        return "Q1"
    if rank <= 0.50:
        return "Q2"
    if rank <= 0.75:
        return "Q3"
    return "Q4"


class Command(BaseCommand):
    help = (
        "Audit DialyFob IE and customer features from the selected Style_fty "
        "season record. Read-only; MPO and PO_erp are not used."
    )

    def handle(self, *args, **options):
        try:
            daily_model = apps.get_model("pki", "DialyFob")
        except LookupError as exc:
            raise CommandError("Cannot find pki.DialyFob.") from exc

        report_dir = Path(settings.BASE_DIR) / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        category_path = report_dir / "dailyfob_ftystyle_season_match_audit.csv"
        if not category_path.exists():
            raise CommandError(
                f"Missing {category_path}. Run audit_dailyfob_ftystyle_season_match first."
            )

        # Both category and customer come from the same selected Style_fty row.
        feature_map = {}
        with category_path.open("r", newline="", encoding="utf-8-sig") as file:
            for row in csv.DictReader(file):
                key = (
                    clean(row.get("FACTORY")),
                    clean(row.get("GROUP")),
                    clean(row.get("STYLE")),
                    clean(row.get("FTYSTYLE")),
                )
                status = clean(row.get("MATCH_STATUS"))
                category = clean(row.get("STYLE_TYPE_TEXT"))
                customer = clean(row.get("CUSTOMER_TEXT"))
                feature_map[key] = {
                    "category": category if status == "UNIQUE" and category not in UNINFORMATIVE_TYPES else "",
                    "customer": customer if status == "UNIQUE" else "",
                    "match_status": status,
                    "season": clean(row.get("SELECTED_SEASON")),
                }

        style_stats = defaultdict(lambda: {
            "qty": 0, "earned_ie": 0.0, "valid_ie_qty": 0, "ie_values": [],
            "valid_ie_rows": 0, "valid_hours": 0.0, "earned_eff": 0.0,
        })
        customer_stats = defaultdict(lambda: {
            "qty": 0, "earned_eff": 0.0, "hours": 0.0,
            "styles": set(), "valid_rows": 0,
        })
        category_ie_values = defaultdict(list)
        overall_style_ie = defaultdict(lambda: {"earned_ie": 0.0, "valid_qty": 0})
        source_rows = 0
        valid_ie_rows = 0
        valid_eff_rows = 0

        qs = daily_model.objects.filter(
            prod_date__gte=START_DATE,
            qty_int__gt=0,
        ).values(
            "fty_text", "group_text", "style_text", "ftystyle_text",
            "prod_date", "qty_int", "wkie_float", "wkhour_float",
        )
        for row in qs.iterator(chunk_size=3000):
            source_rows += 1
            factory = clean(row["fty_text"])
            group = clean(row["group_text"])
            style = clean(row["style_text"])
            factory_style = clean(row["ftystyle_text"])
            qty = row["qty_int"] or 0
            ie = float(row["wkie_float"] or 0)
            hours = float(row["wkhour_float"] or 0)

            key = (factory, group, style, factory_style)
            feature = feature_map.get(key, {})
            category = feature.get("category", "")
            customer = feature.get("customer", "")
            stat = style_stats[key]
            stat["qty"] += qty

            if ie > 0:
                earned_ie = qty * ie
                stat["earned_ie"] += earned_ie
                stat["valid_ie_qty"] += qty
                stat["ie_values"].append(ie)
                stat["valid_ie_rows"] += 1
                overall_key = (factory, style, factory_style, category)
                overall_style_ie[overall_key]["earned_ie"] += earned_ie
                overall_style_ie[overall_key]["valid_qty"] += qty
                valid_ie_rows += 1

            if ie > 0 and hours > 0:
                stat["earned_eff"] += qty * ie
                stat["valid_hours"] += hours
                valid_eff_rows += 1
                if customer:
                    ckey = (factory, group, customer, category)
                    cstat = customer_stats[ckey]
                    cstat["qty"] += qty
                    cstat["earned_eff"] += qty * ie
                    cstat["hours"] += hours
                    cstat["styles"].add(style)
                    cstat["valid_rows"] += 1

        # Compare a style's IE with other styles in the same category.
        for (factory, style, factory_style, category), stat in overall_style_ie.items():
            if category and stat["valid_qty"] > 0:
                category_ie_values[category].append(
                    stat["earned_ie"] / stat["valid_qty"]
                )
        for values in category_ie_values.values():
            values.sort()

        ie_rows = []
        feature_status_counts = defaultdict(int)
        for key, stat in sorted(style_stats.items()):
            factory, group, style, factory_style = key
            feature = feature_map.get(key, {})
            category = feature.get("category", "")
            customer = feature.get("customer", "")
            status = feature.get("match_status", "NO_STYLE_FTY_KEY")
            feature_status_counts[status] += 1
            mean_ie = stat["earned_ie"] / stat["valid_ie_qty"] if stat["valid_ie_qty"] else 0
            values = category_ie_values.get(category, [])
            ie_rows.append({
                "FACTORY": factory,
                "GROUP": group,
                "STYLE": style,
                "FTYSTYLE": factory_style,
                "SELECTED_SEASON": feature.get("season", ""),
                "CATEGORY": category,
                "CUSTOMER_TEXT": customer,
                "STYLE_FTY_MATCH_STATUS": status,
                "PRODUCTION_QTY": stat["qty"],
                "VALID_IE_ROWS": stat["valid_ie_rows"],
                "QTY_WEIGHTED_IE": round(mean_ie, 4),
                "MIN_ROW_IE": round(min(stat["ie_values"]), 4) if stat["ie_values"] else "",
                "MAX_ROW_IE": round(max(stat["ie_values"]), 4) if stat["ie_values"] else "",
                "IE_QUARTILE_WITHIN_CATEGORY": percentile_band(mean_ie, values) if category else "",
                "IE_EFFICIENCY_PERCENT": round(
                    stat["earned_eff"] / stat["valid_hours"] * 100, 2
                ) if stat["valid_hours"] else "",
            })

        customer_rows = []
        for (factory, group, customer, category), stat in sorted(customer_stats.items()):
            customer_rows.append({
                "FACTORY": factory,
                "GROUP": group,
                "CUSTOMER_TEXT": customer,
                "CATEGORY": category,
                "STYLE_COUNT": len(stat["styles"]),
                "PRODUCTION_QTY": stat["qty"],
                "VALID_ROWS": stat["valid_rows"],
                "WEIGHTED_IE_EFFICIENCY_PERCENT": round(
                    stat["earned_eff"] / stat["hours"] * 100, 2
                ) if stat["hours"] else "",
            })

        write_csv(
            report_dir / "dailyfob_ie_style_profile.csv",
            ["FACTORY", "GROUP", "STYLE", "FTYSTYLE", "SELECTED_SEASON",
             "CATEGORY", "CUSTOMER_TEXT", "STYLE_FTY_MATCH_STATUS",
             "PRODUCTION_QTY", "VALID_IE_ROWS", "QTY_WEIGHTED_IE",
             "MIN_ROW_IE", "MAX_ROW_IE", "IE_QUARTILE_WITHIN_CATEGORY",
             "IE_EFFICIENCY_PERCENT"],
            ie_rows,
        )
        write_csv(
            report_dir / "dailyfob_customer_group_ie_profile.csv",
            ["FACTORY", "GROUP", "CUSTOMER_TEXT", "CATEGORY", "STYLE_COUNT",
             "PRODUCTION_QTY", "VALID_ROWS", "WEIGHTED_IE_EFFICIENCY_PERCENT"],
            customer_rows,
        )

        summary = [
            {"METRIC": "DIALYFOB_SOURCE_ROWS", "VALUE": source_rows},
            {"METRIC": "STYLE_IE_PROFILE_KEYS", "VALUE": len(ie_rows)},
            {"METRIC": "CUSTOMER_GROUP_CATEGORY_KEYS", "VALUE": len(customer_rows)},
            {"METRIC": "VALID_IE_ROWS_WIE_GT_ZERO", "VALUE": valid_ie_rows},
            {"METRIC": "VALID_EFFICIENCY_ROWS_WIE_AND_HOURS_GT_ZERO", "VALUE": valid_eff_rows},
            {"METRIC": "STYLE_FTY_CUSTOMER_KEYS_WITH_CUSTOMER", "VALUE": sum(bool(v.get("customer")) for v in feature_map.values())},
        ]
        for status, count in sorted(feature_status_counts.items()):
            summary.append({"METRIC": f"STYLE_FTY_STATUS_{status}", "VALUE": count})
        write_csv(
            report_dir / "dailyfob_ie_customer_audit_summary.csv",
            ["METRIC", "VALUE"], summary,
        )

        self.stdout.write(self.style.SUCCESS("=== DAILYFOB IE + STYLE_FTY CUSTOMER AUDIT ==="))
        self.stdout.write("Read-only; source filter: prod_date >= 2025-01-01, qty_int > 0")
        self.stdout.write("Customer/category source: selected Style_fty row; MPO and PO_erp are not used.")
        self.stdout.write(f"DialyFob source rows: {source_rows:,}")
        self.stdout.write(f"Style IE profile keys: {len(ie_rows):,}")
        self.stdout.write(f"Customer/group/category keys: {len(customer_rows):,}")
        self.stdout.write(f"Style_fty match statuses: {dict(feature_status_counts)}")
        self.stdout.write("IE quartile: Q1=lower IE, Q4=higher IE; calculated within audited category.")
        self.stdout.write("Note: IE level is a workload indicator, not a proven pure complexity score.")
        self.stdout.write("Completed. No database records were changed.")
