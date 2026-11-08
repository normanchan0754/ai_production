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
    """Return a within-category quartile rank; Q1 means lower IE, Q4 higher IE."""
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
        "Audit DialyFob IE distribution and customer matching to PO_erp. "
        "Read-only; no source records are changed."
    )

    def handle(self, *args, **options):
        try:
            daily_model = apps.get_model("pki", "DialyFob")
            po_model = apps.get_model("pki", "PO_erp")
        except LookupError as exc:
            raise CommandError("Cannot find pki.DialyFob or pki.PO_erp.") from exc

        report_dir = Path(settings.BASE_DIR) / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        category_path = report_dir / "dailyfob_ftystyle_season_match_audit.csv"
        if not category_path.exists():
            raise CommandError(
                f"Missing {category_path}. Run audit_dailyfob_ftystyle_season_match first."
            )

        # Category map uses the audited factory/group/style/factory-style key.
        category_map = {}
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
                if status == "UNIQUE" and category not in UNINFORMATIVE_TYPES:
                    category_map[key] = category

        # Aggregate PO rows in Python. A PO MPO+STYLE may have many size/item
        # rows, so this avoids a one-to-many SQL JOIN against production rows.
        po_by_key = defaultdict(lambda: {"rows": 0, "customers": set()})
        po_by_mpo_style = defaultdict(lambda: {"rows": 0, "factories": set(), "customers": set()})
        po_rows = 0
        for row in po_model.objects.values(
            "ftyname_text", "mpo_text", "style_text", "customer_text"
        ).iterator(chunk_size=3000):
            po_rows += 1
            factory = clean(row["ftyname_text"])
            mpo = clean(row["mpo_text"])
            style = clean(row["style_text"])
            customer = clean(row["customer_text"])
            if not mpo or not style:
                continue
            broad = po_by_mpo_style[(mpo, style)]
            broad["rows"] += 1
            if factory:
                broad["factories"].add(factory)
            if customer:
                broad["customers"].add(customer)
            if factory:
                exact = po_by_key[(factory, mpo, style)]
                exact["rows"] += 1
                if customer:
                    exact["customers"].add(customer)

        # Production aggregates: style IE profile and customer/group IE profile.
        style_stats = defaultdict(lambda: {
            "qty": 0, "earned_ie": 0.0, "valid_ie_qty": 0, "ie_values": [],
            "valid_ie_rows": 0, "valid_hours": 0.0, "earned_eff": 0.0,
        })
        overall_style_ie = defaultdict(lambda: {"earned_ie": 0.0, "valid_qty": 0})
        customer_stats = defaultdict(lambda: {
            "qty": 0, "earned_eff": 0.0, "hours": 0.0,
            "styles": set(), "mpo_styles": set(), "valid_rows": 0,
        })
        production_keys = defaultdict(lambda: {
            "rows": 0, "qty": 0, "hours": 0.0,
            "dialy_customers": set(), "ie_qty": 0, "earned_ie": 0.0,
        })
        source_rows = 0
        valid_ie_rows = 0
        valid_eff_rows = 0
        unmatched_customer_rows = 0
        exact_customer_rows = 0
        fallback_other_factory_rows = 0
        customer_conflict_rows = 0
        customer_mismatch_rows = 0

        qs = daily_model.objects.filter(
            prod_date__gte=START_DATE,
            qty_int__gt=0,
        ).values(
            "fty_text", "group_text", "style_text", "ftystyle_text",
            "mpo_text", "CSTNAME", "prod_date", "qty_int",
            "wkie_float", "wkhour_float",
        )
        for row in qs.iterator(chunk_size=3000):
            source_rows += 1
            factory = clean(row["fty_text"])
            group = clean(row["group_text"])
            style = clean(row["style_text"])
            factory_style = clean(row["ftystyle_text"])
            mpo = clean(row["mpo_text"])
            dialy_customer = clean(row["CSTNAME"])
            qty = row["qty_int"] or 0
            ie = float(row["wkie_float"] or 0)
            hours = float(row["wkhour_float"] or 0)

            style_key = (factory, group, style, factory_style)
            category = category_map.get(style_key, "")
            s = style_stats[style_key]
            s["qty"] += qty
            if ie > 0:
                s["earned_ie"] += qty * ie
                s["valid_ie_qty"] += qty
                overall = overall_style_ie[(factory, style, factory_style)]
                overall["earned_ie"] += qty * ie
                overall["valid_qty"] += qty
                s["ie_values"].append(ie)
                s["valid_ie_rows"] += 1
                valid_ie_rows += 1
            if ie > 0 and hours > 0:
                s["earned_eff"] += qty * ie
                s["valid_hours"] += hours
                valid_eff_rows += 1

            pkey = (factory, mpo, style)
            p = production_keys[pkey]
            p["rows"] += 1
            p["qty"] += qty
            p["hours"] += hours
            if dialy_customer:
                p["dialy_customers"].add(dialy_customer)
            if ie > 0:
                p["ie_qty"] += qty
                p["earned_ie"] += qty * ie

            if not mpo or not style or not factory:
                unmatched_customer_rows += 1
                continue

            exact = po_by_key.get((factory, mpo, style))
            broad = po_by_mpo_style.get((mpo, style))
            if exact and exact["customers"]:
                exact_customer_rows += 1
                if len(exact["customers"]) > 1:
                    customer_conflict_rows += 1
                if dialy_customer and dialy_customer not in exact["customers"]:
                    customer_mismatch_rows += 1
                customers = exact["customers"]
                customer = next(iter(customers)) if len(customers) == 1 else "MULTI"
            elif exact:
                unmatched_customer_rows += 1
                customer = ""
            elif broad and broad["customers"]:
                fallback_other_factory_rows += 1
                customer = ""
            else:
                unmatched_customer_rows += 1
                customer = ""

            if customer:
                ckey = (factory, group, customer, category)
                c = customer_stats[ckey]
                c["qty"] += qty
                c["styles"].add(style)
                c["mpo_styles"].add((mpo, style))
                if ie > 0 and hours > 0:
                    c["earned_eff"] += qty * ie
                    c["hours"] += hours
                    c["valid_rows"] += 1

        # IE quartiles are calculated within each audited style category.
        category_ie_values = defaultdict(list)
        for (factory, style, factory_style), stat in overall_style_ie.items():
            category_candidates = {
                category_map.get((factory, group, style, factory_style), "")
                for (f, group, s, fs) in style_stats
                if (f, s, fs) == (factory, style, factory_style)
            }
            category_candidates.discard("")
            if len(category_candidates) == 1 and stat["valid_qty"] > 0:
                category_ie_values[next(iter(category_candidates))].append(
                    stat["earned_ie"] / stat["valid_qty"]
                )
        for category in category_ie_values:
            category_ie_values[category].sort()

        ie_rows = []
        for key, stat in sorted(style_stats.items()):
            factory, group, style, factory_style = key
            category = category_map.get(key, "")
            mean_ie = stat["earned_ie"] / stat["valid_ie_qty"] if stat["valid_ie_qty"] else 0
            sorted_values = category_ie_values.get(category, [])
            ie_rows.append({
                "FACTORY": factory,
                "GROUP": group,
                "STYLE": style,
                "FTYSTYLE": factory_style,
                "CATEGORY": category,
                "PRODUCTION_QTY": stat["qty"],
                "VALID_IE_ROWS": stat["valid_ie_rows"],
                "QTY_WEIGHTED_IE": round(mean_ie, 4),
                "MIN_ROW_IE": round(min(stat["ie_values"]), 4) if stat["ie_values"] else "",
                "MAX_ROW_IE": round(max(stat["ie_values"]), 4) if stat["ie_values"] else "",
                "IE_QUARTILE_WITHIN_CATEGORY": percentile_band(mean_ie, sorted_values) if category else "",
                "IE_EFFICIENCY_PERCENT": round(
                    stat["earned_eff"] / stat["valid_hours"] * 100, 2
                ) if stat["valid_hours"] else "",
            })

        customer_rows = []
        for (factory, group, customer, category), stat in sorted(customer_stats.items()):
            customer_rows.append({
                "FACTORY": factory,
                "GROUP": group,
                "CUSTOMER": customer,
                "CATEGORY": category,
                "STYLE_COUNT": len(stat["styles"]),
                "MPO_STYLE_COUNT": len(stat["mpo_styles"]),
                "PRODUCTION_QTY": stat["qty"],
                "VALID_ROWS": stat["valid_rows"],
                "WEIGHTED_IE_EFFICIENCY_PERCENT": round(
                    stat["earned_eff"] / stat["hours"] * 100, 2
                ) if stat["hours"] else "",
            })

        audit_rows = []
        for (factory, mpo, style), stat in sorted(production_keys.items()):
            if not mpo or not style or not factory:
                status = "INCOMPLETE_KEY"
                po_customers = set()
                po_factories = set()
            else:
                exact = po_by_key.get((factory, mpo, style))
                broad = po_by_mpo_style.get((mpo, style))
                po_customers = exact["customers"] if exact else set()
                po_factories = broad["factories"] if broad else set()
                if len(po_customers) == 1:
                    status = "MATCH_UNIQUE_CUSTOMER"
                elif len(po_customers) > 1:
                    status = "MATCH_MULTIPLE_CUSTOMERS"
                elif exact:
                    status = "MATCH_CUSTOMER_BLANK"
                elif po_factories:
                    status = "OTHER_FACTORY_ONLY"
                else:
                    status = "NO_PO_MATCH"
            audit_rows.append({
                "FACTORY": factory,
                "MPO": mpo,
                "STYLE": style,
                "DIALYFob_CUSTOMER": " | ".join(sorted(stat["dialy_customers"])),
                "PO_CUSTOMER": " | ".join(sorted(po_customers)),
                "PO_FACTORY_CANDIDATES": " | ".join(sorted(po_factories)),
                "PRODUCTION_ROWS": stat["rows"],
                "PRODUCTION_QTY": stat["qty"],
                "MATCH_STATUS": status,
            })

        write_csv(
            report_dir / "dailyfob_ie_style_profile.csv",
            ["FACTORY", "GROUP", "STYLE", "FTYSTYLE", "CATEGORY",
             "PRODUCTION_QTY", "VALID_IE_ROWS", "QTY_WEIGHTED_IE",
             "MIN_ROW_IE", "MAX_ROW_IE", "IE_QUARTILE_WITHIN_CATEGORY",
             "IE_EFFICIENCY_PERCENT"],
            ie_rows,
        )
        write_csv(
            report_dir / "dailyfob_customer_match_audit.csv",
            ["FACTORY", "MPO", "STYLE", "DIALYFob_CUSTOMER", "PO_CUSTOMER",
             "PO_FACTORY_CANDIDATES", "PRODUCTION_ROWS", "PRODUCTION_QTY",
             "MATCH_STATUS"],
            audit_rows,
        )
        write_csv(
            report_dir / "dailyfob_customer_group_ie_profile.csv",
            ["FACTORY", "GROUP", "CUSTOMER", "CATEGORY", "STYLE_COUNT",
             "MPO_STYLE_COUNT", "PRODUCTION_QTY", "VALID_ROWS",
             "WEIGHTED_IE_EFFICIENCY_PERCENT"],
            customer_rows,
        )

        status_counts = defaultdict(int)
        for row in audit_rows:
            status_counts[row["MATCH_STATUS"]] += 1
        summary = [
            {"METRIC": "DIALYFOB_SOURCE_ROWS", "VALUE": source_rows},
            {"METRIC": "PO_ERP_SOURCE_ROWS", "VALUE": po_rows},
            {"METRIC": "STYLE_IE_PROFILE_KEYS", "VALUE": len(ie_rows)},
            {"METRIC": "CUSTOMER_AUDIT_FACTORY_MPO_STYLE_KEYS", "VALUE": len(audit_rows)},
            {"METRIC": "VALID_IE_ROWS_WIE_GT_ZERO", "VALUE": valid_ie_rows},
            {"METRIC": "VALID_EFFICIENCY_ROWS_WIE_AND_HOURS_GT_ZERO", "VALUE": valid_eff_rows},
            {"METRIC": "PRODUCTION_ROWS_MATCHED_EXACT_FACTORY_MPO_STYLE", "VALUE": exact_customer_rows},
            {"METRIC": "PRODUCTION_ROWS_ONLY_MATCHED_OTHER_FACTORY", "VALUE": fallback_other_factory_rows},
            {"METRIC": "PRODUCTION_ROWS_NO_CUSTOMER_MATCH_OR_INCOMPLETE", "VALUE": unmatched_customer_rows},
            {"METRIC": "PRODUCTION_ROWS_WITH_MULTIPLE_PO_CUSTOMERS", "VALUE": customer_conflict_rows},
            {"METRIC": "PRODUCTION_ROWS_DIALY_CSTNAME_DIFFERS_FROM_PO", "VALUE": customer_mismatch_rows},
        ]
        for status, count in sorted(status_counts.items()):
            summary.append({"METRIC": f"KEY_STATUS_{status}", "VALUE": count})
        write_csv(report_dir / "dailyfob_ie_customer_audit_summary.csv",
                  ["METRIC", "VALUE"], summary)

        self.stdout.write(self.style.SUCCESS("=== DAILYFOB IE + CUSTOMER AUDIT ==="))
        self.stdout.write("Read-only; source filter: prod_date >= 2025-01-01, qty_int > 0")
        self.stdout.write(f"DialyFob source rows: {source_rows:,}")
        self.stdout.write(f"PO_erp source rows: {po_rows:,}")
        self.stdout.write(f"Style IE profile keys: {len(ie_rows):,}")
        self.stdout.write(f"Factory/MPO/STYLE customer keys: {len(audit_rows):,}")
        self.stdout.write(f"Customer match statuses: {dict(status_counts)}")
        self.stdout.write(f"Exact customer matched production rows: {exact_customer_rows:,}")
        self.stdout.write(f"Other-factory-only production rows: {fallback_other_factory_rows:,}")
        self.stdout.write(f"Customer mismatch rows (DialyFob CSTNAME vs PO): {customer_mismatch_rows:,}")
        self.stdout.write("IE quartile: Q1=lower IE, Q4=higher IE; calculated within audited category.")
        self.stdout.write("Note: IE level is a workload indicator, not a proven pure complexity score.")
        self.stdout.write("Completed. No database records were changed.")
