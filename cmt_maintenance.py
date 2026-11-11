import re
from collections import defaultdict

from django.apps import apps

from .models import CMTMaintenance


def style2cstyle(value):
    """Local copy of the existing PKI conversion rule."""
    if not isinstance(value, str):
        value = str(value or "")
    match = re.search(r".*\((.*?)\).*", value)
    value = value.replace("（", "(").replace("）", ")").replace(" ", "")
    suffix = "(" + match.group(1) + ")" if match else ""
    value = value.replace(suffix, "")
    if len(suffix) > 1:
        suffix = ""
    return (value[:value.find("-")] if "-" in value else value) + suffix


def build_cmt_preview(uploaded_file):
    from openpyxl import load_workbook

    workbook = load_workbook(uploaded_file, read_only=True, data_only=True)
    try:
        values = workbook.active.iter_rows(values_only=True)
        headers = [str(value or "").strip() for value in next(values, ())]
        aliases = {
            "season": ("季別", "季节", "SEASON", "Season"),
            "style": ("STYLE", "Style", "款號", "款号"),
            "cmt": ("CMT", "cmt_float"),
        }
        positions = {}
        for key, choices in aliases.items():
            positions[key] = next((headers.index(name) for name in choices if name in headers), None)
            if positions[key] is None:
                raise ValueError("Excel 必須包含「季別」、「STYLE」、「CMT」三個欄位。")

        source_rows = []
        seasons = set()
        for line_no, row in enumerate(values, start=2):
            season = str(row[positions["season"]] or "").strip()
            style = str(row[positions["style"]] or "").strip()
            raw_cmt = row[positions["cmt"]]
            if not season and not style and raw_cmt in (None, ""):
                continue
            try:
                cmt = float(raw_cmt)
                if cmt < 0:
                    raise ValueError
            except (TypeError, ValueError):
                source_rows.append({"line": line_no, "error": "CMT 不是有效的非負數值"})
                continue
            if not season or not style:
                source_rows.append({"line": line_no, "error": "季別或 STYLE 空白"})
                continue
            source_rows.append({"line": line_no, "season": season, "style": style, "cmt": cmt})
            seasons.add(season)
    finally:
        workbook.close()

    ERP = apps.get_model("pki", "Style_fty_ERP")
    erp_map = defaultdict(set)
    for season, style, factory_style in ERP.objects.filter(
        season_text__in=seasons
    ).values_list("season_text", "style_text", "ftystyle_text"):
        if season and style and factory_style:
            erp_map[(str(season).strip(), str(style).strip())].add(str(factory_style).strip())

    grouped = defaultdict(lambda: defaultdict(set))
    errors = []
    mapped_count = fallback_count = 0
    for item in source_rows:
        if "error" in item:
            errors.append({"line": item["line"], "status": item["error"]})
            continue
        season, style, cmt = item["season"], item["style"], item["cmt"]
        candidates = erp_map.get((season, style), set())
        if len(candidates) > 1:
            errors.append({"line": item["line"], "status": "ERP 對應到多個工廠款號，已略過"})
            continue
        if candidates:
            factory_style = next(iter(candidates))
            mapped_count += 1
        else:
            factory_style = style2cstyle(style)
            fallback_count += 1
        if not factory_style:
            errors.append({"line": item["line"], "status": "無法取得工廠款號"})
            continue
        grouped[(season, factory_style)][cmt].add(style)

    preview = []
    for season, factory_style in sorted(grouped):
        options = [
            {"cmt": cmt, "styles": sorted(styles)}
            for cmt, styles in sorted(grouped[(season, factory_style)].items(), reverse=True)
        ]
        existing = CMTMaintenance.objects.filter(
            season_text=season, factory_style=factory_style
        ).first()
        preview.append({
            "season_text": season,
            "factory_style": factory_style,
            "options": options,
            "old_cmt": existing.cmt_float if existing else None,
            "old_uph": existing.uph_float if existing else None,
        })

    return {
        "rows": preview,
        "errors": errors,
        "source_count": sum(1 for item in source_rows if "error" not in item),
        "mapped_count": mapped_count,
        "fallback_count": fallback_count,
    }



def build_uph_preview(uploaded_file):
    """Build UPH import preview. Style No. is already factory_style/ftystyle_text."""
    from openpyxl import load_workbook

    workbook = load_workbook(uploaded_file, read_only=True, data_only=True)
    try:
        values = workbook.active.iter_rows(values_only=True)
        headers = [str(value or "").strip() for value in next(values, ())]
        aliases = {
            "season": ("季別", "季节", "SEASON", "Season"),
            "style": ("Style No.", "STYLE NO.", "Style No", "ftystyle_text"),
            "uph": ("車縫UPH", "车缝UPH", "UPH", "uph_float"),
        }
        positions = {}
        for key, choices in aliases.items():
            positions[key] = next((headers.index(name) for name in choices if name in headers), None)
            if positions[key] is None:
                raise ValueError("UPH Excel 必須包含「季別」、「Style No.」、「車縫UPH」三個欄位。")

        grouped = defaultdict(lambda: defaultdict(int))
        errors = []
        source_count = 0
        for line_no, row in enumerate(values, start=2):
            season = str(row[positions["season"]] or "").strip()
            factory_style = str(row[positions["style"]] or "").strip()
            raw_uph = row[positions["uph"]]
            if not season and not factory_style and raw_uph in (None, ""):
                continue
            try:
                uph = float(raw_uph)
                if uph <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                errors.append({"line": line_no, "status": "車縫UPH 不是有效的正數"})
                continue
            if not season or not factory_style:
                errors.append({"line": line_no, "status": "季別或 Style No. 空白"})
                continue
            grouped[(season, factory_style)][uph] += 1
            source_count += 1
    finally:
        workbook.close()

    preview = []
    for season, factory_style in sorted(grouped):
        options = [
            {"uph": uph, "count": count}
            for uph, count in sorted(grouped[(season, factory_style)].items(), reverse=True)
        ]
        existing = CMTMaintenance.objects.filter(
            season_text=season, factory_style=factory_style
        ).first()
        preview.append({
            "season_text": season,
            "factory_style": factory_style,
            "options": options,
            "old_uph": existing.uph_float if existing else None,
            "old_cmt": existing.cmt_float if existing else None,
        })

    return {"rows": preview, "errors": errors, "source_count": source_count}
