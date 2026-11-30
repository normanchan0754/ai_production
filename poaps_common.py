from __future__ import annotations

from datetime import date, datetime, timedelta

from django.apps import apps
from django.core.exceptions import ValidationError


EPSILON = 1e-7


def _as_date(value, label="日期", required=False):
    if value in (None, ""):
        if required:
            raise ValidationError(f"{label}不可空白。")
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValidationError(f"{label}必須是 YYYY-MM-DD 日期。")


def load_line_settings(*, factory, line_name, similar=None):
    """
    讀取 ProductionLineStyle 正式設定，並驗證每個 Similar 只有一筆有效設定。
    回傳 {Similar_text: {id, switch_time, capacity_per_hour, style_available_date}}。
    """
    factory = str(factory or "").strip()
    line_name = str(line_name or "").strip()
    if not factory or not line_name:
        raise ValidationError("讀取 LINE_STYLE 設定時，工廠及 GROUP 不可空白。")

    Model = apps.get_model("ai_production", "ProductionLineStyle")
    qs = Model.objects.filter(fty_text=factory, line_name=line_name)
    if similar is not None:
        qs = qs.filter(Similar_text=str(similar).strip())

    settings = {}
    duplicates = {}
    for row in qs.values(
        "id", "Similar_text", "switch_time",
        "capacity_per_hour", "style_available_date",
    ):
        key = str(row.get("Similar_text") or "").strip()
        if not key:
            raise ValidationError(
                f"ProductionLineStyle ID {row['id']} 的 Similar_text 是空白。"
            )
        if key in settings:
            duplicates.setdefault(key, [settings[key]["id"]]).append(row["id"])
            continue

        try:
            switch_time = float(row.get("switch_time") or 0)
            rate = float(row.get("capacity_per_hour") or 0)
        except (TypeError, ValueError):
            raise ValidationError(
                f"LINE_STYLE ID {row['id']} 的 switch_time 或 capacity_per_hour 不是有效數值。"
            )
        # switch_time=0 代表該款不需要換款工時，沿用 APS Engine 的既有處理；
        # 負數不合法，每小時產能則必須大於 0。
        if switch_time < 0 or rate <= 0:
            raise ValidationError(
                f"{line_name} 款式 {key} 設定無效"
                f"（switch_time={switch_time:g}, capacity_per_hour={rate:g}）。"
            )
        settings[key] = {
            "id": row["id"],
            "switch_time": switch_time,
            "capacity_per_hour": rate,
            "style_available_date": _as_date(
                row.get("style_available_date"), "款式可生產日期"
            ),
        }

    if duplicates:
        detail = "；".join(
            f"{key}（ID：{'、'.join(map(str, ids))}）"
            for key, ids in duplicates.items()
        )
        raise ValidationError(f"LINE_STYLE 有重複設定，請先整理：{detail}")

    if similar is not None and not settings:
        raise ValidationError(
            f"{line_name} 找不到款式 {str(similar).strip()} 的 LINE_STYLE 設定。"
        )
    return settings



def load_line_history_state(*, factory, group, before_date):
    """
    統一讀取 APS_CONFIRM / REPLAN / FCS Daily V2 / V3 的產線歷史狀態。

    以該工廠、GROUP 的 FCS_DAILY 最早 prod_date 作為來源分界：
    - 分界日前：PLAN_ERP（planqty_int > 0）
    - 分界日當天及之後：FCS_DAILY（只計真正生產記錄）
    兩個來源都只讀取 before_date 之前的資料。
    """
    factory = str(factory or "").strip()
    group = str(group or "").strip()
    cutoff = _as_date(before_date, "歷史截止日期", required=True)
    if not factory or not group:
        raise ValidationError("讀取產線歷史時，工廠及 GROUP 不可空白。")

    FcsDaily = apps.get_model("pki", "Fcs_Dialy")
    PlanErp = apps.get_model("pki", "Plan_erp")

    # 分界日期是該產線 FCS_DAILY 最早的排產日期；
    # 即使最早當天是 BLANK / 換款記錄，也不能把當天重複納入 PLAN_ERP。
    first_fcs_date = (
        FcsDaily.objects.filter(
            fty_text=factory,
            group_text=group,
            prod_date__isnull=False,
        )
        .order_by("prod_date")
        .values_list("prod_date", flat=True)
        .first()
    )

    history_styles = set()
    current_style = None

    # 第一段：PLAN_ERP 僅負責 FCS_DAILY 最早排產日期之前。
    erp_qs = PlanErp.objects.filter(
        ftytext_text=factory,
        group_text=group,
        plandate_date__lt=cutoff,
        planqty_int__gt=0,
    )
    if first_fcs_date is not None:
        erp_qs = erp_qs.filter(plandate_date__lt=first_fcs_date)

    erp_rows = erp_qs.order_by(
        "plandate_date", "plangroupno_text", "plancolno_text", "id"
    ).values("Similar_text", "planqty_int")

    for row in erp_rows.iterator():
        similar = str(row.get("Similar_text") or "").strip()
        if not similar:
            continue
        history_styles.add(similar)
        current_style = similar

    # 第二段：分界日期當天及之後，完全由 FCS_DAILY 負責。
    fcs_qs = FcsDaily.objects.filter(
        fty_text=factory,
        group_text=group,
        prod_date__lt=cutoff,
    )
    if first_fcs_date is not None:
        fcs_qs = fcs_qs.filter(prod_date__gte=first_fcs_date)
    else:
        # 尚無 FCS_DAILY 排程時，歷史只由 PLAN_ERP 提供。
        fcs_qs = fcs_qs.none()

    fcs_rows = fcs_qs.order_by(
        "prod_date", "sequence", "id"
    ).values(
        "Similar_text", "style_text", "qty_int", "is_switch_record"
    )

    for row in fcs_rows.iterator():
        similar = str(row.get("Similar_text") or "").strip()
        style_name = str(row.get("style_text") or "").strip().upper()
        try:
            qty = float(row.get("qty_int") or 0)
        except (TypeError, ValueError):
            qty = 0.0

        if (
            not similar
            or style_name in {"", "BLANK", "UNPLAN"}
            or bool(row.get("is_switch_record"))
            or qty <= 0
        ):
            continue

        history_styles.add(similar)
        current_style = similar

    return {
        "history_styles": history_styles,
        "current_style": current_style,
        "first_fcs_date": first_fcs_date,
    }

def get_working_calendar(*, start_date, end_date, aps_file):
    """
    統一工作日、假期及每日工時。
    工作日為星期一至星期六；星期日及 Holiday 不工作。
    每日工時只採用 APS FILE.hours_per_day_int，不使用 FactoryCalendar。
    """
    start = _as_date(start_date, "開始日期", required=True)
    end = _as_date(end_date, "結束日期", required=True)
    if end < start:
        raise ValidationError("結束日期不可早於開始日期。")

    daily_hours = float(getattr(aps_file, "hours_per_day_int", 0) or 9)
    if daily_hours <= 0:
        raise ValidationError("APS FILE 每日工時必須大於 0。")

    Holiday = apps.get_model("pki", "Holiday")
    # Holiday 模型是全域假期表，沒有工廠欄位；所有工廠共用同一組假期。
    holidays = set(
        Holiday.objects.filter(
            hdate_date__range=(start, end)
        ).values_list("hdate_date", flat=True)
    )

    workdays = []
    cursor = start
    while cursor <= end:
        if cursor.weekday() < 6 and cursor not in holidays:
            workdays.append(cursor)
        cursor += timedelta(days=1)

    return {
        "start_date": start,
        "end_date": end,
        "holidays": holidays,
        "workdays": workdays,
        "daily_hours": daily_hours,
    }


def calculate_switch_hours(*, similar, is_new, line_settings=None,
                           factory=None, line_name=None):
    """統一 NEW／CO 換款工時：NEW=switch_time/rate；CO=(switch_time/4)/rate。"""
    settings = line_settings
    if settings is None:
        if not factory or not line_name:
            raise ValidationError("計算換款工時必須提供 line_settings 或 factory/line_name。")
        settings = load_line_settings(
            factory=factory, line_name=line_name, similar=similar
        )

    key = str(similar or "").strip()
    setting = settings.get(key)
    if not setting:
        raise ValidationError(f"找不到款式 {key} 的 LINE_STYLE 換款設定。")

    raw = float(setting["switch_time"])
    rate = float(setting["capacity_per_hour"])
    if raw < 0 or rate <= 0:
        raise ValidationError(f"款式 {key} 的 switch_time 或 capacity_per_hour 無效。")
    if raw == 0:
        return 0.0
    return (raw if is_new else raw / 4.0) / rate


def get_material_release_date(*, material_date, pre_lead_days=0):
    """材料到廠日加上 APS 上線前置天數；前置天數按日曆日計算。"""
    material = _as_date(material_date, "材料到廠日", required=True)
    try:
        lead = max(0, int(pre_lead_days or 0))
    except (TypeError, ValueError):
        raise ValidationError("上線前置天數必須是非負整數。")
    return material + timedelta(days=lead)


def get_style_available_date(*, similar, line_settings=None,
                             factory=None, line_name=None):
    """取得 LINE_STYLE 設定中的款式可生產日期。"""
    settings = line_settings
    if settings is None:
        if not factory or not line_name:
            raise ValidationError("查詢款式可生產日期必須提供 line_settings 或 factory/line_name。")
        settings = load_line_settings(
            factory=factory, line_name=line_name, similar=similar
        )
    setting = settings.get(str(similar or "").strip())
    if not setting:
        raise ValidationError(f"找不到款式 {similar} 的 LINE_STYLE 設定。")
    # LINE_STYLE.style_available_date 是可選欄位；未設定時沿用 APS
    # 原有行為，不額外限制款式開始日期。
    return _as_date(
        setting.get("style_available_date"), "款式可生產日期"
    )


def get_order_schedule_window(
    *, window_start, window_end, material_date, pre_lead_days=0,
    style_available_date=None, crd_date=None, original_date=None,
    keep_original_date=False, grace_days=0,
):
    """
    計算訂單可排日期區間。
    最早日=max FILTER 起日、材料放行日、款式可生產日。
    最遲日=min FILTER 止日、CRD+grace；keep_original_date 時再受原排程日期限制。
    """
    start = _as_date(window_start, "FILTER 開始日期", required=True)
    end = _as_date(window_end, "FILTER 結束日期", required=True)
    if end < start:
        raise ValidationError("FILTER 結束日期不可早於開始日期。")

    material_release = get_material_release_date(
        material_date=material_date, pre_lead_days=pre_lead_days
    )
    available = _as_date(style_available_date, "款式可生產日期")
    crd = _as_date(crd_date, "CRD", required=True)
    try:
        # 允許負數日期偏移，以兼容 APS 舊規則 grace_period - 1；
        # 例如 grace_period=0 時，最遲日期就是 CRD 前一天。
        grace = int(grace_days or 0)
    except (TypeError, ValueError):
        raise ValidationError("CRD 日期偏移必須是整數。")

    earliest_candidates = [start, material_release]
    if available is not None:
        earliest_candidates.append(available)
    earliest = max(earliest_candidates)
    latest = min(end, crd + timedelta(days=grace))
    original = _as_date(original_date, "原排程日期")
    if keep_original_date:
        if original is None:
            raise ValidationError("保留原排程日期時，必須提供 original_date。")
        latest = min(latest, original)

    return {
        "earliest_date": earliest,
        "latest_date": latest,
        "material_release_date": material_release,
        "style_available_date": available,
        "crd_deadline": crd + timedelta(days=grace),
        "original_date": original,
        "is_feasible": earliest <= latest,
    }


def allocate_switch_segments(*, remaining_hours, available_hours):
    """
    分配當日換款工時片段。
    呼叫端須把回傳的 remaining_hours 帶到下一工作日，不能每日重新計算總換款工時。
    """
    try:
        remaining = max(0.0, float(remaining_hours or 0))
        available = max(0.0, float(available_hours or 0))
    except (TypeError, ValueError):
        raise ValidationError("換款剩餘工時及當日可用工時必須是數值。")

    segment = min(remaining, available)
    left = max(0.0, remaining - segment)
    complete = left <= EPSILON
    return {
        "segment_hours": 0.0 if segment <= EPSILON else segment,
        "remaining_hours": 0.0 if complete else left,
        "switch_complete": complete,
    }


def validate_daily_capacity(*, daily_capacity, fixed_hours=0,
                            switch_hours=0, production_hours=0, rows=None):
    """
    統一每日產能核算。可傳入工時合計，或傳入含 fixed/switch/production 欄位的 rows。
    """
    try:
        capacity = float(daily_capacity)
        if rows is not None:
            fixed = sum(float(row.get("fixed_hours") or 0) for row in rows)
            switch = sum(float(row.get("switch_hours") or 0) for row in rows)
            production = sum(float(row.get("production_hours") or 0) for row in rows)
        else:
            fixed = float(fixed_hours or 0)
            switch = float(switch_hours or 0)
            production = float(production_hours or 0)
    except (TypeError, ValueError, AttributeError):
        raise ValidationError("每日產能核算資料必須是有效數值。")

    if capacity <= 0 or min(fixed, switch, production) < 0:
        raise ValidationError("每日產能必須大於 0，各類工時不可為負數。")

    total = fixed + switch + production
    return {
        "capacity_hours": capacity,
        "fixed_hours": fixed,
        "switch_hours": switch,
        "production_hours": production,
        "total_hours": total,
        "remaining_hours": max(0.0, capacity - total),
        "over_capacity": total > capacity + EPSILON,
        "valid": total <= capacity + EPSILON,
    }
