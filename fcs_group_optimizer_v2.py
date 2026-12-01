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
    load_line_settings,
    load_line_history_state,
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


def build_fcs_group_optimize_v2_preview(
    *, factory, group, style, date_from, date_to, locked_only=False, aps_file_id=""
):
    """
    Unified batch scheduler (preview only).
    PO quantities may be split across dates. Similar_text is the style identity.
    No database writes are performed.
    """
    factory = str(factory or "").strip()
    group = str(group or "").strip()
    style_filter = str(style or "").strip()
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

    # 保留優化前的線上歷史狀態，避免後續模擬排程改變統計起點。
    original_seen_styles = set(seen_styles)
    original_current_style = current_style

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
        demand.append({
            "row": row, "similar": similar, "qty_left": qty, "hours_left": h,
            "hours_per_qty": h / qty, "release": release, "deadline": deadline,
            "material_release": schedule_window["material_release_date"],
            "material_date": material, "available_date": available,
            "original_date": day,
        })

    # NEW / CO 換款工時統一由 poaps_common 計算。
    def switch_hours(similar, is_new):
        return calculate_switch_hours(
            similar=similar,
            is_new=is_new,
            line_settings=line_settings,
        )

    # Daily batch sequence: one Similar_text per day. Split PO demand as capacity permits.
    days = calendar["workdays"]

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
            # 固定排程只有一款時，該款決定當日線上狀態。
            current_style = next(iter(fixed_today))
            seen_styles.add(current_style)
        elif len(fixed_today) > 1:
            # 同日多個固定款式沒有可靠的先後順序，不能推斷換款狀態。
            warnings.append(
                f"{day.isoformat()}：固定排程同日包含多個 Similar_text，"
                "為避免錯算 NEW／CO，本日不插入其他款式。"
            )
            daily_rows.append({
                "date": day.isoformat(), "fixed_hours": round(occupied, 2),
                "switch_hours": 0.0, "production_hours": 0.0,
                "total_hours": round(occupied, 2), "capacity_hours": capacity,
                "over_capacity": occupied > capacity + 1e-6, "similar": "",
            })
            continue

        available_capacity = max(0.0, capacity - occupied)
        production_hours = 0.0
        day_switch_hours = 0.0
        selected_styles = []
        blocked_by_switch = []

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
                # 換款完成日必須仍有正數工時可安排生產。
                if accumulated > required_hours + 1e-7:
                    return check_day
            return None

        # 同一工作日可連續安排多個 Similar_text。
        # 每次轉款先扣除 NEW／CO 工時，完成換款後才可生產目標款。
        loop_guard = 0
        while available_capacity > 1e-7:
            loop_guard += 1
            if loop_guard > max(100, len(remaining) * 4 + 20):
                warnings.append(
                    f"{day.isoformat()}：當日多款排程達到安全迴圈上限，"
                    "已停止分配以避免重複排程。"
                )
                break

            if pending_switch:
                target_style = pending_switch["to_style"]
                eligible = [
                    item for item in remaining
                    if item["similar"] == target_style
                    and item["hours_left"] > 1e-7
                    and item["release"] <= day <= item["deadline"]
                ]
                if not eligible:
                    warnings.append(
                        f"{day.isoformat()}：跨日換款 {target_style} 尚未完成，"
                        "但當日沒有日期條件符合的 PO。"
                    )
                    break
                selected_style = target_style
                is_new = pending_switch["is_new"]
            else:
                candidates = []
                for similar in {
                    item["similar"] for item in remaining
                    if item["hours_left"] > 1e-7
                }:
                    eligible = [
                        item for item in remaining
                        if item["similar"] == similar
                        and item["hours_left"] > 1e-7
                        and item["release"] <= day <= item["deadline"]
                    ]
                    if not eligible:
                        continue
                    if fixed_today and similar not in fixed_today:
                        continue

                    due = min(item["deadline"] for item in eligible)
                    release = min(item["release"] for item in eligible)
                    backlog_hours = sum(item["hours_left"] for item in eligible)
                    switch_needed = current_style != similar
                    is_new = similar not in seen_styles
                    sh = switch_hours(similar, is_new) if switch_needed else 0.0

                    if switch_needed:
                        finish_day = switch_finish_day(similar, sh)
                        if finish_day is None or not any(
                            item["deadline"] >= finish_day for item in eligible
                        ):
                            blocked_by_switch.append((similar, sh))
                            continue

                    # 先排交期較早、剩餘可排工作日較少的需求，避免
                    # 款式延續偏好先耗盡其他 PO 的交期窗口；緊迫度相同時，
                    # 再優先延續當前款式及已生產過的款式以減少 NEW／CO。
                    remaining_window_workdays = min(
                        sum(
                            1 for check_day in days
                            if day <= check_day <= item["deadline"]
                        )
                        for item in eligible
                    )
                    candidates.append((
                        due,
                        remaining_window_workdays,
                        0 if similar == current_style else 1,
                        0 if similar in seen_styles else 1,
                        -backlog_hours,
                        release,
                        sh,
                        similar,
                        eligible, switch_needed, is_new,
                    ))

                candidates.sort(key=lambda x: (
                    x[0], x[1], x[2], x[3], x[4], x[5], x[6], x[7]
                ))
                if not candidates:
                    break

                (
                    _, _, _, _, _, _, sh, selected_style,
                    eligible, switch_needed, is_new,
                ) = candidates[0]

                if switch_needed:
                    pending_switch = {
                        "from_style": current_style or "",
                        "to_style": selected_style,
                        "switch_type": "NEW" if is_new else "CO",
                        "is_new": is_new,
                        "total_hours": sh,
                        "remaining_hours": sh,
                        "transition_id": (
                            f"{day.isoformat()}-{selected_style}-"
                            f"{'NEW' if is_new else 'CO'}"
                        ),
                    }
                    transitions += 1

            if pending_switch:
                # 每次只消耗當日剩餘產能；未完成時保留狀態到下一工作日。
                segment = allocate_switch_segments(
                    remaining_hours=pending_switch["remaining_hours"],
                    available_hours=available_capacity,
                )
                segment_hours = segment["segment_hours"]
                if segment_hours > 1e-7:
                    day_switch_hours += segment_hours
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
                    # 換款尚未完成；本日剩餘產能已全部用於換款。
                    break

                current_style = selected_style
                seen_styles.add(selected_style)
                pending_switch = None

            # 換款完成（或本來就在同款）後，盡量利用當日剩餘工時。
            eligible = [
                item for item in remaining
                if item["similar"] == selected_style
                and item["hours_left"] > 1e-7
                and item["release"] <= day <= item["deadline"]
            ]
            eligible.sort(key=lambda item: (
                item["deadline"], item["release"], item["original_date"],
                int(item["row"].get("sequence") or 0),
                int(item["row"]["id"]),
            ))

            produced_this_round = 0.0
            for item in eligible:
                if available_capacity <= 1e-7:
                    break
                piece_hours = min(item["hours_left"], available_capacity)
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
                    "hours": batch["hours"], "reason": "OPTIMIZED_BATCH",
                })
                item["qty_left"] -= piece_qty
                item["hours_left"] -= piece_hours
                available_capacity -= piece_hours
                production_hours += piece_hours
                produced_this_round += piece_hours

            if produced_this_round <= 1e-7:
                # 避免在沒有實際生產的情況下重複選中同一款式。
                break

            current_style = selected_style
            seen_styles.add(selected_style)
            if selected_style not in selected_styles:
                selected_styles.append(selected_style)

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
            "similar": "、".join(selected_styles),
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
                            "日期條件符合，但當日沒有可用排程產能"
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

    # 未安排 PO 診斷：以實際排程後每日剩餘工時為基礎，不改變 V2 分配結果。
    used_by_date = defaultdict(float)
    for audit_item in capacity_audit:
        used_by_date[audit_item["date"]] += float(audit_item.get("hours") or 0)
    timeline = []
    for event in switch_events:
        timeline.append((event["date"], 0, event.get("to_style") or ""))
    for batch in batches:
        timeline.append((batch["date"], 1, batch.get("similar") or ""))
    timeline.sort(key=lambda item: (item[0], item[1]))

    unallocated = []
    for item in remaining:
        if item["hours_left"] <= 1e-5:
            continue

        release = item["release"]
        deadline = item["deadline"]
        window_days = [
            day for day in days
            if release <= day <= deadline
        ]
        window_free_hours = 0.0
        for day in window_days:
            used_hours = used_by_date.get(day.isoformat(), 0.0)
            window_free_hours += max(0.0, capacity - used_hours)

        # 以 PO 最早可排日之前的排程事件還原當時線上款式，估算一次 NEW／CO。
        state_style = original_current_style
        state_seen = set(original_seen_styles)
        for event_date, _priority, event_style in timeline:
            if event_date >= release.isoformat():
                break
            if event_style:
                state_style = event_style
                state_seen.add(event_style)

        switch_needed = state_style != item["similar"]
        is_new_switch = item["similar"] not in state_seen
        estimated_switch_hours = (
            switch_hours(item["similar"], is_new_switch)
            if switch_needed else 0.0
        )
        estimated_switch_type = (
            ("NEW" if is_new_switch else "CO")
            if switch_needed else "無"
        )
        net_free_hours = max(0.0, window_free_hours - estimated_switch_hours)
        hours_gap = net_free_hours - item["hours_left"]

        if not window_days:
            diagnosis = "可排日期範圍內沒有工作日"
        elif window_free_hours + 1e-6 < item["hours_left"]:
            diagnosis = "日期範圍內剩餘產能不足"
        elif (
            estimated_switch_hours > 1e-6
            and window_free_hours + 1e-6
                < item["hours_left"] + estimated_switch_hours
        ):
            diagnosis = "扣除 NEW／CO 換款工時後產能不足"
        else:
            diagnosis = "理論工時足夠，可能受多款競爭或排程順序限制"

        unallocated.append({
            "id": item["row"]["id"],
            "style": item["row"].get("style_text") or "",
            "similar": item["similar"],
            "mpo": item["row"].get("mpo_text") or "",
            "qty_remaining": round(item["qty_left"], 4),
            "hours_remaining": round(item["hours_left"], 4),
            "release": release.isoformat(),
            "deadline": deadline.isoformat(),
            "workday_count": len(window_days),
            "window_free_hours": round(window_free_hours, 4),
            "estimated_switch_type": estimated_switch_type,
            "estimated_switch_hours": round(estimated_switch_hours, 4),
            "net_free_hours": round(net_free_hours, 4),
            "hours_gap": round(hours_gap, 4),
            "diagnosis": diagnosis,
            "reason": diagnosis,
        })

    allocated_by_id = defaultdict(lambda: {"qty": 0.0, "hours": 0.0, "dates": set()})
    for batch in batches:
        item = allocated_by_id[batch["id"]]
        item["qty"] += batch["qty"]
        item["hours"] += batch["hours"]
        item["dates"].add(batch["date"])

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
    # 統計優化前的實際款式切換：沿用歷史線上款式及相同 NEW／CO 工時計算規則。
    before_switch_totals = defaultdict(lambda: {
        "new_hours": 0.0, "co_hours": 0.0,
        "new_count": 0, "co_count": 0,
    })
    before_switch_events = []
    before_current_style = original_current_style
    before_seen_styles = set(original_seen_styles)
    for item in sorted(rows, key=lambda r: (
        r["prod_date"], int(r.get("sequence") or 0), int(r["id"])
    )):
        similar = str(item.get("Similar_text") or "").strip()
        if not similar or is_blank(item):
            continue

        # 已存在的 NEW／CO 記錄直接沿用原工時，避免重複推算。
        if item.get("is_switch_record"):
            switch_type = str(item.get("switch_type") or "").strip().upper()
            if switch_type not in {"NEW", "CO"}:
                continue
            is_new_record = switch_type == "NEW"
            hours = _hours(item)
            if hours <= 0:
                hours = calculate_switch_hours(
                    similar=similar, is_new=is_new_record,
                    line_settings=line_settings,
                )
            bucket = before_switch_totals[similar]
            bucket["new_hours" if switch_type == "NEW" else "co_hours"] += hours
            bucket["new_count" if switch_type == "NEW" else "co_count"] += 1
            before_switch_events.append({
                "date": item["prod_date"].isoformat(),
                "similar": similar, "switch_type": switch_type,
                "hours": round(hours, 4), "source": "EXISTING_SWITCH_RECORD",
            })
            before_seen_styles.add(similar)
            before_current_style = similar
            continue

        if float(item.get("qty_int") or 0) <= 0:
            continue
        if before_current_style != similar:
            is_new = similar not in before_seen_styles
            switch_type = "NEW" if is_new else "CO"
            hours = calculate_switch_hours(
                similar=similar, is_new=is_new, line_settings=line_settings
            )
            bucket = before_switch_totals[similar]
            bucket["new_hours" if is_new else "co_hours"] += hours
            bucket["new_count" if is_new else "co_count"] += 1
            before_switch_events.append({
                "date": item["prod_date"].isoformat(),
                "similar": similar, "switch_type": switch_type,
                "hours": round(hours, 4), "source": "INFERRED_FROM_SEQUENCE",
            })
        before_seen_styles.add(similar)
        before_current_style = similar

    before_switch_by_similar = [
        {
            "similar": similar,
            "new_hours": round(values["new_hours"], 2),
            "co_hours": round(values["co_hours"], 2),
            "total_hours": round(values["new_hours"] + values["co_hours"], 2),
            "new_count": values["new_count"],
            "co_count": values["co_count"],
        }
        for similar, values in sorted(before_switch_totals.items())
    ]
    before_switch_count = len(before_switch_events)

    return {
        "optimizer_version": "V2_IDLE_CHANGEOVER",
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
        "before_switch_count": before_switch_count,
        "before_switch_by_similar": before_switch_by_similar,
        "before_switch_events": before_switch_events,
        "before_switch_hours": round(sum(
            item["total_hours"] for item in before_switch_by_similar
        ), 2),
        "after_switch_count": transitions,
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
        "preview_status": (
            "BLOCKED_OVER_CAPACITY" if after_over else
            "BLOCKED_AUDIT_MISMATCH" if audit_mismatches else
            "BLOCKED_LOCK_AUDIT" if not lock_audit_ok else
            "READY_FOR_REVIEW"
        ),
        "warnings": warnings + ([
            f"LOCK 稽核失敗：未保留記錄 {missing_locked_ids}；被移動記錄 {moved_locked_ids}。"
        ] if not lock_audit_ok else []) + [
            f"{item['date']}：稽核工時與每日合計不一致，差額 {item['difference']:.2f}h。"
            for item in audit_mismatches
        ],
        "write_back": False,
        "note": "V2 idle/changeover improvement：每日可安排多個 Similar_text；先按 CRD 與剩餘可排工作日排序，避免款式延續偏好耗盡其他 PO 的交期窗口；緊迫度相同時優先延續現有款式及已生產款式以減少 NEW／CO。每次換款先扣除工時，完成後再安排目標款，盡量利用當日剩餘產能。材料日期、APS 上線前置天數、可生產日期、CRD、每日產能及 LOCK 規則不變；NEW／CO 換款可跨連續工作日分段累計，換款完成前不安排目標款生產；仍為確定性貪婪策略，非全域最佳化；不會寫入資料庫。",
    }
