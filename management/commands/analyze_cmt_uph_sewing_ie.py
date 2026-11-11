import csv
import math
from collections import defaultdict
from pathlib import Path

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.conf import settings


REPORT_DIR = Path(settings.BASE_DIR) / "reports"
TBA_VALUES = {"", "TBA", "N/A", "NA", "未分類", "未指定"}


def clean(value):
    return str(value or "").strip()


def normalized(value):
    return clean(value).upper()


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def average(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def weighted_average(numerator, denominator):
    return numerator / denominator if denominator else None


def pearson(rows, x_key, y_key):
    pairs = [(r[x_key], r[y_key]) for r in rows
             if r.get(x_key) is not None and r.get(y_key) is not None]
    if len(pairs) < 2:
        return None, len(pairs)
    xs = [p[0] for p in pairs]
    ys = [p[1] for p in pairs]
    mx, my = average(xs), average(ys)
    dx = [v - mx for v in xs]
    dy = [v - my for v in ys]
    denom = math.sqrt(sum(v * v for v in dx) * sum(v * v for v in dy))
    return (sum(a * b for a, b in zip(dx, dy)) / denom if denom else None), len(pairs)


def write_csv(path, rows, fieldnames):
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({
                key: ("" if row.get(key) is None else row.get(key))
                for key in fieldnames
            })


def summarize(rows, dimensions):
    buckets = defaultdict(list)
    for row in rows:
        key = tuple(row.get(field, "") for field in dimensions)
        if any(field in {"STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE"}
               and normalized(value) in TBA_VALUES
               for field, value in zip(dimensions, key)):
            continue
        buckets[key].append(row)

    output = []
    for key, items in sorted(buckets.items(), key=lambda item: tuple(str(v) for v in item[0])):
        style_buckets = defaultdict(list)
        for item in items:
            style_buckets[(item["SEASON"], item["CUSTOMER"], item["FACTORY_STYLE"])].append(item)

        style_rows = []
        for style_items in style_buckets.values():
            first = style_items[0]
            ie_qty_hours = sum(r.get("IE_QTY_HOURS") or 0 for r in style_items)
            ie_qty = sum(r.get("IE_QTY") or 0 for r in style_items)
            eff_ie_qty_hours = sum(r.get("EFF_VALID_IE_QTY_HOURS") or 0 for r in style_items)
            eff_labor_hours = sum(r.get("EFF_VALID_LABOR_HOURS") or 0 for r in style_items)
            ie_hp = weighted_average(ie_qty_hours, ie_qty)
            style_rows.append({
                "FACTORY_STYLE": first["FACTORY_STYLE"],
                "CMT": next((r["CMT"] for r in style_items if r.get("CMT") is not None), None),
                "UPH": next((r["UPH"] for r in style_items if r.get("UPH") is not None), None),
                "SEWING_IE_SECONDS": ie_hp * 3600 if ie_hp is not None else None,
                "SEWING_EFFICIENCY": eff_ie_qty_hours / eff_labor_hours * 100 if eff_labor_hours > 0 else None,
                "QTY": sum(r["QTY"] for r in style_items),
            })

        cmts = [r["CMT"] for r in style_rows if r["CMT"] is not None]
        uphs = [r["UPH"] for r in style_rows if r["UPH"] is not None]
        ies = [r["SEWING_IE_SECONDS"] for r in style_rows if r["SEWING_IE_SECONDS"] is not None]
        effs = [r["SEWING_EFFICIENCY"] for r in style_rows if r["SEWING_EFFICIENCY"] is not None]
        row = dict(zip(dimensions, key))
        row.update({
            "FACTORY_STYLE_COUNT": len(style_rows),
            "STYLE_GROUP_COUNT": len(items),
            "QTY": sum(r["QTY"] for r in style_rows),
            "CMT_COUNT": len(cmts), "AVG_CMT": average(cmts),
            "MIN_CMT": min(cmts) if cmts else None, "MAX_CMT": max(cmts) if cmts else None,
            "UPH_COUNT": len(uphs), "AVG_UPH": average(uphs),
            "MIN_UPH": min(uphs) if uphs else None, "MAX_UPH": max(uphs) if uphs else None,
            "AVG_SEWING_IE_SECONDS": average(ies), "AVG_SEWING_EFFICIENCY": average(effs),
        })
        row["CMT_IE_CORRELATION"], row["CMT_IE_N"] = pearson(style_rows, "CMT", "SEWING_IE_SECONDS")
        row["UPH_IE_CORRELATION"], row["UPH_IE_N"] = pearson(style_rows, "UPH", "SEWING_IE_SECONDS")
        row["CMT_UPH_CORRELATION"], row["CMT_UPH_N"] = pearson(style_rows, "CMT", "UPH")
        output.append(row)
    return output


def build_high_cmt_report(detail, threshold):
    # One row per SEASON + FACTORY_STYLE. Group/customer repetitions are combined.
    buckets = defaultdict(list)
    for row in detail:
        if row.get("CMT") is not None and row["CMT"] > threshold:
            buckets[(row["SEASON"], row["FACTORY_STYLE"])].append(row)

    output = []
    for (season, factory_style), items in buckets.items():
        def joined(field):
            values = sorted({clean(item.get(field)) for item in items if clean(item.get(field))})
            return " | ".join(values)

        ie_qty_hours = sum(item.get("IE_QTY_HOURS") or 0 for item in items)
        ie_qty = sum(item.get("IE_QTY") or 0 for item in items)
        eff_ie_qty_hours = sum(item.get("EFF_VALID_IE_QTY_HOURS") or 0 for item in items)
        eff_labor_hours = sum(item.get("EFF_VALID_LABOR_HOURS") or 0 for item in items)
        ie_hours_per_piece = weighted_average(ie_qty_hours, ie_qty)
        sewing_ie_seconds = ie_hours_per_piece * 3600 if ie_hours_per_piece is not None else None
        sewing_efficiency = (
            eff_ie_qty_hours / eff_labor_hours * 100 if eff_labor_hours > 0 else None
        )
        cmt_values = [item["CMT"] for item in items if item.get("CMT") is not None]
        output.append({
            "SEASON": season,
            "FACTORY_STYLE": factory_style,
            "CMT": max(cmt_values) if cmt_values else None,
            "CUSTOMERS": joined("CUSTOMER"),
            "FACTORIES": joined("FACTORY"),
            "GROUPS": joined("GROUP"),
            "RAW_STYLES": joined("RAW_STYLES"),
            "STYLE_FTY_TYPE": joined("STYLE_FTY_TYPE"),
            "STYLE_FTY_ERP_TYPE": joined("STYLE_FTY_ERP_TYPE"),
            "UPH": next((item["UPH"] for item in items if item.get("UPH") is not None), None),
            "SEWING_IE_SECONDS": round(sewing_ie_seconds, 2) if sewing_ie_seconds is not None else None,
            "SEWING_EFFICIENCY": round(sewing_efficiency, 2) if sewing_efficiency is not None else None,
            "QTY": round(sum(item["QTY"] for item in items), 2),
            "PRODUCTION_RECORDS": sum(item["PRODUCTION_RECORDS"] for item in items),
            "CUSTOMER_COUNT": len({item["CUSTOMER"] for item in items if item["CUSTOMER"]}),
            "FACTORY_COUNT": len({item["FACTORY"] for item in items if item["FACTORY"]}),
            "GROUP_COUNT": len({item["GROUP"] for item in items if item["GROUP"]}),
            "DETAIL_GROUP_ROWS": len(items),
        })

    output.sort(key=lambda row: (-row["CMT"], row["SEASON"], row["FACTORY_STYLE"]))
    return output


class Command(BaseCommand):
    help = (
        "Analyze CMT and all-process UPH against historical sewing IE. "
        "Read-only source analysis; exports CSV reports."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output-dir", default=str(REPORT_DIR),
            help="Output directory for CSV reports (default: BASE_DIR/reports)."
        )
        parser.add_argument(
            "--high-cmt-threshold", type=float, default=150,
            help="Export styles with CMT strictly greater than this value (default: 150)."
        )

    def handle(self, *args, **options):
        DialyFob = apps.get_model("pki", "DialyFob")
        StyleERP = apps.get_model("pki", "Style_fty_ERP")
        StyleFty = apps.get_model("pki", "Style_fty")
        CMTMaintenance = apps.get_model("ai_production", "CMTMaintenance")

        output_dir = Path(options["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)

        self.stdout.write("Loading style mappings...")
        # STYLE_FTY detailed type: join by season + original style number.
        fty_type_map = defaultdict(set)
        fty_rows = StyleFty.objects.values_list(
            "season_text__name", "style_text", "customer_text__name",
            "style_type_text__name",
        ).iterator(chunk_size=5000)
        for season, style, customer, style_type in fty_rows:
            key = (normalized(season), normalized(style))
            if all(key) and normalized(style_type) not in TBA_VALUES:
                fty_type_map[key].add(clean(style_type))

        # STYLE_FTY_ERP main type: join by season + factory style number.
        erp_type_map = defaultdict(set)
        erp_customer_map = defaultdict(set)
        erp_raw_styles = defaultdict(set)
        erp_rows = StyleERP.objects.values_list(
            "season_text", "ftystyle_text", "style_text",
            "customer_text", "style_type_text",
        ).iterator(chunk_size=5000)
        for season, factory_style, raw_style, customer, style_type in erp_rows:
            key = (normalized(season), normalized(factory_style))
            if not all(key):
                continue
            if normalized(style_type) not in TBA_VALUES:
                erp_type_map[key].add(clean(style_type))
            if normalized(customer) not in TBA_VALUES:
                erp_customer_map[key].add(clean(customer))
            if clean(raw_style):
                erp_raw_styles[key].add(clean(raw_style))

        # CMT and UPH are independently optional. Zero is treated as missing.
        metric_map = {}
        metric_rows = CMTMaintenance.objects.values_list(
            "season_text", "factory_style", "cmt_float", "uph_float"
        ).iterator(chunk_size=5000)
        for season, factory_style, cmt, uph in metric_rows:
            key = (normalized(season), normalized(factory_style))
            if not all(key):
                continue
            cmt_value, uph_value = number(cmt), number(uph)
            metric_map[key] = {
                "CMT": cmt_value if cmt_value is not None and cmt_value > 0 else None,
                "UPH": uph_value if uph_value is not None and uph_value > 0 else None,
            }

        self.stdout.write("Aggregating DialyFob history...")
        source = DialyFob.objects.filter(qty_int__gt=0).values_list(
            "season_text", "CSTNAME", "fty_text", "group_text",
            "style_text", "ftystyle_text", "qty_int",
            "wkie_float", "wkhour_float",
        ).iterator(chunk_size=10000)

        # Aggregate production first, before joining mappings, to avoid row multiplication.
        buckets = defaultdict(lambda: {
            "QTY": 0.0, "IE_QTY_HOURS": 0.0, "IE_QTY": 0.0,
            "LABOR_HOURS": 0.0, "EFF_VALID_IE_QTY_HOURS": 0.0,
            "EFF_VALID_LABOR_HOURS": 0.0, "RAW_STYLES": set(), "RECORDS": 0,
        })
        for season, customer, factory, group, raw_style, factory_style, qty, wkie, labor in source:
            season = normalized(season)
            customer = normalized(customer)
            factory = normalized(factory)
            group = normalized(group)
            raw_style = clean(raw_style)
            factory_style = normalized(factory_style)
            qty_value = number(qty)
            if not season or not factory_style or qty_value is None or qty_value <= 0:
                continue
            key = (season, customer, factory, group, factory_style)
            item = buckets[key]
            item["QTY"] += qty_value
            item["RECORDS"] += 1
            if raw_style:
                item["RAW_STYLES"].add(raw_style)
            ie_value, labor_value = number(wkie), number(labor)
            # wkie_float is hours per piece (sewing IE); wkhour_float is actual team labor.
            if ie_value is not None and ie_value > 0:
                item["IE_QTY_HOURS"] += qty_value * ie_value
                item["IE_QTY"] += qty_value
            if labor_value is not None and labor_value > 0:
                item["LABOR_HOURS"] += labor_value
            if ie_value is not None and ie_value > 0 and labor_value is not None and labor_value > 0:
                item["EFF_VALID_IE_QTY_HOURS"] += qty_value * ie_value
                item["EFF_VALID_LABOR_HOURS"] += labor_value

        detail = []
        for (season, customer, factory, group, factory_style), item in buckets.items():
            metric = metric_map.get((season, factory_style), {})
            ie_hours_per_piece = weighted_average(item["IE_QTY_HOURS"], item["IE_QTY"])
            sewing_ie_seconds = ie_hours_per_piece * 3600 if ie_hours_per_piece is not None else None
            sewing_efficiency = (
                item["EFF_VALID_IE_QTY_HOURS"] / item["EFF_VALID_LABOR_HOURS"] * 100
                if item["EFF_VALID_LABOR_HOURS"] > 0 and item["EFF_VALID_IE_QTY_HOURS"] > 0 else None
            )

            raw_styles = sorted(item["RAW_STYLES"])
            fty_types = set()
            for raw_style in raw_styles:
                fty_types.update(fty_type_map.get((season, normalized(raw_style)), set()))
            erp_key = (season, factory_style)
            erp_types = erp_type_map.get(erp_key, set())

            # Keep the two type systems separate. Do not force TBA/blank into type analysis.
            fty_type = next(iter(fty_types)) if len(fty_types) == 1 else (
                "MULTIPLE" if len(fty_types) > 1 else ""
            )
            erp_type = next(iter(erp_types)) if len(erp_types) == 1 else (
                "MULTIPLE" if len(erp_types) > 1 else ""
            )
            mapped_customers = erp_customer_map.get(erp_key, set())
            detail.append({
                "SEASON": season,
                "CUSTOMER": customer,
                "FACTORY": factory,
                "GROUP": group,
                "FACTORY_STYLE": factory_style,
                "RAW_STYLE_COUNT": len(raw_styles),
                "RAW_STYLES": " | ".join(raw_styles),
                "ERP_CUSTOMER": " | ".join(sorted(mapped_customers)),
                "STYLE_FTY_TYPE": fty_type,
                "STYLE_FTY_ERP_TYPE": erp_type,
                "CMT": metric.get("CMT"),
                "UPH": metric.get("UPH"),
                "QTY": round(item["QTY"], 2),
                "SEWING_IE_SECONDS": round(sewing_ie_seconds, 2) if sewing_ie_seconds is not None else None,
                "SEWING_LABOR_HOURS": round(item["LABOR_HOURS"], 2),
                "IE_QTY_HOURS": round(item["IE_QTY_HOURS"], 6),
                "IE_QTY": round(item["IE_QTY"], 2),
                "EFF_VALID_IE_QTY_HOURS": round(item["EFF_VALID_IE_QTY_HOURS"], 6),
                "EFF_VALID_LABOR_HOURS": round(item["EFF_VALID_LABOR_HOURS"], 2),
                "SEWING_EFFICIENCY": round(sewing_efficiency, 2) if sewing_efficiency is not None else None,
                "PRODUCTION_RECORDS": item["RECORDS"],
                "CMT_PRESENT": 1 if metric.get("CMT") is not None else 0,
                "UPH_PRESENT": 1 if metric.get("UPH") is not None else 0,
            })

        detail.sort(key=lambda r: (
            r["SEASON"], r["CUSTOMER"], r["FACTORY"], r["GROUP"], r["FACTORY_STYLE"]
        ))
        detail_fields = [
            "SEASON", "CUSTOMER", "FACTORY", "GROUP", "FACTORY_STYLE",
            "RAW_STYLE_COUNT", "RAW_STYLES", "ERP_CUSTOMER",
            "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE", "CMT", "UPH", "QTY",
            "SEWING_IE_SECONDS", "SEWING_LABOR_HOURS", "IE_QTY_HOURS", "IE_QTY",
            "EFF_VALID_IE_QTY_HOURS", "EFF_VALID_LABOR_HOURS", "SEWING_EFFICIENCY",
            "PRODUCTION_RECORDS", "CMT_PRESENT", "UPH_PRESENT",
        ]
        write_csv(output_dir / "CMT_UPH_Sewing_IE_Detail.csv", detail, detail_fields)

        # High-CMT investigation: one row per season + factory style.
        high_cmt_rows = build_high_cmt_report(detail, options["high_cmt_threshold"])
        high_cmt_fields = [
            "SEASON", "FACTORY_STYLE", "CMT", "CUSTOMERS", "FACTORIES", "GROUPS",
            "RAW_STYLES", "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE", "UPH",
            "SEWING_IE_SECONDS", "SEWING_EFFICIENCY", "QTY", "PRODUCTION_RECORDS",
            "CUSTOMER_COUNT", "FACTORY_COUNT", "GROUP_COUNT", "DETAIL_GROUP_ROWS",
        ]
        high_cmt_path = output_dir / "CMT_High_Value_Investigation.csv"
        write_csv(high_cmt_path, high_cmt_rows, high_cmt_fields)
        self.stdout.write(
            f"High-CMT investigation: {len(high_cmt_rows):,} unique season/style rows "
            f"(CMT > {options['high_cmt_threshold']:g})."
        )

        summary_specs = [
            ("CMT_UPH_Summary_Customer_Season.csv", ["CUSTOMER", "SEASON"]),
            ("CMT_UPH_Summary_STYLE_FTY_Type.csv", ["STYLE_FTY_TYPE"]),
            ("CMT_UPH_Summary_STYLE_FTY_ERP_Type.csv", ["STYLE_FTY_ERP_TYPE"]),
        ]
        summary_fields = [
            "CUSTOMER", "SEASON", "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE",
            "FACTORY_STYLE_COUNT", "STYLE_GROUP_COUNT", "QTY",
            "CMT_COUNT", "AVG_CMT", "MIN_CMT", "MAX_CMT",
            "UPH_COUNT", "AVG_UPH", "MIN_UPH", "MAX_UPH",
            "AVG_SEWING_IE_SECONDS", "AVG_SEWING_EFFICIENCY",
            "CMT_IE_CORRELATION", "CMT_IE_N", "UPH_IE_CORRELATION", "UPH_IE_N",
            "CMT_UPH_CORRELATION", "CMT_UPH_N",
        ]
        for filename, dimensions in summary_specs:
            rows = summarize(detail, dimensions)
            write_csv(output_dir / filename, rows, summary_fields)

        # Cross-tab keeps both type sources side by side; TBA/blank rows are excluded.
        cross_rows = [
            row for row in detail
            if row["STYLE_FTY_TYPE"] not in TBA_VALUES
            and row["STYLE_FTY_ERP_TYPE"] not in TBA_VALUES
        ]
        cross_fields = [
            "SEASON", "CUSTOMER", "FACTORY", "GROUP", "FACTORY_STYLE",
            "STYLE_FTY_TYPE", "STYLE_FTY_ERP_TYPE", "CMT", "UPH",
            "SEWING_IE_SECONDS", "SEWING_EFFICIENCY", "QTY",
        ]
        write_csv(
            output_dir / "CMT_UPH_Summary_Type_Cross.csv",
            cross_rows, cross_fields,
        )

        self.stdout.write(self.style.SUCCESS(
            f"Completed. {len(detail):,} factory-style records exported to {output_dir}"
        ))
        self.stdout.write("Source database was read only; no production records were changed.")
        self.stdout.write(
            "CMT and UPH are independently optional; no high-CMT outlier filter was applied."
        )
