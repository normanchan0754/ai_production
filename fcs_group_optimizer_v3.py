from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta

from django.apps import apps
from django.core.exceptions import ValidationError

from .poaps_common import (
    allocate_switch_segments,
    calculate_switch_hours,
    get_order_schedule_window,
    get_working_calendar,
    load_line_history_state,
    load_line_settings,
    validate_daily_capacity,
)


def _date(value, label):
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValidationError(f"{label}必須是 YYYY-MM-DD 日期。")


def _hours(row):
    value = float(row.get("hours_used") or 0)
    if value > 0:
        return value
    rate = float(row.get("capacity_per_hour") or 0)
    qty = float(row.get("qty_int") or 0)
    return qty / rate if rate > 0 else 0.0


def _workday(day, holidays):
    return day.weekday() < 6 and day not in holidays


def build_fcs_group_optimize_v3_preview(
    *, factory, group, style, date_from, date_to, locked_only=False,
    aps_file_id="", objective="CRD"
):
    """
    CRD-near PO scheduler (preview only). V3 is independent from V2.
    It delays PO starts until their estimated latest-start date.
    No database writes are performed.
    """
    factory = str(factory or "").strip()
    group = str(group or "").strip()
    style_filter = str(style or "").strip()
    objective = str(objective or "CRD").strip().upper()
    if objective not in {"CRD", "MIN_SWITCH"}:
        raise ValidationError("V3 優化目標無效。")
    if not factory or not group or group.upper() == "UNPLAN":
        raise ValidationError("缺少有效的工廠或 GROUP。")

    start = _date(date_from, "生產日期起")
    end = _date(date_to, "生產日期止")
    if end < start:
        raise ValidationError("生產日期止不可早於生產日期起。")

    APSFile = apps.get_model("pki", "APS_File")
    aps = APSFile.objects.filter(pk=aps_file_id, fty_text=factory).first() if aps_file_id else None
    if aps is None:
        raise ValidationError("找不到目前工廠對應的 APS FILE。")
    calendar = get_working_calendar(
        start_date=start, end_date=end, aps_file=aps
    )
    capacity = calendar["daily_hours"]
    pre_lead = max(0, int(aps.pre_leadtime_int or 0))

    FcsDaily = apps.get_model("pki", "Fcs_Dialy")
    rows = list(FcsDaily.objects.filter(
        fty_text=factory, group_text=group, prod_date__range=(start, end)
    ).order_by("prod_date", "sequence", "id").values(
        "id", "fty_text", "group_text", "style_text", "Similar_text",
        "buy_text", "mpo_text", "prod_date", "pocrd_date", "sequence",
        "qty_int", "dailyqty_int", "order_id", "locked_bool",
        "standard_arrival_date", "latest_crd_date", "hours_used",
        "capacity_per_hour", "is_switch_record", "switch_type", "switch_time",
    ))

    if not rows:
        raise ValidationError("目前 FILTER 範圍沒有 FCS DAILY 記錄。")

    history_state = load_line_history_state(
        factory=factory,
        group=group,
        before_date=start,
    )
    seen_styles = set(history_state["history_styles"])
    current_style = history_state["current_style"]

    line_settings = load_line_settings(factory=factory, line_name=group)
    available_dates = {
        similar: setting["style_available_date"]
        for similar, setting in line_settings.items()
        if setting["style_available_date"] is not None
    }

    StyleSetting = apps.get_model("ai_production", "StyleSchedulingSetting")
    style_locks = {
        str(item["Similar_text"] or "").strip(): bool(item["locked_bool"])
        for item in StyleSetting.objects.filter(fty_text=factory).values("Similar_text", "locked_bool")
    }

    # Recover material dates using the same order_id key as POAPS.
    POUNPLAN = apps.get_model("ai_production", "POUNPLAN")
    material_by_order = {}
    for po in POUNPLAN.objects.filter(fty_text=factory).values(
        "fty_text", "mpo_text", "pocrd_date", "style_text", "season_text", "buy_text", "Material_date"
    ):
        due = po.get("pocrd_date")
        due_key = due.strftime("%Y%m%d") if due else ""
        key = "|".join(str(value or "").strip() for value in (
            po.get("fty_text"), po.get("mpo_text"), due_key,
            po.get("style_text"), po.get("season_text"), po.get("buy_text"),
        ))
        material = po.get("Material_date")
        if material and (key not in material_by_order or material < material_by_order[key]):
            material_by_order[key] = material

    for row in rows:
        if not row.get("standard_arrival_date"):
            row["standard_arrival_date"] = material_by_order.get(str(row.get("order_id") or "").strip())

    holidays = calendar["holidays"]
    days = calendar["workdays"]
    day_index = {day: index for index, day in enumerate(days)}

    def is_blank(row):
        return str(row.get("style_text") or "").strip().upper() in {"", "BLANK"}

    def matches_style(row):
        return not style_filter or style_filter.casefold() in str(row.get("style_text") or "").casefold()

    fixed_loads = defaultdict(float)
    fixed_styles = defaultdict(set)
    original_loads = defaultdict(float)
    demand = []
    capacity_audit = []
    fixed_ids = set()
    switch_rows = []
    for row in rows:
        day = row["prod_date"]
        if day is None or is_blank(row):
            continue
        h = _hours(row)
        original_loads[day] += h
        similar = str(row.get("Similar_text") or "").strip()
        fixed = (
            bool(row.get("locked_bool"))
            or bool(style_locks.get(similar, False))
            or not matches_style(row)
            or (locked_only and not bool(row.get("locked_bool")))
        )
        if row.get("is_switch_record"):
            switch_rows.append(row)

            # NEW / CO 也必須遵守目前 STYLE FILTER。
            # LOCK、STYLE LOCK、FILTER 範圍外的換款記錄全部保留。
            fixed = (
                bool(row.get("locked_bool"))
                or bool(style_locks.get(similar, False))
                or not matches_style(row)
                or (locked_only and not bool(row.get("locked_bool")))
            )
        if fixed:
            fixed_ids.add(row["id"])
            fixed_loads[day] += h
            capacity_audit.append({
                "date": day.isoformat(),
                "category": "FIXED_SWITCH" if row.get("is_switch_record") else "FIXED_PO",
                "id": row["id"],
                "style": row.get("style_text") or "",
                "similar": similar,
                "mpo": row.get("mpo_text") or "",
                "order_id": row.get("order_id") or "",
                "qty": round(float(row.get("qty_int") or 0), 4),
                "hours": round(h, 4),
                "reason": (
                    "LOCK" if row.get("locked_bool") else
                    "LINE_STYLE_LOCK" if style_locks.get(similar, False) else
                    "STYLE_FILTER_OUTSIDE" if not matches_style(row) else
                    "LOCKED_ONLY_FILTER" if locked_only else
                    "FIXED_SWITCH_RECORD"
                ),
            })
            if not row.get("is_switch_record") and similar:
                fixed_styles[day].add(similar)
            continue
        if row.get("is_switch_record"):
            continue

        qty = float(row.get("qty_int") or 0)
        if qty <= 0 or h <= 0 or not similar:
            fixed_ids.add(row["id"])
            fixed_loads[day] += h
            capacity_audit.append({
                "date": day.isoformat(), "category": "FIXED_PO",
                "id": row["id"], "style": row.get("style_text") or "",
                "similar": similar, "mpo": row.get("mpo_text") or "",
                "order_id": row.get("order_id") or "",
                "qty": round(qty, 4), "hours": round(h, 4),
                "reason": "MISSING_QTY_HOURS_OR_SIMILAR",
            })
            continue
        material = row.get("standard_arrival_date")
        available = available_dates.get(similar)
        crd = row.get("latest_crd_date") or row.get("pocrd_date")
        if not material or not available or not crd:
            fixed_ids.add(row["id"])
            fixed_loads[day] += h
            capacity_audit.append({
                "date": day.isoformat(), "category": "FIXED_PO",
                "id": row["id"], "style": row.get("style_text") or "",
                "similar": similar, "mpo": row.get("mpo_text") or "",
                "order_id": row.get("order_id") or "",
                "qty": round(qty, 4), "hours": round(h, 4),
                "reason": "MISSING_MATERIAL_AVAILABLE_OR_CRD",
            })
            continue
        schedule_window = get_order_schedule_window(
            window_start=start,
            window_end=end,
            material_date=material,
            pre_lead_days=pre_lead,
            style_available_date=available,
            crd_date=crd,
        )
        release = schedule_window["earliest_date"]
        deadline = schedule_window["latest_date"]
        if release > deadline:
            fixed_ids.add(row["id"])
            fixed_loads[day] += h
            capacity_audit.append({
                "date": day.isoformat(), "category": "FIXED_PO",
                "id": row["id"], "style": row.get("style_text") or "",
                "similar": similar, "mpo": row.get("mpo_text") or "",
                "order_id": row.get("order_id") or "",
                "qty": round(qty, 4), "hours": round(h, 4),
                "reason": "RELEASE_AFTER_DEADLINE",
            })
            continue
        # 估算 PO 最遲開工日：把生產工時及首次換款工時折算為工作日，
        # 從 CRD deadline 倒數；實際排程仍會逐日核算每日產能及換款。
        is_new_estimate = similar not in seen_styles
        estimated_switch = (
            calculate_switch_hours(
                similar=similar,
                is_new=is_new_estimate,
                line_settings=line_settings,
            )
            if current_style != similar else 0.0
        )
        required_days = max(1, int((h + estimated_switch + capacity - 1e-9) // capacity))
        # CRD 可能落在星期日或 Holiday；倒數時使用 CRD 前最後一個工作日。
        deadline_index = max(
            (index for workday, index in day_index.items() if workday <= deadline),
            default=0,
        )
        latest_start_index = max(0, deadline_index - required_days + 1)
        latest_start = max(release, days[latest_start_index]) if days else release
        demand.append({
            "row": row, "similar": similar, "qty_left": qty, "hours_left": h,
            "hours_per_qty": h / qty, "release": release, "deadline": deadline,
            "material_release": schedule_window["material_release_date"],
            "material_date": material, "available_date": available,
            "original_date": day, "latest_start": latest_start,
        })

    # 同一 PO 可能分散在多筆 FCS_DAILY 原始日期記錄。
    # V3 以整張 PO 的總工時反推最遲開工日，避免只按單筆記錄估算而過早開工。
    po_groups = defaultdict(list)
    for item in demand:
        po_key = (
            item["similar"],
            str(item["row"].get("order_id") or "").strip()
            or f"ROW:{item['row']['id']}",
        )
        po_groups[po_key].append(item)

    for po_items in po_groups.values():
        po_hours = sum(item["hours_left"] for item in po_items)
        po_release = max(item["release"] for item in po_items)
        po_deadline = min(item["deadline"] for item in po_items)
        po_similar = po_items[0]["similar"]
        po_is_new = po_similar not in seen_styles
        po_switch = (
            calculate_switch_hours(
                similar=po_similar,
                is_new=po_is_new,
                line_settings=line_settings,
            )
            if current_style != po_similar else 0.0
        )

        # 由 CRD 向前倒數，使用每天扣除固定／LOCK 工時後的真實剩餘產能。
        # 假日已不在 days 內；材料及 STYLE 放行日期則共同限制最早可排日。
        feasible_days = [
            workday for workday in days
            if po_release <= workday <= po_deadline
        ]
        required_hours = po_hours + po_switch
        accumulated_capacity = 0.0
        po_latest_start = feasible_days[0] if feasible_days else po_release
        found_capacity_window = False
        for workday in reversed(feasible_days):
            free_hours = max(
                0.0, capacity - fixed_loads.get(workday, 0.0)
            )
            accumulated_capacity += free_hours
            po_latest_start = workday
            if accumulated_capacity + 1e-7 >= required_hours:
                found_capacity_window = True
                break

        for item in po_items:
            item["po_total_hours"] = po_hours
            item["po_switch_hours_estimate"] = po_switch
            item["latest_start"] = po_latest_start
            item["latest_start_capacity_feasible"] = found_capacity_window

    # NEW / CO 換款工時統一由 poaps_common 計算。
    def switch_hours(similar, is_new):
        return calculate_switch_hours(
            similar=similar,
            is_new=is_new,
            line_settings=line_settings,
        )

    # V3 normally schedules one movable style per date. A second style may use
    # a same-day gap only when its complete changeover and at least one whole PO fit.
    remaining = list(demand)
    batches = []
    switch_events = []
    pending_switch = None
    warnings = []
    daily_rows = []
    transitions = 0
    total_switch_hours = 0.0
    idle_gap_audit = []
    for day in days:
        occupied = fixed_loads.get(day, 0.0)
        if occupied > capacity + 1e-6:
            daily_rows.append({
                "date": day.isoformat(), "fixed_hours": round(occupied, 2),
                "switch_hours": 0.0, "production_hours": 0.0,
                "total_hours": round(occupied, 2), "capacity_hours": capacity,
                "over_capacity": True, "similar": "",
            })
            continue

        fixed_today = fixed_styles.get(day, set())
        if len(fixed_today) == 1:
            # A locked/style-locked PO determines the line state for this date.
            current_style = next(iter(fixed_today))
            seen_styles.add(current_style)
        elif len(fixed_today) > 1:
            warnings.append(
                f"{day.isoformat()}：固定排程同日包含多個 Similar_text，V2 不會再插入其他款式。"
            )
            daily_rows.append({
                "date": day.isoformat(), "fixed_hours": round(occupied, 2),
                "switch_hours": 0.0, "production_hours": 0.0,
                "total_hours": round(occupied, 2), "capacity_hours": capacity,
                "over_capacity": occupied > capacity + 1e-6, "similar": "",
            })
            continue
        candidates = []
        blocked_by_switch = []
        available_capacity_today = max(0.0, capacity - occupied)

        def switch_finish_day(target_style, required_hours):
            accumulated = 0.0
            for check_day in days[days.index(day):]:
                locked_styles = fixed_styles.get(check_day, set())
                if len(locked_styles) > 1:
                    break
                if locked_styles and target_style not in locked_styles:
                    break
                free_hours = max(0.0, capacity - fixed_loads.get(check_day, 0.0))
                if free_hours <= 1e-7:
                    break
                accumulated += free_hours
                # Keep positive capacity on the completion day for production.
                if accumulated > required_hours + 1e-7:
                    return check_day
            return None

        if pending_switch:
            similar = pending_switch["to_style"]
            eligible = [
                item for item in remaining
                if item["similar"] == similar and item["hours_left"] > 1e-7
                and item["release"] <= day <= item["deadline"]
            ]
            if eligible:
                due = min(item["deadline"] for item in eligible)
                release = min(item["release"] for item in eligible)
                backlog_hours = sum(item["hours_left"] for item in eligible)
                selected = (
                    1, 0 if pending_switch["is_new"] else 1,
                    due, -backlog_hours, release, pending_switch["total_hours"],
                    similar, eligible, True, pending_switch["is_new"],
                )
            else:
                selected = None
                warnings.append(
                    f"{day.isoformat()}：跨日換款 {similar} 尚未完成，但當日已沒有可排 PO。"
                )
        else:
            for similar in {item["similar"] for item in remaining if item["hours_left"] > 1e-7}:
                eligible = [item for item in remaining if item["similar"] == similar
                            and item["hours_left"] > 1e-7
                            and item["release"] <= day <= item["deadline"]]
                if not eligible:
                    continue

                due = min(item["deadline"] for item in eligible)
                release = min(item["release"] for item in eligible)
                backlog_hours = sum(item["hours_left"] for item in eligible)
                # latest_start 只作緊急程度參考，不再排除尚未到期的 PO。

                # 先處理已到最遲開工日的需求，再按 CRD；
                # 同等緊急程度下才優先延續現有款式及降低換款成本。
                switch_needed = current_style != similar
                is_new = similar not in seen_styles
                sh = switch_hours(similar, is_new) if switch_needed else 0.0

                if fixed_today and similar not in fixed_today:
                    continue

                finish_day = day
                if switch_needed:
                    finish_day = switch_finish_day(similar, sh)
                    if finish_day is None or not any(
                        item["deadline"] >= finish_day for item in eligible
                    ):
                        blocked_by_switch.append((similar, sh))
                        continue

                candidates.append((
                    0 if similar == current_style else 1,
                    0 if similar in seen_styles else 1,
                    due, -backlog_hours, release, sh, similar, eligible,
                    switch_needed, is_new,
                ))

            if objective == "MIN_SWITCH":
                def switch_objective_key(candidate):
                    urgent = any(day >= item["latest_start"] for item in candidate[7])
                    return (
                        0 if urgent else 1,
                        candidate[2] if urgent else date.max,
                        candidate[0], candidate[1], candidate[5],
                        candidate[2], candidate[3], candidate[4], candidate[6],
                    )
                candidates.sort(key=switch_objective_key)
            else:
                candidates.sort(key=lambda x: (
                    0 if any(day >= item["latest_start"] for item in x[7]) else 1,
                    x[2], x[0], x[1], x[5], x[3], x[4], x[6],
                ))
            selected = candidates[0] if candidates else None

        if selected is None and blocked_by_switch:
            blocked_text = "、".join(
                f"{similar}（{hours:.2f}h）" for similar, hours in blocked_by_switch
            )
            warnings.append(
                f"{day.isoformat()}：候選款式在連續可用工作日內無法完成換款並保留生產工時，無可行款式可排：{blocked_text}。"
            )
        production_hours = 0.0
        day_switch_hours = 0.0
        selected_style = ""
        if selected:
            _, _, _, _, _, sh, selected_style, eligible, switch_needed, is_new = selected
            available_capacity = max(0.0, capacity - occupied)

            if switch_needed and pending_switch is None:
                pending_switch = {
                    "from_style": current_style or "",
                    "to_style": selected_style,
                    "switch_type": "NEW" if is_new else "CO",
                    "is_new": is_new,
                    "total_hours": sh,
                    "remaining_hours": sh,
                    "transition_id": f"{day.isoformat()}-{selected_style}-{('NEW' if is_new else 'CO')}",
                }
                transitions += 1

            if pending_switch:
                if pending_switch["to_style"] != selected_style:
                    raise ValidationError("跨日換款狀態與當日選擇款式不一致。")
                segment = allocate_switch_segments(
                    remaining_hours=pending_switch["remaining_hours"],
                    available_hours=available_capacity,
                )
                segment_hours = segment["segment_hours"]
                if segment_hours > 1e-7:
                    day_switch_hours = segment_hours
                    available_capacity -= segment_hours
                    pending_switch["remaining_hours"] = segment["remaining_hours"]
                    total_switch_hours += segment_hours
                    switch_events.append({
                        "date": day.isoformat(),
                        "from_style": pending_switch["from_style"],
                        "to_style": selected_style,
                        "switch_type": pending_switch["switch_type"],
                        "hours": round(segment_hours, 4),
                        "transition_id": pending_switch["transition_id"],
                        "switch_complete": segment["switch_complete"],
                    })
                    capacity_audit.append({
                        "date": day.isoformat(),
                        "category": pending_switch["switch_type"],
                        "id": "", "style": selected_style,
                        "similar": selected_style, "mpo": "NEW／CO",
                        "order_id": "", "qty": 0,
                        "hours": round(segment_hours, 4),
                        "reason": "GENERATED_SWITCH_EVENT",
                    })

                if not segment["switch_complete"]:
                    # 換款未完成：當日不可生產目標款式，下一工作日繼續。
                    selected = None
                else:
                    current_style = selected_style
                    seen_styles.add(selected_style)
                    pending_switch = None

            if selected:
                # 先按整張 PO 分組及排序，避免逐筆 FCS_DAILY 記錄交錯排產。
                po_groups_today = defaultdict(list)
                for item in eligible:
                    po_id = str(item["row"].get("order_id") or "").strip()
                    po_key = po_id or f"ROW:{item['row']['id']}"
                    po_groups_today[po_key].append(item)

                ordered_po_groups = sorted(
                    po_groups_today.values(),
                    key=lambda po_items: (
                        min(x["deadline"] for x in po_items),
                        min(x["release"] for x in po_items),
                        min(x["original_date"] for x in po_items),
                        str(po_items[0]["row"].get("order_id") or ""),
                    ),
                )

                for po_items in ordered_po_groups:
                    if available_capacity <= 1e-7:
                        break

                    po_hours_left = sum(x["hours_left"] for x in po_items)
                    if po_hours_left <= 1e-7:
                        continue

                    # PO 可在今日剩餘工時內完成，就整張完成後才處理下一張。
                    if po_hours_left <= available_capacity + 1e-7:
                        target_po_hours = po_hours_left
                    # 只有整張 PO 大於每日總產能，才允許跨日拆分。
                    elif po_hours_left > capacity + 1e-7:
                        target_po_hours = available_capacity
                    else:
                        # PO 本身一天做得完，只是今日剩餘工時不足：留待下一工作日。
                        continue

                    for item in sorted(
                        po_items,
                        key=lambda x: (
                            x["original_date"],
                            int(x["row"].get("sequence") or 0),
                            int(x["row"]["id"]),
                        ),
                    ):
                        if target_po_hours <= 1e-7 or available_capacity <= 1e-7:
                            break

                        piece_hours = min(
                            item["hours_left"], target_po_hours, available_capacity
                        )
                        piece_qty = min(
                            item["qty_left"], piece_hours / item["hours_per_qty"]
                        )
                        if piece_hours >= item["hours_left"] - 1e-7:
                            piece_qty = item["qty_left"]
                        piece_hours = piece_qty * item["hours_per_qty"]
                        if piece_qty <= 1e-8 or piece_hours <= 1e-8:
                            continue

                        batch = {
                            "id": item["row"]["id"], "similar": selected_style,
                            "style": item["row"].get("style_text") or "",
                            "mpo": item["row"].get("mpo_text") or "",
                            "order_id": item["row"].get("order_id") or "",
                            "date": day.isoformat(), "qty": round(piece_qty, 4),
                            "hours": round(piece_hours, 4),
                            "from_date": item["original_date"].isoformat(),
                            "split": piece_qty < float(item["row"].get("qty_int") or 0) - 1e-6,
                        }
                        batches.append(batch)
                        capacity_audit.append({
                            "date": day.isoformat(), "category": "PRODUCTION",
                            "id": batch["id"], "style": batch["style"],
                            "similar": selected_style, "mpo": batch["mpo"],
                            "order_id": batch["order_id"], "qty": batch["qty"],
                            "hours": batch["hours"],
                            "reason": "OPTIMIZED_BATCH",
                        })
                        item["qty_left"] = max(0.0, item["qty_left"] - piece_qty)
                        item["hours_left"] = max(0.0, item["hours_left"] - piece_hours)
                        if item["qty_left"] <= 1e-5 or item["hours_left"] <= 1e-5:
                            item["qty_left"] = 0.0
                            item["hours_left"] = 0.0
                        available_capacity -= piece_hours
                        production_hours += piece_hours
                        target_po_hours -= piece_hours
                if production_hours > 0:
                    current_style = selected_style
                    seen_styles.add(selected_style)

                # Use a sufficiently large residual gap for one additional
                # Similar. Never start a changeover that spans another day here,
                # and never split a PO just to fill the gap.
                if production_hours > 0 and pending_switch is None and not fixed_today:
                    gap_candidates = []
                    for similar in {item["similar"] for item in remaining
                                    if item["hours_left"] > 1e-7
                                    and item["similar"] != selected_style}:
                        gap_eligible = [item for item in remaining
                                        if item["similar"] == similar
                                        and item["hours_left"] > 1e-7
                                        and item["release"] <= day <= item["deadline"]]
                        if not gap_eligible:
                            continue
                        gap_is_new = similar not in seen_styles
                        gap_switch_hours = switch_hours(similar, gap_is_new)
                        gap_capacity = max(0.0, capacity - occupied - day_switch_hours - production_hours)
                        if (gap_switch_hours <= 1e-7
                                or gap_switch_hours >= gap_capacity - 1e-7
                                or switch_finish_day(similar, gap_switch_hours) != day):
                            continue
                        eligible_item_ids = {id(item) for item in gap_eligible}
                        all_po_groups = defaultdict(list)
                        for item in remaining:
                            if item["hours_left"] <= 1e-7:
                                continue
                            po_id = str(item["row"].get("order_id") or "").strip()
                            all_po_groups[po_id or f"ROW:{item['row']['id']}"].append(item)
                        po_groups = {
                            po_key: po_items
                            for po_key, po_items in all_po_groups.items()
                            if all(id(item) in eligible_item_ids
                                   and item["similar"] == similar
                                   for item in po_items)
                        }
                        whole_po_hours = [sum(x["hours_left"] for x in po_items)
                                          for po_items in po_groups.values()]
                        if not any(hours <= gap_capacity - gap_switch_hours + 1e-7
                                   for hours in whole_po_hours):
                            continue
                        gap_candidates.append((
                            0 if any(day >= item["latest_start"] for item in gap_eligible) else 1,
                            min(item["deadline"] for item in gap_eligible),
                            gap_switch_hours, similar, gap_eligible, gap_is_new,
                            po_groups,
                        ))

                    if gap_candidates:
                        gap_candidates.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
                        _, _, gap_switch_hours, gap_style, gap_eligible, gap_is_new, gap_groups = gap_candidates[0]
                        gap_hours = max(0.0, capacity - occupied - day_switch_hours - production_hours)
                        gap_transition_id = f"{day.isoformat()}-{gap_style}-{'NEW' if gap_is_new else 'CO'}"
                        transitions += 1
                        day_switch_hours += gap_switch_hours
                        total_switch_hours += gap_switch_hours
                        gap_hours -= gap_switch_hours
                        switch_events.append({
                            "date": day.isoformat(), "from_style": selected_style,
                            "to_style": gap_style,
                            "switch_type": "NEW" if gap_is_new else "CO",
                            "hours": round(gap_switch_hours, 4),
                            "transition_id": gap_transition_id,
                            "switch_complete": True,
                        })
                        capacity_audit.append({
                            "date": day.isoformat(),
                            "category": "NEW" if gap_is_new else "CO",
                            "id": "", "style": gap_style, "similar": gap_style,
                            "mpo": "NEW／CO", "order_id": "", "qty": 0,
                            "hours": round(gap_switch_hours, 4),
                            "reason": "GENERATED_SWITCH_EVENT",
                        })
                        ordered_gap_groups = sorted(
                            gap_groups.values(),
                            key=lambda po_items: (
                                min(x["deadline"] for x in po_items),
                                min(x["release"] for x in po_items),
                                min(x["original_date"] for x in po_items),
                                str(po_items[0]["row"].get("order_id") or ""),
                            ),
                        )
                        for po_items in ordered_gap_groups:
                            po_hours_left = sum(x["hours_left"] for x in po_items)
                            if po_hours_left <= 1e-7 or po_hours_left > gap_hours + 1e-7:
                                continue
                            target_po_hours = po_hours_left
                            for item in sorted(
                                po_items,
                                key=lambda x: (x["original_date"],
                                               int(x["row"].get("sequence") or 0),
                                               int(x["row"]["id"])),
                            ):
                                if target_po_hours <= 1e-7:
                                    break
                                piece_hours = min(item["hours_left"], target_po_hours)
                                piece_qty = min(item["qty_left"], piece_hours / item["hours_per_qty"])
                                if piece_hours >= item["hours_left"] - 1e-7:
                                    piece_qty = item["qty_left"]
                                piece_hours = piece_qty * item["hours_per_qty"]
                                if piece_qty <= 1e-8 or piece_hours <= 1e-8:
                                    continue
                                batch = {
                                    "id": item["row"]["id"], "similar": gap_style,
                                    "style": item["row"].get("style_text") or "",
                                    "mpo": item["row"].get("mpo_text") or "",
                                    "order_id": item["row"].get("order_id") or "",
                                    "date": day.isoformat(), "qty": round(piece_qty, 4),
                                    "hours": round(piece_hours, 4),
                                    "from_date": item["original_date"].isoformat(),
                                    "split": piece_qty < float(item["row"].get("qty_int") or 0) - 1e-6,
                                }
                                batches.append(batch)
                                capacity_audit.append({
                                    "date": day.isoformat(), "category": "PRODUCTION",
                                    "id": batch["id"], "style": batch["style"],
                                    "similar": gap_style, "mpo": batch["mpo"],
                                    "order_id": batch["order_id"], "qty": batch["qty"],
                                    "hours": batch["hours"], "reason": "OPTIMIZED_BATCH",
                                })
                                item["qty_left"] = max(0.0, item["qty_left"] - piece_qty)
                                item["hours_left"] = max(0.0, item["hours_left"] - piece_hours)
                                if item["qty_left"] <= 1e-5 or item["hours_left"] <= 1e-5:
                                    item["qty_left"] = 0.0
                                    item["hours_left"] = 0.0
                                gap_hours -= piece_hours
                                production_hours += piece_hours
                                target_po_hours -= piece_hours
                        current_style = gap_style
                        seen_styles.add(gap_style)
                        selected_style = f"{selected_style}, {gap_style}"

        capacity_check = validate_daily_capacity(
            daily_capacity=capacity,
            fixed_hours=occupied,
            switch_hours=day_switch_hours,
            production_hours=production_hours,
        )
        total = capacity_check["total_hours"]
        daily_rows.append({
            "date": day.isoformat(), "fixed_hours": round(occupied, 2),
            "switch_hours": round(day_switch_hours, 2),
            "production_hours": round(production_hours, 2),
            "total_hours": round(total, 2), "capacity_hours": capacity,
            "over_capacity": capacity_check["over_capacity"],
            "similar": selected_style if production_hours else "",
        })

        # Audit fully idle workdays against the PO backlog as it existed on that date.
        if total <= 1e-6:
            active = [item for item in remaining if item["qty_left"] > 1e-5]
            if not active:
                idle_gap_audit.append({
                    "date": day.isoformat(), "style": "", "similar": "", "mpo": "",
                    "qty_remaining": 0, "material_date": "", "material_release": "",
                    "available_date": "", "deadline": "",
                    "reason": "當日沒有尚未完成的可移動 PO",
                })
            else:
                for item in active:
                    if day < item["material_release"]:
                        reason = "材料到廠期 + APS 上線前置天數未滿"
                    elif day < item["available_date"]:
                        reason = "LINE STYLE 尚未到可生產日期"
                    elif day > item["deadline"]:
                        reason = "已超過 CRD"
                    else:
                        blocked = next(
                            (hours for similar, hours in blocked_by_switch
                             if similar == item["similar"]), None
                        )
                        reason = (
                            f"換款工時 {blocked:.2f}h 無法在連續可用工作日內完成"
                            if blocked is not None else
                            "日期條件符合，但當日優化器選擇其他款式／單款日規則"
                        )
                    idle_gap_audit.append({
                        "date": day.isoformat(),
                        "style": item["row"].get("style_text") or "",
                        "similar": item["similar"],
                        "mpo": item["row"].get("mpo_text") or "",
                        "qty_remaining": round(item["qty_left"], 4),
                        "material_date": item["material_date"].isoformat()
                            if item["material_date"] else "",
                        "material_release": item["material_release"].isoformat(),
                        "available_date": item["available_date"].isoformat(),
                        "deadline": item["deadline"].isoformat(),
                        "reason": reason,
                    })

    unallocated = []
    for item in remaining:
        if item["hours_left"] > 1e-5:
            unallocated.append({
                "id": item["row"]["id"], "similar": item["similar"],
                "mpo": item["row"].get("mpo_text") or "",
                "qty_remaining": round(item["qty_left"], 4),
                "hours_remaining": round(item["hours_left"], 4),
                "release": item["release"].isoformat(),
                "deadline": item["deadline"].isoformat(),
                "reason": "日期範圍內沒有足夠可用產能或未能在 CRD 前完成",
            })

    # Keep the existing APS_CONFIRM plan as a feasible incumbent. The greedy
    # CRD-near pass may miss a valid complete arrangement because it commits to
    # one Similar at a time. If the source plan itself respects this calendar,
    # each PO's release/CRD window, and daily capacity, use it instead of
    # returning a worse plan with unallocated orders.
    baseline_fallback_used = False
    baseline_switch_events = []
    if unallocated:
        baseline_dates_valid = all(
            item["original_date"] in day_index
            and item["release"] <= item["original_date"] <= item["deadline"]
            for item in demand
        ) and all(day in day_index for day in original_loads)
        baseline_po_crd_valid = all(
            all(item["original_date"] <= min(po_item["deadline"] for po_item in po_items)
                for item in po_items)
            for po_items in po_groups.values()
        )
        baseline_capacity_valid = all(
            hours <= capacity + 1e-6 for hours in original_loads.values()
        )
        demand_similars = {item["similar"] for item in demand}
        baseline_switch_rows = [
            row for row in switch_rows if row["id"] not in fixed_ids
        ]
        baseline_switches_valid = all(
            str(row.get("Similar_text") or row.get("style_text") or "").strip()
            in demand_similars
            and str(row.get("switch_type") or "CO").strip().upper() in {"NEW", "CO"}
            and row["prod_date"] in day_index
            for row in baseline_switch_rows
        )

        if (baseline_dates_valid and baseline_po_crd_valid
                and baseline_capacity_valid and baseline_switches_valid):
            batches = []
            baseline_hours_by_day = defaultdict(float)
            baseline_similars_by_day = defaultdict(set)
            for item in demand:
                row = item["row"]
                day = item["original_date"]
                qty = float(row.get("qty_int") or 0)
                hours = qty * item["hours_per_qty"]
                batches.append({
                    "id": row["id"], "similar": item["similar"],
                    "style": row.get("style_text") or "",
                    "mpo": row.get("mpo_text") or "",
                    "order_id": row.get("order_id") or "",
                    "date": day.isoformat(), "qty": round(qty, 4),
                    "hours": round(hours, 4),
                    "from_date": day.isoformat(), "split": False,
                })
                baseline_hours_by_day[day] += hours
                baseline_similars_by_day[day].add(item["similar"])
                item["qty_left"] = 0.0
                item["hours_left"] = 0.0

            switch_events = []
            for row in baseline_switch_rows:
                day = row["prod_date"]
                similar = str(row.get("Similar_text") or row.get("style_text") or "").strip()
                switch_type = str(row.get("switch_type") or "CO").strip().upper()
                hours = _hours(row)
                event = {
                    "date": day.isoformat(), "from_style": "",
                    "to_style": similar, "switch_type": switch_type,
                    # Preserve the original switch-record precision. Rounding it
                    # here before combining it with full-precision PO hours can
                    # create a small artificial capacity overrun in the fallback.
                    "hours": hours,
                    "transition_id": f"APS_CONFIRM-{row['id']}",
                    "category": switch_type,
                }
                switch_events.append(event)
                baseline_switch_events.append(event)

            baseline_audit = [
                entry for entry in capacity_audit
                if entry.get("category") in {"FIXED_PO", "FIXED_SWITCH"}
            ]
            for event in switch_events:
                baseline_audit.append({
                    "date": event["date"], "category": event["switch_type"],
                    "id": None, "style": event["to_style"],
                    "similar": event["to_style"], "mpo": "",
                    "order_id": "", "qty": 0,
                    "hours": event["hours"],
                    "reason": "APS_CONFIRM_BASELINE_SWITCH",
                })
            for batch in batches:
                baseline_audit.append({
                    "date": batch["date"], "category": "PRODUCTION",
                    "id": batch["id"], "style": batch["style"],
                    "similar": batch["similar"], "mpo": batch["mpo"],
                    "order_id": batch["order_id"], "qty": batch["qty"],
                    "hours": batch["hours"],
                    "reason": "APS_CONFIRM_BASELINE_BATCH",
                })
            capacity_audit = baseline_audit

            switch_hours_by_day = defaultdict(float)
            for event in switch_events:
                switch_hours_by_day[event["date"]] += event["hours"]
            daily_rows = []
            for day in days:
                fixed_hours = fixed_loads.get(day, 0.0)
                switch_hours_today = switch_hours_by_day.get(day.isoformat(), 0.0)
                production_hours_today = baseline_hours_by_day.get(day, 0.0)
                total_hours = fixed_hours + switch_hours_today + production_hours_today
                daily_rows.append({
                    "date": day.isoformat(),
                    "fixed_hours": round(fixed_hours, 2),
                    "switch_hours": round(switch_hours_today, 2),
                    "production_hours": round(production_hours_today, 2),
                    "total_hours": round(total_hours, 2),
                    "capacity_hours": capacity,
                    "over_capacity": total_hours > capacity + 1e-6,
                    "similar": ", ".join(sorted(baseline_similars_by_day.get(day, set()))),
                })
            unallocated = []
            idle_gap_audit = []
            transitions = len(switch_events)
            total_switch_hours = sum(event["hours"] for event in switch_events)
            baseline_fallback_used = True
            warnings.append(
                "V3 貪心排程未能排完全部 PO；原 APS_CONFIRM 排程通過日期、CRD 與每日產能檢查，已改用原排程作完整可行方案。"
            )

    allocated_by_id = defaultdict(lambda: {"qty": 0.0, "hours": 0.0, "dates": set()})
    for batch in batches:
        item = allocated_by_id[batch["id"]]
        item["qty"] += batch["qty"]
        item["hours"] += batch["hours"]
        item["dates"].add(batch["date"])

    # PO 完成稽核：以同一 Similar_text + order_id 彙總原始需求及已排數量。
    po_completion_groups = defaultdict(list)
    for item in demand:
        po_id = str(item["row"].get("order_id") or "").strip()
        po_key = (
            item["similar"],
            po_id or f"ROW:{item['row']['id']}",
        )
        po_completion_groups[po_key].append(item)

    po_completion_audit = []
    po_crd_risk_count = 0
    for (similar, po_key), po_items in po_completion_groups.items():
        original_qty = sum(
            float(x["row"].get("qty_int") or 0) for x in po_items
        )
        remaining_qty = sum(x["qty_left"] for x in po_items)
        original_hours = sum(
            float(x["row"].get("qty_int") or 0) * x["hours_per_qty"]
            for x in po_items
        )
        remaining_hours = sum(x["hours_left"] for x in po_items)
        po_batches = [
            batch for batch in batches
            if any(batch["id"] == x["row"]["id"] for x in po_items)
        ]
        allocated_dates = sorted({batch["date"] for batch in po_batches})
        # 同一 PO 若來源記錄的 CRD 不一致，採最早 CRD 作保守稽核。
        po_deadline = min(x["deadline"] for x in po_items)
        allocated_before_crd_hours = sum(
            float(batch["hours"] or 0)
            for batch in po_batches
            if date.fromisoformat(batch["date"]) <= po_deadline
        )
        allocated_after_crd_hours = sum(
            float(batch["hours"] or 0)
            for batch in po_batches
            if date.fromisoformat(batch["date"]) > po_deadline
        )
        allocated_qty = max(0.0, original_qty - remaining_qty)
        crd_shortfall_hours = max(
            0.0, original_hours - allocated_before_crd_hours
        )

        if remaining_qty <= 1e-5 and allocated_after_crd_hours <= 1e-5:
            crd_status = "COMPLETE_ON_TIME"
        elif remaining_qty <= 1e-5:
            crd_status = "COMPLETE_LATE"
        elif po_deadline <= end:
            crd_status = "AT_RISK"
        else:
            crd_status = "PENDING_OUTSIDE_RANGE"

        if crd_status in {"COMPLETE_LATE", "AT_RISK"}:
            po_crd_risk_count += 1

        po_completion_audit.append({
            "similar": similar,
            "order_id": (
                str(po_items[0]["row"].get("order_id") or "").strip()
            ),
            "original_qty": round(original_qty, 4),
            "allocated_qty": round(allocated_qty, 4),
            "remaining_qty": round(remaining_qty, 4),
            "original_hours": round(original_hours, 4),
            "remaining_hours": round(remaining_hours, 4),
            "crd": po_deadline.isoformat(),
            "allocated_before_crd_hours": round(allocated_before_crd_hours, 4),
            "allocated_after_crd_hours": round(allocated_after_crd_hours, 4),
            "crd_shortfall_hours": round(crd_shortfall_hours, 4),
            "crd_status": crd_status,
            "scheduled_dates": allocated_dates,
        })

    moved_rows = []
    for item in demand:
        allocated = allocated_by_id[item["row"]["id"]]
        if allocated["qty"] > 0:
            moved_rows.append({
                "id": item["row"]["id"], "similar": item["similar"],
                "style": item["row"].get("style_text") or "",
                "original_date": item["original_date"].isoformat(),
                "batch_dates": sorted(allocated["dates"]),
                "original_qty": round(float(item["row"].get("qty_int") or 0), 4),
                "allocated_qty": round(allocated["qty"], 4),
                "allocated_hours": round(allocated["hours"], 4),
            })

    # Explicitly audit both lock layers. A locked row must remain on its original
    # date and must never appear in the movable batch output.
    locked_fcs_rows = [
        row for row in rows if bool(row.get("locked_bool"))
    ]
    locked_style_rows = [
        row for row in rows
        if bool(style_locks.get(str(row.get("Similar_text") or "").strip(), False))
    ]
    locked_ids = {
        row["id"] for row in (locked_fcs_rows + locked_style_rows)
    }
    fixed_audit_by_id = {
        entry.get("id"): entry
        for entry in capacity_audit
        if entry.get("id") in locked_ids
        and entry.get("category") in {"FIXED_PO", "FIXED_SWITCH"}
    }
    missing_locked_ids = sorted(locked_ids - set(fixed_audit_by_id))
    moved_locked_ids = sorted(
        locked_ids.intersection({batch["id"] for batch in batches})
    )
    preserved_locked_count = len(locked_ids) - len(missing_locked_ids)
    lock_audit_ok = not missing_locked_ids and not moved_locked_ids
    lock_audit = {
        "fcs_locked_row_count": len(locked_fcs_rows),
        "line_style_locked_row_count": len(locked_style_rows),
        "locked_row_count": len(locked_ids),
        "preserved_locked_row_count": preserved_locked_count,
        "missing_locked_row_ids": missing_locked_ids,
        "moved_locked_row_ids": moved_locked_ids,
        "ok": lock_audit_ok,
        "status": (
            "NO_LOCKED_ROWS" if not locked_ids else
            "PASS" if lock_audit_ok else "FAILED"
        ),
    }

    # Reconcile every optimized day against the underlying audit rows.
    audit_by_day = defaultdict(lambda: {
        "fixed_hours": 0.0, "new_hours": 0.0, "co_hours": 0.0,
        "production_hours": 0.0, "row_count": 0,
    })
    for entry in capacity_audit:
        bucket = audit_by_day[entry["date"]]
        bucket["row_count"] += 1
        if entry["category"] in {"FIXED_PO", "FIXED_SWITCH"}:
            bucket["fixed_hours"] += float(entry["hours"] or 0)
        elif entry["category"] == "NEW":
            bucket["new_hours"] += float(entry["hours"] or 0)
        elif entry["category"] == "CO":
            bucket["co_hours"] += float(entry["hours"] or 0)
        elif entry["category"] == "PRODUCTION":
            bucket["production_hours"] += float(entry["hours"] or 0)

    audit_mismatches = []
    for day_row in daily_rows:
        bucket = audit_by_day[day_row["date"]]
        audit_total = (
            bucket["fixed_hours"] + bucket["new_hours"] +
            bucket["co_hours"] + bucket["production_hours"]
        )
        if abs(audit_total - float(day_row["total_hours"])) > 0.02:
            audit_mismatches.append({
                "date": day_row["date"],
                "reported_total": round(float(day_row["total_hours"]), 4),
                "audit_total": round(audit_total, 4),
                "difference": round(audit_total - float(day_row["total_hours"]), 4),
            })
        day_row["audit_breakdown"] = {
            "fixed_hours": round(bucket["fixed_hours"], 4),
            "new_hours": round(bucket["new_hours"], 4),
            "co_hours": round(bucket["co_hours"], 4),
            "production_hours": round(bucket["production_hours"], 4),
            "audit_total_hours": round(audit_total, 4),
            "audit_row_count": bucket["row_count"],
        }

    before_over = sum(1 for day, value in original_loads.items() if value > capacity + 1e-6)
    after_over = sum(1 for item in daily_rows if item["over_capacity"])
    before_switch_count = 0
    before_switch_by_similar = defaultdict(lambda: {
        "similar": "", "new_count": 0, "new_hours": 0.0,
        "co_count": 0, "co_hours": 0.0, "total_hours": 0.0,
    })
    prior = None
    before_seen_styles = set(history_state["history_styles"])
    for item in sorted(rows, key=lambda r: (r["prod_date"], int(r.get("sequence") or 0), int(r["id"]))):
        similar = str(item.get("Similar_text") or "").strip()
        if not item.get("is_switch_record") and similar and not is_blank(item):
            if prior is not None and prior != similar:
                before_switch_count += 1
                switch_type = "CO" if similar in before_seen_styles else "NEW"
                entry = before_switch_by_similar[similar]
                entry["similar"] = similar
                entry[f"{switch_type.lower()}_count"] += 1
                hours = switch_hours(similar, switch_type == "NEW")
                entry[f"{switch_type.lower()}_hours"] += hours
                entry["total_hours"] += hours
            before_seen_styles.add(similar)
            prior = similar

    return {
        "optimizer_version": "V3_MIN_SWITCH" if objective == "MIN_SWITCH" else "V3_CRD_NEAR",
        "factory": factory, "group": group,
        "date_from": start.isoformat(), "date_to": end.isoformat(),
        "daily_capacity_hours": capacity, "pre_leadtime_days": pre_lead,
        "total_rows": len(rows), "fixed_rows": len(fixed_ids),
        "lock_audit": lock_audit,
        "movable_rows": len(demand), "batch_count": len(batches),
        "split_batch_count": sum(1 for item in batches if item["split"]),
        "allocated_qty": round(sum(item["qty"] for item in batches), 2),
        "allocated_hours": round(sum(item["hours"] for item in batches), 2),
        "unallocated_count": len(unallocated), "unallocated": unallocated,
        "po_completion_audit": po_completion_audit,
        "po_crd_risk_count": po_crd_risk_count,
        "before_switch_count": before_switch_count,
        "before_switch_by_similar": [
            {key: (round(value, 4) if key.endswith("hours") else value)
             for key, value in entry.items()}
            for _, entry in sorted(before_switch_by_similar.items())
        ],
        "after_switch_count": before_switch_count if baseline_fallback_used else transitions,
        "switch_hours": round(total_switch_hours, 2),
        "switch_events": switch_events,
        "daily_capacity": daily_rows,
        "idle_gap_audit": idle_gap_audit,
        "batches": batches, "moved_rows": moved_rows,
        "before_over_capacity_days": before_over,
        "after_over_capacity_days": after_over,
        "capacity_audit": capacity_audit,
        "capacity_audit_mismatches": audit_mismatches,
        "capacity_audit_ok": not audit_mismatches,
        "baseline_fallback_used": baseline_fallback_used,
        "preview_status": (
            "BLOCKED_OVER_CAPACITY" if after_over else
            "BLOCKED_AUDIT_MISMATCH" if audit_mismatches else
            "BLOCKED_LOCK_AUDIT" if not lock_audit_ok else
            "BLOCKED_UNALLOCATED" if unallocated else
            "CRD_AT_RISK" if po_crd_risk_count else
            "READY_FOR_REVIEW"
        ),
        "warnings": warnings + ([
            f"LOCK 稽核失敗：未保留記錄 {missing_locked_ids}；被移動記錄 {moved_locked_ids}。"
        ] if not lock_audit_ok else []) + [
            f"{item['date']}：稽核工時與每日合計不一致，差額 {item['difference']:.2f}h。"
            for item in audit_mismatches
        ] + [
            f"PO {item['order_id'] or item['similar']}：CRD {item['crd']}，狀態 {item['crd_status']}，尚欠 {item['remaining_hours']:.2f}h，CRD 前工時缺口 {item['crd_shortfall_hours']:.2f}h。"
            for item in po_completion_audit
            if item["crd_status"] in {"COMPLETE_LATE", "AT_RISK"}
        ],
        "write_back": False,
        "note": "V3 先以逐日 CRD-near 規則排程，再核對所有 PO 是否完整且準時。若貪心排程未完成，但原 APS_CONFIRM 排程符合工作日、材料／STYLE 放行、CRD 與每日產能限制，預覽會採用原排程作完整可行方案，避免把原本可排的 PO 變成未排。原排程也不可行時，仍標記 BLOCKED_UNALLOCATED；LOCK、STYLE LOCK、假日及 NEW／CO 跨日工時規則照常檢查。此為預覽計算，不會寫入資料庫。",
    }
