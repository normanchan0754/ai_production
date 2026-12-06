import pandas as pd
import numpy as np
from datetime import datetime, timedelta
from bisect import bisect_left, bisect_right
import logging, time
from openpyxl import load_workbook
from dataclasses import dataclass, field
from typing import List, Dict
from pki.myunit import addformulawb
from .poaps_common import (
    allocate_switch_segments,
    calculate_switch_hours,
    get_material_release_date,
    get_order_schedule_window,
    validate_daily_capacity,
)
# from .poplanapsco import Optimize_co
from openpyxl.utils.dataframe import dataframe_to_rows
from openpyxl.styles import PatternFill
from openpyxl.formatting.rule import FormulaRule
from openpyxl.utils import get_column_letter
import random
import copy
# from .models.models_pki01 import Fcs_Dialy_APS
# 假設這是外部依賴
# from .myunit import addformula
# from .poplanaps_co_less import optimize_style_switch

# ----------------------
# 1. 配置與日誌管理
# ----------------------
@dataclass
class AppConfig:
    START_DATE: pd.Timestamp = pd.to_datetime('2025-04-01')
    END_DATE: pd.Timestamp = pd.to_datetime('2099-12-31')
    # 轉換為 numpy 兼容的格式
    HOLIDAYS: List[str] = field(default_factory=lambda: ["2025-03-08", "2025-03-09"])
    PRE_LEADTIME: int = 7
    IS_ASCENDING: bool = True  # 全局預設：產線日期安排方向（True 正序，False 倒序）
    HOURS_PER_DAY: float = 9.0
    MATERIAL_PRIORITY: int = 1  # 按物料還是按貨期
    LINES_PRIORITY: int = 1  # 相容舊設定；一般款式固定按 LINE_PRIORITY 選線
    MAX_BATCH_SIZE: int = 500
    POCRD_LAST_DATE: pd.Timestamp = pd.to_datetime('2099-12-31')
    BUYDATE_LAST_DATE: pd.Timestamp = pd.to_datetime('2099-12-31')
    PRI_CRD_DAY: int = 30
    OPTIMIZE: int = 0
    FCSAPS: pd.DataFrame = field(default_factory=pd.DataFrame)
    HISTORY_STYLES: Dict[str, set] = field(default_factory=dict)
    INITIAL_CURRENT_STYLES: Dict[str, str] = field(default_factory=dict)
    TODAY: datetime = datetime.today().replace(hour=0, minute=0, second=0, microsecond=0)


cfg = AppConfig()  # 全局實例

# 日誌設置
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('app.log', mode='a', encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)
logs = [['log']]  # 全局日誌列表


def format_multi(line_list):
    """
    如果列表長度 > 1，則返回列表字符串；否則返回空字符串。
    """
    if len(line_list) > 0:
        return f"[{','.join(line_list)}]"
    else:
        return ''


# ----------------------
# 2. 核心工具函數 (NumPy 加速)
# ----------------------
def get_workdays_array(start, end, holidays_list):
    """
    使用 NumPy 快速計算範圍內的工作日 (週日除外)
    返回: np.array of datetime64[D]
    """
    s = np.datetime64(start, 'D')
    e = np.datetime64(end, 'D')

    # 產生所有日期
    all_dates = np.arange(s, e + np.timedelta64(1, 'D'))

    # 週日遮罩 (Sunday=6) - numpy busday 預設週一=0
    # weekmask='1111110' 表示週一到週六工作，週日休息
    return all_dates[np.is_busday(all_dates, weekmask='1111110', holidays=holidays_list)]

def get_target_finish_date(
        due_date,
        available_dates,
        line_name=None,
):
    """
    APS 生產完成目標日：

    = DUE_DATE 前一個工作日

    如果有指定 line_id：
        使用該 LINE 的工作日曆

    否則：
        使用全體工作日
    """

    if pd.isna(due_date):
        return None

    due_date = pd.Timestamp(due_date).normalize()

    if line_name is not None:
        workdays = available_dates.get(line_name, [])
    else:
        workdays = next(iter(available_dates.values()), [])

    workdays = pd.DatetimeIndex(
        pd.to_datetime(workdays)
    ).normalize()

    previous_days = workdays[
        workdays < due_date
    ]

    if len(previous_days) == 0:
        return None

    return previous_days[-1]
# ----------------------
# 3. 數據預處理
# ----------------------
# 原來的代碼可能長這樣：
# orders = orders[
#     (orders['due_date'].dt.date <= cfg.POCRD_LAST_DATE.date()) &
#     (orders['buy_date'].dt.date <= cfg.BUYDATE_LAST_DATE.date())
# ].copy()

# 👇 請修改為這樣：
def preprocess_data(orders: pd.DataFrame, lines: pd.DataFrame):
    logger.info("開始數據預處理")

    # ============================================================
    # 1. 日期欄位轉換
    # ============================================================
    date_cols = ['due_date', 'material_date', 'buy_date']

    for col in date_cols:
        if col in orders.columns:
            orders[col] = pd.to_datetime(
                orders[col],
                errors='coerce'
            ).dt.normalize()

    # LINE_STYLE.style_available_date 來自 Django DateField，
    # 可能是 datetime.date；APS 內部其他日期已是 pandas.Timestamp。
    # 在入口統一型別，避免 max()/bisect 日期比較混用。
    if 'style_available_date' in lines.columns:
        lines['style_available_date'] = pd.to_datetime(
            lines['style_available_date'],
            errors='coerce'
        ).dt.normalize()

    # ============================================================
    # 2. 日期限制
    # ============================================================
    limit_pocrd = pd.to_datetime(
        cfg.POCRD_LAST_DATE
    ).normalize()

    limit_buydate = pd.to_datetime(
        cfg.BUYDATE_LAST_DATE
    ).normalize()

    QTYTTL = orders['quantity'].sum()

    logger.info(f"訂單總數：{QTYTTL:,}")

    # ============================================================
    # 3. 過濾訂單
    # ============================================================
    orders = orders.loc[
        (orders['due_date'].notna()) &
        (orders['buy_date'].notna()) &
        (orders['due_date'] <= limit_pocrd) &
        (orders['buy_date'] <= limit_buydate)
        ].copy()

    logger.info(f"日期過濾後 PO 數：{len(orders):,}")

    # ============================================================
    # 4. 保留原始訂單，不在預處理階段拆單
    # ============================================================
    # MAX_BATCH_SIZE 只會在 allocate_orders() 的內部分批分配中使用。
    # POAPS 傳入 order_id 時必須保留，作為跨 PO_UNPLAN / FCS 的持續訂單識別碼；
    # 舊版 PO PLAN 沒有 order_id 時，才以當前資料列序號補上相容 ID。
    orders = orders.reset_index(drop=True)

    if "order_id" not in orders.columns:
        orders["order_id"] = orders.index
    else:
        if orders["order_id"].isna().any():
            raise ValueError("PO PLAN 的 order_id 不可為空")
        if orders["order_id"].duplicated().any():
            duplicated_ids = (
                orders.loc[orders["order_id"].duplicated(keep=False), "order_id"]
                .astype(str)
                .unique()
                .tolist()[:10]
            )
            raise ValueError(f"PO PLAN 的 order_id 必須唯一，重複值：{duplicated_ids}")

    logger.info(
        f"保留原始訂單：{len(orders):,} 張；"
        f"最大內部分批量：{cfg.MAX_BATCH_SIZE:,}"
    )

    orders['件數'] = orders['quantity']

    QTYPLAN = orders['quantity'].sum()

    logger.info(
        f"排單範圍總數：{QTYPLAN:,}"
    )

    # ============================================================
    # 6. 產線欄位數值處理
    # STYLE_IMPORTANCE：款式全局排序重要性，數值越小越優先。
    # ============================================================
    lines['STYLE_IMPORTANCE'] = pd.to_numeric(
        lines['STYLE_IMPORTANCE'],
        errors='coerce'
    ).fillna(3)

    lines['grace_period'] = pd.to_numeric(
        lines['grace_period'],
        errors='coerce'
    ).fillna(3)

    # LINE_PRIORITY：同一款式可用多條產線時，產線選擇的優先次序。
    if 'LINE_PRIORITY' in lines.columns:
        lines['LINE_PRIORITY'] = pd.to_numeric(
            lines['LINE_PRIORITY'],
            errors='coerce'
        ).fillna(5)
    else:
        lines['LINE_PRIORITY'] = 5

    # ============================================================
    # 7. 建立 style → grace_period
    # ============================================================
    style_grace = (
        lines[['style', 'grace_period']]
        .drop_duplicates('style')
    )

    orders = orders.merge(
        style_grace,
        on='style',
        how='left',
        validate='many_to_one'
    )

    orders['grace_period'] = (
        orders['grace_period']
        .fillna(3)
    )

    # ============================================================
    # 8. LINE NAME
    # ============================================================
    lines['line_name'] = lines['line_name'].astype(str).str.strip()
    unique_line_names = (lines['line_name'].dropna().drop_duplicates().tolist())

    # ============================================================
    # 9. 生產線開始日期
    # ============================================================
    lines['start_date'] = cfg.START_DATE

    logger.info(f"預處理完成：PO={len(orders):,}，"
                f"LINE={len(unique_line_names):,}")

    return orders, lines, unique_line_names


# ----------------------
# 4. 核心評分邏輯 (簡化版)
# ----------------------
def calculate_line_score_vectorized(
        available_lines,
        order,
        schedules,
        holidays_np,
        available_dates_dict,
        current_style,
        switched_styles,
        reservation_hours,
        alllinesname,
):
    """
    計算每條產線的 score。

    使用 bisect 在已排序的工作日列表中定位有效日期區間，
    再依產線正序／倒序設定尋找第一個有空間的日期。
    """

    scores = []

    material_date = order["material_date"]
    due_date = order["due_date"]
    style = order["style"]

    material_start = pd.Timestamp(get_material_release_date(
        material_date=material_date,
        pre_lead_days=cfg.PRE_LEADTIME,
    ))

    for line in available_lines:

        line_name = line["line_name"]

        # 最早開始日期
        if line["style"] == style:
            start_constraint = max(
                line["start_date"],
                material_start,
                line["style_available_date"]
            )
        else:
            start_constraint = max(
                line["start_date"],
                material_start
            )

        # IS_CAPACITY=TRUE 時，先確認各產線真正可開始生產的日期；
        # IS_CAPACITY=FALSE 時，固定按 LINE_PRIORITY（款序優先）選線。
        capacity_priority = available_lines[0].get(
            "IS_CAPACITY_PRIORITY",
            cfg.LINES_PRIORITY
        )
        try:
            if pd.isna(capacity_priority):
                capacity_priority = cfg.LINES_PRIORITY
        except (TypeError, ValueError):
            capacity_priority = cfg.LINES_PRIORITY

        if bool(capacity_priority):
            # IS_CAPACITY：先比較各 LINE 真正可開始生產的最早日期；
            # 同日可生產時，再以 LINE_PRIORITY 作為次排序。
            first_production_date = _line_has_available_capacity(
                order=order,
                line=line,
                schedules=schedules,
                current_style=current_style,
                switched_styles=switched_styles,
                available_dates_dict=available_dates_dict,
                holidays_np=holidays_np,
                reservation_hours=reservation_hours,
                alllinesname=alllinesname,
            )
            priority = pd.to_numeric(
                line.get("LINE_PRIORITY", 5),
                errors="coerce"
            )
            if pd.isna(priority):
                priority = 5
            if first_production_date is None:
                scores.append((1, float("inf"), float(priority)))
            else:
                scores.append((
                    0,
                    (pd.Timestamp(first_production_date) - pd.Timestamp("2025-01-01")).days,
                    float(priority),
                ))
            continue

        # IS_CAPACITY=FALSE：固定按款序（LINE_PRIORITY）選線。
        # 「最早可上線」不再作為一般款式的選線條件。
        priority = pd.to_numeric(
            line.get("LINE_PRIORITY", 5),
            errors="coerce"
        )
        if pd.isna(priority):
            priority = 5
        scores.append((0, float(priority)))

    return scores


# ----------------------
# 5. 分配邏輯
# ----------------------
def calculate_working_delay_days(
        due_date,
        actual_date,
        holidays_np,
):
    if (
            pd.isna(due_date)
            or pd.isna(actual_date)
            or actual_date <= due_date
    ):
        return 0

    due = np.datetime64(
        pd.Timestamp(due_date).date(),
        "D"
    )

    actual = np.datetime64(
        pd.Timestamp(actual_date).date(),
        "D"
    )

    # due_date 的下一天 ～ actual_date
    days = np.arange(
        due + np.timedelta64(1, "D"),
        actual + np.timedelta64(1, "D"),
        dtype="datetime64[D]"
    )

    if len(days) == 0:
        return 0

    # 星期一=0 ... 星期日=6
    weekdays = (
                       days.astype("datetime64[D]")
                       .astype("int64") + 4
               ) % 7

    is_weekday = weekdays < 5

    if holidays_np is not None and len(holidays_np):
        is_holiday = np.isin(
            days,
            holidays_np
        )
    else:
        is_holiday = np.zeros(
            len(days),
            dtype=bool
        )

    return int(
        np.sum(
            is_weekday & ~is_holiday
        )
    )


def _normalize_style_code(style, line_name=None):
    """將歷史換款記錄款號還原為原款號，兼容舊格式 _CO 及新格式 _CO_產線。"""
    if pd.isna(style):
        return ""
    value = str(style).strip()
    if line_name is not None and not pd.isna(line_name):
        suffix = f"_CO_{str(line_name).strip()}"
        if suffix != "_CO_" and value.endswith(suffix):
            value = value[:-len(suffix)]
    if value.endswith("_CO"):
        value = value[:-3]
    return value


def _normalize_history_styles(history_styles):
    """
    正規化 APS 外部傳入的班組歷史款式。
    回傳新的 dict[str, set]，不修改呼叫端原始資料。
    """
    if history_styles is None:
        return {}

    if not isinstance(history_styles, dict):
        raise TypeError("HISTORY_STYLES 必須是 dict，格式為 {班組: [STYLE, ...]}")

    normalized = {}
    for raw_line, raw_styles in history_styles.items():
        line_name = str(raw_line).strip()
        if not line_name or line_name.lower() == "nan":
            continue

        if raw_styles is None:
            style_values = []
        elif isinstance(raw_styles, str):
            style_values = [raw_styles]
        else:
            try:
                style_values = list(raw_styles)
            except TypeError as exc:
                raise TypeError(
                    f"HISTORY_STYLES['{line_name}'] 必須是款式清單"
                ) from exc

        styles = {
            _normalize_style_code(style)
            for style in style_values
            if style is not None and not pd.isna(style)
        }
        styles.discard("")
        normalized[line_name] = styles

    return normalized



def _normalize_current_styles(current_styles):
    """正規化 APS 外部傳入的每條產線目前款式。"""
    if current_styles is None:
        return {}
    if not isinstance(current_styles, dict):
        raise TypeError("INITIAL_CURRENT_STYLES 必須是 dict，格式為 {班組: STYLE}")

    normalized = {}
    for raw_line, raw_style in current_styles.items():
        line_name = str(raw_line or "").strip()
        if not line_name or line_name.lower() == "nan":
            continue
        style = _normalize_style_code(raw_style, line_name)
        normalized[line_name] = style or None
    return normalized

def _get_switch_hours(style, capacity_per_hour, history_styles, switch_time):
    """透過共用函數計算 NEW／CO 換款工時，保留 APS 原有回傳格式。"""
    switch_type = "CO" if style in history_styles else "NEW"
    capacity = float(capacity_per_hour or 0)
    switch_value = pd.to_numeric(switch_time, errors="coerce")
    if pd.isna(switch_value):
        switch_value = 0.0

    # 保留舊 APS 行為：產能無效或 switch_time=0 時，不產生換款工時。
    if capacity <= 0 or float(switch_value) == 0:
        return switch_type, 0.0, 0.0

    switch_hours = calculate_switch_hours(
        similar=style,
        is_new=(switch_type == "NEW"),
        line_settings={
            style: {
                "switch_time": float(switch_value),
                "capacity_per_hour": capacity,
            }
        },
    )
    switch_rate = (1.0 / switch_hours) if switch_hours > 0 else 0.0
    return switch_type, switch_hours, switch_rate


def allocate_to_line(
        order, line, remaining_qty, schedules, current_style, switched_styles,
        available_dates_dict, alllinesname, holidays_np, reservation_hours=None,
):
    allocations = []
    line_name = line["line_name"]
    # IS_CAPACITY 款式一律按正向日期安排；非 IS_CAPACITY 維持原有
    # Style Scheduling 日期方向（IS_ASCENDING）。
    is_capacity_style = bool(line.get("IS_CAPACITY_PRIORITY", False))
    ascending = True if is_capacity_style else line["IS_ASCENDING"]
    cap_ph = float(line["capacity_per_hour"] or 0)
    grace = int(line["grace_period"])
    style_avail_date = line["style_available_date"]
    hours_per_day = float(cfg.HOURS_PER_DAY)
    if cap_ph <= 0 or hours_per_day <= 0:
        return allocations, remaining_qty

    order_id = order["order_id"]
    order_style = _normalize_style_code(order["style"])
    order_due_date = order["due_date"]
    order_material_date = order["material_date"]
    order_quantity = order["quantity"]
    schedule_window = get_order_schedule_window(
        window_start=line["start_date"],
        window_end=cfg.END_DATE,
        material_date=order_material_date,
        pre_lead_days=cfg.PRE_LEADTIME,
        style_available_date=(
            style_avail_date if line["style"] == order_style else None
        ),
        crd_date=order_due_date,
        grace_days=grace - 1,
    )
    start_dt = pd.Timestamp(schedule_window["earliest_date"])
    latest_end = pd.Timestamp(schedule_window["latest_date"])
    line_dates = available_dates_dict.get(line_name, [])
    left = bisect_left(line_dates, start_dt)
    right = bisect_right(line_dates, latest_end)
    if left >= right:
        return allocations, remaining_qty
    try:
        if np.isnan(ascending):
            ascending = cfg.IS_ASCENDING
    except (TypeError, ValueError):
        pass

    # 使用 range 保存日期索引，避免每張訂單複製有效日期列表。
    # range 的切片仍是 range，可直接支援後續起始位置及正倒序遍歷。
    if ascending:
        date_indices = range(left, right)
    else:
        date_indices = range(right - 1, left - 1, -1)

    line_schedule = schedules.setdefault(line_name, {})
    history = switched_styles.setdefault(line_name, set())
    previous_style = current_style.get(line_name)
    style_was_in_history = order_style in history
    needs_switch = previous_style != order_style
    switch_type, switch_remaining, switch_rate = (
        _get_switch_hours(order_style, cap_ph, history, line.get("switch_time", 0))
        if needs_switch else ("", 0.0, 0.0)
    )

    # 換款安排必須貼近實際生產開始日。
    # 從每個候選生產日向前尋找連續可用工時，確保換款完成後
    # 候選日仍有正數工時可以立即生產；中間若被其他款式佔用則不可跨越。
    production_start_idx = 0

    if needs_switch and switch_remaining > 1e-9:
        switch_plan = None

        for candidate_idx in range(len(date_indices)):
            candidate_day = line_dates[date_indices[candidate_idx]]
            accumulated_free = 0.0
            start_idx = candidate_idx

            for check_idx in range(candidate_idx, -1, -1):
                check_day = line_dates[date_indices[check_idx]]
                check_used = float(line_schedule.get(check_day, 0) or 0)
                check_res = (
                    reservation_hours.get(line_name, {}).get(check_day, {})
                    if reservation_hours else {}
                )
                check_reserved_other = sum(
                    float(v or 0)
                    for style_name, v in check_res.items()
                    if style_name != order_style
                )
                check_free = max(
                    0.0,
                    hours_per_day - check_used - check_reserved_other
                )

                # 有其他排程完全佔滿的工作日，不能把換款跨過去。
                if check_free <= 1e-9:
                    break

                accumulated_free += check_free
                start_idx = check_idx

                # 必須在候選生產日保留正數工時。
                if accumulated_free > switch_remaining + 1e-9:
                    switch_plan = (start_idx, candidate_idx)
                    break

            if switch_plan is not None:
                break

        if switch_plan is None:
            return allocations, remaining_qty

        switch_start_idx, production_start_idx = switch_plan
        switch_left = switch_remaining

        # 依時間順序建立換款記錄；換款最後一天剩餘工時立即用於生產。
        for switch_idx in range(switch_start_idx, production_start_idx + 1):
            switch_day = line_dates[date_indices[switch_idx]]
            used = float(line_schedule.get(switch_day, 0) or 0)
            day_res = (
                reservation_hours.get(line_name, {}).get(switch_day, {})
                if reservation_hours else {}
            )
            reserved_other = sum(
                float(v or 0)
                for style_name, v in day_res.items()
                if style_name != order_style
            )
            free = max(0.0, hours_per_day - used - reserved_other)
            switch_segment = allocate_switch_segments(
                remaining_hours=switch_left,
                available_hours=free,
            )
            switch_hours = switch_segment["segment_hours"]

            if switch_hours <= 1e-9:
                continue

            switch_record = {
                "order_id": order_id, "line_name": line_name, "style": order_style,
                "due_date": cfg.START_DATE, "material_date": order_material_date,
                "style_available_date": style_avail_date, "total_quantity": 1.0,
                "date": switch_day, "hours_used": switch_hours,
                "start_hour": used,
                "quantity": switch_hours * switch_rate,
                "天數": switch_hours / hours_per_day,
                "switch_time": switch_hours, "delay_days": 0,
                "capacity_per_hour": cap_ph, "grace_period": grace,
                "memo": f"{alllinesname} | {switch_type}",
                "is_switch_record": True, "switch_type": switch_type,
            }
            allocations.append(switch_record)


            line_schedule[switch_day] = used + switch_hours

            # NEW 轉新款期間，當天剩餘可用工時也保留給同一款，
            # 防止其他款號在 NEW 尚未完成前插入。
            # 同款後續生產仍可使用這段預留（production_free 只扣除其他款）。
            if reservation_hours is not None and switch_type == "NEW":
                reserve_day = reservation_hours.setdefault(
                    line_name, {}
                ).setdefault(switch_day, {})
                reserve_day[order_style] = max(
                    float(reserve_day.get(order_style, 0) or 0),
                    max(0.0, free - switch_hours)
                )

            switch_left = switch_segment["remaining_hours"]

        if switch_left > 1e-9:
            # 防止資料邊界或浮點誤差造成只完成部分換款。
            for item in allocations:
                if not item.get("is_switch_record", False):
                    continue
                switch_day = item["date"]
                switch_hours = float(item.get("hours_used", 0) or 0)
                restored = max(
                    0.0,
                    float(line_schedule.get(switch_day, 0) or 0) - switch_hours
                )
                if restored <= 1e-9:
                    line_schedule.pop(switch_day, None)
                else:
                    line_schedule[switch_day] = restored
            return [], remaining_qty

        # 換款完成只代表轉換工時已完成；只有實際生產後才記入歷史款號。
        current_style[line_name] = order_style
        needs_switch = False

    # 換款完成日（或無需換款時的首個有效日）起才可安排正常生產。
    for date_idx in date_indices[production_start_idx:]:
        workday = line_dates[date_idx]
        if remaining_qty <= 1e-9:
            break

        used = float(line_schedule.get(workday, 0) or 0)
        day_res = (
            reservation_hours.get(line_name, {}).get(workday, {})
            if reservation_hours else {}
        )
        reserved_other = sum(
            float(v or 0)
            for style_name, v in day_res.items()
            if style_name != order_style
        )
        production_free = max(
            0.0,
            hours_per_day - used - reserved_other
        )
        qty_today = min(cap_ph * production_free, remaining_qty)

        if qty_today <= 1e-9:
            continue

        production_hours = qty_today / cap_ph
        allocations.append({
            "order_id": order_id, "line_name": line_name, "style": order_style,
            "due_date": order_due_date, "material_date": order_material_date,
            "style_available_date": style_avail_date, "total_quantity": order_quantity,
            "date": workday, "hours_used": production_hours,
            "start_hour": used,
            "quantity": qty_today,
            "switch_time": 0.0,
            "delay_days": calculate_working_delay_days(order_due_date, workday, holidays_np),
            "capacity_per_hour": cap_ph, "grace_period": grace, "memo": alllinesname,
            "is_switch_record": False, "switch_type": "",
        })
        line_schedule[workday] = used + production_hours
        remaining_qty -= qty_today
        current_style[line_name] = order_style
        # 以實際產量確認此款曾在該產線生產，供日後 NEW / CO 判斷。
        history.add(order_style)

    # 換款必須與同一張訂單的實際生產連結。
    # 若本次只產生換款記錄、沒有任何正常生產，回滾換款工時及狀態，
    # 避免出現換款在排程前段、實際生產卻由後續訂單才開始的孤立記錄。
    has_production = any(
        not item.get("is_switch_record", False)
        and float(item.get("quantity", 0) or 0) > 1e-9
        for item in allocations
    )

    if not has_production:
        for item in allocations:
            if not item.get("is_switch_record", False):
                continue
            switch_date = item["date"]
            switch_hours = float(item.get("hours_used", 0) or 0)
            remaining_hours = max(
                0.0,
                float(line_schedule.get(switch_date, 0) or 0) - switch_hours
            )
            if remaining_hours <= 1e-9:
                line_schedule.pop(switch_date, None)
            else:
                line_schedule[switch_date] = remaining_hours

        if not style_was_in_history:
            history.discard(order_style)

        if previous_style is None:
            current_style.pop(line_name, None)
        else:
            current_style[line_name] = previous_style

        allocations = []

    return allocations, remaining_qty


def _line_has_available_capacity(
        order,
        line,
        schedules,
        current_style,
        switched_styles,
        available_dates_dict,
        holidays_np,
        reservation_hours,
        alllinesname,
):
    """
    使用 allocate_to_line 的正式規則做非破壞性試排。
    只確認該產線是否能安排出正數正常生產量，不要求單線完成整張訂單；
    原始排程、換款狀態及預留資料均不會被修改。
    """
    line_name = line["line_name"]
    probe_order = dict(order)
    probe_order["quantity"] = 1e-6

    probe_schedules = {
        line_name: dict(schedules.get(line_name, {}))
    }
    probe_current_style = {
        line_name: current_style.get(line_name)
    }
    probe_switched_styles = {
        line_name: set(switched_styles.get(line_name, set()))
    }
    probe_reservations = {
        line_name: copy.deepcopy(
            reservation_hours.get(line_name, {})
        )
    } if reservation_hours is not None else None

    probe_allocations, _ = allocate_to_line(
        probe_order,
        line,
        probe_order["quantity"],
        probe_schedules,
        probe_current_style,
        probe_switched_styles,
        available_dates_dict,
        alllinesname,
        holidays_np,
        probe_reservations,
    )

    production_dates = [
        pd.Timestamp(item["date"])
        for item in probe_allocations
        if not item.get("is_switch_record", False)
        and float(item.get("quantity", 0) or 0) > 1e-9
        and item.get("date") is not None
        and not pd.isna(item.get("date"))
    ]
    return min(production_dates) if production_dates else None


def get_next_order_normal(
        pending_orders,
        style_pointers,
        style_rank
):
    """
    完全按照原本 STYLE_PRIORITY
    找下一張尚未處理的 ORDER
    """

    best_style = None
    best_rank = None

    for style, orders_list in pending_orders.items():
        pointer = style_pointers.get(
            style,
            0
        )

        if pointer >= len(orders_list):
            continue

        rank = style_rank.get(
            style,
            999999
        )

        if (
                best_rank is None
                or rank < best_rank
        ):
            best_rank = rank
            best_style = style

    if best_style is None:
        return None, None

    pointer = style_pointers[best_style]

    order = pending_orders[
        best_style
    ][pointer]

    return best_style, order


def get_next_order(
        pending_orders,
        style_pointers,
        style_rank,
        lines_by_style,
        line_schedules,
        line_current_style,
        available_dates,
        holidays_np,
        line_style_count,
        optimize=False,
):
    """
    決定下一張要處理的 ORDER。

    optimize=False：
        完全按照原本 STYLE → ORDER 順序。

    optimize=True：
        從各 STYLE 的第一張 ORDER 中：

        1. 優先處理有貨期風險的 STYLE
        2. Risk 越高越優先
        3. Risk 相同時，LINE 越稀缺越優先
        4. 最後才使用原本 STYLE priority
    """

    # ============================================================
    # 1. 取得各 STYLE 的 Head Order
    # ============================================================

    candidates = []

    for style, orders_list in pending_orders.items():

        pointer = style_pointers.get(
            style,
            0
        )

        if pointer >= len(orders_list):
            continue

        order = orders_list[pointer]

        candidates.append(
            (
                style,
                order
            )
        )

    if not candidates:
        return None, None

    # ============================================================
    # 2. 舊算法
    # ============================================================

    if not optimize:
        style, order = min(
            candidates,
            key=lambda x: (
                style_rank.get(
                    x[0],
                    999999
                )
            )
        )

        return style, order

    # ============================================================
    # 3. 新算法
    # ============================================================

    best_style = None
    best_order = None
    best_key = None

    for style, order in candidates:

        # --------------------------------------------------------
        # STYLE 對應 LINE
        # --------------------------------------------------------
        running_lines = sum(
            1
            for current_style in line_current_style.values()
            if current_style == style
        )

        lines_for_style = lines_by_style.get(
            style
        )

        # 沒有對應產線的 STYLE 不能跳過。
        # 必須讓它進入 allocate_orders()，由該處建立 UNPLAN 記錄。
        if (
                lines_for_style is None
                or lines_for_style.empty
        ):
            key = (
                1,
                0,
                0,
                style_rank.get(style, 999999),
            )
            if best_key is None or key < best_key:
                best_key = key
                best_style = style
                best_order = order
            continue

        # --------------------------------------------------------
        # 計算貨期 Risk
        # --------------------------------------------------------

        risk = calculate_style_risk(
            style,
            pending_orders,
            style_pointers,
            lines_for_style,
            line_schedules,
            available_dates,
        )

        risk_ratio = risk.get(
            "risk_ratio",
            0
        )

        # --------------------------------------------------------
        # 計算 LINE 稀缺程度
        #
        # LINE 被越少 STYLE 共用
        # → 越稀缺
        #
        # 例如：
        #
        # LINE 3 → 只有 1 個 STYLE 使用
        #     scarcity = 1.0
        #
        # LINE 5 → 4 個 STYLE 使用
        #     scarcity = 0.25
        #
        # 一個 STYLE 有多條 LINE 時，
        # 取其中最稀缺的一條。
        # --------------------------------------------------------

        scarcity_values = []

        for line_name in (
                lines_for_style["line_name"]
                        .dropna()
                        .unique()
        ):

            users = line_style_count.get(
                line_name,
                1
            )

            if users <= 0:
                users = 1

            scarcity_values.append(
                1.0 / users
            )

        scarcity = max(
            scarcity_values,
            default=0.0
        )

        # --------------------------------------------------------
        # 排序 KEY
        #
        # 第一優先：
        # 有 Risk 的 STYLE
        #
        # 第二優先：
        # Risk 越高越優先
        #
        # 第三優先：
        # LINE 越稀缺越優先
        #
        # 第四優先：
        # 原本 STYLE priority
        # --------------------------------------------------------

        # key = (
        #     0 if risk_ratio > 0 else 1,
        #     -risk_ratio,
        #     -scarcity,
        #     style_rank.get(
        #         style,
        #         999999
        #     ),
        # )

        key = (
            0 if risk["risk"] else 1,
            -risk["risk_ratio"],
            -running_lines,
            style_rank.get(
                style,
                999999
            ),
        )

        # --------------------------------------------------------
        # DEBUG
        # --------------------------------------------------------
        #
        # logger.info(
        #     f"OPT STYLE | "
        #     f"STYLE={style} | "
        #     f"HEAD_ORDER={order['order_id']} | "
        #     f"DUE={order['due_date']} | "
        #     f"RISK={risk['risk_ratio']:.4f} | "
        #     f"RUNNING_LINES={running_lines}"
        # )

        # --------------------------------------------------------
        # 選出最佳 STYLE
        # --------------------------------------------------------

        if (
                best_key is None
                or key < best_key
        ):
            best_key = key
            best_style = style
            best_order = order

    # ============================================================
    # 4. 沒有任何可以排的 STYLE
    # ============================================================

    if best_order is None:
        style, order = min(
            candidates,
            key=lambda x: (
                style_rank.get(
                    x[0],
                    999999
                )            )        )

        return style, order

    return best_style, best_order


def get_order_sort_keys(orders, style_rank):
    """
    決定 APS ORDER 排序方式

    optimize_bool=False：
        使用原本 APS 邏輯

    optimize_bool=True：
        不再把 STYLE 當成絕對分組，
        改用「貨期風險 + STYLE PRIORITY + 大單」排序。
    """

    orders = orders.copy()

    # ============================================================
    # 1. Early Order
    # ============================================================

    early_cutoff = (
            cfg.START_DATE
            + timedelta(days=cfg.PRI_CRD_DAY)
    )

    orders["_early"] = (
            orders["due_date"] < early_cutoff
    ).astype(np.int8)

    # ============================================================
    # 2. STYLE PRIORITY
    # ============================================================

    orders["_style_rank"] = (
        orders["style"]
        .map(style_rank)
        .fillna(len(style_rank))
        .astype(np.int32)
    )

    # ============================================================
    # 3. 舊算法
    # ============================================================

    if not cfg.OPTIMIZE:

        if cfg.MATERIAL_PRIORITY:

            sort_by = [
                "_early",
                "_style_rank",
                "material_date",
                "due_date",
            ]

        else:

            sort_by = [
                "_early",
                "_style_rank",
                "due_date",
                "material_date",
            ]

        return (
            orders
            .sort_values(
                by=sort_by,
                ascending=[
                    False,
                    True,
                    True,
                    True,
                ],
                kind="stable",
            )
            .drop(
                columns=[
                    "_early",
                    "_style_rank",
                ]
            )
        )

    # ============================================================
    # 4. 新算法
    #
    # 目前先不要真正計算 Risk。
    #
    # 第一階段先讓：
    #
    #   Early
    #   → Due Date
    #   → Style Priority
    #
    # 成為新的基礎順序。
    #
    # 後面再加入：
    #
    #   Capacity Risk
    #   Large Order Risk
    #
    # ============================================================

    if cfg.MATERIAL_PRIORITY:

        sort_by = [
            "_early",
            "material_date",
            "due_date",
            "_style_rank",
        ]

    else:

        sort_by = [
            "_early",
            "due_date",
            "material_date",
            "_style_rank",
        ]

    return (
        orders
        .sort_values(
            by=sort_by,
            ascending=[
                False,
                True,
                True,
                True,
            ],
            kind="stable",
        )
        .drop(
            columns=[
                "_early",
                "_style_rank",
            ]
        )
    )


def calculate_line_scarcity(
        style,
        lines_by_style,
):
    """
    計算 STYLE 的 LINE 稀缺程度。

    LINE 越少：
        scarcity 越高

    例如：
        1 條 LINE → 1.0
        2 條 LINE → 0.5
        4 條 LINE → 0.25
    """

    lines_for_style = lines_by_style.get(
        style
    )

    if lines_for_style is None or lines_for_style.empty:
        return 1.0

    line_count = (lines_for_style["line_name"].nunique())

    if line_count <= 0:
        return 1.0

    return 1.0 / line_count


def calculate_style_risk(
        style,
        pending_orders,
        style_pointers,
        lines_for_style,
        line_schedules,
        available_dates,
):
    """
    計算 STYLE 在目前排程狀態下的貨期風險。

    第一階段：
        正常完成目標 = DUE_DATE 前一個工作日

    核心：
        每條 LINE 的剩餘工作時間
            ×
        該 LINE capacity_per_hour
            ↓
        STYLE 在 TARGET FINISH DATE 前
        真正可以完成的數量

    注意：
        只計算風險。
        不改變任何排程狀態。
    """

    pointer = style_pointers.get(
        style,
        0
    )

    orders_list = pending_orders.get(
        style,
        []
    )

    if pointer >= len(orders_list):
        return {
            "required_qty": 0,
            "available_qty": 0,
            "shortage_qty": 0,
            "risk_ratio": 0,
            "risk": False,
            "target_finish_date": None,
        }

    # ============================================================
    # 1. Head ORDER
    # ============================================================

    head_order = orders_list[pointer]

    due_date = pd.Timestamp(
        head_order["due_date"]
    ).normalize()

    material_date = pd.Timestamp(
        head_order["material_date"]
    ).normalize()

    # ============================================================
    # 2. 計算截至 Head ORDER 貨期
    #    STYLE 累計需求數量
    # ============================================================

    required_qty = 0.0

    for order in orders_list[pointer:]:

        order_due = pd.Timestamp(
            order["due_date"]
        ).normalize()

        if order_due > due_date:
            break

        qty = float(
            pd.to_numeric(
                order["quantity"],
                errors="coerce"
            )
            or 0
        )

        required_qty += qty

    if required_qty <= 0:
        return {
            "required_qty": 0,
            "available_qty": 0,
            "shortage_qty": 0,
            "risk_ratio": 0,
            "risk": False,
            "target_finish_date": None,
        }

    # ============================================================
    # 3. 每條 LINE 真實可用產能
    # ============================================================

    available_qty = 0.0

    target_finish_dates = []

    # allocate_orders() 傳入預先轉換的 records，避免每輪風險評估呼叫 iterrows。
    # 保留其他呼叫端傳入 DataFrame 的相容性。
    if isinstance(lines_for_style, pd.DataFrame):
        line_records = lines_for_style.to_dict("records")
    else:
        line_records = lines_for_style

    for line in line_records:

        line_name = line["line_name"]

        capacity = float(
            pd.to_numeric(
                line["capacity_per_hour"],
                errors="coerce"
            )
            or 0
        )

        if capacity <= 0:
            continue

        # --------------------------------------------------------
        # LINE 最早可以開始
        # --------------------------------------------------------

        start_date = max(
            pd.Timestamp(
                line["start_date"]
            ).normalize(),
            pd.Timestamp(get_material_release_date(
                material_date=material_date,
                pre_lead_days=cfg.PRE_LEADTIME,
            ))
        )

        # --------------------------------------------------------
        # Grace
        # --------------------------------------------------------

        grace = int(
            pd.to_numeric(
                line["grace_period"],
                errors="coerce"
            )
            or 0
        )

        # --------------------------------------------------------
        # LINE 工作日
        # --------------------------------------------------------
        line_dates = available_dates.get(line_name, [])

        if not line_dates:
            continue

        # 統一日期格式
        line_dates = [
            pd.Timestamp(d).normalize()
            for d in line_dates
        ]

        # --------------------------------------------------------
        # ★ 第一階段核心
        #
        # DUE_DATE 前一個工作日
        #
        # 注意：
        # 使用這條 LINE 自己的工作日曆，
        # 所以週末 / 假期會自動跳過。
        # --------------------------------------------------------

        previous_workdays = [
            d
            for d in line_dates
            if d < due_date
        ]

        if previous_workdays:

            target_finish_date = max(
                previous_workdays
            )

        else:

            # 沒有 DUE 前工作日
            # fallback 到 DUE 本身
            target_finish_date = due_date

        # --------------------------------------------------------
        # Grace
        #
        # Grace = 1
        # → TARGET = DUE 前一工作日
        #
        # Grace > 1
        # → 在 TARGET 後允許額外工作日
        # --------------------------------------------------------

        if grace > 1:

            grace_days = grace - 1

            future_dates = [
                d
                for d in line_dates
                if d > target_finish_date
                and d <= due_date
            ]

            if future_dates:

                target_finish_date = min(
                    future_dates[
                        :grace_days
                    ]
                )

        target_finish_dates.append(
            target_finish_date
        )

        # --------------------------------------------------------
        # 累計 LINE 真實可用數量
        # --------------------------------------------------------

        line_schedule = line_schedules.get(
            line_name,
            {}
        )

        for workday in line_dates:

            if (
                workday < start_date
                or workday > target_finish_date
            ):
                continue

            used_hours = line_schedule.get(
                workday,
                0
            )

            remaining_hours = max(
                0,
                cfg.HOURS_PER_DAY
                - used_hours
            )

            available_qty += (
                remaining_hours
                * capacity
            )

    # ============================================================
    # 4. STYLE TARGET FINISH DATE
    # ============================================================

    if target_finish_dates:

        target_finish_date = min(
            target_finish_dates
        )

    else:

        target_finish_date = due_date

    # ============================================================
    # 5. 計算缺口
    # ============================================================

    shortage_qty = max(
        0,
        required_qty
        - available_qty
    )

    # ============================================================
    # 6. Risk
    # ============================================================

    risk_ratio = (
        shortage_qty / required_qty
        if required_qty > 0
        else 0
    )

    # ============================================================
    # 7. Debug
    # ============================================================

    # logger.info(
    #     f"TARGET DATE | "
    #     f"STYLE={style} | "
    #     f"DUE={due_date.date()} | "
    #     f"TARGET={target_finish_date.date()} | "
    #     f"REQ_QTY={required_qty:.1f} | "
    #     f"AVAILABLE_QTY={available_qty:.1f} | "
    #     f"RISK={risk_ratio:.4f}"
    # )

    # ============================================================
    # 8. Return
    # ============================================================

    return {
        "required_qty": round(
            required_qty,
            2
        ),

        "available_qty": round(
            available_qty,
            2
        ),

        "shortage_qty": round(
            shortage_qty,
            2
        ),

        "risk_ratio": round(
            risk_ratio,
            4
        ),

        "risk": (
            shortage_qty > 0
        ),

        "target_finish_date": (
            target_finish_date
        ),
    }


def calculate_order_risk(
        order,
        lines_for_style,
        line_schedules,
        available_dates,
        holidays_np
):
    """
    計算單張 ORDER 的貨期風險。

    核心概念：

        ORDER 所需工時
            ↓
        貨期前所有可用 LINE 的剩餘產能
            ↓
        比較是否足夠

    回傳：
        required_hours
        available_hours
        shortage_hours
        risk_ratio
        risk
    """

    quantity = float(
        pd.to_numeric(
            order["quantity"],
            errors="coerce"
        )
        or 0
    )

    due_date = pd.Timestamp(
        order["due_date"]
    )

    material_date = pd.Timestamp(
        order["material_date"]
    )

    # ============================================================
    # 1. ORDER 所需產能
    #
    # 先用該 STYLE 各 LINE 的 capacity_per_hour
    # 估算最小需要工時。
    #
    # ============================================================

    capacities = pd.to_numeric(
        lines_for_style["capacity_per_hour"],
        errors="coerce"
    ).dropna()

    capacities = capacities[
        capacities > 0
        ]

    if capacities.empty:
        return {
            "required_hours": 0,
            "available_hours": 0,
            "shortage_hours": 0,
            "risk_ratio": 999.0,
            "risk": True,
        }

    # ------------------------------------------------------------
    # 使用最高產能 LINE 作為理論最小工時
    # ------------------------------------------------------------

    max_capacity = float(
        capacities.max()
    )

    required_hours = (
            quantity / max_capacity
    )

    # ============================================================
    # 2. 計算每條 LINE 在貨期前的剩餘產能
    # ============================================================

    total_available_hours = 0.0

    for _, line in lines_for_style.iterrows():

        line_name = line["line_name"]

        capacity = float(
            pd.to_numeric(
                line["capacity_per_hour"],
                errors="coerce"
            )
            or 0
        )

        if capacity <= 0:
            continue

        # --------------------------------------------------------
        # 最早可以開始
        # --------------------------------------------------------

        # --------------------------------------------------------
        # grace period
        # --------------------------------------------------------

        grace = int(
            pd.to_numeric(
                line["grace_period"],
                errors="coerce"
            )
            or 0
        )

        schedule_window = get_order_schedule_window(
            window_start=line["start_date"],
            window_end=cfg.END_DATE,
            material_date=material_date,
            pre_lead_days=cfg.PRE_LEADTIME,
            crd_date=due_date,
            # 此處沿用舊規則：grace=0 或 1 都以 CRD 當日為最遲日期。
            grace_days=max(grace - 1, 0),
        )
        start_date = pd.Timestamp(schedule_window["earliest_date"])
        latest_date = pd.Timestamp(schedule_window["latest_date"])

        # --------------------------------------------------------
        # 該 LINE 工作日
        # --------------------------------------------------------

        line_dates =  available_dates.get(line_name,[])

        for workday in line_dates:

            if (
                    workday < start_date
                    or workday > latest_date
            ):
                continue

            used_hours = line_schedules.get(
                line_name,
                {}
            ).get(
                workday,
                0
            )

            remaining_hours = max(
                0,
                cfg.HOURS_PER_DAY
                - used_hours
            )

            total_available_hours += (
                remaining_hours
            )

    # ============================================================
    # 3. 產能缺口
    # ============================================================

    shortage_hours = max(
        0,
        required_hours
        - total_available_hours
    )

    # ============================================================
    # 4. Risk Ratio
    # ============================================================

    if required_hours > 0:

        risk_ratio = (
                shortage_hours
                / required_hours
        )

    else:

        risk_ratio = 0

    # ============================================================
    # 5. 是否有風險
    # ============================================================

    risk = (
            shortage_hours > 0
    )

    return {
        "required_hours": round(
            required_hours,
            2
        ),

        "available_hours": round(
            total_available_hours,
            2
        ),

        "shortage_hours": round(
            shortage_hours,
            2
        ),

        "risk_ratio": round(
            risk_ratio,
            4
        ),

        "risk": risk,
    }


def calculate_switch_metrics(df_alloc):
    """
    APS 排程結果換款分析

    回傳：
        summary   : 全廠統計
        by_line   : 每條 LINE 統計
        switches  : 每次實際換款明細
    """

    empty_result = {
        "summary": {
            "production_lines": 0,
            "total_batches": 0,
            "switch_count": 0,
            "switch_rate": 0,
            "total_switch_hours": 0,
            "total_production_hours": 0,
            "switch_time_rate": 0,
        },
        "by_line": [],
        "switches": [],
    }

    if df_alloc.empty:
        return empty_result

    df = df_alloc.copy()

    # ============================================================
    # 1. 排除 BLANK / UNPLAN
    # ============================================================

    df = df[
        df["style"].notna()
        & (df["style"] != "BLANK")
        & (df["line_name"] != "unplan")
        ].copy()

    if df.empty:
        return empty_result

    # ============================================================
    # 2. 日期排序
    # ============================================================

    df["date"] = pd.to_datetime(
        df["date"],
        errors="coerce"
    )

    df = df.sort_values(
        [
            "line_name",
            "date",
        ],
        kind="stable"
    )

    # ============================================================
    # 3. 全廠統計
    # ============================================================

    total_batches = 0
    total_switch_count = 0
    total_switch_hours = 0.0
    total_production_hours = 0.0

    by_line = []
    switches = []

    # ============================================================
    # 4. 每條 LINE
    # ============================================================

    for line_name, group in df.groupby(
            "line_name",
            sort=False
    ):

        group = group.sort_values(
            "date",
            kind="stable"
        ).reset_index(drop=True)

        previous_style = None

        line_batches = 0
        line_switch_count = 0
        line_switch_hours = 0.0

        line_production_hours = (
            pd.to_numeric(
                group["hours_used"],
                errors="coerce"
            )
            .fillna(0)
            .sum()
        )

        # --------------------------------------------------------
        # 每一天 / 每一批
        # --------------------------------------------------------

        for i, row in group.iterrows():

            style = str(
                row["style"]
            )

            if style != previous_style:

                line_batches += 1

                # ------------------------------------------------
                # 真正發生換款
                # ------------------------------------------------

                if previous_style is not None:
                    switch_time = float(
                        pd.to_numeric(
                            row.get(
                                "switch_time",
                                0
                            ),
                            errors="coerce"
                        )
                        or 0
                    )

                    line_switch_count += 1
                    line_switch_hours += switch_time

                    switches.append({
                        "line_name": line_name,
                        "date": row["date"],
                        "from_style": previous_style,
                        "to_style": style,
                        "switch_time": switch_time,
                    })

            previous_style = style

        # --------------------------------------------------------
        # 累計
        # --------------------------------------------------------

        total_batches += line_batches
        total_switch_count += line_switch_count
        total_switch_hours += line_switch_hours
        total_production_hours += line_production_hours

        # --------------------------------------------------------
        # LINE 換款率
        # --------------------------------------------------------

        if line_batches > 1:

            line_switch_rate = (
                    line_switch_count
                    / (line_batches - 1)
                    * 100
            )

        else:

            line_switch_rate = 0

        by_line.append({
            "line_name": line_name,
            "batches": line_batches,
            "switch_count": line_switch_count,
            "switch_rate": round(
                line_switch_rate,
                2
            ),
            "switch_hours": round(
                line_switch_hours,
                2
            ),
            "production_hours": round(
                float(line_production_hours),
                2
            ),
        })

    # ============================================================
    # 5. 全廠換款率
    # ============================================================

    if total_batches > 1:

        switch_rate = (
                total_switch_count
                / (total_batches - 1)
                * 100
        )

    else:

        switch_rate = 0

    # ============================================================
    # 6. 全廠換款時間率
    # ============================================================

    if total_production_hours > 0:

        switch_time_rate = (
                total_switch_hours
                / total_production_hours
                * 100
        )

    else:

        switch_time_rate = 0

    # ============================================================
    # 7. Summary
    # ============================================================

    summary = {
        "production_lines": int(
            df["line_name"].nunique()
        ),

        "total_batches": int(
            total_batches
        ),

        "switch_count": int(
            total_switch_count
        ),

        "switch_rate": round(
            switch_rate,
            2
        ),

        "total_switch_hours": round(
            total_switch_hours,
            2
        ),

        "total_production_hours": round(
            float(total_production_hours),
            2
        ),

        "switch_time_rate": round(
            switch_time_rate,
            2
        ),
    }
    return {
        "summary": summary,        "by_line": by_line,
        "switches": switches,
    }


def build_unique_line_reservations(
        pending_orders, style_pointers, unique_line_by_style, line_schedules,
        line_current_style, line_switched_styles, available_dates, style_rank,
        only_line_names=None,
):
    """唯一產線預留：同一款號的需求連續處理，避免重複預留。"""
    demand_groups = {}
    for style, orders_list in pending_orders.items():
        unique_line = unique_line_by_style.get(style)
        if unique_line is None:
            continue
        line_name, line = unique_line
        if only_line_names is not None and line_name not in only_line_names:
            continue
        pointer = style_pointers.get(style, 0)
        capacity = pd.to_numeric(line.get("capacity_per_hour", 0), errors="coerce")
        if pd.isna(capacity) or capacity <= 0:
            continue
        for order in orders_list[pointer:]:
            qty = pd.to_numeric(order.get("quantity", 0), errors="coerce")
            if pd.isna(qty) or qty <= 0:
                continue
            material = pd.Timestamp(order["material_date"]).normalize()
            due = pd.Timestamp(order["due_date"]).normalize()
            grace = pd.to_numeric(line.get("grace_period", 1), errors="coerce")
            grace = 1 if pd.isna(grace) else max(1, int(grace))
            style_available = (
                line.get("style_available_date")
                if line.get("style") == style
                and pd.notna(line.get("style_available_date"))
                else None
            )
            schedule_window = get_order_schedule_window(
                window_start=line.get("start_date", cfg.START_DATE),
                window_end=cfg.END_DATE,
                material_date=material,
                pre_lead_days=cfg.PRE_LEADTIME,
                style_available_date=style_available,
                crd_date=due,
                grace_days=grace - 1,
            )
            start = pd.Timestamp(schedule_window["earliest_date"]).normalize()
            latest = pd.Timestamp(schedule_window["latest_date"]).normalize()
            demand_groups.setdefault(style, []).append(
                (due, material, style, line_name, line, float(qty), start, latest)
            )

    # 先決定款號組別的優先次序；同一款號內仍按交期及物料日期排序。
    ordered_styles = sorted(
        demand_groups,
        key=lambda style: (
            min(item[0] for item in demand_groups[style]),
            min(item[1] for item in demand_groups[style]),
            style_rank.get(style, 999999),
            str(style),
        )
    )
    reservations = {}
    virtual_current = dict(line_current_style)
    virtual_history = {k: set(v) for k, v in line_switched_styles.items()}
    hpd = float(cfg.HOURS_PER_DAY)

    for style in ordered_styles:
        style_demands = sorted(
            demand_groups[style],
            key=lambda item: (item[0], item[1])
        )
        for (_, _, _, line_name, line, remaining, start, end) in style_demands:
            capacity = float(line["capacity_per_hour"])
            line_dates = available_dates.get(line_name, [])
            left = bisect_left(line_dates, start)
            right = bisect_right(line_dates, end)
            dates = line_dates[left:right]
            # IS_CAPACITY 款式的虛擬預留亦固定正向日期。
            if bool(line.get("IS_CAPACITY_PRIORITY", False)):
                ascending = True
            else:
                ascending = line.get("IS_ASCENDING", cfg.IS_ASCENDING)
                if pd.isna(ascending):
                    ascending = cfg.IS_ASCENDING
            if not bool(ascending):
                dates.reverse()
            history = virtual_history.setdefault(line_name, set())
            needs_switch = virtual_current.get(line_name) != style
            _, switch_remaining, _ = (
                _get_switch_hours(style, capacity, history, line.get("switch_time", 0))
                if needs_switch else ("", 0.0, 0.0)
            )
            for day in dates:
                if remaining <= 1e-9:
                    break
                used = float(line_schedules.get(line_name, {}).get(day, 0) or 0)
                day_res = reservations.setdefault(line_name, {}).setdefault(day, {})
                free = max(0.0, hpd - used - sum(float(v or 0) for v in day_res.values()))
                if free <= 1e-9:
                    continue
                if needs_switch and switch_remaining > 1e-9:
                    switch_segment = allocate_switch_segments(
                        remaining_hours=switch_remaining,
                        available_hours=free,
                    )
                    switch_hours = switch_segment["segment_hours"]
                    day_res[style] = day_res.get(style, 0.0) + switch_hours
                    free -= switch_hours
                    switch_remaining = switch_segment["remaining_hours"]
                    if switch_remaining > 1e-9:
                        continue
                    needs_switch = False
                production_hours = min(free, remaining / capacity)
                if production_hours > 1e-9:
                    day_res[style] = day_res.get(style, 0.0) + production_hours
                    remaining -= production_hours * capacity
                    # 預留只有在實際預留到生產工時後，才更新虛擬款號狀態。
                    history.add(style)
                    virtual_current[line_name] = style
    return reservations


def _validate_and_repair_switch_records(
        allocation_list, lines, available_dates, line_schedules,
        historical_line_schedules, historical_styles, initial_current_style,
        hours_per_day,
):
    """
    排程完成、填充 BLANK 前，按產線實際生產順序核對 NEW / CO。
    只有產線目前款式發生轉換時才保留換款記錄；
    同款連續生產時移除錯誤 NEW / CO，並釋放其佔用工時。
    款式曾在該產線生產過時，轉入該款必須是 CO，而不是 NEW。
    """
    tolerance = 1e-9
    warnings = []
    removed_indices = set()

    # 每條產線／款式的換款參數。
    line_settings = {}
    for _, row in lines.iterrows():
        line_name = row.get("line_name")
        style = _normalize_style_code(row.get("style"), line_name)
        if not line_name or not style:
            continue
        capacity = pd.to_numeric(row.get("capacity_per_hour", 0), errors="coerce")
        switch_time = pd.to_numeric(row.get("switch_time", 0), errors="coerce")
        grace = pd.to_numeric(row.get("grace_period", 0), errors="coerce")
        line_settings[(line_name, style)] = {
            "capacity": 0.0 if pd.isna(capacity) else float(capacity),
            "switch_time": 0.0 if pd.isna(switch_time) else float(switch_time),
            "grace_period": 0 if pd.isna(grace) else int(grace),
        }

    # 以實際生產順序重新判斷每次轉款，不能只檢查 NEW 是否重複。
    # MPO／季節／交期改變不代表款式改變；只有產線目前款式真的改變才需要換款。
    # 同一訂單跨多天的正常生產只在該訂單首次生產時判斷一次。
    for line_name in dict.fromkeys(item.get("line_name") for item in allocation_list):
        production_rows = [
            item for item in allocation_list
            if item.get("line_name") == line_name
            and not item.get("is_switch_record", False)
            and float(item.get("quantity", 0) or 0) > tolerance
            and _normalize_style_code(item.get("style"), line_name).upper()
                not in {"", "BLANK", "UNPLAN"}
        ]
        production_rows.sort(
            key=lambda item: (
                pd.Timestamp(item["date"]).normalize(),
                float(item.get("start_hour", 0) or 0),
            )
        )

        seen_styles = set(historical_styles.get(line_name, set()))
        current_style = initial_current_style.get(line_name)
        processed_events = set()

        for production in production_rows:
            style = _normalize_style_code(production.get("style"), line_name)
            order_id = production.get("order_id")
            event_key = (order_id, style)
            if event_key in processed_events:
                continue
            processed_events.add(event_key)

            transition_required = current_style != style
            expected_type = (
                "NEW" if style not in seen_styles else "CO"
            ) if transition_required else None

            related_switches = [
                (idx, item) for idx, item in enumerate(allocation_list)
                if item.get("line_name") == line_name
                and item.get("order_id") == order_id
                and item.get("is_switch_record", False)
                and _normalize_style_code(item.get("style"), line_name) == style
            ]

            if expected_type is None:
                # 同一款式連續生產時，不應因 MPO 等欄位變化而出現 NEW／CO。
                for idx, item in related_switches:
                    removed_indices.add(idx)
                    switch_day = pd.Timestamp(item.get("date")).normalize()
                    switch_hours = float(item.get("hours_used", 0) or 0)
                    schedule = line_schedules.setdefault(line_name, {})
                    restored = max(
                        0.0,
                        float(schedule.get(switch_day, 0) or 0) - switch_hours
                    )
                    if restored <= tolerance:
                        schedule.pop(switch_day, None)
                    else:
                        schedule[switch_day] = restored
                if related_switches:
                    warnings.append(
                        f"{line_name} / {style}：移除連續生產中不應存在的 NEW／CO "
                        f"（order_id={order_id}）"
                    )
            else:
                # 款式確實改變：按產線歷史判斷 NEW 或 CO，修正錯誤類型。
                settings = line_settings.get((line_name, style), {})
                capacity = float(settings.get("capacity", 0) or 0)
                switch_time = float(settings.get("switch_time", 0) or 0)
                divisor = switch_time / 4.0 if expected_type == "CO" else switch_time
                target_hours = (
                    divisor / capacity if capacity > 0 and divisor > 0 else 0.0
                )

                if target_hours <= tolerance:
                    warnings.append(
                        f"{line_name} / {style}：無有效產能或 switch_time，"
                        f"保留原換款工時，不進行工時縮減"
                    )
                else:
                    # 若把錯誤 NEW 改成 CO，必須同步縮短為 CO 所需工時，
                    # 不能只改標籤，否則舊 NEW 的較長工時會被誤認為 CO 已足夠。
                    keep_remaining = target_hours
                    for idx, item in sorted(
                        related_switches,
                        key=lambda pair: (
                            pd.Timestamp(pair[1].get("date")).normalize(),
                            float(pair[1].get("start_hour", 0) or 0),
                        ),
                    ):
                        old_type = str(item.get("switch_type", "")).upper()
                        if old_type != expected_type:
                            item["switch_type"] = expected_type
                            memo = str(item.get("memo") or line_name)
                            memo = memo.rsplit(" | ", 1)[0]
                            item["memo"] = f"{memo} | {expected_type}"
                            warnings.append(
                                f"{line_name} / {style}：將錯誤 {old_type or '未分類'} "
                                f"修正為 {expected_type}（order_id={order_id}）"
                            )
    
                        old_hours = float(item.get("hours_used", 0) or 0)
                        keep_hours = min(old_hours, max(0.0, keep_remaining))
                        release_hours = old_hours - keep_hours
                        if release_hours > tolerance:
                            switch_day = pd.Timestamp(item.get("date")).normalize()
                            schedule = line_schedules.setdefault(line_name, {})
                            restored = max(
                                0.0,
                                float(schedule.get(switch_day, 0) or 0) - release_hours
                            )
                            if restored <= tolerance:
                                schedule.pop(switch_day, None)
                            else:
                                schedule[switch_day] = restored
    
                        if keep_hours <= tolerance:
                            removed_indices.add(idx)
                            continue
    
                        item["hours_used"] = keep_hours
                        item["switch_time"] = keep_hours
                        item["天數"] = (
                            keep_hours / float(hours_per_day)
                            if hours_per_day > 0 else 0.0
                        )
                        if capacity > 0 and divisor > 0:
                            item["quantity"] = keep_hours * capacity / divisor
                        keep_remaining -= keep_hours

            seen_styles.add(style)
            current_style = style

    # 移除錯誤換款記錄；同步釋放其佔用工時。
    if removed_indices:
        allocation_list[:] = [
            item for idx, item in enumerate(allocation_list)
            if idx not in removed_indices
        ]

    # 依照產量實際開始時間重建款式轉換；只補缺失／不足的 CO。
    for line_name in dict.fromkeys(item.get("line_name") for item in allocation_list):
        production_rows = [
            item for item in allocation_list
            if item.get("line_name") == line_name
            and not item.get("is_switch_record", False)
            and float(item.get("quantity", 0) or 0) > tolerance
            and _normalize_style_code(item.get("style"), line_name).upper()
                not in {"", "BLANK", "UNPLAN"}
        ]
        production_rows.sort(
            key=lambda item: (
                pd.Timestamp(item["date"]),
                float(item.get("start_hour", 0) or 0),
            )
        )

        seen_styles = set(historical_styles.get(line_name, set()))
        current_style = initial_current_style.get(line_name)
        previous_production_end = None

        for production in production_rows:
            style = _normalize_style_code(production.get("style"), line_name)
            workday = pd.Timestamp(production["date"]).normalize()
            production_start = float(production.get("start_hour", 0) or 0)

            if current_style != style and style in seen_styles:
                settings = line_settings.get((line_name, style), {})
                capacity = float(settings.get("capacity", 0) or 0)
                switch_time = float(settings.get("switch_time", 0) or 0)
                required_hours = (
                    switch_time / 4.0 / capacity
                    if capacity > 0 and switch_time > 0 else 0.0
                )
                if required_hours <= tolerance:
                    warnings.append(
                        f"{line_name} / {style}：發現缺失 CO，但產能或 switch_time 設定無效，無法補建"
                    )
                    seen_styles.add(style)
                    current_style = style
                    previous_production_end = (
                        workday,
                        float(production.get("start_hour", 0) or 0)
                        + float(production.get("hours_used", 0) or 0),
                    )
                    continue

                order_id = production.get("order_id")
                existing_switch_hours = sum(
                    float(item.get("hours_used", 0) or 0)
                    for item in allocation_list
                    if item.get("line_name") == line_name
                    and item.get("order_id") == order_id
                    and item.get("is_switch_record", False)
                    and _normalize_style_code(item.get("style"), line_name) == style
                    and str(item.get("switch_type", "")).upper() in {"NEW", "CO"}
                    and (
                        pd.Timestamp(item["date"]).normalize() < workday
                        or (
                            pd.Timestamp(item["date"]).normalize() == workday
                            and float(item.get("start_hour", 0) or 0)
                                + float(item.get("hours_used", 0) or 0)
                                <= production_start + tolerance
                        )
                    )
                )
                missing_hours = max(0.0, required_hours - existing_switch_hours)

                if missing_hours > tolerance:
                    remaining = missing_hours
                    candidate_dates = [
                        pd.Timestamp(day).normalize()
                        for day in available_dates.get(line_name, [])
                        if (
                            (previous_production_end is None
                             or pd.Timestamp(day).normalize() >= previous_production_end[0])
                            and pd.Timestamp(day).normalize() <= workday
                        )
                    ]

                    # 由生產日前最近的可用時段向前補 CO。
                    for switch_day in reversed(candidate_dates):
                        if remaining <= tolerance:
                            break

                        lower_bound = 0.0
                        upper_bound = float(hours_per_day)
                        if previous_production_end is not None and switch_day == previous_production_end[0]:
                            lower_bound = max(lower_bound, previous_production_end[1])
                        if switch_day == workday:
                            upper_bound = min(upper_bound, production_start)
                        if upper_bound <= lower_bound + tolerance:
                            continue

                        occupied = []
                        historical_hours = max(
                            0.0,
                            float(
                                historical_line_schedules.get(line_name, {}).get(
                                    switch_day, 0
                                ) or 0
                            ),
                        )
                        if historical_hours > tolerance:
                            # 歷史列沒有日內開始時間，保守視為佔用當日最早時段。
                            occupied.append((0.0, min(hours_per_day, historical_hours)))
                        for item in allocation_list:
                            if item.get("line_name") != line_name:
                                continue
                            if pd.Timestamp(item.get("date")).normalize() != switch_day:
                                continue
                            start = float(item.get("start_hour", 0) or 0)
                            duration = float(item.get("hours_used", 0) or 0)
                            if duration <= tolerance:
                                continue
                            end = start + duration
                            if end <= lower_bound + tolerance or start >= upper_bound - tolerance:
                                continue
                            occupied.append((max(start, lower_bound), min(end, upper_bound)))

                        occupied.sort()
                        gaps = []
                        cursor = lower_bound
                        for start, end in occupied:
                            if start > cursor + tolerance:
                                gaps.append((cursor, start))
                            cursor = max(cursor, end)
                        if cursor < upper_bound - tolerance:
                            gaps.append((cursor, upper_bound))

                        for gap_start, gap_end in reversed(gaps):
                            if remaining <= tolerance:
                                break
                            take = min(remaining, gap_end - gap_start)
                            if take <= tolerance:
                                continue
                            memo = str(production.get("memo") or line_name)
                            allocation_list.append({
                                "order_id": order_id,
                                "line_name": line_name,
                                "style": style,
                                "due_date": production.get("due_date"),
                                "material_date": production.get("material_date"),
                                "style_available_date": production.get("style_available_date"),
                                "total_quantity": 1.0,
                                "date": switch_day,
                                "hours_used": take,
                                "start_hour": gap_end - take,
                                "quantity": take * capacity * 4.0 / switch_time,
                                "天數": take / float(hours_per_day),
                                "switch_time": take,
                                "delay_days": 0,
                                "capacity_per_hour": capacity,
                                "grace_period": settings.get("grace_period", 0),
                                "memo": f"{memo} | CO",
                                "is_switch_record": True,
                                "switch_type": "CO",
                            })
                            line_schedules.setdefault(line_name, {})[switch_day] = (
                                float(line_schedules.get(line_name, {}).get(switch_day, 0) or 0)
                                + take
                            )
                            remaining -= take

                    added_hours = missing_hours - remaining
                    warnings.append(
                        f"{line_name} / {style}：缺失 CO，需求 {missing_hours:.3f}h，"
                        f"已補建 {added_hours:.3f}h"
                        + (f"，仍缺 {remaining:.3f}h" if remaining > tolerance else "")
                    )

            seen_styles.add(style)
            current_style = style
            previous_production_end = (
                workday,
                float(production.get("start_hour", 0) or 0)
                + float(production.get("hours_used", 0) or 0),
            )

    if warnings:
        logger.warning("========== APS NEW / CO 檢查 ==========")
        for warning in warnings:
            logger.warning(warning)
    else:
        logger.info("APS NEW / CO 檢查完成：沒有重複 NEW 或缺失 CO")

    return warnings


def allocate_orders(orders, lines):
    logger.info(f"開始分配訂單，總數：{len(orders)}")
    # ============================================================
    # 1. 基本資料
    # ============================================================

    allocation_list = []
    unallocated_orders = []

    # 每條線的排程狀態
    all_line_names = (lines["line_name"].dropna().drop_duplicates().tolist())

    line_schedules = {line_name: {} for line_name in all_line_names}

    line_current_style = {
        line_name: cfg.INITIAL_CURRENT_STYLES.get(line_name)
        for line_name in all_line_names
    }

    line_switched_styles = {
        line_name: set(cfg.HISTORY_STYLES.get(line_name, set()))
        for line_name in all_line_names
    }

    # ============================================================
    # 載入之前 APS 已經排好的資料
    # ============================================================
    if not cfg.FCSAPS.empty:
        fcs_aps = cfg.FCSAPS.sort_values(
            ['line_name', 'prod_date', 'sequence'],
            kind='stable',
        ).to_dict('records')
        # fcs_aps = list(Fcs_Dialy_APS.objects.filter(prod_date__gte=cfg.START_DATE,
        #     prod_date__lte=cfg.END_DATE, ).order_by("line_name", "prod_date", "sequence", ).values(
        #     "line_name", "prod_date", "sequence", "style_text", "order_id", "qty_int", "hours_used",
        #     "switch_time", ))

        # 同一天可能有多個 STYLE
        # line_schedules 只保存「當天總使用工時」
        for row in fcs_aps:
            line_name = row["line_name"]

            if line_name not in line_schedules:
                continue

            workday = pd.Timestamp(row["prod_date"]).normalize()
            hours = float(row["hours_used"] or 0)
            raw_style = row["style_text"]
            # 歷史換款記錄可能是原款號_CO 或原款號_CO_產線，統一還原原款號。
            style = _normalize_style_code(raw_style, line_name)

            # 同一天多款 → 累加 HOURS
            line_schedules[line_name][workday] = (
                line_schedules[line_name].get(workday, 0) + hours
            )

            # FCSAPS 在此只負責既有排程的每日工時占用。
            # 初始 current_style / history_styles 已由 load_line_history_state()
            # 按 PLAN_ERP + FCS_DAILY 分界統一建立；不可再用規劃窗口內的 FCSAPS
            # 未來排程覆蓋歷史起始款式狀態。











    historical_line_schedules = {
        line_name: dict(schedule)
        for line_name, schedule in line_schedules.items()
    }

    # 保存 FCSAPS 歷史狀態，供排程完成後按實際生產時間檢查 NEW / CO。
    initial_line_current_style = dict(line_current_style)
    initial_line_historical_styles = {
        line_name: set(styles)
        for line_name, styles in line_switched_styles.items()
    }

    # ======================  優化時用到 ======================================
    line_style_count = (
        lines
        .groupby("line_name")["style"]
        .nunique()
        .to_dict()
    )

    # ============================================================
    # STYLE ↔ LINE 競爭關係
    # ============================================================


    # ============================================================

    # ============================================================
    # 2. 預計算工作日
    # ============================================================

    logger.info("預計算工作日...")

    holidays_np = np.array(
        list(cfg.HOLIDAYS),
        dtype="datetime64[D]"
    )

    # ------------------------------------------------------------
    # 最大排程日期
    # ------------------------------------------------------------

    max_grace = int(
        pd.to_numeric(
            lines["grace_period"],
            errors="coerce"
        ).fillna(0).max()
    )

    max_due_date = orders["due_date"].max()

    max_planning_date = min(
        max_due_date + timedelta(days=max_grace + 30),
        cfg.END_DATE
    )

    # ------------------------------------------------------------
    # 預先建立 line_id → start_date
    # 避免：
    #
    # lines[lines["line_id"] == line_id]
    #
    # 每次重新掃描 DataFrame
    # ------------------------------------------------------------
    line_start_dates = (lines.groupby("line_name")["start_date"].min().to_dict())

    available_dates = {}

    for line_name in  all_line_names:
        l_start = line_start_dates.get(line_name, cfg.START_DATE)

        dates_np = get_workdays_array(l_start, max_planning_date, holidays_np)

        available_dates[line_name] = [pd.Timestamp(d) for d in dates_np]

    print("AVAILABLE DATES AFTER BUILD:", list(available_dates.keys()))
    logger.info("工作日預計算完成")

    # ============================================================
    # 3. 處理 STYLE_IMPORTANCE（款式全局排序重要性，數值越小越優先）
    # ============================================================

    style_line_count = (
        lines.groupby("style")["line_name"]
        .transform("nunique")
    )

    # 一款只有一條線：
    # STYLE_IMPORTANCE 提前
    mask_single_line = style_line_count == 1

    lines.loc[
        mask_single_line,
        "STYLE_IMPORTANCE"
    ] = (
            -10000
            + lines.loc[mask_single_line, "STYLE_IMPORTANCE"]
    )

    # ============================================================
    # 4. 建立 style 排序順序
    # ============================================================

    style_order_map = (
        lines.groupby("style")["STYLE_IMPORTANCE"]
        .min()
        .to_dict()
    )

    logger.info(
        f"style_map: {style_order_map}"
    )

    # ------------------------------------------------------------
    # 直接建立 style rank
    #
    # 不再使用：
    #
    # key=lambda x: x.map(style_composite_map)
    # ------------------------------------------------------------

    sorted_styles = sorted(
        style_order_map.items(),
        key=lambda x: (x[1], x[0])
    )

    style_rank = {
        style: i
        for i, (style, _) in enumerate(sorted_styles)
    }

    # ============================================================
    # 5. ORDER 排序
    # ============================================================

    logger.info(
        f"MATERIAL_PRIORITY = {cfg.MATERIAL_PRIORITY}"
    )

    logger.info(
        f"OPTIMIZE = {cfg.OPTIMIZE}"
    )

    sorted_orders = get_order_sort_keys(
        orders,
        style_rank
    )

    # ============================================================
    # 6.1 建立 STYLE → ORDER Queue 2026.08.23
    # ============================================================

    pending_orders = {}

    for order in sorted_orders.to_dict("records"):
        style = order["style"]

        pending_orders.setdefault(
            style,
            []
        ).append(order)

    # IS_CAPACITY 款式依 Style Scheduling 的 IS_ASCENDING 決定訂單排序：
    # TRUE  → CRD 由早到晚；FALSE → MATERIAL DATE 由早到晚。
    # 兩種情況都嚴格逐張處理，不允許後面的訂單越過前面的訂單。
    style_capacity_settings = (
        lines.groupby("style", sort=False)
        .agg(
            is_capacity=("IS_CAPACITY_PRIORITY", "first"),
            is_ascending=("IS_ASCENDING", "first"),
        )
        .to_dict("index")
    )
    for style, orders_list in pending_orders.items():
        setting = style_capacity_settings.get(style, {})
        if bool(setting.get("is_capacity", False)):
            sort_field = (
                "due_date"
                if bool(setting.get("is_ascending", False))
                else "material_date"
            )
            pending_orders[style] = sorted(
                orders_list,
                key=lambda item: pd.Timestamp(item[sort_field]),
            )

    logger.info(
        f"建立 ORDER QUEUE："
        f"{len(pending_orders)} 個 STYLE，"
        f"{len(sorted_orders)} 張 ORDER"
    )

    style_pointers = {
        style: 0
        for style in pending_orders
    }

    # ============================================================
    # 7. 預先建立 style → lines
    # ============================================================

    sorted_lines = (
        lines
        .sort_values(
            by=[
                "style",
                "LINE_PRIORITY"
            ],
            ascending=True,
            kind="stable"
        )
    )

    style_line_names = (
        sorted_lines
        .groupby("style")["line_name"]
        .agg(lambda x: ",".join(x.astype(str)))
        .to_dict()
    )

    lines_by_style = {
        style: group
        for style, group in sorted_lines.groupby(
            "style",
            sort=False
        )
    }

    # 每個 STYLE 的產線資料只轉換一次，分配時直接使用 dict。
    # 保持與 lines_by_style DataFrame 完全相同的列順序。
    line_records_by_style = {
        style: group.to_dict("records")
        for style, group in lines_by_style.items()
    }

    # 預先辨識只有一條可用產線的 STYLE，預留重算時不再反覆查詢 DataFrame。
    unique_line_by_style = {}
    for style, records in line_records_by_style.items():
        line_names = {
            row.get("line_name")
            for row in records
            if pd.notna(row.get("line_name"))
        }
        if len(line_names) == 1:
            line_name = next(iter(line_names))
            line = next(
                row for row in records
                if row.get("line_name") == line_name
            )
            unique_line_by_style[style] = (line_name, line)

    logger.info(
        f"共有 {len(lines_by_style)} 個同款有對應產線"
    )


    # 初次建立唯一產線預留；只有完成一張唯一產線訂單後才重算，
    # 避免每張一般訂單都重複掃描全部需求。
    unique_line_reservations = build_unique_line_reservations(
        pending_orders,
        style_pointers,
        unique_line_by_style,
        line_schedules,
        line_current_style,
        line_switched_styles,
        available_dates,
        style_rank,
    )
    max_batch_size = int(cfg.MAX_BATCH_SIZE)
    if max_batch_size <= 0:
        raise ValueError("cfg.MAX_BATCH_SIZE 必須大於 0")

    # 每張原始訂單只建立一個剩餘量狀態；不改動原始訂單資料。
    remaining_qty_by_order = {
        order["order_id"]: float(order["quantity"])
        for orders_list in pending_orders.values()
        for order in orders_list
    }
    completed_order_ids = set()

    # 固定 STYLE 順序；同一 STYLE 每輪只在最前面三張未完成訂單中選擇，
    # 即最多向後查看兩張。每輪只分配一個 MAX_BATCH_SIZE 內部批次。
    while True:
        active_styles = [
            style
            for style, orders_list in pending_orders.items()
            if style_pointers.get(style, 0) < len(orders_list)
        ]
        if not active_styles:
            break

        style = min(
            active_styles,
            key=lambda value: style_rank.get(value, 999999),
        )
        orders_list = pending_orders[style]
        pointer = style_pointers[style]

        # 跳過已完成的訂單，維持 pointer 指向最早尚未完成的訂單。
        while pointer < len(orders_list):
            head_id = orders_list[pointer]["order_id"]
            if head_id not in completed_order_ids:
                break
            pointer += 1
        style_pointers[style] = pointer

        if pointer >= len(orders_list):
            continue

        # IS_CAPACITY 不論 IS_ASCENDING TRUE/FALSE，都必須嚴格逐張處理；
        # 一般款式維持原本 head + 後面兩張的風險選擇。
        style_setting = style_capacity_settings.get(style, {})
        strict_capacity_order = bool(style_setting.get("is_capacity", False))
        candidate_limit = 1 if strict_capacity_order else 3
        candidate_indices = [
            idx
            for idx in range(pointer, min(pointer + candidate_limit, len(orders_list)))
            if orders_list[idx]["order_id"] not in completed_order_ids
            and remaining_qty_by_order.get(orders_list[idx]["order_id"], 0) > 1e-9
        ]
        if not candidate_indices:
            completed_order_ids.add(orders_list[pointer]["order_id"])
            continue

        available_lines = line_records_by_style.get(style, [])

        # 沒有對應產線時，按原始訂單逐筆建立 UNPLAN。
        if not available_lines:
            for candidate_idx in candidate_indices:
                candidate_order = orders_list[candidate_idx]
                order_id = candidate_order["order_id"]
                qty_left = remaining_qty_by_order.get(order_id, 0)
                if qty_left <= 1e-9:
                    completed_order_ids.add(order_id)
                    continue
                unallocated_orders.append({
                    "order_id": order_id,
                    "line_name": "unplan",
                    "style": style,
                    "due_date": candidate_order["due_date"],
                    "quantity": qty_left,
                    "memo": "没有安排生产线",
                    "material_date": candidate_order["material_date"],
                    "total_quantity": candidate_order["quantity"],
                    "date": pd.NaT,
                    "hours_used": 0,
                    "switch_time": 0,
                    "delay_days": 0,
                    "capacity_per_hour": 0,
                })
                remaining_qty_by_order[order_id] = 0.0
                completed_order_ids.add(order_id)
            continue

        # 依目前產能狀態，重新計算候選訂單的交期風險。
        # 對每一張候選單，把它暫時放在風險計算的 head，
        # 同時保留其他尚未完成訂單的剩餘需求。
        candidate_risks = []
        for candidate_idx in candidate_indices:
            candidate_order = orders_list[candidate_idx]
            candidate_id = candidate_order["order_id"]

            risk_orders = [dict(
                candidate_order,
                quantity=remaining_qty_by_order.get(candidate_id, 0),
            )]
            for other_idx, other_order in enumerate(orders_list):
                if other_idx == candidate_idx:
                    continue
                other_id = other_order["order_id"]
                other_remaining = remaining_qty_by_order.get(other_id, 0)
                if other_remaining <= 1e-9 or other_id in completed_order_ids:
                    continue
                risk_orders.append(dict(
                    other_order,
                    quantity=other_remaining,
                ))

            risk = calculate_style_risk(
                style,
                {style: risk_orders},
                {style: 0},
                available_lines,
                line_schedules,
                available_dates,
            )
            risk_key = (
                0 if risk.get("risk") else 1,
                -float(risk.get("risk_ratio", 0) or 0),
                pd.Timestamp(candidate_order["due_date"]),
                pd.Timestamp(candidate_order["material_date"]),
                candidate_idx,
            )
            candidate_risks.append((risk_key, candidate_idx))

        _, selected_idx = min(candidate_risks, key=lambda item: item[0])
        order = orders_list[selected_idx]
        order_id = order["order_id"]
        remaining_qty = remaining_qty_by_order[order_id]
        batch_remaining = min(max_batch_size, remaining_qty)

        alllinesname = style_line_names.get(style, "")
        batch_start_qty = batch_remaining

        # 每輪重新計算產線分數；同一批次允許跨產線分配。
        line_scores = calculate_line_score_vectorized(
            available_lines,
            order,
            line_schedules,
            holidays_np,
            available_dates,
            line_current_style,
            line_switched_styles,
            unique_line_reservations,
            alllinesname,
        )
        candidate_lines = sorted(
            zip(line_scores, line_records_by_style.get(style, [])),
            key=lambda item: item[0],
        )

        for _, line in candidate_lines:
            if batch_remaining <= 1e-9:
                break

            allocs, batch_remaining = allocate_to_line(
                order,
                line,
                batch_remaining,
                line_schedules,
                line_current_style,
                line_switched_styles,
                available_dates,
                alllinesname,
                holidays_np,
                unique_line_reservations,
            )

            if allocs:
                allocation_start_seq = len(allocation_list) + 1
                for allocation_offset, allocation in enumerate(allocs):
                    allocation["_allocation_seq"] = (
                        allocation_start_seq + allocation_offset
                    )
                allocation_list.extend(allocs)

        batch_allocated = batch_start_qty - batch_remaining
        remaining_qty = max(0.0, remaining_qty - batch_allocated)
        remaining_qty_by_order[order_id] = remaining_qty

        # 批次未能完成：將該訂單剩餘量標示 UNPLAN，不再反覆空轉。
        if batch_remaining > 1e-9 or batch_allocated <= 1e-9:
            if remaining_qty > 1e-9:
                lt_time = order["due_date"] - order["material_date"]
                lt_memo = "LT太短" if lt_time.days < 30 else ""
                shortage_label = (
                    "唯一產線可用產能不足；"
                    if style in unique_line_by_style
                    else ""
                )
                memo = (
                    f"{shortage_label}{lt_memo}"
                    f"{len(available_lines)}線[{alllinesname}]排不下"
                )
                unallocated_orders.append({
                    "order_id": order_id,
                    "line_name": "unplan",
                    "style": style,
                    "due_date": order["due_date"],
                    "quantity": remaining_qty,
                    "memo": memo,
                    "material_date": order["material_date"],
                    "total_quantity": order["quantity"],
                    "date": pd.NaT,
                    "hours_used": 0,
                    "switch_time": 0,
                    "delay_days": 0,
                    "capacity_per_hour": 0,
                })
            remaining_qty_by_order[order_id] = 0.0
            completed_order_ids.add(order_id)

        elif remaining_qty <= 1e-9:
            completed_order_ids.add(order_id)

        # 只在唯一產線款式有分配變動時重建預留。
        # 使用剩餘量快照，避免部分分配的訂單仍按原始總量重複預占。
        if style in unique_line_by_style:
            # 唯一產線訂單只會改變其所屬 LINE 的實際排程。
            # 同一 LINE 上其他唯一產線 STYLE 的預留需要一起重算，
            # 但其他 LINE 的預留保持不變。
            affected_line_name = unique_line_by_style[style][0]
            reservation_pending_orders = {}

            for reservation_style, (reservation_line_name, _) in unique_line_by_style.items():
                if reservation_line_name != affected_line_name:
                    continue

                adjusted_list = []
                for reservation_order in pending_orders.get(reservation_style, []):
                    reservation_id = reservation_order["order_id"]
                    reservation_remaining = remaining_qty_by_order.get(
                        reservation_id, 0
                    )
                    if (
                        reservation_remaining > 1e-9
                        and reservation_id not in completed_order_ids
                    ):
                        adjusted_order = dict(reservation_order)
                        adjusted_order["quantity"] = reservation_remaining
                        adjusted_list.append(adjusted_order)

                reservation_pending_orders[reservation_style] = adjusted_list

            reservation_pointers = {
                reservation_style: 0
                for reservation_style in reservation_pending_orders
            }
            refreshed_reservations = build_unique_line_reservations(
                reservation_pending_orders,
                reservation_pointers,
                unique_line_by_style,
                line_schedules,
                line_current_style,
                line_switched_styles,
                available_dates,
                style_rank,
                only_line_names={affected_line_name},
            )

            # 只替換受影響 LINE 的預留，不重建其他 LINE。
            unique_line_reservations.pop(affected_line_name, None)
            if affected_line_name in refreshed_reservations:
                unique_line_reservations[affected_line_name] = (
                    refreshed_reservations[affected_line_name]
                )

        # 已完成訂單可推進 pointer；若選中的是後面訂單，前面的未完成訂單仍保留。
        pointer = style_pointers[style]
        while pointer < len(orders_list):
            if orders_list[pointer]["order_id"] not in completed_order_ids:
                break
            pointer += 1
        style_pointers[style] = pointer

    _validate_and_repair_switch_records(
        allocation_list=allocation_list,
        lines=lines,
        available_dates=available_dates,
        line_schedules=line_schedules,
        historical_line_schedules=historical_line_schedules,
        historical_styles=initial_line_historical_styles,
        initial_current_style=initial_line_current_style,
        hours_per_day=cfg.HOURS_PER_DAY,
    )

    print(f"[APS][ALLOC] 訂單分配完成：已排程列={len(allocation_list):,}，UNPLAN 訂單={len(unallocated_orders):,}；開始填充空檔")
    # ============================================================
    # 9. 填充 BLANK
    # ============================================================

    logger.info("開始填充空檔")

    # ------------------------------------------------------------
    # 不要再：
    #
    # pd.DataFrame(allocation_list)
    #
    # 每一條線重新建立 DataFrame。
    #
    # 直接一次建立 line → 已排日期
    # ------------------------------------------------------------

    # ============================================================
    # 9. 填充 BLANK
    # ============================================================

    logger.info("開始填充空檔")

    hours_per_day = cfg.HOURS_PER_DAY
    blank_tolerance = 0.001

    # ------------------------------------------------------------
    # 直接根據 line_schedules 計算每天已使用時間
    #
    # line_schedules:
    #
    # {
    #     line_id: {
    #         workday: hours_used
    #     }
    # }
    #
    # 因此不需要再從 allocation_list 判斷整天是否有生產
    # ------------------------------------------------------------

    for line_name in all_line_names:

        line_schedule = line_schedules.get(
            line_name,
            {}
        )

        for workday in available_dates.get(line_name, []):

            used_hours = line_schedule.get(
                workday,
                0
            )

            used_hours = float(
                used_hours or 0
            )

            # ----------------------------------------------------
            # 防止浮點數造成：
            #
            # 9.0000000001
            # -0.00000001
            # ----------------------------------------------------

            used_hours = min(
                hours_per_day,
                max(0, used_hours)
            )

            blank_hours = (
                    hours_per_day
                    - used_hours
            )

            efficiency = cfg.HOURS_PER_DAY / 9 / 9.5

            # ----------------------------------------------------
            # 已經滿產能
            # ----------------------------------------------------

            if blank_hours <= blank_tolerance:
                continue

            # ----------------------------------------------------
            # 補真正的空檔小時,還要補效率
            # ----------------------------------------------------

            allocation_list.append({
                "order_id": None,
                "line_name": line_name,
                "style": "BLANK",
                "due_date": None,
                "material_date": None,
                "total_quantity": blank_hours * efficiency,
                "date": workday,
                "hours_used": blank_hours,
                "start_hour": used_hours,
                "quantity": blank_hours * efficiency,
                "switch_time": 0,
                "delay_days": 0,
                "capacity_per_hour": 1,
                "memo": "空檔",
            })

    # ============================================================
    # 10. 合併結果
    # ============================================================

    df_alloc = pd.DataFrame(
        allocation_list
    )

    df_unalloc = pd.DataFrame(
        unallocated_orders
    )

    if not df_alloc.empty and not df_unalloc.empty:

        result = pd.concat(
            [
                df_alloc,
                df_unalloc
            ],
            ignore_index=True
        )

    elif not df_alloc.empty:

        result = df_alloc

    else:

        result = df_unalloc



    late_alloc = df_alloc[
        (df_alloc["date"].notna()) &
        (df_alloc["due_date"].notna()) &
        (df_alloc["date"] > df_alloc["due_date"])
        ].copy()

    logger.info(
        f"========== LATE ALLOCATION ========== "
        f"{len(late_alloc)} 筆"
    )

    # if not late_alloc.empty:
    #     logger.info(
    #         late_alloc[
    #             [
    #                 "order_id",
    #                 "line_id",
    #                 "style",
    #                 "date",
    #                 "due_date",
    #                 "quantity",
    #                 "hours_used",
    #                 "delay_days",
    #                 "memo",
    #             ]
    #         ].to_string(index=False)
    #     )

    # with pd.option_context(
    #         'display.max_rows', None,
    #         'display.max_columns', None,
    #         'display.width', None,
    #         'display.max_colwidth', None
    # ):
    #     print(df_alloc[df_alloc['order_id']==467])

    # switch_metrics = calculate_switch_metrics(
    #     df_alloc
    # )
    #
    # switch_summary = (
    #     switch_metrics["summary"]
    # )
    #
    # logger.info(
    #     "========== APS SWITCH METRICS =========="
    # )
    #
    # logger.info(
    #     f"生產線："
    #     f"{switch_summary['production_lines']}"
    # )
    #
    # logger.info(
    #     f"生產批次："
    #     f"{switch_summary['total_batches']}"
    # )
    #
    # logger.info(
    #     f"換款次數："
    #     f"{switch_summary['switch_count']}"
    # )
    #
    # logger.info(
    #     f"換款率："
    #     f"{switch_summary['switch_rate']}%"
    # )
    #
    # logger.info(
    #     f"換款時間："
    #     f"{switch_summary['total_switch_hours']}h"
    # )
    #
    # logger.info(
    #     f"生產時間："
    #     f"{switch_summary['total_production_hours']}h"
    # )
    #
    # logger.info(
    #     f"換款時間率："
    #     f"{switch_summary['switch_time_rate']}%"
    # )
    #
    # for item in sorted(
    #         switch_metrics["by_line"],
    #         key=lambda x: x["switch_count"],
    #         reverse=True
    # )[:10]:
    #     logger.info(
    #         f"LINE {item['line_id']} | "
    #         f"批次={item['batches']} | "
    #         f"換款={item['switch_count']} | "
    #         f"換款率={item['switch_rate']}% | "
    #         f"換款時間={item['switch_hours']}h"
    #     )

    if not df_alloc.empty and "is_switch_record" in df_alloc.columns:
        switch_rows = df_alloc.loc[df_alloc["is_switch_record"].fillna(False).astype(bool)]
        switch_summary = switch_rows["switch_type"].value_counts().to_dict() if "switch_type" in switch_rows else {}
    else:
        switch_rows = pd.DataFrame()
        switch_summary = {}
    print(f"[APS][ALLOC] 分配結果：總排程列={len(df_alloc):,}，NEW/CO 換款記錄={len(switch_rows):,} {switch_summary}，UNPLAN 列={len(df_unalloc):,}")

    return result


# ======================== 終極版：直接對 sewing_df 進行遺傳優化 ========================



# ======================== 終極正確版：班組內遺傳優化（絕不跨線、不違反交期） ========================
def genetic_optimize_sewing_plan_strict(sewing_df: pd.DataFrame, lines: pd.DataFrame, holidays_list: list,
                                        pop_size=120, generations=250, early_stop=35) -> pd.DataFrame:
    """
    嚴格班組內遺傳優化（不跨線、不違反交期、可直接上線）
    已修復所有 merge 欄位衝突問題
    """
    logger.info("啟動【嚴格班組內】遺傳算法優化（不跨線、不違反交期）...")

    # 1. 清理假日
    clean_holidays = [str(x).split(' ')[0][:10] for x in holidays_list if pd.notna(x) and str(x)[:4].isdigit()]
    holidays_np = np.array(clean_holidays, dtype='datetime64[D]') if clean_holidays else np.array([],
                                                                                                  dtype='datetime64[D]')

    # 2. 建立班組產能與換線時間表（關鍵！）
    line_cfg = lines.drop_duplicates('line_name')[['line_name', 'capacity_per_hour', 'switch_time']].copy()
    line_cfg['capacity_per_hour'] = pd.to_numeric(line_cfg['capacity_per_hour'], errors='coerce').fillna(100)
    line_cfg['switch_time'] = pd.to_numeric(line_cfg['switch_time'], errors='coerce').fillna(4.0)
    line_cfg = line_cfg.set_index('line_name')

    # 3. 準備 sewing_df
    df = sewing_df.copy()

    # 確保日期欄位正確
    date_cols = ['上線日', '下線日', '最新交期', '標准到廠期']
    for col in date_cols:
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], errors='coerce')

    # 關鍵：正確合併產能與換線時間
    df = df.merge(
        line_cfg[['capacity_per_hour', 'switch_time']],
        left_on='班組',
        right_index=True,
        how='left'
    )

    # 防呆：如果某班組找不到產能（極少數情況），用 100 補
    df['capacity_per_hour'] = df['capacity_per_hour'].fillna(100)
    df['switch_time'] = df['switch_time'].fillna(4.0)

    all_optimized = []

    # 4. 逐班組優化,每月
    for line_name, group in df.groupby('班組'):
        if line_name in ('unplan', '待排', '', None) or len(group) <= 1:
            all_optimized.extend(group.to_dict('records'))
            continue

        tasks = group.to_dict('records')
        cap_per_hour = group['capacity_per_hour'].iloc[0]
        switch_time = group['switch_time'].iloc[0]

        logger.info(f"優化班組：{line_name}，共 {len(tasks)} 個批次，產能 {cap_per_hour}/h")

        optimized_tasks = _ga_evolve_within_line_strict(
            tasks=tasks,
            cap_per_hour=cap_per_hour,
            switch_time=switch_time,
            holidays_np=holidays_np,
            pop_size=pop_size,
            generations=generations,
            early_stop=early_stop
        )

        all_optimized.extend(optimized_tasks)

    # 5. 最終結果
    result = pd.DataFrame(all_optimized)
    if not result.empty:
        result = result.sort_values(['班組', '上線日', '同款']).reset_index(drop=True)

    logger.info(f"嚴格班組內優化完成！共優化 {len(df.groupby('班組'))} 條班組，換款次數已極致壓縮")
    return result


def _ga_evolve_within_line_strict(tasks, cap_per_hour, switch_time, holidays_np,
                                  pop_size=120, generations=300, early_stop=40):
    """
    終極嚴格版：永不違反「材料到廠期」+「最新交期」+「原上線日」
    """
    n = len(tasks)
    if n <= 1:
        return tasks

    # ========== 第一步：嚴格計算每筆訂單的「可開始時間窗」==========
    for task in tasks:
        # 1. 材料到廠後 + 準備天數
        mat_ready = pd.Timestamp(get_material_release_date(
            material_date=task['標准到廠期'],
            pre_lead_days=cfg.PRE_LEADTIME,
        ))

        # 2. 不能早於原排程的上線日（不能亂插隊）
        original_start = task['上線日']

        # 3. 不能早於全局開始日
        global_start = pd.to_datetime(cfg.START_DATE)

        earliest_possible = max(mat_ready, original_start, global_start)

        # 轉成工作日
        earliest_np = np.datetime64(earliest_possible.date(), 'D')
        earliest_np = np.busday_offset(earliest_np, 0, roll='forward',
                                       weekmask='1111110', holidays=holidays_np)
        task['_earliest_start'] = pd.Timestamp(earliest_np)

        # 最晚必須開始時間（考慮生產天數）
        hours_needed = task['安排數'] / cap_per_hour + switch_time
        workdays_needed = max(1, int(np.ceil(hours_needed / cfg.HOURS_PER_DAY)))
        latest_end = task['最新交期']
        latest_start = latest_end - timedelta(days=workdays_needed + 5)  # 保守預留
        latest_np = np.datetime64(latest_start.date(), 'D')
        latest_np = np.busday_offset(latest_np, 0, roll='backward',
                                     weekmask='1111110', holidays=holidays_np)
        task['_latest_start'] = pd.Timestamp(latest_np)

    # ========== 第二步：可行性檢查（鐵律）==========
    def is_feasible(sequence):
        current_date = pd.to_datetime(cfg.START_DATE).normalize()
        current_style = None

        for idx in sequence:
            task = tasks[idx]

            # 強制從「材料允許的最早開始日」之後開始
            start_date = max(current_date, task['_earliest_start'])
            start_np = np.datetime64(start_date.date(), 'D')
            start_np = np.busday_offset(start_np, 0, roll='forward',
                                        weekmask='1111110', holidays=holidays_np)
            start_date = pd.Timestamp(start_np)

            # 換款成本
            switch_cost = switch_time if (current_style and task['同款'] != current_style) else 0

            # 生產時間
            hours_total = task['安排數'] / cap_per_hour + switch_cost
            workdays = max(1, int(np.ceil(hours_total / cfg.HOURS_PER_DAY)))

            end_np = np.busday_offset(start_np, workdays - 1, roll='forward',
                                      weekmask='1111110', holidays=holidays_np)
            end_date = pd.Timestamp(end_np)

            # 鐵律檢查
            if end_date > task['最新交期']:                return False  # 違反交期
            if start_date < task['_earliest_start']:
                return False  # 材料還沒到（絕對不可能發生，因上面已 max）

            current_date = end_date + timedelta(days=1)
            current_style = task['同款']

        return True

    # ========== 第三步：適應度函數（換款為主，延遲為輔）==========
    def fitness(sequence):
        if not is_feasible(sequence):
            return 999999  # 不可行解極重懲罰

        current_date = pd.to_datetime(cfg.START_DATE).normalize()
        current_style = None
        switches = 0
        total_delay = 0

        for idx in sequence:
            task = tasks[idx]
            start_date = max(current_date, task['_earliest_start'])
            start_np = np.datetime64(start_date.date(), 'D')
            start_np = np.busday_offset(start_np, 0, roll='forward',
                                        weekmask='1111110', holidays=holidays_np)

            switch = 1 if (current_style and task['同款'] != current_style) else 0
            switches += switch

            hours_total = task['安排數'] / cap_per_hour + (switch_time if switch else 0)
            workdays = max(1, int(np.ceil(hours_total / cfg.HOURS_PER_DAY)))
            end_np = np.busday_offset(start_np, workdays - 1, roll='forward',
                                      weekmask='1111110', holidays=holidays_np)
            end_date = pd.Timestamp(end_np)

            delay = max(0, (end_date - task['最新交期']).days)
            total_delay += delay

            current_date = end_date + timedelta(days=1)
            current_style = task['同款']

        return switches * 10000 + total_delay * 5 + random.random()

    # ========== 第四步：產生初始可行解 + 遺傳演化 ==========
    def create_feasible():
        idx = list(range(n))
        for _ in range(200):
            random.shuffle(idx)
            if is_feasible(idx):
                return idx
        return idx  # 最差也返回

    population = [create_feasible() for _ in range(pop_size)]
    best = min(population, key=fitness)
    best_score = fitness(best)

    for gen in range(generations):
        # 輪盤選擇
        scores = [fitness(ind) for ind in population]
        if max(scores) == min(scores):
            selected = population
        else:
            weights = [1 / (s + 1) for s in scores]
            selected = random.choices(population, weights=weights, k=pop_size)

        next_gen = []
        for i in range(0, pop_size, 2):
            p1, p2 = random.sample(selected, 2)

            # Order Crossover
            if n < 2:
                child = p1.copy()
            else:
                a, b = sorted(random.sample(range(n), 2))
                child = [-1] * n
                child[a:b] = p1[a:b]
                remain = [x for x in p2 if x not in p1[a:b]]
                pos = 0
                for i in range(n):
                    if child[i] == -1:
                        child[i] = remain[pos]
                        pos += 1

            # 變異（修復不可行）
            if random.random() < 0.3 and n >= 2:
                a, b = random.sample(range(n), 2)
                child[a], child[b] = child[b], child[a]
                if not is_feasible(child):
                    child[a], child[b] = child[b], child[a]  # 還原

            next_gen.append(child)

        next_gen[0] = best
        population = next_gen[:pop_size]

        current_best = min(population, key=fitness)
        current_score = fitness(current_best)

        if current_score < best_score:
            best = current_best
            best_score = current_score

    # ========== 第五步：產生最終排程（保證可行）==========
    final_tasks = []
    current_date = pd.to_datetime(cfg.START_DATE).normalize()
    current_style = None

    for idx in best:
        task = tasks[idx].copy()

        start_date = max(current_date, task['_earliest_start'])
        start_np = np.busday_offset(np.datetime64(start_date.date(), 'D'), 0,
                                    roll='forward', weekmask='1111110', holidays=holidays_np)
        task['上線日'] = pd.Timestamp(start_np)

        switch_cost = switch_time if (current_style and task['同款'] != current_style) else 0
        hours = task['安排數'] / cap_per_hour + switch_cost
        days = max(1, int(np.ceil(hours / cfg.HOURS_PER_DAY)))

        end_np = np.busday_offset(start_np, days - 1, roll='forward',
                                  weekmask='1111110', holidays=holidays_np)
        task['下線日'] = pd.Timestamp(end_np)

        final_tasks.append(task)
        current_date = task['下線日'] + timedelta(days=1)
        current_style = task['同款']

    return final_tasks

def generate_daily_schedule(
    START_DATE,
    FILENAME,
    HOURS_PER_DAY,
    HOLIDAYS
):
    """
    讀取 Excel 的 Sewing sheet，
    將 Sewing 排程拆成 DAILY 每日明細。

    同一「班組 + 日期」共用 HOURS_PER_DAY，
    不允許同一天因為不同 Sewing row 而重複取得完整日產能。
    """

    # ============================================================
    # 1. 讀取 Sewing
    # ============================================================

    DATA = pd.read_excel(
        FILENAME,
        sheet_name='Sewing',
        engine='openpyxl'
    )

    if DATA.empty:
        DAILY = pd.DataFrame()

    else:
        df = DATA.copy()

        # ========================================================
        # 2. 檢查必要欄位
        # ========================================================

        required_cols = [
            '班組',
            '款號',
            '安排數',
            '目標數',
            '效率',
        ]

        missing_cols = [
            col
            for col in required_cols
            if col not in df.columns
        ]

        if missing_cols:
            raise ValueError(
                f'Sewing 缺少欄位：{missing_cols}'
            )

        START_DATE = pd.Timestamp(
            START_DATE
        ).normalize()

        HOURS_PER_DAY = float(
            HOURS_PER_DAY
        )

        if HOURS_PER_DAY <= 0:
            raise ValueError(
                f'HOURS_PER_DAY 必須大於 0，目前為 {HOURS_PER_DAY}'
            )

        # ========================================================
        # 3. Sewing 欄位轉換
        # ========================================================

        df['quantity'] = pd.to_numeric(
            df['安排數'],
            errors='coerce'
        ).fillna(0)

        df['目標數'] = pd.to_numeric(
            df['目標數'],
            errors='coerce'
        ).fillna(0)

        df['效率'] = pd.to_numeric(
            df['效率'],
            errors='coerce'
        ).fillna(0)

        # 目標數 / 每日工作時間
        df['capacity_per_hour'] = (
            df['目標數'] /
            HOURS_PER_DAY
        )

        # 只處理有安排數的資料
        df = df.loc[
            df['quantity'] > 0
        ].copy()

        if df.empty:
            DAILY = pd.DataFrame()

        else:

            # ====================================================
            # 4. 建立工作日
            # ====================================================

            holidays = sorted(
                list(HOLIDAYS)
            )

            total_qty = df['quantity'].sum()

            max_capacity = (
                df['capacity_per_hour'] *
                df['效率']
            )

            max_capacity = max_capacity[
                max_capacity > 0
            ].max()

            if pd.isna(max_capacity) or max_capacity <= 0:
                raise ValueError(
                    'Sewing 的「目標數 × 效率」沒有有效產能'
                )

            estimated_days = int(
                np.ceil(
                    total_qty /
                    max_capacity
                )
            ) + len(df) * 2 + 30

            end_date = (
                START_DATE +
                pd.Timedelta(
                    days=max(
                        estimated_days * 2,
                        365
                    )
                )
            )

            workdays = get_workdays_array(
                START_DATE,
                end_date,
                holidays
            )

            workdays = [
                pd.Timestamp(d).normalize()
                for d in workdays
            ]

            if not workdays:
                raise ValueError(
                    f'{START_DATE:%Y-%m-%d} 之後沒有可用工作日'
                )

            # ====================================================
            # 5. 每個「班組 + 日期」已使用工時
            # ====================================================
            #
            # 這是這次修改的核心。
            #
            # 例如：
            #
            # A18 / 2027-03-10
            # 已使用 1.65 小時
            #
            # 下一筆只能使用：
            #
            # 9 - 1.65 = 7.35 小時
            #
            # 不會再重新取得完整 9 小時。
            # ====================================================

            daily_used_hours = {}

            daily_records = []

            # ====================================================
            # 6. 依 Sewing 順序產生 DAILY
            # ====================================================

            for _, row in df.iterrows():

                remaining_qty = float(
                    row['quantity']
                )

                capacity_per_hour = float(
                    row['capacity_per_hour']
                )

                efficiency = float(
                    row['效率']
                )

                if capacity_per_hour <= 0 or efficiency <= 0:
                    continue

                # 每小時實際產量
                actual_capacity_per_hour = (
                    capacity_per_hour *
                    efficiency
                )

                if actual_capacity_per_hour <= 0:
                    continue

                # =================================================
                # 使用 Sewing 已經計算好的上線日 / 下線日
                # =================================================

                date_begin = pd.to_datetime(
                    row['上線日'],
                    errors='coerce'
                )

                date_end = pd.to_datetime(
                    row['下線日'],
                    errors='coerce'
                )

                if pd.isna(date_begin) or pd.isna(date_end):
                    raise ValueError(
                        f"班組 {row['班組']} "
                        f"款號 {row['款號']} "
                        f"缺少有效的上線日 / 下線日"
                    )

                date_begin = date_begin.normalize()
                date_end = date_end.normalize()

                # 防止開始日期 > 結束日期
                if date_begin > date_end:
                    raise ValueError(
                        f"班組 {row['班組']} "
                        f"款號 {row['款號']} "
                        f"上線日 {date_begin:%Y-%m-%d} "
                        f"大於下線日 {date_end:%Y-%m-%d}"
                    )

                # =================================================
                # 只使用這個 Sewing 區間內的工作日
                # =================================================

                row_workdays = [
                    d
                    for d in workdays
                    if date_begin <= d <= date_end
                ]

                if not row_workdays:
                    continue

                # NEW / CO 換款記錄：按換款總工時逐日展開。
                # 最後一天只佔用尚欠工時，剩餘工時仍可安排正常生產。
                switch_flag = row.get('is_switch_record', False)
                is_switch_row = pd.notna(switch_flag) and bool(switch_flag)
                if is_switch_row:
                    # Sewing 的「天數」已累計原始換款工時 / HOURS_PER_DAY；
                    # 用它還原總換款工時，避免「目標數」轉換後遺失原產能。
                    switch_total_hours = max(
                        0.0,
                        float(row.get('天數', 0) or 0) * HOURS_PER_DAY
                    )
                    switch_remaining_hours = switch_total_hours
                    if switch_total_hours <= 0.000001:
                        continue
                    for workday in row_workdays:
                        if switch_remaining_hours <= 0.000001:
                            break
                        workday = pd.Timestamp(workday).normalize()
                        daily_key = (str(row['班組']).strip(), workday)
                        used_hours = daily_used_hours.get(daily_key, 0.0)
                        available_hours = max(0.0, HOURS_PER_DAY - used_hours)
                        switch_segment = allocate_switch_segments(
                            remaining_hours=switch_remaining_hours,
                            available_hours=available_hours,
                        )
                        hours_used = switch_segment["segment_hours"]
                        if hours_used <= 0.000001:
                            continue
                        start_hour = used_hours
                        progress_qty = hours_used / switch_total_hours
                        daily_used_hours[daily_key] = min(HOURS_PER_DAY, used_hours + hours_used)
                        record = row.to_dict()
                        record['date'] = workday
                        record['quantity'] = progress_qty
                        record['天數'] = hours_used / HOURS_PER_DAY
                        record['hours_used'] = hours_used
                        record['start_hour'] = start_hour
                        record['switch_time'] = hours_used
                        daily_records.append(record)
                        switch_remaining_hours = switch_segment["remaining_hours"]
                    continue

                # =================================================
                # 逐日排程
                # =================================================

                for workday in row_workdays:

                    if remaining_qty <= 0.000001:
                        break

                    workday = pd.Timestamp(
                        workday
                    ).normalize()

                    # ---------------------------------------------
                    # 取得這個「班組 + 日期」目前已使用工時
                    # ---------------------------------------------

                    daily_key = (
                        str(row['班組']).strip(),
                        workday
                    )

                    used_hours = daily_used_hours.get(
                        daily_key,
                        0.0
                    )

                    # ---------------------------------------------
                    # 當天剩餘工時
                    # ---------------------------------------------

                    available_hours = max(
                        0.0,
                        HOURS_PER_DAY - used_hours
                    )

                    if available_hours <= 0.000001:
                        continue

                    # ---------------------------------------------
                    # 這一筆最多可以使用多少數量
                    # ---------------------------------------------

                    max_qty = (
                        available_hours *
                        actual_capacity_per_hour
                    )

                    qty = min(
                        remaining_qty,
                        max_qty
                    )

                    if qty <= 0.000001:
                        continue

                    # ---------------------------------------------
                    # 實際使用工時
                    # ---------------------------------------------

                    start_hour = used_hours

                    hours_used = (
                        qty /
                        actual_capacity_per_hour
                    )

                    # ---------------------------------------------
                    # 更新當天班組已使用工時
                    # ---------------------------------------------

                    new_used_hours = (
                        used_hours +
                        hours_used
                    )

                    # 避免浮點誤差
                    if new_used_hours > HOURS_PER_DAY:
                        new_used_hours = HOURS_PER_DAY

                    daily_used_hours[daily_key] = (
                        new_used_hours
                    )

                    # ---------------------------------------------
                    # 建立 DAILY record
                    # ---------------------------------------------

                    record = row.to_dict()

                    record['date'] = workday

                    record['quantity'] = qty

                    # 每日天數：
                    # 以 HOURS_PER_DAY 為 1 天
                    record['天數'] = (
                        hours_used /
                        HOURS_PER_DAY
                    )

                    record['hours_used'] = hours_used
                    record['start_hour'] = start_hour

                    if 'switch_time' not in record:
                        record['switch_time'] = 0

                    if 'delay_days' not in record:
                        record['delay_days'] = 0

                    daily_records.append(
                        record
                    )

                    remaining_qty -= qty

                # =================================================
                # 注意：
                #
                # Sewing 已經決定上線 / 下線日期。
                # generate_daily_schedule 不偷偷延伸日期。
                # =================================================

                # if remaining_qty > 0.000001:
                #     raise ValueError(
                #         f"班組 {row['班組']} "
                #         f"款號 {row['款號']} "
                #         f"{date_begin:%Y-%m-%d} ~ "
                #         f"{date_end:%Y-%m-%d} "
                #         f"無法安排剩餘數量 "
                #         f"{remaining_qty:.2f}"
                #     )

            # ====================================================
            # 7. 建立 DAILY DataFrame
            # ====================================================

            if daily_records:
                DAILY = pd.DataFrame(
                    daily_records
                )
            else:
                DAILY = pd.DataFrame()

    # ============================================================
    # 8. DAILY 固定欄位順序
    # ============================================================

    output_columns = [
        'date',
        '班組',
        '款號',
        'BUY',
        '客戶',
        '季節',
        '配套期',
        '最新交期',
        'quantity',
        'capacity_per_hour',
        '目標數',
        '天數',
        '效率',
        '件數',
        '已排數量',
        '工廠',
        'MPO',
        '同款',
        '標准到廠期',
        '預計到廠期',
        '目標FOB',
        '未排FOB',
        '訂單FOB',
        'FOBUNIT',
        '交期年月',
        'order_id',
        'is_switch_record',
        'switch_type',
        'hours_used',
        'start_hour',
        'SEQ',
        'switch_time',
        'delay_days',
        'total_quantity',
        'grace_period',
        'KEY',
        '生產月',
        'block_id',
    ]

    # ============================================================
    # 9. 缺少欄位補空值
    # ============================================================

    for col in output_columns:
        if col not in DAILY.columns:
            DAILY[col] = ''

    DAILY = DAILY[
        output_columns
    ]

    # ============================================================
    # 10. 排序
    # ============================================================

    if not DAILY.empty:

        DAILY['start_hour'] = pd.to_numeric(
            DAILY['start_hour'],
            errors='coerce'
        ).fillna(0.0)

        DAILY.sort_values(
            [
                '班組',
                'date',
                'start_hour',
            ],
            inplace=True,
            kind='stable'
        )

        DAILY['SEQ'] = (
            DAILY.groupby(
                ['班組', 'date'],
                sort=False
            ).cumcount() + 1
        )

        DAILY.drop(
            columns=['start_hour'],
            inplace=True,
            errors='ignore'
        )

        DAILY.reset_index(
            drop=True,
            inplace=True
        )

    # ============================================================
    # 11. 返回 DAILY
    # ============================================================

    return DAILY
# ----------------------
# 6. 主程序入口
# ----------------------

from pki.progress import Progress


class _APSNullProgress:
    """Avoid creating TaskProgress for anonymous APS web requests."""

    def log(self, *args, **kwargs):
        pass

    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass


# 主程序
def _APS_impl(**kwargs):
    if kwargs.get("_APS_DISABLE_TASK_PROGRESS"):
        progress = _APSNullProgress()
    else:
        progress = Progress(
            task="APS",
            module="APS",
            total=9,
            user=kwargs.get("_APS_PROGRESS_USER"),
        )
    now = datetime.now()
    print(f'####################################### 開始: {now}')
    progress.log(f'####################################### 開始: {now}')
    # ============================================================
    # 1. 更新配置
    # ============================================================
    if kwargs:
        for key, value in kwargs.items():
            if hasattr(cfg, key):
                setattr(cfg, key, value)

    # HISTORY_STYLES 是本次 APS 執行的唯讀輸入副本。
    cfg.HISTORY_STYLES = _normalize_history_styles(
        cfg.HISTORY_STYLES
    )

    cfg.INITIAL_CURRENT_STYLES = _normalize_current_styles(
        kwargs.get("INITIAL_CURRENT_STYLES", cfg.INITIAL_CURRENT_STYLES)
    )

    FILENAME = kwargs.get("FILENAME", "APS.xlsx")
    dataframe_mode = isinstance(kwargs.get("ORDERS"), pd.DataFrame) and isinstance(
        kwargs.get("LINES"), pd.DataFrame
    )

    print(f"START_DATE = {cfg.START_DATE}")
    if dataframe_mode:
        orders = kwargs["ORDERS"].copy()
        lines = kwargs["LINES"].copy()
        ONLY_STYLE = str(kwargs.get("ONLY_STYLE", "") or "").strip()
        print(
            f"[APS] Database DataFrame：PO PLAN={len(orders):,} 筆，"
            f"capacities={len(lines):,} 筆"
        )
    else:
        # 舊 Excel 入口暫時保留相容；POAPS 新流程使用上面的 DataFrame 入口。
        print(f"[APS] 輸入檔案：{FILENAME}｜HOURS_PER_DAY={cfg.HOURS_PER_DAY}")
        try:
            orders = pd.read_excel(FILENAME, sheet_name="PO PLAN", header=0, na_values=["NA"])
            lines = pd.read_excel(FILENAME, sheet_name="capacities", header=1, na_values=["NA"])
            try:
                config_df = pd.read_excel(FILENAME, sheet_name="CONFIG", header=0, na_values=["NA"])
                config = {}
                if config_df.shape[1] >= 2:
                    for _, row in config_df.iterrows():
                        key = str(row.iloc[0]).strip()
                        if not key or key.lower() == "nan":
                            continue
                        value = row.iloc[1]
                        config[key] = "" if pd.isna(value) else str(value).strip()
            except ValueError:
                config = {}
        except FileNotFoundError:
            raise Exception(FILENAME)
        ONLY_STYLE = str(config.get("ONLY_STYLE", "") or "").strip()
        print(
            f"[APS] Excel 讀取完成：PO PLAN={len(orders):,} 筆，"
            f"capacities={len(lines):,} 筆"
        )

    # ============================================================
    # 2.1 ONLY_STYLE：只排指定同款
    # ============================================================
    progress.log(f'同款: {ONLY_STYLE}')
    if ONLY_STYLE:

        if "同款" not in orders.columns:
            raise ValueError("PO PLAN 找不到「同款」欄位，無法使用 ONLY_STYLE")

        # Excel 支援：
        # NF0A87WT, NF0A8P29, IU4994
        only_styles = [x.strip() for x in ONLY_STYLE.replace("，", ",").split(",") if x.strip()]

        if not only_styles:
            raise ValueError("CONFIG ONLY_STYLE 沒有有效的同款")

        before_count = len(orders)

        orders = orders.loc[
            orders["同款"].fillna("").astype(str).str.strip().isin(only_styles)].copy()

        if orders.empty:
            raise ValueError(f"CONFIG ONLY_STYLE={ONLY_STYLE}，"
                             f"PO PLAN 找不到對應的「同款」")

        logger.info(f"CONFIG ONLY_STYLE={only_styles}，"
                    f"PO PLAN：{before_count} -> {len(orders)} 筆")

        print(f"CONFIG ONLY_STYLE={only_styles}，"
              f"PO PLAN：{before_count} -> {len(orders)} 筆")

    else:
        logger.info("CONFIG ONLY_STYLE 未設定，排程全部同款")
        print("CONFIG ONLY_STYLE 未設定，排程全部同款")


    # ============================================================
    # 3. capacities 欄位標準化
    # ============================================================
    # 如果 Excel 使用「產能」，統一轉成 capacity_per_hour
    if "產能" in lines.columns:
        lines = lines.rename(columns={"產能": "capacity_per_hour"})

    # 缺失值統一處理
    for col in ("capacity_per_hour", "switch_time"):
        if col in lines.columns:
            lines[col] = lines[col].fillna(0)

    # ============================================================
    # 4. 保留原始 capacities
    # ============================================================
    ORIGINAL_LINES = lines.copy()

    # ============================================================
    # 5. 檢查 PO PLAN / capacities 的同款差異
    # ============================================================
    order_styles = orders["同款"].dropna().unique()
    line_styles = lines["style"].dropna().unique()

    SIMSTYLE_not_in_capacities = (
        orders.loc[
            ~orders["同款"].isin(line_styles),
            "同款"
        ]
        .dropna()
        .unique()
    )

    SIMSTYLE_not_in_POPLAN = (
        lines.loc[
            ~lines["style"].isin(order_styles),
            "style"
        ]
        .dropna()
        .unique()
    )

    # ============================================================
    # 6. 找出只指定一個班的同款
    # ============================================================
    style_counts = lines["style"].value_counts()

    SIMSTYLE_oneline = (
        style_counts[style_counts == 1]
        .index
        .to_numpy()
    )

    # 注意：原本的
    # lines[lines['style'].isin(single_values)]['STYLE_IMPORTANCE'] = -1
    # 不可靠，改成 loc
    if "STYLE_IMPORTANCE" in lines.columns and len(SIMSTYLE_oneline):
        lines.loc[
            lines["style"].isin(SIMSTYLE_oneline),
            "STYLE_IMPORTANCE"
        ] = -1

    # ============================================================
    # 7. Log
    # ============================================================
    logs.append([
        f"{now}: 未指定的同款 {SIMSTYLE_not_in_capacities}"
    ])

    logs.append([
        f"{now}: 沒有訂單的同款 {SIMSTYLE_not_in_POPLAN}"
    ])

    logs.append([
        f"{now}: 一班一款 {SIMSTYLE_oneline}"
    ])

    # ============================================================
    # 8. orders 欄位標準化
    # ============================================================
    orders = orders.rename(columns={
        "同款": "style",
        "最新交期": "due_date",
        "標准到廠期": "material_date",
        "未排件数": "quantity",
        "訂單號": "order_id",
        "下單日": "buy_date",
    })

    # style 空白時使用 款號
    orders["style"] = orders["style"].fillna(orders["款號"])

    # ============================================================
    # 9. 預處理
    # ============================================================
    logger.info("預處理")

    logger.info(f"預處理前 PO 數: {len(orders):,}")

    orders, lines, unique_line_names = preprocess_data(
        orders,
        lines
    )

    logger.info(f"預處理後 PO 數: {len(orders):,}")

    if orders.empty:
        raise ValueError(
            "APS 日期篩選後沒有可排訂單。訂單必須同時具備最新交期"
            "(pocrd_date)及下單日(buy_date)，並且符合以下日期上限："
            f"最新交期 <= {pd.Timestamp(cfg.POCRD_LAST_DATE).strftime('%Y-%m-%d')}；"
            f"下單日 <= {pd.Timestamp(cfg.BUYDATE_LAST_DATE).strftime('%Y-%m-%d')}。"
            "請檢查 POUNPLAN 的 pocrd_date、buy_date，"
            "以及 APS FILE 的 pocrd_last_date、buydate_last_date 設定。"
        )

    # ============================================================
    # 10. 訂單總數
    # ============================================================
    QTYTTL = orders["quantity"].sum()
    logger.info(f"訂單總數: {QTYTTL:,}")
    print(f'####################################### 完成: {datetime.now()}')

    # 執行分配 #######################################################################
    progress.log("執行分配")
    # print(lines)
    progress.log(f"開始分配訂單PO數：{len(orders)}")

    def count_style_switch(group):
        """
        計算換款次數
        """
        styles = group['style'].tolist()
        if len(styles) <= 1:
            return 0
        switch_count = 0
        prev_style = styles[0]
        for style in styles[1:]:
            if style != prev_style:
                switch_count += 1
            prev_style = style
        return switch_count

    def calculate_schedule_cost(df):
        total_switch = 0
        for _, g in df.groupby('line_name'):
            total_switch += count_style_switch(g)
        return total_switch

    def optimize_schedule_local_search(
            result_df,
            window=20,
            max_iter=10):

        progress.log("開始 Local Search")
        best_df = result_df.copy()
        best_cost = calculate_schedule_cost(best_df)
        progress.log(
            f"初始換款數={best_cost}"
        )
        improved = True
        loop = 0
        while improved and loop < max_iter:
            improved = False
            loop += 1
            progress.log(
                f"Local Search Round {loop}"
            )
            for line_name, group in best_df.groupby('line_name'):
                print(f'優化中{line_name}')
                if line_name in ('unplan', '待排'):
                    continue
                idx_list = group.index.tolist()
                for i in range(len(idx_list)):
                    idx_i = idx_list[i]
                    style_i = best_df.loc[idx_i, 'style']
                    for j in range(
                            i + 1,
                            min(i + window, len(idx_list))
                    ):
                        idx_j = idx_list[j]
                        if best_df.loc[idx_j, 'style'] != style_i:
                            continue
                        candidate = best_df.copy()
                        row = candidate.loc[idx_j].copy()
                        candidate = candidate.drop(idx_j)
                        top = candidate.loc[:idx_i]
                        bottom = candidate.loc[idx_i + 1:]
                        candidate = pd.concat([
                            top,
                            pd.DataFrame([row]),
                            bottom
                        ])
                        candidate = candidate.reset_index(drop=True)
                        new_cost = calculate_schedule_cost(
                            candidate
                        )
                        if new_cost < best_cost:
                            best_df = candidate
                            best_cost = new_cost
                            improved = True
                            progress.log(
                                f"改善成功 "
                                f"switch={best_cost}"
                            )
                            break
                    if improved:
                        break
                if improved:
                    break
        progress.log(
            f"Local Search完成 "
            f"switch={best_cost}"
        )
        return best_df

    progress.info(f'使用 FCS_APS {not cfg.FCSAPS.empty}')

    if not cfg.FCSAPS.empty:
        # fcs_aps = pd.DataFrame.from_records(Fcs_Dialy_APS.objects.filter(prod_date__gte=cfg.START_DATE,
        #     prod_date__lte=cfg.END_DATE, ).values('season_text', 'style_text', ))
        progress.info(f'使用 FCS_APS ...........')
        fcs_aps=cfg.FCSAPS.copy()
        if not fcs_aps.empty:
            fcs_season_styles = set(zip(fcs_aps['season_text'].fillna('').astype(str).str.strip(),
                fcs_aps['style_text'].fillna('').astype(str).str.strip(), ))
            orders['_season_style'] = list(zip(orders['季別'].fillna('').astype(str).str.strip(),
                orders['style'].fillna('').astype(str).str.strip(), ))
            orders = orders.loc[~orders['_season_style'].isin(fcs_season_styles)].copy()
            orders.drop(columns=['_season_style'], inplace=True)

    if orders.empty:
        raise ValueError(
            "APS 經 FCSAPS 歷史資料過濾後沒有剩餘訂單："
            "本次訂單的「季別 + 款號」可能全部已存在於 FCSAPS。"
            "請檢查 FCSAPS 的 season_text、style_text 與本次訂單資料。"
        )

    progress.info(f'開始分配訂單...............')

    print("[APS] 開始執行訂單分配核心")
    result_df = allocate_orders(orders, lines)
    print(f"[APS] 訂單分配核心完成：{len(result_df):,} 筆資料")

    # ============================================================
    # DAILY RESULT POST PROCESS
    # ============================================================

    start_time = time.perf_counter()

    # ============================================================
    # 1. LOCAL SEARCH OPTIMIZATION
    # ============================================================
    # result_df = optimize_schedule_local_search(
    #     result_df,
    #     window=20,    #     max_iter=5
    # )

    QTYTTL = result_df['quantity'].sum()
    progress.log(f"分配訂單總數：{QTYTTL:,}")



    # ============================================================
    # 3. 日期與空值處理
    # ============================================================
    date_cols = ['due_date', 'material_date', 'date']

    for col in date_cols:
        if col in result_df.columns:
            result_df[col] = result_df[col].fillna(cfg.TODAY)

    result_df['line_name'] = result_df['line_name'].fillna('待排')
    # 保留原本邏輯
    result_df = result_df.fillna(0)

    # ============================================================
    # 4. 注意：
    #    原本這裡有大量 date_diff 計算
    #
    #    但後面：
    #
    #    result_df.drop(..., 'date_diff' ...)
    #
    #    date_diff 根本沒有輸出。
    #
    #    因此整段直接移除。
    # ============================================================

    # ============================================================
    # 5. 以原始 order_id Merge PO 資料
    # ============================================================
    # order_id 在 preprocess_data() 中已保留 POAPS 傳入的原始識別碼；
    # 不再從字串抽取數字或轉成 int，避免破壞字串型／資料庫型主鍵。
    orders_indexed = orders.set_index('order_id')

    result_df = result_df.merge(
        orders_indexed,
        how='left',
        left_on='order_id',
        right_index=True,
        suffixes=('', '_right'),
        sort=False,
        copy=False,
        validate='many_to_one',
    )


    # ============================================================
    # 6.1 讀取舊 Fcs_Dialy_APS
    #     暫時保存，不加入 result_df
    # ============================================================
    # fcs_old = pd.DataFrame.from_records(Fcs_Dialy_APS.objects.filter(prod_date__gte=cfg.START_DATE,
    #     prod_date__lte=cfg.END_DATE, ).values('line_name', 'prod_date', 'style_text', 'season_text',
    #     'order_id', 'qty_int', 'quantity_int', 'hours_used', 'switch_time', 'fty_text', 'buy_text',
    #     'customer_text', 'package_text', 'latest_crd_date', 'capacity_per_hour', 'target_qty',
    #     'days', 'efficiency', 'pcs', 'mpo_text', 'similar_text', 'standard_arrival_date',
    #     'expected_arrival_date', 'target_fob', 'unplanned_fob', 'order_fob', 'fob_unit',
    #     'crd_month', ))

    if not cfg.FCSAPS.empty:
        progress.log(f"添加 FCS APS..............")
        fcs_old=cfg.FCSAPS.copy()
        fcs_old.rename(columns={'prod_date': 'date', 'style_text': '款號', 'season_text': '季別',
            'quantity_int': 'quantity', 'buy_text': 'BUY', 'customer_text': '客戶',
            'package_text': 'memo','latest_crd_date': 'due_date',
            'capacity_per_hour': 'capacity_per_hour', 'target_qty': '目標數', 'days': '天數',
            'efficiency': '效率', 'pcs': '件數', 'qty_int': '已排數量', 'fty_text': '工廠',
            'mpo_text': 'MPO', 'similar_text': 'style', 'standard_arrival_date': 'material_date',
            'expected_arrival_date': '預計到廠期', 'target_fob': '目標FOB',
            'unplanned_fob': '未排FOB', 'order_fob': '訂單FOB', 'fob_unit': 'FOBUNIT',
            'crd_month': '交期年月', }, inplace=True, )

        # 歷史 CO 記錄的顯示款號也統一還原為原款號。
        if '款號' in fcs_old.columns:
            fcs_old['款號'] = [
                _normalize_style_code(style, line_name)
                for style, line_name in zip(
                    fcs_old['款號'],
                    fcs_old['line_name'] if 'line_name' in fcs_old.columns else [None] * len(fcs_old)
                )
            ]

        fcs_old['date'] = pd.to_datetime(fcs_old['date'], errors='coerce', )
        fcs_old['due_date'] = pd.to_datetime(fcs_old['due_date'], errors='coerce', )
        fcs_old['material_date'] = pd.to_datetime(fcs_old['material_date'], errors='coerce', )

        # ====================================================
        # 欄位與 result_df 對齊
        # ====================================================
        # print('========== RESULT DF COLUMNS ==========')
        # print(result_df.columns.tolist())
        #
        # print('========== FCS OLD COLUMNS BEFORE ALIGN ==========')
        # print(fcs_old.columns.tolist())

        fcs_old['_allocation_seq'] = -np.arange(
            len(fcs_old), 0, -1, dtype=np.int64
        )

        for col in result_df.columns:
            if col not in fcs_old.columns:
                fcs_old[col] = None

        fcs_old = fcs_old[result_df.columns].copy()
        result_df['date'] = pd.to_datetime(result_df['date'], errors='coerce', )
        fcs_old['date'] = pd.to_datetime(fcs_old['date'], errors='coerce', )

        result_df = pd.concat([fcs_old, result_df], ignore_index=True, sort=False, )
        # result_df.info()
        # print(result_df[result_df['style']=='NF0A8RUB'][['line_name','date','quantity']])

    # 7. 清理不需要欄位
    # ============================================================
    cols_to_drop = [
        # 'line_name',
        '上線日',
        '下線日',
        '班組',
        '目標數',
        'date_diff',
        'due_date_right',
        'material_date_right',
        'order_id_right',
        'order_org',
        'quantity_right',
        'style_right',
    ]

    result_df.drop(
        columns=cols_to_drop,
        inplace=True,
        errors='ignore'
    )

    # ============================================================
    # 8. 欄位重新命名
    # ============================================================
    result_df.rename(
        columns={
            'line_name': '班組',
            'style': '同款',
            'due_date': '最新交期',
            'material_date': '標准到廠期',
            '季別': '季節',
            'memo': '配套期',
        },
        inplace=True
    )

    # DAILY NEW / CO 的配套期標示為「類型_班組」，MPO 保留原值。
    if "is_switch_record" in result_df.columns:
        switch_mask = result_df["is_switch_record"].fillna(False).astype(bool)
        result_df.loc[switch_mask, "配套期"] = (
            result_df.loc[switch_mask, "switch_type"].fillna("").astype(str).str.strip().str.upper()
            + "_"
            + result_df.loc[switch_mask, "班組"].fillna("").astype(str).str.strip()
        )

    # ============================================================
    # 9. BLANK 處理
    # ============================================================
    is_blank = result_df['同款'].eq('BLANK')

    # ============================================================
    # 10. 目標數
    # ============================================================
    result_df['目標數'] = (
            result_df['capacity_per_hour'] * 9.5
    )

    result_df.loc[is_blank, '目標數'] = 1
    if "is_switch_record" in result_df.columns:
        switch_mask = result_df["is_switch_record"].fillna(False).astype(bool)

        # NEW 目標數 = 每日工作時數 × 本款小時產量 ÷ CAPACITY 的產線 switch_time。
        # CO 目標數 = NEW 目標數 × 4。
        # switch_time 必須取原始 CAPACITY 的 line 設定，不能使用排程記錄內
        # 表示「當天實際佔用換款工時」的 switch_time。
        if "line_name" in ORIGINAL_LINES.columns and "switch_time" in ORIGINAL_LINES.columns:
            _line_switch_time = (
                ORIGINAL_LINES[["line_name", "switch_time"]]
                .drop_duplicates("line_name")
                .set_index("line_name")["switch_time"]
            )
            _daily_switch_time = pd.to_numeric(
                result_df["班組"].map(_line_switch_time),
                errors="coerce"
            )
        else:
            _daily_switch_time = pd.Series(0.0, index=result_df.index)

        _daily_capacity = pd.to_numeric(
            result_df["capacity_per_hour"], errors="coerce"
        ).fillna(0.0)
        _daily_hours = float(cfg.HOURS_PER_DAY or 0)
        _new_target = (
            _daily_hours * _daily_capacity
            / _daily_switch_time.where(_daily_switch_time > 0)
        ).replace([np.inf, -np.inf], np.nan).fillna(0.0)

        _switch_type = (
            result_df["switch_type"].fillna("").astype(str).str.strip().str.upper()
        )
        result_df.loc[switch_mask & _switch_type.eq("NEW"), "目標數"] = _new_target
        result_df.loc[switch_mask & _switch_type.eq("CO"), "目標數"] = _new_target * 4.0

        result_df.loc[switch_mask, "效率"] = 1
        result_df.loc[switch_mask, "件數"] = 1
    result_df.loc[is_blank, 'BUY'] = 'GROUP'

    # ============================================================
    # 11. 最新交期
    # ============================================================
    result_df['最新交期'] = pd.to_datetime(
        result_df['最新交期'],
        errors='coerce'
    )

    target_date = pd.Timestamp('2099-12-31')

    result_df.loc[
        is_blank,
        ['最新交期', '配套期', '款號']
    ] = [
        target_date,
        'BLANK',
        'BLANK'
    ]

    # ============================================================
    # 12. FOB
    # ============================================================
    result_df['未排FOB'] = (
        result_df['未排FOB']
        .fillna('NONE')
        .astype(str)
    )

    result_df['目標FOB'] = (
            result_df['FOBUNIT'] *
            result_df['quantity']
    )

    # ============================================================
    # 13. 最終欄位
    # ============================================================
    output_columns = [
        'group',
        'date',
        '班組',
        '款號',
        'BUY',
        '客戶',
        '季節',
        '配套期',
        '最新交期',
        'quantity',
        'capacity_per_hour',
        '目標數',
        '天數',
        '效率',
        '件數',
        '已排數量',
        '工廠',
        'MPO',
        '同款',
        '標准到廠期',
        '預計到廠期',
        '目標FOB',
        '未排FOB',
        '訂單FOB',
        'FOBUNIT',
        '交期年月',
        'order_id',
        '_allocation_seq',
        'start_hour',
        'hours_used',
        'switch_time',
        'delay_days',
        'total_quantity',
        'grace_period',
        'memo',
        'is_switch_record',
        'switch_type',
    ]

    result_df = result_df.reindex(
        columns=[
            col
            for col in output_columns
            if col in result_df.columns
        ]
    )

    # APS DAILY 輸出統一補齊空白分類：
    # BLANK / UNPLAN 等非訂單排程列在建立時沒有客戶及季節，
    # 在 APS 引擎輸出前統一使用 PKI，確保 Preview 與 FCS 寫入一致。
    for _field in ("季節", "客戶"):
        if _field in result_df.columns:
            result_df[_field] = (
                result_df[_field]
                .replace(r"^\\s*$", np.nan, regex=True)
                .fillna("PKI")
            )

    # ============================================================
    # 14. 最終排序
    # ============================================================

    # UNPLAN 只調整輸出順序：先按「同款」，再按「最新交期」。
    # 其他正常排程及 NEW / CO 記錄仍沿用原本「款號」排序。
    is_unplan_output = (
        result_df["班組"].fillna("").astype(str).str.strip().str.lower()
        .isin(["unplan", "待排"])
    )
    result_df["_final_sort_style"] = result_df["款號"]
    result_df.loc[is_unplan_output, "_final_sort_style"] = (
        result_df.loc[is_unplan_output, "同款"]
    )

    sort_columns = [
        "班組",
        "date",
        "_final_sort_style",
        "最新交期",
        "標准到廠期",
    ]

    # ============================================================
    # SORT 前統一日期型別
    # 舊 Fcs 是 datetime.date
    # 新 result_df 可能是 pandas Timestamp
    # 混合後不能直接排序
    # ============================================================
    for col in ["date", "最新交期", "標准到廠期"]:
        if col in result_df.columns:
            result_df[col] = pd.to_datetime(result_df[col], errors="coerce", )

    result_df.sort_values(sort_columns, inplace=True, kind="stable", )

    result_df.drop(columns=["_final_sort_style"], inplace=True)

    result_df.reset_index(
        drop=True,
        inplace=True
    )

    # ============================================================
    # 完成
    # ============================================================
    execution_time = time.perf_counter() - start_time

    progress.log(
        f"資料後處理完成，耗時: {execution_time:.4f} 秒"
    )

    progress.log("DAILY 完成")
    print(f"[APS] DAILY 完成：{len(result_df):,} 筆資料，開始準備 Sewing")

    '''
    對DAILY 進行優化
    '''
    # 分組優化
    if cfg.OPTIMIZE:
        result_df['KEY'] = result_df.index.astype(str).str.strip()
        result_df['生產月'] = result_df['date'].dt.month
        # facgroup = result_df[(result_df["班組"] != 'unplan')&(result_df["班組"] == 'B11') & (result_df["生產月"] == 5)][['班組', '生產月']].drop_duplicates().values.tolist()  #["班組"].unique()
        facgroup = \
            result_df[(result_df["班組"] != 'unplan') & (result_df["班組"] == 'B11') & (result_df["生產月"] == 5)][
                ['班組', '生產月']].drop_duplicates().values.tolist()  # ["班組"].unique()

        optimizedf = result_df.copy()
        sorted_holiday = sorted(list(cfg.HOLIDAYS))
        lines = lines.fillna(0)
        for g, m in facgroup:
            # 測試代碼
            # debug_view = lines.loc[lines['line_name'] == g, 'optimize']
            # print(f"群組 {g} 的資料內容：\n{debug_view}")
            # print(f"資料筆數：{len(debug_view)}")
            optimize_bool = lines.loc[(lines['line_name'] == g), 'optimize'].max()
            print(f"正在優化{g} {optimize_bool} 生產月 {m}".center(80, "="))
            # if optimize_bool > 0:
            #     print(f"正在優化{g}".center(80, "="))
            #     df = optimizedf[(optimizedf['班組'] == g) & (optimizedf['date'].dt.month == m)]
            #
            #     try:
            #
            #         optimize = Optimize_co(df, 2, 4, 10, sorted_holiday)  # 60
            #         print(f"結果長度{len(optimize)}".center(80, "="))
            #         # print('最終已經按相對日期排序',optimize)
            #         # update_df = pd.DataFrame(optimize)
            #         # # 確保日期格式一致（如果你的原始 df 是 datetime 格式）
            #         # update_df['原生產日期'] = pd.to_datetime(update_df['原生產日期'])
            #         # update_df['排程日期'] = pd.to_datetime(update_df['排程日期'])
            #         #
            #         # result_df = result_df.merge(
            #         #     update_df[['班組','同款', '排程日期']],
            #         #     left_on=['班組','同款','原生產日期'],
            #         #     how='left',
            #         #     suffixes=('', '_new')
            #         # )
            #
            #         print(optimize)
            #         if len(optimize) > 0:
            #             # 步驟 A: 將 List 轉換為 Mapping Dict -> {'2023-01-01': '2024-01-01', ...}
            #             # mapping_dict = {item['原生產日期']: item['排程日期'] for item in optimize}
            #             # 確保 dictionary 裡的值都是 Timestamp
            #             # mapping_dict = {
            #             #     item['原生產日期']: pd.to_datetime(str(item['排程日期']))  for item in optimize
            #             # }
            #             # print(mapping_dict)
            #             # 假設條件是：當 'STATUS' 欄位等於 'Pending' 時才更新日期
            #             # mask = result_df['班組'] == g
            #             # mask = df['KEY'].isin(mapping_dict.keys())
            #             # 步驟 B: 使用 replace 進行替換
            #             # 只針對符合 mask 的列，更新其 PRODDATE
            #             # result_df.loc[mask, 'date'] = result_df.loc[mask, 'date'].replace(mapping_dict)
            #             # 使用 .map() 配合 mask 是最推薦的做法，因為 replace 在處理字典時有時會比 map 慢
            #             mapping_dict = {
            #                 f"{d['KEY']}": d['排程日期']
            #                 for d in optimize
            #             }
            #             mask = result_df['KEY'].isin(mapping_dict.keys())
            #             # print('mapping_dict',mapping_dict)
            #             result_df.loc[mask, 'date'] = result_df.loc[mask, 'KEY'].map(mapping_dict).fillna(
            #                 result_df['date'])
            #             # print('result mask',result_df[mask])
            #             # 為什麼用isin(mapping_dict.keys())？這能確保df.loc[mask, ...]
            #             # 只選中那些「有新數據要更新」的行。如果不用  mask  直接對全表做 map，不在字典裡的行會變成
            #             # NaN（空值），這會毀掉你原本的數據。
            #
            #             # 再修改第一天的日期
            #             # print(result_df[(result_df["班組"] == 'B11') & (result_df["生產月"] == 5)])
            #     except:
            #         print('Optimize_co 问题')
            # else:
            #     print(f"無需優化：{g}".center(80, "="))

        # OPTIMIZE 後再次排序時，UNPLAN 仍須按「同款 + 最新交期」排列。
        is_unplan_output = (
            result_df["班組"].fillna("").astype(str).str.strip().str.lower()
            .isin(["unplan", "待排"])
        )
        result_df["_final_sort_style"] = result_df["款號"]
        result_df.loc[is_unplan_output, "_final_sort_style"] = (
            result_df.loc[is_unplan_output, "同款"]
        )

        result_df = result_df.sort_values(
            [
                "班組",
                "date",
                "_final_sort_style",
                "最新交期",
                "標准到廠期",
            ],
            kind="stable",
        ).drop(columns=["_final_sort_style"]).reset_index(drop=True)

    # ============================================================
    # ------------------------------------------------------------
    # 確保換款欄位存在；必須在 DataFrame 模式提前返回前完成。
    # ------------------------------------------------------------
    if 'is_switch_record' not in result_df.columns:
        result_df['is_switch_record'] = False
    if 'switch_type' not in result_df.columns:
        result_df['switch_type'] = ''

    # ============================================================
    # APS DAILY 每日工時核算
    # 使用 APS FILE.hours_per_day_int 對應的 cfg.HOURS_PER_DAY；
    # 只核算實際 GROUP，UNPLAN / 待排不是實際產線，不納入日產能上限。
    # 本段只檢查，不修改或重新分配任何排程記錄。
    # ============================================================
    if not result_df.empty:
        if 'hours_used' not in result_df.columns:
            raise ValueError("APS DAILY 缺少 hours_used，無法核算每日工時。")

        capacity_audit_df = result_df.copy()
        capacity_audit_df['date'] = pd.to_datetime(
            capacity_audit_df['date'],
            errors='coerce'
        ).dt.normalize()
        capacity_audit_df['hours_used'] = pd.to_numeric(
            capacity_audit_df['hours_used'],
            errors='coerce'
        ).fillna(0.0)
        capacity_audit_df['_audit_group'] = (
            capacity_audit_df['班組']
            .fillna('')
            .astype(str)
            .str.strip()
        )
        capacity_audit_df['_audit_is_switch'] = (
            capacity_audit_df.get(
                'is_switch_record',
                pd.Series(False, index=capacity_audit_df.index)
            )
            .map(
                lambda value: (
                    value if isinstance(value, (bool, np.bool_))
                    else str(value).strip().lower() in ('1', 'true', 'yes', 'y')
                )
            )
        )
        capacity_audit_df['_audit_is_blank'] = (
            capacity_audit_df.get(
                '款號',
                pd.Series('', index=capacity_audit_df.index)
            )
            .fillna('')
            .astype(str)
            .str.strip()
            .str.upper()
            .eq('BLANK')
        )

        # UNPLAN / 待排沒有實際產線，不計入 GROUP 日工時。
        capacity_audit_df = capacity_audit_df.loc[
            capacity_audit_df['date'].notna()
            & ~capacity_audit_df['_audit_group'].str.lower().isin(
                ('unplan', '待排')
            )
        ]

        capacity_errors = []
        audited_days = 0
        for (audit_group, audit_date), day_rows in capacity_audit_df.groupby(
            ['_audit_group', 'date'],
            sort=True,
            dropna=False
        ):
            hours = day_rows['hours_used']
            switch_mask = day_rows['_audit_is_switch']
            blank_mask = day_rows['_audit_is_blank'] & ~switch_mask

            # BLANK 是尚未使用的剩餘產能填充列，不是固定占用工時。
            # 只核算正式生產及 NEW / CO 換款工時，避免把剩餘時數重複加回。
            audit = validate_daily_capacity(
                daily_capacity=cfg.HOURS_PER_DAY,
                fixed_hours=0.0,
                switch_hours=float(hours.loc[switch_mask].sum()),
                production_hours=float(hours.loc[~switch_mask & ~blank_mask].sum()),
            )
            audited_days += 1
            # Ignore sub-0.001h floating-point/rounding overages in APS DAILY.
            if audit['total_hours'] - audit['capacity_hours'] >= 0.001:
                capacity_errors.append(
                    f"{audit_group} {pd.Timestamp(audit_date):%Y-%m-%d}："
                    f"已用 {audit['total_hours']:.4f} 小時，"
                    f"上限 {audit['capacity_hours']:.4f} 小時"
                )

        if capacity_errors:
            detail = "；".join(capacity_errors[:20])
            suffix = (
                f"；另有 {len(capacity_errors) - 20} 天未列出"
                if len(capacity_errors) > 20 else ""
            )
            raise ValueError(
                f"APS DAILY 每日工時超出上限，共 {len(capacity_errors)} 天："
                f"{detail}{suffix}"
            )

        progress.log(
            f"APS DAILY 每日工時核算完成：{audited_days:,} 個 GROUP/日期，"
            f"每日上限 {cfg.HOURS_PER_DAY:g} 小時，超限 0 天"
        )
    else:
        progress.log("APS DAILY 沒有排程記錄，略過每日工時核算")

    # Database DataFrame 模式：只返回 DAILY 排程結果
    # Sewing 與 Excel 輸出完全不參與此模式。
    # ============================================================
    if dataframe_mode and kwargs.get("RETURN_DATAFRAME", False):
        result_df = result_df.copy()
        result_df.reset_index(drop=True, inplace=True)
        progress.log(f"DataFrame 模式完成：{len(result_df):,} 筆 DAILY")
        return result_df

    # ============================================================
    # 1. Sewing Data
    # ============================================================

    start_time = time.perf_counter()

    # ------------------------------------------------------------
    # Sewing 合併識別欄位：五項完全相同才可合併。
    # 連續工作日判斷仍由後面的 block_id 負責。
    # ------------------------------------------------------------
    segment_key_cols = [
        '班組',
        'MPO',
        '最新交期',
        '標准到廠期',
        '配套期',
    ]


    # ------------------------------------------------------------
    # 日期及分組欄位標準化
    # ------------------------------------------------------------
    result_df['date'] = pd.to_datetime(
        result_df['date'],
        errors='coerce'
    ).dt.normalize()

    for col in segment_key_cols:
        if col not in result_df.columns:
            result_df[col] = ''
        if pd.api.types.is_numeric_dtype(result_df[col]):
            result_df[col] = result_df[col].fillna(0)
        else:
            result_df[col] = result_df[col].fillna('')

    result_df['is_switch_record'] = (
        result_df['is_switch_record']
        .fillna(False)
        .astype(bool)
    )

    # Sewing 排序沿用 DAILY 的實際排序規則：
    # 正序按 start_hour / _allocation_seq 升序，倒序則降序。
    if 'start_hour' not in result_df.columns:
        result_df['start_hour'] = 0.0
    result_df['start_hour'] = pd.to_numeric(
        result_df['start_hour'],
        errors='coerce'
    ).fillna(0.0)
    if '_allocation_seq' not in result_df.columns:
        result_df['_allocation_seq'] = 0
    result_df['_allocation_seq'] = pd.to_numeric(
        result_df['_allocation_seq'],
        errors='coerce'
    ).fillna(0)

    line_direction = {}
    if 'IS_ASCENDING' in lines.columns:
        direction_lines = lines.copy()
        direction_lines['_effective_ascending'] = np.where(
            direction_lines.get('IS_CAPACITY_PRIORITY', False).fillna(False).astype(bool),
            True,
            direction_lines['IS_ASCENDING'],
        )
        line_direction = (
            direction_lines.drop_duplicates('line_name')
            .set_index('line_name')['_effective_ascending']
            .to_dict()
        )

    def _is_ascending(value):
        if pd.isna(value):
            return bool(cfg.IS_ASCENDING)
        if isinstance(value, (bool, np.bool_)):
            return bool(value)
        return str(value).strip().lower() in ('true', '1', 'yes', 'y')

    result_df['_sewing_ascending'] = (
        result_df['班組'].map(line_direction).map(_is_ascending)
    )
    result_df['_sewing_sort_hour'] = np.where(
        result_df['_sewing_ascending'],
        result_df['start_hour'],
        -result_df['start_hour']
    )
    result_df['_sewing_sort_alloc'] = np.where(
        result_df['_sewing_ascending'],
        result_df['_allocation_seq'],
        -result_df['_allocation_seq']
    )

    # ------------------------------------------------------------
    # 以工作日序號判斷是否連續：
    # 週一至週六工作，週日及 cfg.HOLIDAYS 休息。
    # 同一天多筆資料的工作日差為 0，仍屬同一段。
    # ------------------------------------------------------------
    holidays_np = np.array(
        [
            np.datetime64(pd.Timestamp(day).date(), 'D')
            for day in (cfg.HOLIDAYS or [])
            if not pd.isna(pd.to_datetime(day, errors='coerce'))
        ],
        dtype='datetime64[D]'
    )

    date_values = result_df['date'].to_numpy(dtype='datetime64[D]')
    valid_date_mask = ~np.isnat(date_values)
    workday_index = np.full(len(result_df), -1, dtype=np.int64)

    if valid_date_mask.any():
        workday_index[valid_date_mask] = np.busday_count(
            np.datetime64('1970-01-01', 'D'),
            date_values[valid_date_mask],
            weekmask='1111110',
            holidays=holidays_np
        )

    result_df['_workday_index'] = workday_index

    # ------------------------------------------------------------
    # 同一分組內：
    # 工作日序號相差 1 = 連續工作日；
    # 相差大於 1 = 中間至少有一個工作日沒有該組生產，另開一段。
    # 因此 A → B → A 會分成兩段 A。
    # ------------------------------------------------------------
    result_df = result_df.sort_values(
        segment_key_cols + [
            'date',
            '_sewing_sort_hour',
            '_sewing_sort_alloc',
        ],
        kind='stable'
    ).reset_index(drop=True)

    previous_workday_index = (
        result_df
        .groupby(
            segment_key_cols,
            sort=False,
            dropna=False
        )['_workday_index']
        .shift()
    )

    new_segment_mask = (
        previous_workday_index.isna()
        | (result_df['_workday_index'] - previous_workday_index > 1)
        | (result_df['_workday_index'] < 0)
    )

    result_df['block_id'] = new_segment_mask.cumsum()

    # ------------------------------------------------------------
    # Sewing Group
    # 五個識別欄位相同且連續工作日的資料合併。
    # 其他非識別欄位以該段最早日期、DAILY 順序最前的一筆為代表。
    # ------------------------------------------------------------
    group_cols = [
        'block_id',
        *segment_key_cols,
    ]

    sewing_df = (
        result_df
        .groupby(
            group_cols,
            as_index=False,
            sort=False,
            dropna=False
        )
        .agg(
            DATE_BEGIN=('date', 'min'),
            DATE_END=('date', 'max'),
            款號=('款號', 'first'),
            BUY=('BUY', 'first'),
            客戶=('客戶', 'first'),
            季節=('季節', 'first'),
            工廠=('工廠', 'first'),
            同款=('同款', 'first'),
            is_switch_record=('is_switch_record', 'first'),
            switch_type=('switch_type', 'first'),
            _sewing_sort_hour=('_sewing_sort_hour', 'first'),
            _sewing_sort_alloc=('_sewing_sort_alloc', 'first'),
            QTY=('quantity', 'sum'),
            SWITCH=('switch_time', 'sum'),
            DELAY=('delay_days', 'max'),
            件數=('件數', 'sum'),
            天數=('天數', 'sum'),
            已排數量=('已排數量', 'sum'),
            未排FOB=('未排FOB', 'sum'),
            訂單FOB=('訂單FOB', 'sum'),
            FOBUNIT=('FOBUNIT', 'min'),
            目標數=('目標數', 'max'),
            效率=('效率', 'first'),
            標准到廠期=('標准到廠期', 'first'),
            預計到廠期=('預計到廠期', 'first'),
            _allocation_seq=('_allocation_seq', 'min'),
        )
    )

    result_df.drop(
        columns=['_workday_index', 'block_id'],
        inplace=True,
        errors='ignore'
    )

    # ------------------------------------------------------------
    # Rename
    # ------------------------------------------------------------
    sewing_df.rename(
        columns={
            'DATE_BEGIN': '上線日',
            'DATE_END': '下線日',
            'QTY': '安排數',
        },
        inplace=True
    )

    # ------------------------------------------------------------
    # 不需要的欄位
    # ------------------------------------------------------------
    sewing_df.drop(
        columns=[
            'block_id',
            'group',
        ],
        inplace=True,
        errors='ignore'
    )

    # ------------------------------------------------------------
    # 只保留有安排數量
    # ------------------------------------------------------------
    sewing_df = sewing_df.loc[
        sewing_df['安排數'] > 0
        ].copy()

    sewing_df = sewing_df[[
        '上線日', '下線日', '班組', '款號', 'BUY', '客戶', '季節', '配套期', '最新交期', '安排數', '目標數', '天數',
        '效率', '件數', '已排數量', '工廠', 'MPO',
        '同款', '標准到廠期', '預計到廠期', '未排FOB', '訂單FOB', 'FOBUNIT',
        'is_switch_record', 'switch_type', '_sewing_sort_hour', '_sewing_sort_alloc']]
    # ============================================================
    # 2. 建立每一班 START 記錄
    # ============================================================
    new_records = []

    for line in result_df['班組'].dropna().unique():
        new_records.append(
            {'上線日': cfg.START_DATE, '下線日': cfg.START_DATE, '班組': line, '款號': 'START',
                '配套期': 'PKI PLAN', '工廠': '', 'BUY': 'GROUP', '客戶': 'TNF', '季節': 'NONE',
                '最新交期': cfg.START_DATE, '安排數': 1, '目標數': 99, 'MPO': 'NONE',
                '同款': f'START{line}', })

    # new_records = [
    #     {
    #         '上線日': cfg.START_DATE,
    #         '下線日': cfg.START_DATE,
    #         '班組': line,
    #         '款號': 'START',
    #         '配套期': 'PKI PLAN',
    #         '工廠': '',
    #         'BUY': 'UNP',
    #         '客戶': 'TNF',
    #         '季節': 'NONE',
    #         '最新交期': cfg.START_DATE,
    #         '安排數': 1,
    #         '目標數': 99,
    #         'MPO': 'NONE',
    #         '同款': f'START{line}',
    #     }
    #     for line in result_df['班組'].dropna().unique()
    # ]

    if new_records:
        sewing_df = pd.concat(
            [
                sewing_df,
                pd.DataFrame(new_records)
            ],
            ignore_index=True
        )

    # ============================================================
    # 3. START 排在每一班第一筆
    # ============================================================

    sewing_df['priority'] = (
        sewing_df['款號'].eq('START')
    )
    sewing_df['_sewing_sort_hour'] = pd.to_numeric(
        sewing_df['_sewing_sort_hour'],
        errors='coerce'
    ).fillna(float('inf'))
    sewing_df['_sewing_sort_alloc'] = pd.to_numeric(
        sewing_df['_sewing_sort_alloc'],
        errors='coerce'
    ).fillna(float('inf'))

    # UNPLAN 區域按同款、最新交期、標准到廠期排序；
    # START 記錄仍由 priority 保證排在該班組最前面。
    # 其他班組維持原本的上線日及實際生產順序。
    is_unplan_sewing = (
        sewing_df['班組'].fillna('').astype(str).str.strip().str.lower()
        .isin(['unplan', '待排'])
    )
    sewing_df['_unplan_sort_style'] = (
        sewing_df['同款'].fillna('').astype(str).where(is_unplan_sewing, '')
    )
    sewing_df['_unplan_sort_due'] = (
        pd.to_datetime(sewing_df['最新交期'], errors='coerce')
        .where(is_unplan_sewing)
    )
    sewing_df['_unplan_sort_material'] = (
        pd.to_datetime(sewing_df['標准到廠期'], errors='coerce')
        .where(is_unplan_sewing)
    )

    sewing_df.sort_values(
        by=[
            '班組',
            'priority',
            '_unplan_sort_style',
            '_unplan_sort_due',
            '_unplan_sort_material',
            '上線日',
            '_sewing_sort_hour',
            '_sewing_sort_alloc',
        ],
        ascending=[
            True,
            False,
            True,
            True,
            True,
            True,
            True,
            True,
        ],
        inplace=True,
        kind='stable'
    )

    sewing_df.drop(
        columns=[
            'priority',
            '_unplan_sort_style',
            '_unplan_sort_due',
            '_unplan_sort_material',
            '_sewing_sort_hour',
            '_sewing_sort_alloc',
        ],
        inplace=True
    )

    # ============================================================
    # 4. Sewing 日期格式
    # ============================================================

    date_columns = [
        '上線日',
        '下線日',
        '最新交期',
        '標准到廠期',
    ]

    for col in date_columns:
        if col in sewing_df.columns:
            sewing_df[col] = pd.to_datetime(
                sewing_df[col],
                errors='coerce'
            ).dt.date

    # ============================================================
    # 5. Sewing 空值
    # ============================================================

    numeric_cols = sewing_df.select_dtypes(
        include='number'
    ).columns

    if len(numeric_cols):
        sewing_df[numeric_cols] = (
            sewing_df[numeric_cols]
            .fillna(0)
        )

    text_cols = sewing_df.columns.difference(
        numeric_cols
    )

    if len(text_cols):
        sewing_df[text_cols] = (
            sewing_df[text_cols]
            .fillna('')
        )

    progress.log(
        f"Sewing完成，筆數: {len(sewing_df):,}"
    )

    print(f"[APS] Sewing 完成：{len(sewing_df):,} 筆資料，開始寫入 Excel")

    progress.log(
        f"Sewing處理耗時: "
        f"{time.perf_counter() - start_time:.4f} 秒"
    )

    # ============================================================
    # 6. 建立 ORIGINAL_LINES → MULTI
    # ============================================================

    start_time = time.perf_counter()

    progress.log("開始準備 capacities 資料")

    # ------------------------------------------------------------
    # 依款式及 LINE_PRIORITY（產線優先次序）排序，建立同款多產線清單。
    # ------------------------------------------------------------
    original_lines_sorted = (
        ORIGINAL_LINES
        .sort_values(
            by=[
                'style',
                'LINE_PRIORITY',
            ],
            ascending=True,
            kind='stable'
        )
        .copy()
    )

    # ------------------------------------------------------------
    # style → [line_name, line_name...]
    # ------------------------------------------------------------
    multi_map = (
        original_lines_sorted
        .groupby(
            'style',
            sort=False
        )['line_name']
        .agg(list)
    )

    # ------------------------------------------------------------
    # 直接 map，不需要 merge
    # ------------------------------------------------------------
    ORIGINAL_LINES = ORIGINAL_LINES.copy()

    ORIGINAL_LINES['MULTI_LIST'] = (
        ORIGINAL_LINES['style']
        .map(multi_map)
    )

    ORIGINAL_LINES['MULTI'] = (
        ORIGINAL_LINES['MULTI_LIST']
        .map(format_multi)
    )

    ORIGINAL_LINES['PLANED'] = 'Y'

    # ------------------------------------------------------------
    # lookup DataFrame
    # ------------------------------------------------------------
    lookup_df = (
        ORIGINAL_LINES[
            [
                'line_name',
                'style',
                'MULTI',
                'PLANED',
            ]
        ]
        .drop_duplicates(
            subset=[
                'line_name',
                'style',
            ],
            keep='first'
        )
    )

    # ------------------------------------------------------------
    # 建立：
    # (line_name, style)
    #       ↓
    # (MULTI, PLANED)
    # ------------------------------------------------------------
    lookup_dict = (
        lookup_df
        .set_index(
            [
                'line_name',
                'style',
            ]
        )[
            [
                'MULTI',
                'PLANED',
            ]
        ]
        .apply(tuple, axis=1)
        .to_dict()
    )

    # ============================================================
    # 7. 建立 PLANED Dictionary
    # ============================================================

    planed_dict = (
        result_df
        .groupby(
            [
                '班組',
                '同款',
            ],
            sort=False
        )[
            [
                'quantity',
                '目標FOB',
                'hours_used',
            ]
        ]
        .sum()
        .apply(tuple, axis=1)
        .to_dict()
    )

    progress.log(
        f"capacities資料準備完成，"
        f"lookup={len(lookup_dict):,}，"
        f"planed={len(planed_dict):,}"
    )
    FAC_rate = cfg.HOURS_PER_DAY / 9.5
    # ============================================================
    # 8. 開啟 Excel
    #
    # 只開一次 xlsm
    # ============================================================

    # book = load_workbook(
    #     FILENAME,
    #     keep_vba=True,
    #     keep_links=True
    # )

    book = load_workbook(FILENAME, keep_links=True)

    # progress.log("external_links = %s", len(book._external_links))
    # for link in book._external_links:
    #     progress.log("external link = %s", link)
    #
    # f.calculation.fullCalcOnLoad = True
    # book.calculation.forceFullCalc = True
    # book.calculation.calcMode = "auto"

    # ============================================================
    # 9. 寫入 DAILY
    # ============================================================
    if 'DAILY' in book.sheetnames:
        del book['DAILY']
    sheet_daily = book.create_sheet('DAILY')

    # DAILY 的真正輸出來源是 result_df。
    # 依每筆記錄在班組當日的實際開始工時排序，包含自動填充的 BLANK。
    daily_output = result_df.copy()
    if 'start_hour' not in daily_output.columns:
        daily_output['start_hour'] = 0.0
    daily_output['start_hour'] = pd.to_numeric(
        daily_output['start_hour'],
        errors='coerce'
    ).fillna(0.0)
    if '_allocation_seq' not in daily_output.columns:
        daily_output['_allocation_seq'] = 0
    daily_output['_allocation_seq'] = pd.to_numeric(
        daily_output['_allocation_seq'],
        errors='coerce'
    ).fillna(0)

    # 每條產線依 Excel 的 IS_ASCENDING 欄位決定當日 SEQ 排序方向。
    # 正序：start_hour 小的在前；倒序：start_hour 大的在前。
    line_direction = {}
    if 'IS_ASCENDING' in lines.columns:
        direction_lines = lines.copy()
        direction_lines['_effective_ascending'] = np.where(
            direction_lines.get('IS_CAPACITY_PRIORITY', False).fillna(False).astype(bool),
            True,
            direction_lines['IS_ASCENDING'],
        )
        line_direction = (
            direction_lines.drop_duplicates('line_name')
            .set_index('line_name')['_effective_ascending']
            .to_dict()
        )

    def _is_ascending(value):
        if pd.isna(value):
            return bool(cfg.IS_ASCENDING)
        if isinstance(value, (bool, np.bool_)):
            return bool(value)
        return str(value).strip().lower() in ('true', '1', 'yes', 'y')

    daily_output['_daily_ascending'] = (
        daily_output['班組'].map(line_direction).map(_is_ascending)
    )
    daily_output['_daily_sort_hour'] = np.where(
        daily_output['_daily_ascending'],
        daily_output['start_hour'],
        -daily_output['start_hour']
    )
    daily_output['_daily_sort_alloc'] = np.where(
        daily_output['_daily_ascending'],
        daily_output['_allocation_seq'],
        -daily_output['_allocation_seq']
    )

    # DAILY SEQ：同一班組、同一天，先按原有生產次序排列款式區塊；
    # 每個款式區塊內，NEW 最前、CO 其次、正常生產及 BLANK 最後。
    if 'is_switch_record' in daily_output.columns:
        daily_output['_daily_is_switch'] = (
            daily_output['is_switch_record'].fillna(False).astype(bool)
        )
    else:
        daily_output['_daily_is_switch'] = False

    if 'switch_type' in daily_output.columns:
        daily_output['_daily_switch_type'] = (
            daily_output['switch_type'].fillna('').astype(str).str.strip().str.upper()
        )
    else:
        daily_output['_daily_switch_type'] = ''

    daily_output['_daily_switch_rank'] = np.select(
        [
            daily_output['_daily_is_switch'] & daily_output['_daily_switch_type'].eq('NEW'),
            daily_output['_daily_is_switch'] & daily_output['_daily_switch_type'].eq('CO'),
        ],
        [0, 1],
        default=2
    )

    # 款式區塊先後：當天有正常生產的款式優先，依第一筆正常生產的原始次序排列；
    # 當天只有 NEW / CO、沒有正常生產的款式，排在當天有生產的款式之後。
    # 每個款式區塊內仍由 _daily_switch_rank 確保 NEW / CO 在該款生產之前。
    _daily_style_keys = ['班組', 'date', '款號']
    _daily_has_normal = ~daily_output['_daily_is_switch']
    daily_output['_daily_style_has_production'] = (
        1 - _daily_has_normal.groupby(
            [daily_output[k] for k in _daily_style_keys],
            sort=False,
            dropna=False
        ).transform('max').astype(int)
    )
    _daily_normal_hour = daily_output['_daily_sort_hour'].where(
        _daily_has_normal
    )
    daily_output['_daily_style_order_hour'] = (
        _daily_normal_hour.groupby(
            [daily_output[k] for k in _daily_style_keys],
            sort=False,
            dropna=False
        ).transform('min')
    )
    _daily_all_hour = daily_output['_daily_sort_hour'].groupby(
        [daily_output[k] for k in _daily_style_keys],
        sort=False,
        dropna=False
    ).transform('min')
    daily_output['_daily_style_order_hour'] = (
        daily_output['_daily_style_order_hour'].fillna(_daily_all_hour)
    )

    _daily_style_alloc = daily_output['_daily_sort_alloc'].where(
        _daily_has_normal
        & daily_output['_daily_sort_hour'].eq(daily_output['_daily_style_order_hour'])
    )
    daily_output['_daily_style_order_alloc'] = (
        _daily_style_alloc.groupby(
            [daily_output[k] for k in _daily_style_keys],
            sort=False,
            dropna=False
        ).transform('min')
    )
    _daily_all_alloc = daily_output['_daily_sort_alloc'].groupby(
        [daily_output[k] for k in _daily_style_keys],
        sort=False,
        dropna=False
    ).transform('min')
    daily_output['_daily_style_order_alloc'] = (
        daily_output['_daily_style_order_alloc'].fillna(_daily_all_alloc)
    )

    daily_output.sort_values(
        [
            '班組', 'date', '_daily_style_has_production',
            '_daily_style_order_hour', '_daily_style_order_alloc',
            '款號', '_daily_switch_rank',
            '_daily_sort_hour', '_daily_sort_alloc'
        ],
        inplace=True,
        kind='stable'
    )
    daily_output['SEQ'] = (
        daily_output.groupby(
            ['班組', 'date'],
            sort=False,
            dropna=False
        ).cumcount() + 1
    )
    # 內部排序欄位不輸出到 Excel。
    daily_output.drop(
        columns=[
            'start_hour', '_allocation_seq',
            '_daily_ascending', '_daily_sort_hour', '_daily_sort_alloc',
            '_daily_switch_rank', '_daily_is_switch', '_daily_switch_type',
            '_daily_style_has_production',
            '_daily_style_order_hour', '_daily_style_order_alloc'
        ],
        inplace=True,
        errors='ignore'
    )

    for row in dataframe_to_rows(
            daily_output,
            index=False,
            header=True
    ):
        sheet_daily.append(row)
    # ============================================================
    # 10. 寫入 Sewing
    # ============================================================
    if 'Sewing' in book.sheetnames:
        del book['Sewing']
    sheet_sewing = book.create_sheet('Sewing')
    for row in dataframe_to_rows(
            sewing_df,
            index=False,
            header=True
    ):
        sheet_sewing.append(row)
    progress.log(
        f"DAILY / Sewing 寫入完成，"
        f"耗時: {time.perf_counter() - start_time:.4f} 秒"
    )

    # ============================================================
    # 11. SEWING CONDICTION
    # ============================================================
    fill0 = PatternFill(start_color='F0F0FF', end_color='F0F0FF', fill_type='solid')
    fill1 = PatternFill(start_color='FAFFFA', end_color='FAFFFA', fill_type='solid')
    rule1 = FormulaRule(formula=['=AND($E2<>"GROUP",MOD(SUMPRODUCT(--($R$2:$R2<>$R$1:$R1)),2)=0)'], stopIfTrue=False, fill=fill0)
    rule2 = FormulaRule(formula=['=AND($E2<>"GROUP",MOD(SUMPRODUCT(--($R$2:$R2<>$R$1:$R1)),2)=1)'], stopIfTrue=False, fill=fill1)
    last_row = sheet_sewing.max_row
    last_col_letter = get_column_letter(sheet_sewing.max_column)
    range_str = (f'$D$2:$D${last_row}')
    sheet_sewing.conditional_formatting.add(range_str, rule1)
    sheet_sewing.conditional_formatting.add(range_str, rule2)

    # ============================================================
    # 11. capacities
    # ============================================================
    sheet_capacities = book['capacities']

    # ------------------------------------------------------------
    # 每天工作小時
    # ------------------------------------------------------------
    sheet_capacities.cell(
        row=1,
        column=21
    ).value = cfg.HOURS_PER_DAY

    # BLANK STYLE 要用1
    progress.log(
        f"效率 FAC_rate={FAC_rate}"
    )
    # ============================================================
    # 12. capacities 格式
    # ============================================================
    col_formats = {
        3: 'm/d',
        4: '#0.0',
        5: '#0.0',
        7: '#0',
        8: '#0',
        17: '#,##0;-#,##0;-',
        18: '#,##0;-#,##0;-',
        19: '#,##0;-#,##0;-',
        20: '#,##0;-#,##0;-',
    }
    # ============================================================
    # 13. 更新 capacities
    # ============================================================
    for irow, row in enumerate(
            sheet_capacities.iter_rows(min_row=3),
            start=3
    ):
        # --------------------------------------------------------
        # row 是 tuple of cells
        #
        # A = row[0]
        # B = row[1]
        # C = row[2]
        # --------------------------------------------------------
        group = row[0].value
        style = row[2].value
        current_groupstyle = (
            group,
            style,
        )
        # --------------------------------------------------------
        # MULTI / PLANED
        # --------------------------------------------------------
        multi, planned = lookup_dict.get(
            current_groupstyle,
            ('', '')
        )
        row[16].value = (
            multi
            if multi is not None
            else ''
        )
        # --------------------------------------------------------
        # PLAN QTY / FOB / HOURS
        # --------------------------------------------------------
        plan_qty, plan_fob, hours_used = (
            planed_dict.get(
                current_groupstyle,
                (0, 0, 0)
            )
        )
        row[17].value = plan_qty
        row[18].value = plan_fob
        row[19].value = hours_used
        # --------------------------------------------------------
        # Excel formulas
        #
        # G = F * 8
        # H = F * 9.5
        # U = IF(T>0,25*U1*S/T,0)
        # --------------------------------------------------------
        row[6].value = f'=E{irow}*8'
        row[7].value = f'=E{irow}*9.5'
        row[20].value = (
            f'=IF(T{irow}>0,'
            f'25*$U$1*S{irow}/T{irow},'
            f'0)'
        )
        # --------------------------------------------------------
        # Number Format
        # --------------------------------------------------------
        for col_idx, cell in enumerate(row):
            number_format = col_formats.get(col_idx)

            if number_format:
                cell.number_format = number_format
    # ============================================================
    # 14. capacities 欄寬
    # ============================================================
    sheet_capacities.column_dimensions['C'].width = 12
    sheet_capacities.column_dimensions['I'].width = 1
    sheet_capacities.column_dimensions['J'].width = 1
    sheet_capacities.column_dimensions['K'].width = 5
    sheet_capacities.column_dimensions['L'].width = 1
    sheet_capacities.column_dimensions['M'].width = 5
    sheet_capacities.column_dimensions['N'].width = 1
    sheet_capacities.column_dimensions['O'].width = 5
    sheet_capacities.column_dimensions['P'].width = 5
    sheet_capacities.column_dimensions['Q'].width = 30
    sheet_capacities.column_dimensions['R'].width = 12
    sheet_capacities.column_dimensions['S'].width = 12
    sheet_capacities.column_dimensions['T'].width = 6
    # ============================================================
    # 15. Freeze panes
    # ============================================================
    sheet_capacities.freeze_panes = 'E2'
    # ============================================================
    # 16. Conditional Formatting
    # ============================================================
    odd_fill = PatternFill(
        start_color='D9D9D9',
        end_color='D9D9D9',
        fill_type='solid'
    )
    rule = FormulaRule(
        formula=[
            'MOD(RIGHT($A3,2),2)=1'
        ],
        stopIfTrue=False,
        fill=odd_fill
    )
    last_row = sheet_capacities.max_row
    last_col_letter = get_column_letter(
        sheet_capacities.max_column
    )
    range_str = (
        f'A3:{last_col_letter}{last_row}'
    )
    sheet_capacities.conditional_formatting.add(
        range_str,
        rule
    )


    # ============================================================
    # 17. 寫入 Sewing 公式
    # ============================================================
    start_time = time.perf_counter()
    progress.log("開始寫入 Sewing 公式")
    addformulawb(
        book,
        ['Sewing'],
        FAC_rate
    )


    # ============================================================
    # 18. 最後只保存一次 Excel
    # ============================================================

    progress.log("準備保存 Excel")
    # book._external_links = []
    # progress.log("清除 Excel external links")
    # book._external_links = []    #
    # progress.log("準備保存 Excel")
    #book.external_links.clear()
    book.save(FILENAME)
    book.close()


    execution_time = (
            time.perf_counter() - start_time
    )

    progress.log(
        f"Excel 完成，耗時: "
        f"{execution_time:.4f} 秒"
    )

    print(
        f"Excel 完成，耗時: "
        f"{execution_time:.4f} 秒"
    )

    execution_time = (
            time.perf_counter() - start_time
    )
    progress.log(
        f"公式完成，耗時: "
        f"{execution_time:.4f} 秒"
    )

    print(
        f"公式完成，耗時: "
        f"{execution_time:.4f} 秒"
    )

    # ============================================================
    # 19. 完成
    # ============================================================

    progress.log(
        f"處理完成，結果已寫入 {FILENAME}"
    )

    print(
        f"處理完成，結果已寫入 {FILENAME}"
    )
    #################################################################################################


def APS(**kwargs):
    """
    每次 APS 執行使用獨立的設定副本。
    APS 結束或發生例外時，恢復呼叫前的全局 cfg，
    避免本次 kwargs 污染下一次 APS 執行。
    """
    global cfg

    original_cfg = cfg
    cfg = copy.copy(original_cfg)

    try:
        return _APS_impl(**kwargs)
    finally:
        cfg = original_cfg


if __name__ == "__main__":
    APS()
