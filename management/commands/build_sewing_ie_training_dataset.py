import csv
import math
from collections import defaultdict
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


TBA_VALUES = {"", "TBA", "N/A", "NA", "未分類", "未指定"}


def clean(value):
    return str(value or "").strip()


def norm(value):
    return clean(value).upper()


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({
                field: ("" if row.get(field) is None else row.get(field))
                for field in fields
            })


def single_or_multiple(values):
    values = sorted({clean(value) for value in values if clean(value)})
    if not values:
        return ""
    return values[0] if len(values) == 1 else "MULTIPLE"


class Command(BaseCommand):
    help = (
        "Build a read-only style-level dataset for predicting missing Sewing IE "
        "from CMT, UPH, customer, season and two independent style-type sources."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output-dir",
            default=str(Path(settings.BASE_DIR) / "reports"),
            help="Output directory for CSV files.",
        )

    def handle(self, *args, **options):
        try:
            DialyFob = apps.get_model("pki", "DialyFob")
            StyleERP = apps.get_model("pki", "Style_fty_ERP")
            StyleFty = apps.get_model("pki", "Style_fty")
            CMTMaintenance = apps.get_model("ai_production", "CMTMaintenance")
        except LookupError as exc:
            raise CommandError(f"Required model is unavailable: {exc}") from exc

        output_dir = Path(options["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)

        self.stdout.write("1/4 Loading STYLE_FTY mappings...")
        fty_types = defaultdict(set)
        fty_mapping_rows = defaultdict(list)
        fty_rows = StyleFty.objects.values_list(
            "id", "season_text__name", "style_text", "style_type_text__name",
            "customer_text__name", "factoryname_text__name"
        ).iterator(chunk_size=5000)
        for row_id, season, raw_style, style_type, customer, factory in fty_rows:
            key = (norm(season), norm(raw_style))
            category = clean(style_type)
            if all(key):
                fty_mapping_rows[key].append({
                    "id": row_id, "style": clean(raw_style),
                    "factory_style": "", "customer": clean(customer),
                    "factory": clean(factory), "style_type": category,
                })
                if norm(category) not in TBA_VALUES:
                    fty_types[key].add(category)

        self.stdout.write("2/4 Loading STYLE_FTY_ERP mappings...")
        erp_types = defaultdict(set)
        erp_customers = defaultdict(set)
        erp_mapping_rows = defaultdict(list)
        erp_rows = StyleERP.objects.values_list(
            "id", "season_text", "style_text", "ftystyle_text",
            "style_type_text", "customer_text", "factoryname_text"
        ).iterator(chunk_size=5000)
        for row_id, season, raw_style, factory_style, style_type, customer, factory in erp_rows:
            key = (norm(season), norm(factory_style))
            if not all(key):
                continue
            category = clean(style_type)
            customer = clean(customer)
            erp_mapping_rows[key].append({
                "id": row_id, "style": clean(raw_style),
                "factory_style": clean(factory_style), "customer": customer,
                "factory": clean(factory), "style_type": category,
            })
            if norm(category) not in TBA_VALUES:
                erp_types[key].add(category)
            if norm(customer) not in TBA_VALUES:
                erp_customers[key].add(norm(customer))

        self.stdout.write("3/4 Loading CMT/UPH...")
        metrics = {}
        metric_conflicts = set()
        metric_rows = CMTMaintenance.objects.values_list(
            "season_text", "factory_style", "cmt_float", "uph_float"
        ).iterator(chunk_size=5000)
        for season, factory_style, cmt, uph in metric_rows:
            key = (norm(season), norm(factory_style))
            if not all(key):
                continue
            cmt_value, uph_value = number(cmt), number(uph)
            metrics[key] = {
                "CMT": cmt_value if cmt_value is not None and cmt_value > 0 else None,
                "UPH": uph_value if uph_value is not None and uph_value > 0 else None,
            }

        self.stdout.write("4/4 Aggregating actual sewing IE...")
        # One target row per SEASON + FACTORY_STYLE. Aggregate production before
        # joining maintenance/type tables so mapping multiplicity cannot inflate qty.
        buckets = defaultdict(lambda: {
            "qty": 0.0,
            "ie_qty_hours": 0.0,
            "ie_qty": 0.0,
            "records": 0,
            "customers": set(),
            "factories": set(),
            "groups": set(),
            "raw_styles": set(),
        })
        source = DialyFob.objects.filter(qty_int__gt=0).values_list(
            "season_text", "CSTNAME", "fty_text", "group_text",
            "style_text", "ftystyle_text", "qty_int", "wkie_float",
        ).iterator(chunk_size=10000)

        source_rows = 0
        for season, customer, factory, group, raw_style, factory_style, qty, wkie in source:
            source_rows += 1
            season = norm(season)
            factory_style = norm(factory_style)
            qty_value = number(qty)
            if not season or not factory_style or qty_value is None or qty_value <= 0:
                continue

            key = (season, factory_style)
            item = buckets[key]
            item["qty"] += qty_value
            item["records"] += 1
            for field, value in (
                ("customers", customer), ("factories", factory),
                ("groups", group), ("raw_styles", raw_style),
            ):
                value = norm(value)
                if value and value not in TBA_VALUES:
                    item[field].add(value)

            ie_value = number(wkie)
            # DialyFob.wkie_float is Sewing IE in hours per piece.
            if ie_value is not None and ie_value > 0:
                item["ie_qty_hours"] += qty_value * ie_value
                item["ie_qty"] += qty_value

        output = []
        for (season, factory_style), item in buckets.items():
            metric = metrics.get((season, factory_style), {})
            raw_style_types = set()
            for raw_style in item["raw_styles"]:
                raw_style_types.update(fty_types.get((season, raw_style), set()))

            erp_key = (season, factory_style)
            style_fty_type = single_or_multiple(raw_style_types)
            style_erp_type = single_or_multiple(erp_types.get(erp_key, set()))
            customer_values = set(item["customers"])
            erp_customer_values = erp_customers.get(erp_key, set())
            ie_seconds = (
                item["ie_qty_hours"] / item["ie_qty"] * 3600
                if item["ie_qty"] > 0 else None
            )
            cmt = metric.get("CMT")
            uph = metric.get("UPH")
            pattern = (
                "BOTH" if cmt is not None and uph is not None else
                "CMT_ONLY" if cmt is not None else
                "UPH_ONLY" if uph is not None else "NEITHER"
            )

            output.append({
                "SEASON": season,
                "FACTORY_STYLE": factory_style,
                "CUSTOMER": single_or_multiple(customer_values),
                "CUSTOMER_COUNT": len(customer_values),
                "ERP_CUSTOMER": single_or_multiple(erp_customer_values),
                # Actual customer conflict is determined only from production
                # history (DialyFob.CSTNAME), never from ERP mapping differences.
                "CUSTOMER_MAPPING_CONFLICT": int(len(customer_values) > 1),
                "ERP_CUSTOMER_MAPPING_MISMATCH": int(
                    bool(customer_values) and bool(erp_customer_values)
                    and customer_values != erp_customer_values
                ),
                "CMT": cmt,
                "UPH": uph,
                "INPUT_PATTERN": pattern,
                "STYLE_FTY_TYPE": style_fty_type,
                "STYLE_FTY_TYPE_COUNT": len(raw_style_types),
                "STYLE_FTY_ERP_TYPE": style_erp_type,
                "STYLE_FTY_ERP_TYPE_COUNT": len(erp_types.get(erp_key, set())),
                "STYLE_TYPE_CONFLICT": int(
                    style_fty_type == "MULTIPLE" or style_erp_type == "MULTIPLE"
                ),
                "TARGET_IE_SECONDS": ie_seconds,
                "TARGET_IE_QTY": item["ie_qty"],
                "PRODUCTION_QTY": item["qty"],
                "PRODUCTION_RECORDS": item["records"],
                "FACTORIES": " | ".join(sorted(item["factories"])),
                "GROUPS": " | ".join(sorted(item["groups"])),
                "RAW_STYLES": " | ".join(sorted(item["raw_styles"])),
            })

        output.sort(key=lambda row: (row["SEASON"], row["FACTORY_STYLE"]))
        fields = [
            "SEASON", "FACTORY_STYLE", "CUSTOMER", "CUSTOMER_COUNT",
            "ERP_CUSTOMER", "CUSTOMER_MAPPING_CONFLICT",
            "ERP_CUSTOMER_MAPPING_MISMATCH",
            "CMT", "UPH", "INPUT_PATTERN",
            "STYLE_FTY_TYPE", "STYLE_FTY_TYPE_COUNT",
            "STYLE_FTY_ERP_TYPE", "STYLE_FTY_ERP_TYPE_COUNT",
            "STYLE_TYPE_CONFLICT", "TARGET_IE_SECONDS", "TARGET_IE_QTY",
            "PRODUCTION_QTY", "PRODUCTION_RECORDS",
            "FACTORIES", "GROUPS", "RAW_STYLES",
        ]
        detail_path = output_dir / "Sewing_IE_Training_Dataset.csv"
        write_csv(detail_path, fields, output)

        # Preserve the original mapping rows behind every flagged key so that
        # conflicts can be reviewed without guessing or changing master data.
        conflict_rows = []
        for row in output:
            if not (row["CUSTOMER_MAPPING_CONFLICT"]
                    or row["ERP_CUSTOMER_MAPPING_MISMATCH"]
                    or row["STYLE_TYPE_CONFLICT"]):
                continue
            key = (norm(row["SEASON"]), norm(row["FACTORY_STYLE"]))
            for source_name, mapping_rows in (
                ("STYLE_FTY_ERP", erp_mapping_rows.get(key, [])),
            ):
                for mapping in mapping_rows:
                    conflict_rows.append({
                        "ISSUE": (
                            "CUSTOMER_MAPPING_CONFLICT" if row["CUSTOMER_MAPPING_CONFLICT"]
                            else "ERP_CUSTOMER_MAPPING_MISMATCH"
                            if row["ERP_CUSTOMER_MAPPING_MISMATCH"] else ""
                        ),
                        "SEASON": row["SEASON"],
                        "FACTORY_STYLE": row["FACTORY_STYLE"],
                        "SOURCE": source_name,
                        "SOURCE_ID": mapping["id"],
                        "RAW_STYLE": mapping["style"],
                        "MAPPED_FACTORY_STYLE": mapping["factory_style"],
                        "SOURCE_CUSTOMER": mapping["customer"],
                        "SOURCE_FACTORY": mapping["factory"],
                        "SOURCE_STYLE_TYPE": mapping["style_type"],
                    })
            raw_styles = [norm(x) for x in row["RAW_STYLES"].split(" | ") if norm(x)]
            for raw_style in raw_styles:
                for mapping in fty_mapping_rows.get((key[0], raw_style), []):
                    conflict_rows.append({
                        "ISSUE": "STYLE_TYPE_CONFLICT",
                        "SEASON": row["SEASON"],
                        "FACTORY_STYLE": row["FACTORY_STYLE"],
                        "SOURCE": "STYLE_FTY",
                        "SOURCE_ID": mapping["id"],
                        "RAW_STYLE": mapping["style"],
                        "MAPPED_FACTORY_STYLE": row["FACTORY_STYLE"],
                        "SOURCE_CUSTOMER": mapping["customer"],
                        "SOURCE_FACTORY": mapping["factory"],
                        "SOURCE_STYLE_TYPE": mapping["style_type"],
                    })
            for mapping in erp_mapping_rows.get(key, []):
                if row["STYLE_TYPE_CONFLICT"]:
                    conflict_rows.append({
                        "ISSUE": "STYLE_TYPE_CONFLICT",
                        "SEASON": row["SEASON"],
                        "FACTORY_STYLE": row["FACTORY_STYLE"],
                        "SOURCE": "STYLE_FTY_ERP",
                        "SOURCE_ID": mapping["id"],
                        "RAW_STYLE": mapping["style"],
                        "MAPPED_FACTORY_STYLE": mapping["factory_style"],
                        "SOURCE_CUSTOMER": mapping["customer"],
                        "SOURCE_FACTORY": mapping["factory"],
                        "SOURCE_STYLE_TYPE": mapping["style_type"],
                    })
        write_csv(
            output_dir / "Sewing_IE_Mapping_Conflict_Detail.csv",
            ["ISSUE", "SEASON", "FACTORY_STYLE", "SOURCE", "SOURCE_ID",
             "RAW_STYLE", "MAPPED_FACTORY_STYLE", "SOURCE_CUSTOMER",
             "SOURCE_FACTORY", "SOURCE_STYLE_TYPE"],
            conflict_rows,
        )

        summary = []
        def add_summary(metric, value):
            summary.append({"METRIC": metric, "VALUE": value})

        add_summary("SOURCE_DIALYFOB_ROWS_QTY_GT_ZERO", source_rows)
        add_summary("SEASON_FACTORY_STYLE_ROWS", len(output))
        add_summary("ROWS_WITH_SEWING_IE_TARGET", sum(r["TARGET_IE_SECONDS"] is not None for r in output))
        add_summary("ROWS_WITHOUT_SEWING_IE_TARGET", sum(r["TARGET_IE_SECONDS"] is None for r in output))
        add_summary("ROWS_WITH_CMT", sum(r["CMT"] is not None for r in output))
        add_summary("ROWS_WITH_UPH", sum(r["UPH"] is not None for r in output))
        add_summary("ROWS_WITH_BOTH_CMT_UPH", sum(r["INPUT_PATTERN"] == "BOTH" for r in output))
        add_summary("ROWS_CMT_ONLY", sum(r["INPUT_PATTERN"] == "CMT_ONLY" for r in output))
        add_summary("ROWS_UPH_ONLY", sum(r["INPUT_PATTERN"] == "UPH_ONLY" for r in output))
        add_summary("ROWS_WITH_NEITHER_CMT_UPH", sum(r["INPUT_PATTERN"] == "NEITHER" for r in output))
        add_summary("CUSTOMER_MAPPING_CONFLICT_ROWS", sum(r["CUSTOMER_MAPPING_CONFLICT"] for r in output))
        add_summary("ERP_CUSTOMER_MAPPING_MISMATCH_ROWS", sum(r["ERP_CUSTOMER_MAPPING_MISMATCH"] for r in output))
        add_summary("STYLE_TYPE_CONFLICT_ROWS", sum(r["STYLE_TYPE_CONFLICT"] for r in output))
        add_summary("ROWS_WITH_STYLE_FTY_TYPE", sum(bool(r["STYLE_FTY_TYPE"]) for r in output))
        add_summary("ROWS_WITH_STYLE_FTY_ERP_TYPE", sum(bool(r["STYLE_FTY_ERP_TYPE"]) for r in output))

        for pattern in ("BOTH", "CMT_ONLY", "UPH_ONLY", "NEITHER"):
            rows = [r for r in output if r["INPUT_PATTERN"] == pattern]
            with_target = sum(r["TARGET_IE_SECONDS"] is not None for r in rows)
            add_summary(f"{pattern}_ROWS", len(rows))
            add_summary(f"{pattern}_WITH_TARGET_ROWS", with_target)

        write_csv(
            output_dir / "Sewing_IE_Training_Dataset_Summary.csv",
            ["METRIC", "VALUE"], summary,
        )

        self.stdout.write(self.style.SUCCESS(
            f"Created {detail_path.name}: {len(output):,} season/style rows."
        ))
        self.stdout.write(
            f"Rows with Sewing IE target: "
            f"{sum(r['TARGET_IE_SECONDS'] is not None for r in output):,}"
        )
        self.stdout.write(
            "CMT/UPH missing values remain blank; STYLE_FTY and STYLE_FTY_ERP "
            "remain separate; no production data was changed."
        )
