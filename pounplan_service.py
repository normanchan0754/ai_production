import pandas as pd

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from datetime import date


def _dataframe(queryset):
    return pd.DataFrame.from_records(queryset)


def _safe_value(value, default=None):
    if value is None:
        return default
    try:
        if pd.isna(value):
            return default
    except (TypeError, ValueError):
        pass
    if isinstance(value, pd.Timestamp):
        return value.date()
    return value


def _safe_date(value):
    """Return a valid Python date; treat placeholders such as NFL as NULL."""
    value = _safe_value(value)
    if value is None:
        return None
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        return None
    return parsed.date()


def _group_map(queryset, factory_field):
    result = {}
    for row in queryset:
        key = (str(row["mpo_text"] or "").strip(), str(row[factory_field] or "").strip())
        group = str(row["group_text"] or "").strip()
        if key[0] and key[1] and group:
            result.setdefault(key, set()).add(group)
    return {key: "/".join(sorted(groups)) for key, groups in result.items()}


def _merge_same_mpo_delivery(df):
    """
    Merge rows for the same factory + MPO + delivery date + STYLE + BUY.
    Buy date is not part of the merge key. Similar_text is only a style category.
    Quantity and amount fields are summed; descriptive fields must agree.
    """
    keys = ["工廠", "MPO", "最新交期", "款號", "BUY"]
    sum_columns = [
        "未排件数", "目標數", "件數", "已排數量",
        "未排FOB", "訂單FOB",
    ]
    descriptive_columns = [
        column for column in df.columns
        if column not in keys and column not in sum_columns and column != "下單日"
    ]

    merged_rows = []
    for key, group in df.groupby(keys, dropna=False, sort=False):
        for column in descriptive_columns:
            values = group[column].dropna().astype(str).str.strip().unique()
            if len(values) > 1:
                raise ValidationError(
                    "同一工廠、MPO、貨期的 UNPLAN 明細，"
                    f"欄位「{column}」內容不一致，不能安全合併：{key}"
                )

        row = group.iloc[0].copy()
        for column in sum_columns:
            row[column] = pd.to_numeric(
                group[column], errors="coerce"
            ).fillna(0).sum()
        merged_rows.append(row)

    return pd.DataFrame(merged_rows, columns=df.columns).reset_index(drop=True)


def update_pounplan_from_aps_file(aps_file):
    """
    Rebuild POUNPLAN for one factory using the existing PKI pygen_unplan pipeline.
    This deliberately does not run APS or write/update the APS Excel file.
    """
    from pki.genrpt_unplan import pygen_unplan

    POUNPLAN = apps.get_model("ai_production", "POUNPLAN")
    Plan_erp = apps.get_model("pki", "Plan_erp")
    PO_erp = apps.get_model("pki", "PO_erp")
    Polist = apps.get_model("pki", "Polist")
    Fcs_Dialy = apps.get_model("pki", "Fcs_Dialy")
    Style_FOBIE = apps.get_model("pki", "Style_FOBIE")
    Material_set = apps.get_model("pki", "Material_set")
    Style_fty_ERP = apps.get_model("pki", "Style_fty_ERP")

    factory = (aps_file.fty_text or "").strip()
    season_list = [
        item.strip()
        for item in (aps_file.season_text or "").split(",")
        if item.strip()
    ]
    if not factory:
        raise ValidationError("APS FILE 尚未選擇工廠。")
    if not season_list:
        raise ValidationError("APS FILE 尚未選擇季別。")
    if not aps_file.planstart_date:
        raise ValidationError("APS FILE 缺少排程開始日期。")

    firstday = pd.to_datetime(aps_file.planstart_date)
    today = date.today()

    df_plan = _dataframe(
        Plan_erp.objects.filter(plandate_date__lt=aps_file.planstart_date).values()
    )
    df_po = _dataframe(
        PO_erp.objects.filter(
            season_text__in=season_list,
            ftyname_text=factory,
        ).values()
    )

    if not df_po.empty and {"mpo_text", "pocrd_date"}.issubset(df_po.columns):
        latest_crd = pd.to_datetime(
            df_po.groupby("mpo_text")["pocrd_date"].transform("max"),
            errors="coerce",
        ).dt.date
        df_po = df_po.loc[latest_crd > today].copy()

    df_price = _dataframe(Style_FOBIE.objects.all().values())
    df_material_set = _dataframe(
        Material_set.objects.filter(season_text__in=season_list).values()
    )
    df_erp_style_fty = _dataframe(
        Style_fty_ERP.objects.filter(
            season_text__in=season_list,
            proctype_text__isnull=False,
        ).values("season_text", "ftystyle_text", "proctype_text").distinct()
    )

    df_fcs = Polist.objects.get_unplan_FORMAT("FCS", season_list)
    if df_fcs is None:
        df_fcs = pd.DataFrame()
    df_fcs["po_type"] = "FCS"

    df_lt = []
    _df_ttl, df_polist = pygen_unplan(
        df_plan,
        df_po,
        df_fcs,
        df_price,
        df_lt,
        df_material_set,
        df_erp_style_fty,
    )

    if df_polist is None:
        raise ValidationError("pygen_unplan 沒有回傳訂單資料。")
    df_polist = df_polist.copy()
    if "工廠" not in df_polist.columns:
        raise ValidationError("pygen_unplan 回傳資料缺少「工廠」欄位。")

    df_polist["款號"] = df_polist["款號"].fillna("").replace("", "TBA")
    df_polist = df_polist.loc[df_polist["工廠"].astype(str).str.strip() == factory].copy()

    required_columns = [
        "款號", "BUY", "客戶", "季別", "交期年月", "最新交期",
        "未排件数", "目標數", "天數", "效率", "件數", "已排數量",
        "工廠", "MPO", "同款", "標准到廠期", "預計到廠期",
        "未排FOB", "訂單FOB", "FOBUNIT", "下單日",
    ]
    missing = [column for column in required_columns if column not in df_polist.columns]
    if missing:
        raise ValidationError(
            "pygen_unplan 回傳資料缺少欄位：" + ", ".join(missing)
        )

    # 同一工廠、MPO、貨期、STYLE 及 BUY 合併數量；下單日不參與 KEY。
    df_polist = _merge_same_mpo_delivery(df_polist)

    erp_groups = _group_map(
        Plan_erp.objects.filter(
            plandate_date__lt=aps_file.planstart_date,
            ftyname_text=factory,
        ).values("mpo_text", "ftyname_text", "group_text"),
        "ftyname_text",
    )
    fcs_groups = _group_map(
        Fcs_Dialy.objects.filter(
            season_text__in=season_list,
            fty_text=factory,
        ).values("mpo_text", "fty_text", "group_text"),
        "fty_text",
    )

    fcs_planned = {}
    for row in Fcs_Dialy.objects.filter(
        season_text__in=season_list,
        fty_text=factory,
    ).values("mpo_text", "fty_text", "qty_int"):
        key = (str(row["mpo_text"] or "").strip(), str(row["fty_text"] or "").strip())
        fcs_planned[key] = fcs_planned.get(key, 0.0) + float(row["qty_int"] or 0)

    polist_fields = {field.name for field in Polist._meta.get_fields()}
    if "mpo_text" not in polist_fields:
        raise ValidationError(
            "Polist 模型沒有 mpo_text 欄位，無法按 MPO + 工廠計算 FCS 原始訂單數量。"
        )

    fcs_original = {}
    for row in Polist.objects.filter(
        bulk_text="FCS",
        sea_text__in=season_list,
        planfty_text=factory,
    ).values("mpo_text", "planfty_text", "poqty_int"):
        key = (str(row["mpo_text"] or "").strip(), str(row["planfty_text"] or "").strip())
        fcs_original[key] = fcs_original.get(key, 0) + int(row["poqty_int"] or 0)

    objects = []
    for _, row in df_polist.iterrows():
        mpo = str(_safe_value(row.get("MPO"), "") or "").strip()
        row_factory = str(_safe_value(row.get("工廠"), "") or "").strip()
        key = (mpo, row_factory)

        objects.append(POUNPLAN(
            style_text=str(_safe_value(row.get("款號"), "TBA") or "TBA")[:30],
            buy_text=str(_safe_value(row.get("BUY"), "") or "")[:20],
            customer_text=str(_safe_value(row.get("客戶"), "") or "")[:8],
            season_text=str(_safe_value(row.get("季別"), "") or "")[:12],
            crdmon_text=str(_safe_value(row.get("交期年月"), "") or "")[:8],
            pocrd_date=_safe_date(row.get("最新交期")),
            unplanqty_int=int(_safe_value(row.get("未排件数"), 0) or 0),
            dailyqty_int=int(_safe_value(row.get("目標數"), 0) or 0),
            lt_text=str(_safe_value(row.get("天數"), "") or "")[:100],
            ierate_float=float(_safe_value(row.get("效率"), 0) or 0),
            poqty_int=int(_safe_value(row.get("件數"), 0) or 0),
            planqty_int=int(_safe_value(row.get("已排數量"), 0) or 0),
            fty_text=row_factory[:20],
            mpo_text=mpo[:20],
            Similar_text=str(_safe_value(row.get("同款"), "") or "")[:50],
            Material_date=_safe_date(row.get("標准到廠期")),
            MaterialPO_date=str(_safe_value(row.get("預計到廠期"), "") or "")[:30] or None,
            upplanamt_float=float(_safe_value(row.get("未排FOB"), 0) or 0),
            fobamt_float=float(_safe_value(row.get("訂單FOB"), 0) or 0),
            fob_float=float(_safe_value(row.get("FOBUNIT"), 0) or 0),
            buy_date=_safe_date(row.get("下單日")),
            group_text=erp_groups.get(key, "")[:100],
            fcs_planqty_int=fcs_planned.get(key, 0),
            fcs_unplanqty_int=fcs_original.get(key, 0) - fcs_planned.get(key, 0),
            fcs_group_text=fcs_groups.get(key, "")[:100],
        ))

    with transaction.atomic():
        POUNPLAN.objects.filter(fty_text=factory).delete()
        POUNPLAN.objects.bulk_create(objects, batch_size=2000)

    return len(objects)
