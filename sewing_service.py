from __future__ import annotations

import os

import numpy as np
import pandas as pd
from django.apps import apps
from django.core.exceptions import ValidationError
from openpyxl import load_workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import PatternFill
from openpyxl.utils.dataframe import dataframe_to_rows

from .models import ProductionLineStyle, StyleSchedulingSetting


SEWING_COLUMNS = [
    "上線日", "下線日", "班組", "款號", "BUY", "客戶", "季節", "配套期",
    "最新交期", "安排數", "目標數", "天數", "效率", "件數", "已排數量",
    "工廠", "MPO", "同款", "標准到廠期", "預計到廠期", "未排FOB",
    "訂單FOB", "FOBUNIT", "is_switch_record", "switch_type",
]


def _line_directions(factory, fallback):
    line_rows = list(
        ProductionLineStyle.objects.filter(fty_text=factory)
        .order_by("LINE_PRIORITY", "line_name", "id")
        .values("line_name", "Similar_text")
    )
    settings = dict(
        StyleSchedulingSetting.objects.filter(fty_text=factory)
        .values_list("Similar_text", "IS_ASCENDING")
    )
    result = {}
    for row in line_rows:
        line = str(row["line_name"] or "").strip()
        if line and line not in result:
            result[line] = bool(settings.get(row["Similar_text"], False))
    return result, bool(fallback)


def build_sewing_dataframe(aps_file):
    """只從 pki.Fcs_Dialy 建立 POAPS Sewing；不重新執行 APS。"""
    factory = (aps_file.fty_text or "").strip()
    seasons = [
        value.strip()
        for value in (aps_file.season_text or "").split(",")
        if value.strip()
    ]
    if not factory or not seasons:
        raise ValidationError("APS FILE 缺少工廠或季別設定。")
    if not aps_file.planstart_date:
        raise ValidationError("APS FILE 缺少排程開始日期。")

    Fcs_Dialy = apps.get_model("pki", "Fcs_Dialy")
    rows = list(
        Fcs_Dialy.objects.filter(
            fty_text=factory,
            season_text__in=[*seasons, "PKI", ""],
            prod_date__isnull=False,
        ).order_by("group_text", "prod_date", "sequence", "id").values(
            "id", "fty_text", "group_text", "style_text", "buy_text",
            "customer_text", "season_text", "prod_date", "qty_int",
            "dailyqty_int", "pocrd_date", "package_text", "efficiency",
            "pcs", "aps_qty_int", "mpo_text", "Similar_text",
            "standard_arrival_date", "expected_arrival_date",
            "unplanned_fob", "fobamt_float", "fob_float", "sequence",
            "hours_used", "switch_time", "is_switch_record", "switch_type",
        )
    )
    if not rows:
        raise ValidationError(
            f"Fcs_Dialy 找不到工廠 {factory}、季別 {', '.join(seasons)} 的排程資料。"
        )

    df = pd.DataFrame.from_records(rows)
    df = df.rename(columns={
        "prod_date": "date",
        "group_text": "班組",
        "style_text": "款號",
        "buy_text": "BUY",
        "customer_text": "客戶",
        "season_text": "季節",
        "qty_int": "quantity",
        "dailyqty_int": "目標數",
        "pocrd_date": "最新交期",
        "package_text": "配套期",
        "efficiency": "效率",
        "pcs": "件數",
        "aps_qty_int": "已排數量",
        "fty_text": "工廠",
        "mpo_text": "MPO",
        "Similar_text": "同款",
        "standard_arrival_date": "標准到廠期",
        "expected_arrival_date": "預計到廠期",
        "unplanned_fob": "未排FOB",
        "fobamt_float": "訂單FOB",
        "fob_float": "FOBUNIT",
    })

    numeric_columns = [
        "quantity", "目標數", "效率", "件數", "已排數量",
        "未排FOB", "訂單FOB", "FOBUNIT", "hours_used",
        "switch_time", "sequence",
    ]
    for column in numeric_columns:
        df[column] = pd.to_numeric(df[column], errors="coerce").fillna(0)

    # 暫時不計算訂單 FOB，避免每日 Fcs_Dialy 重複記錄造成重複加總。
    df["未排FOB"] = 0.0
    df["訂單FOB"] = 0.0

    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.normalize()
    for column in ["最新交期", "標准到廠期"]:
        df[column] = pd.to_datetime(df[column], errors="coerce").dt.normalize()
    for column in ["班組", "款號", "BUY", "客戶", "季節", "配套期", "MPO", "同款", "預計到廠期"]:
        df[column] = df[column].fillna("").astype(str).str.strip()

    df["is_switch_record"] = df["is_switch_record"].fillna(False).astype(bool)
    df["switch_type"] = df["switch_type"].fillna("").astype(str).str.strip().str.upper()
    df.loc[~df["is_switch_record"], "switch_type"] = ""

    invalid_switch = df["is_switch_record"] & ~df["switch_type"].isin(["NEW", "CO"])
    if invalid_switch.any():
        examples = df.loc[invalid_switch, ["班組", "款號", "date", "switch_type"]].head(5)
        details = "; ".join(
            f"{row.班組}/{row.款號}/{row.date.date()}: {row.switch_type or '(空白)'}"
            for row in examples.itertuples()
        )
        raise ValidationError(f"Fcs_Dialy 換款記錄缺少有效 NEW/CO 類型：{details}")

    invalid_switch_hours = df["is_switch_record"] & (df["hours_used"] <= 0)
    if invalid_switch_hours.any():
        raise ValidationError("Fcs_Dialy 存在 hours_used 不大於 0 的換款記錄，不能正確產生 Sewing。")

    # 原 DAILY 的 start_hour 不存入 Fcs_Dialy；按同班組、同日期的
    # sequence 累計 hours_used 還原，保持原來的先後次序。
    df = df.sort_values(
        ["班組", "date", "sequence", "id"], kind="stable"
    ).reset_index(drop=True)
    df["_allocation_seq"] = df["sequence"]
    df["start_hour"] = (
        df.groupby(["班組", "date"], sort=False, dropna=False)["hours_used"]
        .transform(lambda values: values.cumsum().shift(fill_value=0))
    )

    hours_per_day = float(aps_file.hours_per_day_int or 9)
    if hours_per_day <= 0:
        raise ValidationError("APS FILE 的 HOURS_PER_DAY 必須大於 0。")
    df["天數"] = df["hours_used"] / hours_per_day

    line_directions, fallback_direction = _line_directions(
        factory, aps_file.ascending_int
    )

    segment_key_cols = ["班組", "MPO", "最新交期", "標准到廠期", "配套期"]
    df["_sewing_ascending"] = df["班組"].map(line_directions)
    df["_sewing_ascending"] = df["_sewing_ascending"].fillna(fallback_direction).astype(bool)
    df["_sewing_sort_hour"] = np.where(
        df["_sewing_ascending"], df["start_hour"], -df["start_hour"]
    )
    df["_sewing_sort_alloc"] = np.where(
        df["_sewing_ascending"], df["_allocation_seq"], -df["_allocation_seq"]
    )

    holidays = list(
        apps.get_model("pki", "Holiday").objects.values_list("hdate_date", flat=True)
    )
    holidays_np = np.array(
        [np.datetime64(value, "D") for value in holidays],
        dtype="datetime64[D]",
    ) if holidays else np.array([], dtype="datetime64[D]")
    if len(holidays_np):
        holidays_np = np.unique(holidays_np)

    date_values = df["date"].to_numpy(dtype="datetime64[D]")
    valid_dates = ~np.isnat(date_values)
    workday_index = np.full(len(df), -1, dtype=np.int64)
    if valid_dates.any():
        workday_index[valid_dates] = np.busday_count(
            np.datetime64("1970-01-01", "D"),
            date_values[valid_dates],
            weekmask="1111110",
            holidays=holidays_np,
        )
    df["_workday_index"] = workday_index

    df = df.sort_values(
        segment_key_cols + ["date", "_sewing_sort_hour", "_sewing_sort_alloc"],
        kind="stable",
    ).reset_index(drop=True)
    previous_index = df.groupby(
        segment_key_cols, sort=False, dropna=False
    )["_workday_index"].shift()
    new_segment = (
        previous_index.isna()
        | (df["_workday_index"] - previous_index > 1)
        | (df["_workday_index"] < 0)
    )
    df["block_id"] = new_segment.cumsum()

    sewing = (
        df.groupby(
            ["block_id", *segment_key_cols],
            as_index=False,
            sort=False,
            dropna=False,
        )
        .agg(
            DATE_BEGIN=("date", "min"),
            DATE_END=("date", "max"),
            款號=("款號", "first"),
            BUY=("BUY", "first"),
            客戶=("客戶", "first"),
            季節=("季節", "first"),
            工廠=("工廠", "first"),
            同款=("同款", "first"),
            is_switch_record=("is_switch_record", "first"),
            switch_type=("switch_type", "first"),
            _sewing_sort_hour=("_sewing_sort_hour", "first"),
            _sewing_sort_alloc=("_sewing_sort_alloc", "first"),
            QTY=("quantity", "sum"),
            件數=("件數", "sum"),
            天數=("天數", "sum"),
            已排數量=("已排數量", "sum"),
            未排FOB=("未排FOB", "sum"),
            訂單FOB=("訂單FOB", "sum"),
            FOBUNIT=("FOBUNIT", "min"),
            目標數=("目標數", "max"),
            效率=("效率", "first"),
            預計到廠期=("預計到廠期", "first"),
            _allocation_seq=("_allocation_seq", "min"),
        )
    )
    sewing = sewing.rename(columns={
        "DATE_BEGIN": "上線日",
        "DATE_END": "下線日",
        "QTY": "安排數",
    })
    sewing = sewing.loc[sewing["安排數"] > 0].copy()

    start_date = pd.Timestamp(aps_file.planstart_date).normalize()
    start_rows = []
    for line in df["班組"].dropna().drop_duplicates().tolist():
        start_rows.append({
            "上線日": start_date,
            "下線日": start_date,
            "班組": line,
            "款號": "START",
            "BUY": "GROUP",
            "客戶": "TNF",
            "季節": "NONE",
            "配套期": "PKI PLAN",
            "最新交期": start_date,
            "安排數": 1,
            "目標數": 99,
            "天數": 0,
            "效率": 0,
            "件數": 0,
            "已排數量": 0,
            "工廠": "",
            "MPO": "NONE",
            "同款": f"START{line}",
            "標准到廠期": pd.NaT,
            "預計到廠期": "",
            "未排FOB": 0,
            "訂單FOB": 0,
            "FOBUNIT": 0,
            "is_switch_record": False,
            "switch_type": "",
            "_sewing_sort_hour": float("-inf"),
            "_sewing_sort_alloc": float("-inf"),
        })

    if start_rows:
        sewing = pd.concat([sewing, pd.DataFrame(start_rows)], ignore_index=True)

    sewing["priority"] = sewing["款號"].eq("START")
    is_unplan = sewing["班組"].fillna("").astype(str).str.strip().str.lower().isin(["unplan", "待排"])
    sewing["_unplan_sort_style"] = sewing["同款"].where(is_unplan, "")
    sewing["_unplan_sort_due"] = pd.to_datetime(
        sewing["最新交期"], errors="coerce"
    ).where(is_unplan)
    sewing["_unplan_sort_material"] = pd.to_datetime(
        sewing["標准到廠期"], errors="coerce"
    ).where(is_unplan)

    sewing = sewing.sort_values(
        [
            "班組", "priority", "_unplan_sort_style", "_unplan_sort_due",
            "_unplan_sort_material", "上線日", "_sewing_sort_hour",
            "_sewing_sort_alloc",
        ],
        ascending=[True, False, True, True, True, True, True, True],
        kind="stable",
    ).reset_index(drop=True)

    sewing = sewing.reindex(columns=SEWING_COLUMNS)
    for column in ["上線日", "下線日", "最新交期", "標准到廠期"]:
        sewing[column] = pd.to_datetime(sewing[column], errors="coerce").dt.date
    numeric = sewing.select_dtypes(include="number").columns
    sewing[numeric] = sewing[numeric].fillna(0)
    for column in sewing.columns.difference(numeric):
        sewing[column] = sewing[column].fillna("")
    return sewing


def update_sewing_sheet(aps_file):
    """更新 APS FILE Excel 的 Sewing sheet；其他工作表不作資料修改。"""
    if not aps_file.F_file:
        raise ValidationError("APS FILE 尚未附加 Excel 文件。")
    file_path = aps_file.F_file.path
    if not os.path.isfile(file_path):
        raise ValidationError("找不到 APS FILE Excel 文件。")

    sewing = build_sewing_dataframe(aps_file)
    from .fcs_unplan_service import build_fcs_unplan_report
    _, unplan_report_rows = build_fcs_unplan_report(
        aps_file.fty_text,
        only_unplan=True,
    )
    keep_vba = os.path.splitext(file_path)[1].lower() == ".xlsm"
    workbook = load_workbook(file_path, keep_vba=keep_vba)
    if "Sewing" in workbook.sheetnames:
        sheet_index = workbook.sheetnames.index("Sewing")
        del workbook["Sewing"]
        sheet = workbook.create_sheet("Sewing", sheet_index)
    else:
        sheet = workbook.create_sheet("Sewing")

    for row in dataframe_to_rows(sewing, index=False, header=True):
        sheet.append(row)

    if sheet.max_row >= 2:
        fill0 = PatternFill(start_color="F0F0FF", end_color="F0F0FF", fill_type="solid")
        fill1 = PatternFill(start_color="FAFFFA", end_color="FAFFFA", fill_type="solid")
        rule1 = FormulaRule(
            formula=['=AND($E2<>"GROUP",MOD(SUMPRODUCT(--($R$2:$R2<>$R$1:$R1)),2)=0)'],
            stopIfTrue=False,
            fill=fill0,
        )
        rule2 = FormulaRule(
            formula=['=AND($E2<>"GROUP",MOD(SUMPRODUCT(--($R$2:$R2<>$R$1:$R1)),2)=1)'],
            stopIfTrue=False,
            fill=fill1,
        )
        sheet.conditional_formatting.add(f"$D$2:$D${sheet.max_row}", rule1)
        sheet.conditional_formatting.add(f"$D$2:$D${sheet.max_row}", rule2)

    # 使用原 POAPS 的 addformulawb，補回公式、欄寬、凍結窗格、數字格式及特殊列底色。
    from pki.myunit import addformulawb

    hours_per_day = float(aps_file.hours_per_day_int or 9)
    fac_rate = hours_per_day / 9.5
    addformulawb(workbook, ["Sewing"], fac_rate)

    # 將 FCS UNPLAN REPORT 追加在 Sewing 原有資料尾部。
    # 欄位依 SEWING_COLUMNS 對應；沒有對應欄位一律留空。
    for item in unplan_report_rows:
        due_date = pd.to_datetime(item.get("pocrd_date"), errors="coerce")
        material_date = pd.to_datetime(item.get("material_date"), errors="coerce")
        report_values = {
            "班組": item.get("fcs_group_text") or "",
            "款號": item.get("style_text") or "",
            "BUY": item.get("buy_text") or "",
            "客戶": item.get("customer_text") or "",
            "季節": item.get("season_text") or "",
            "最新交期": due_date.date() if not pd.isna(due_date) else None,
            "標准到廠期": material_date.date() if not pd.isna(material_date) else None,
            "安排數": int(item.get("unplan_qty") or 0),
            "目標數": int(item.get("po_qty") or 0),
            "已排數量": int(item.get("fcs_qty") or 0),
            "工廠": item.get("fty_text") or "",
            "MPO": item.get("mpo_text") or "",
            "同款": item.get("Similar_text") or "",
            "未排FOB": float(item.get("unplan_fob") or 0),
            "FOBUNIT": float(item.get("fob_unit") or 0),
        }
        sheet.append([report_values.get(column) for column in SEWING_COLUMNS])
        appended_row = sheet.max_row
        for column_index, number_format in {
            1: "m/d", 2: "m/d", 9: "m/d", 10: "#0", 11: "#0.0",
            12: "#0.00", 13: "#0.00", 19: "m/d", 24: "m/d",
        }.items():
            sheet.cell(row=appended_row, column=column_index).number_format = number_format

    # 生成帶時間戳的新檔案，不覆蓋原始 Excel；重複更新時沿用最初的檔名主體。
    from datetime import datetime
    from io import BytesIO
    import re
    from django.core.files.base import ContentFile

    output = BytesIO()
    workbook.save(output)
    workbook.close()

    original_name = os.path.basename(aps_file.F_file.name)
    base_name, extension = os.path.splitext(original_name)
    base_name = re.sub(r"_\d{8}_\d{4}$", "", base_name)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M")
    directory = os.path.dirname(aps_file.F_file.name)
    output_filename = f"{base_name}_{timestamp}{extension}"
    output_name = f"{directory}/{output_filename}" if directory else output_filename

    saved_name = aps_file.F_file.storage.save(
        output_name, ContentFile(output.getvalue())
    )
    aps_file.F_file.name = saved_name
    aps_file.save(update_fields=["F_file"])

    return {
        "rows": len(sewing) + len(unplan_report_rows),
        "unplan_rows": len(unplan_report_rows),
        "quantity": float(pd.to_numeric(sewing["安排數"], errors="coerce").fillna(0).sum()),
        "switch_rows": int(sewing["is_switch_record"].fillna(False).astype(bool).sum()),
        "excel_file": os.path.basename(saved_name),
    }
