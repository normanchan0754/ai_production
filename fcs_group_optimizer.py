from __future__ import annotations

from datetime import date, datetime, timedelta

from django.apps import apps
from django.core.exceptions import ValidationError


def _parse_date(value, label):
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValidationError(f"{label}必須是 YYYY-MM-DD 日期。")


def _workday(value, holidays):
    return value.weekday() < 6 and value not in holidays


def _row_hours(row):
    hours = float(row.get("hours_used") or 0)
    if hours > 0:
        return hours
    capacity = float(row.get("capacity_per_hour") or 0)
    qty = float(row.get("qty_int") or 0)
    return qty / capacity if capacity > 0 else 0.0


def build_fcs_group_optimize_preview(*, factory, group, style, date_from, date_to,
                                     locked_only=False, aps_file_id=""):
    """
    獨立的 FCS DAILY GROUP OPTIMIZE：
    只產生預覽，不寫入 Fcs_Dialy。
    只在目前日期範圍內移動資料；範圍外資料不會被讀取或修改。
    """
    factory = str(factory or "").strip()
    group = str(group or "").strip()
    style = str(style or "").strip()
    if not factory or not group or group.upper() == "UNPLAN":
        raise ValidationError("缺少有效的工廠或 GROUP。")

    start = _parse_date(date_from, "生產日期起")
    end = _parse_date(date_to, "生產日期止")
    if end < start:
        raise ValidationError("生產日期止不可早於生產日期起。")

    APSFile = apps.get_model("pki", "APS_File")
    if not aps_file_id:
        raise ValidationError("請從 APS FILE 開啟 FCS DAILY，才能取得正確的每日工時設定。")
    aps = APSFile.objects.filter(pk=aps_file_id, fty_text=factory).first()
    if aps is None:
        raise ValidationError("找不到目前工廠對應的 APS FILE，請重新開啟 FCS DAILY。")
    daily_capacity = float(aps.hours_per_day_int or 9)
    pre_leadtime_days = max(0, int(aps.pre_leadtime_int or 0))
    if daily_capacity <= 0:
        raise ValidationError("APS 每日工時必須大於 0。")

    FcsDaily = apps.get_model("pki", "Fcs_Dialy")
    rows = list(FcsDaily.objects.filter(
        fty_text=factory,
        group_text=group,
        prod_date__range=(start, end),
    ).order_by("prod_date", "sequence", "id").values(
        "id", "fty_text", "group_text", "style_text", "Similar_text",
        "buy_text", "mpo_text", "prod_date", "pocrd_date", "sequence",
        "qty_int", "dailyqty_int", "order_id", "locked_bool",
        "standard_arrival_date", "latest_crd_date", "hours_used",
        "capacity_per_hour", "is_switch_record", "switch_type", "switch_time",
    ))


    # 讀取 FILTER 起日前的產線狀態，與 ASP_CONFIRM 一樣建立歷史款式及目前款式。
    history_rows = list(FcsDaily.objects.filter(
        fty_text=factory, group_text=group, prod_date__lt=start
    ).order_by("prod_date", "sequence", "id").values(
        "Similar_text", "style_text", "prod_date", "sequence",
        "qty_int", "is_switch_record",
    ))
    historical_styles = set()
    initial_current_style = None
    for history_row in history_rows:
        history_similar = str(history_row.get("Similar_text") or "").strip()
        history_style = str(history_row.get("style_text") or "").strip().upper()
        if (history_similar and history_style not in {"", "BLANK", "UNPLAN"}
                and not history_row.get("is_switch_record")
                and float(history_row.get("qty_int") or 0) > 0):
            historical_styles.add(history_similar)
            initial_current_style = history_similar

    # FCS row 若未保存標準到廠期，依既有 POAPS order_id KEY 回查 POUNPLAN。
    POUNPLAN = apps.get_model("ai_production", "POUNPLAN")
    material_dates = {}
    for po in POUNPLAN.objects.filter(fty_text=factory).values(
        "fty_text", "mpo_text", "pocrd_date", "style_text",
        "season_text", "buy_text", "Material_date",
    ):
        due = po.get("pocrd_date")
        due_key = due.strftime("%Y%m%d") if due else ""
        order_key = "|".join(str(value or "").strip() for value in (
            po.get("fty_text"), po.get("mpo_text"), due_key,
            po.get("style_text"), po.get("season_text"), po.get("buy_text"),
        ))
        material = po.get("Material_date")
        if material and (order_key not in material_dates or material < material_dates[order_key]):
            material_dates[order_key] = material
    for row in rows:
        if not row.get("standard_arrival_date"):
            row["standard_arrival_date"] = material_dates.get(
                str(row.get("order_id") or "").strip()
            )

    ProductionLineStyle = apps.get_model("ai_production", "ProductionLineStyle")
    available_dates = {}
    for item in ProductionLineStyle.objects.filter(
        fty_text=factory, line_name=group
    ).values("Similar_text", "style_available_date"):
        key = str(item.get("Similar_text") or "").strip()
        value = item.get("style_available_date")
        if key and value:
            available_dates[key] = min(value, available_dates.get(key, value))

    StyleSetting = apps.get_model("ai_production", "StyleSchedulingSetting")
    style_locks = {
        str(item["Similar_text"] or "").strip(): bool(item["locked_bool"])
        for item in StyleSetting.objects.filter(fty_text=factory).values("Similar_text", "locked_bool")
    }

    Holiday = apps.get_model("pki", "Holiday")
    holidays = set(Holiday.objects.filter(
        hdate_date__range=(start, end)
    ).values_list("hdate_date", flat=True))

    def matches_filter(row):
        return not style or style.casefold() in str(row.get("style_text") or "").casefold()

    def is_blank(row):
        return not str(row.get("style_text") or "").strip() or str(row.get("style_text") or "").strip().upper() == "BLANK"

    # 固定排程（LOCK、LINE_STYLE LOCK、STYLE filter 以外的資料）先佔用每日工時。
    loads = {}
    fixed_ids = set()
    movable = []
    for row in rows:
        if is_blank(row):
            continue
        row_id = row["id"]
        similar = str(row.get("Similar_text") or "").strip()
        is_fixed = (
            bool(row.get("locked_bool"))
            or bool(row.get("is_switch_record"))
            or bool(style_locks.get(similar, False))
            or not matches_filter(row)
        )
        if locked_only and not bool(row.get("locked_bool")):
            is_fixed = True
        hours = _row_hours(row)
        # 所有原排程先佔用原日期容量；逐筆前移時才釋放該筆原日期工時。
        loads[row["prod_date"]] = loads.get(row["prod_date"], 0.0) + hours
        if is_fixed:
            fixed_ids.add(row_id)
        else:
            movable.append((row, hours))

    # 先依原始日期及 APS sequence 排序，保留同一 PO 的日排順序。
    before_loads = dict(loads)

    movable.sort(key=lambda pair: (
        pair[0]["prod_date"], int(pair[0].get("sequence") or 0), int(pair[0]["id"])
    ))
    previous_order_date = {}
    changes = []
    unchanged = 0
    blocked = 0

    changed_ids = set()
    moved_qty_total = 0.0
    moved_hours_total = 0.0

    for row, hours in movable:
        original_date = row["prod_date"]
        material_date = row.get("standard_arrival_date")
        available_date = available_dates.get(str(row.get("Similar_text") or "").strip())
        crd_date = row.get("latest_crd_date") or row.get("pocrd_date")
        original_qty = float(row.get("qty_int") or 0)

        # 日期資料不完整時不猜測可生產日，避免違反材料期、LINE 可生產期或 CRD。
        if not material_date or not available_date or not crd_date:
            blocked += 1
            previous_order_date[str(row.get("order_id") or row["id"])] = original_date
            continue

        # 上線前置規則：標準材料到廠日 + APS 前置日曆天數。
        # 再同時遵守 FILTER 起日及 LINE_STYLE 可生產日期。
        material_ready_date = material_date + timedelta(days=pre_leadtime_days)
        earliest = max(
            value for value in (start, material_ready_date, available_date) if value is not None
        )
        latest = min(value for value in (end, original_date, crd_date) if value is not None)
        order_key = str(row.get("order_id") or row["id"])
        prior_date = previous_order_date.get(order_key)
        if prior_date:
            earliest = max(earliest, prior_date + timedelta(days=1))

        if hours <= 0 or original_qty <= 0:
            blocked += 1
            previous_order_date[order_key] = original_date
            continue

        # 先釋放此筆原日期的完整工時，再把可拆分數量填入較早日期的剩餘產能。
        # hours_used 與 qty_int 按比例拆分；原日期保留未移動的數量及工時。
        loads[original_date] = max(0.0, loads.get(original_date, 0.0) - hours)
        remaining_hours = hours
        remaining_qty = original_qty
        allocated_dates = []
        candidate = earliest

        while candidate < original_date and candidate <= latest and remaining_hours > 1e-6:
            if _workday(candidate, holidays):
                used = loads.get(candidate, 0.0)
                free_hours = max(0.0, daily_capacity - used)
                if free_hours > 1e-6:
                    piece_hours = min(remaining_hours, free_hours)
                    piece_qty = (
                        original_qty * (piece_hours / hours)
                        if piece_hours < remaining_hours + 1e-9
                        else remaining_qty
                    )
                    # 最後一段吸收浮點尾差，確保拆分數量加總等於原數量。
                    if piece_hours >= remaining_hours - 1e-6:
                        piece_qty = remaining_qty
                    piece_qty = min(remaining_qty, max(0.0, piece_qty))

                    if piece_qty > 1e-9:
                        loads[candidate] = loads.get(candidate, 0.0) + piece_hours
                        remaining_hours -= piece_hours
                        remaining_qty -= piece_qty
                        allocated_dates.append((candidate, piece_qty, piece_hours))
            candidate += timedelta(days=1)

        moved_hours = hours - remaining_hours
        if moved_hours <= 1e-6:
            loads[original_date] = loads.get(original_date, 0.0) + hours
            blocked += 1
            previous_order_date[order_key] = original_date
            continue

        # 剩餘數量繼續留在原日期；若整筆已移走，原日期不再佔用工時。
        if remaining_hours > 1e-6:
            loads[original_date] = loads.get(original_date, 0.0) + remaining_hours
        changed_ids.add(row["id"])
        moved_qty_total += original_qty - remaining_qty
        moved_hours_total += moved_hours

        for assigned, piece_qty, piece_hours in allocated_dates:
            changes.append({
                "id": row["id"],
                "style": row.get("style_text") or "",
                "similar": row.get("Similar_text") or "",
                "buy": row.get("buy_text") or "",
                "mpo": row.get("mpo_text") or "",
                "qty": round(piece_qty, 4),
                "from_date": original_date.isoformat(),
                "to_date": assigned.isoformat(),
                "material_date": material_date.isoformat() if material_date else "",
                "available_date": available_date.isoformat() if available_date else "",
                "crd_date": crd_date.isoformat() if crd_date else "",
                "hours": round(piece_hours, 4),
                "split": remaining_hours > 1e-6,
            })

        if remaining_hours <= 1e-6:
            unchanged += 0
            previous_order_date[order_key] = allocated_dates[-1][0]
        else:
            # 同一 PO 尚有數量留在原日期，下一筆同 PO 必須排在原日期之後。
            previous_order_date[order_key] = original_date

    # ------------------------------------------------------------

    # ------------------------------------------------------------
    # 第二階段：以整個可調度範圍重新集中同款 PO。
    # 先撤銷第一階段的暫存移動，回到原始 PO 分布，再統一按 Similar_text 排序；
    # 這樣第一階段已移動／拆分的 PO 也能參與同款集中。LOCK、LINE_STYLE LOCK、
    # NEW／CO 及 FILTER 範圍外資料仍固定不動。
    # ------------------------------------------------------------
    stage2_moved_count = 0
    stage2_moved_hours = 0.0
    stage2_moved_qty = 0.0
    stage2_warnings = []

    for item in changes:
        moved_day = date.fromisoformat(item["to_date"])
        original_day = date.fromisoformat(item["from_date"])
        moved_hours = float(item.get("hours") or 0)
        loads[moved_day] = max(0.0, loads.get(moved_day, 0.0) - moved_hours)
        loads[original_day] = loads.get(original_day, 0.0) + moved_hours
    changes = []
    changed_ids.clear()
    moved_qty_total = 0.0
    moved_hours_total = 0.0
    blocked = 0

    stage2_groups = {}
    for row, row_hours in movable:
        similar_key = str(row.get("Similar_text") or "").strip()
        if (not similar_key or row_hours <= 1e-6
                or float(row.get("qty_int") or 0) <= 0):
            continue
        stage2_groups.setdefault(similar_key, []).append((row, row_hours))

    def group_earliest_feasible_day(group_items):
        candidates = []
        for item, _ in group_items:
            material = item.get("standard_arrival_date")
            available = available_dates.get(str(item.get("Similar_text") or "").strip())
            crd = item.get("latest_crd_date") or item.get("pocrd_date")
            if not material or not available or not crd:
                continue
            earliest_day = max(
                start,
                material + timedelta(days=pre_leadtime_days),
                available,
            )
            latest_day = min(end, crd)
            if earliest_day <= latest_day:
                candidates.append(earliest_day)
        return min(candidates) if candidates else end + timedelta(days=1)

    # 先排最早具備完整生產條件的款式群組，避免只按原排日期排序，
    # 令可提前生產的款式被排在材料／可生產日期較晚的群組之後。
    ordered_style_groups = sorted(
        stage2_groups.items(),
        key=lambda pair: (
            group_earliest_feasible_day(pair[1]),
            min(item[0]["prod_date"] for item in pair[1]),
            pair[0],
        ),
    )
    stage2_cursor = start
    for similar_key, group_items in ordered_style_groups:
        group_items.sort(key=lambda pair: (
            pair[0]["prod_date"],
            int(pair[0].get("sequence") or 0),
            int(pair[0]["id"]),
        ))
        for row, row_hours in group_items:
            loads[row["prod_date"]] = max(0.0, loads.get(row["prod_date"], 0.0) - row_hours)

        last_group_day = None
        for row, row_hours in group_items:
            material_date = row.get("standard_arrival_date")
            available_date = available_dates.get(similar_key)
            crd_date = row.get("latest_crd_date") or row.get("pocrd_date")
            qty = float(row.get("qty_int") or 0)
            if not material_date or not available_date or not crd_date:
                loads[row["prod_date"]] = loads.get(row["prod_date"], 0.0) + row_hours
                stage2_warnings.append(
                    f"{similar_key} / {row.get('mpo_text') or row.get('order_id') or row['id']}："
                    "缺少材料期、可生產日或 CRD，保留原日期。"
                )
                continue
            if row_hours > daily_capacity + 1e-6:
                loads[row["prod_date"]] = loads.get(row["prod_date"], 0.0) + row_hours
                stage2_warnings.append(
                    f"{similar_key}：單筆工時 {row_hours:.2f}h 超過每日產能，不能整筆集中。"
                )
                continue

            earliest = max(
                start,
                material_date + timedelta(days=pre_leadtime_days),
                available_date,
                stage2_cursor,
            )
            latest = min(end, crd_date)
            candidate = earliest
            destination = None
            while candidate <= latest:
                if (_workday(candidate, holidays)
                        and loads.get(candidate, 0.0) + row_hours <= daily_capacity + 1e-6):
                    destination = candidate
                    break
                candidate += timedelta(days=1)

            if destination is None:
                loads[row["prod_date"]] = loads.get(row["prod_date"], 0.0) + row_hours
                stage2_warnings.append(
                    f"{similar_key} / {row.get('mpo_text') or row.get('order_id') or row['id']}："
                    "同款區段在材料期至 CRD 之間找不到可用產能，保留原日期。"
                )
                continue

            loads[destination] = loads.get(destination, 0.0) + row_hours
            last_group_day = destination
            stage2_cursor = destination
            if destination != row["prod_date"]:
                changes.append({
                    "id": row["id"],
                    "style": row.get("style_text") or "",
                    "similar": similar_key,
                    "buy": row.get("buy_text") or "",
                    "mpo": row.get("mpo_text") or "",
                    "qty": round(qty, 4),
                    "from_date": row["prod_date"].isoformat(),
                    "to_date": destination.isoformat(),
                    "material_date": material_date.isoformat(),
                    "available_date": available_date.isoformat(),
                    "crd_date": crd_date.isoformat(),
                    "hours": round(row_hours, 4),
                    "split": False,
                    "reason": "STAGE2_STYLE_GROUP",
                })
                changed_ids.add(row["id"])
                moved_qty_total += qty
                moved_hours_total += row_hours
                stage2_moved_count += 1
                stage2_moved_qty += qty
                stage2_moved_hours += row_hours

        if last_group_day:
            stage2_cursor = last_group_day + timedelta(days=1)
            while stage2_cursor <= end and not _workday(stage2_cursor, holidays):
                stage2_cursor += timedelta(days=1)

    # NEW / CO：換款記錄不參與一般 PO 提前移動。
    # 將換款放在關聯款式最早生產日，若容量不足，推後未鎖定正常生產。
    # ------------------------------------------------------------
    row_by_id = {row["id"]: row for row in rows}
    switch_changes = []
    switch_warnings = []
    normal_rows = [row for row in rows if not is_blank(row) and not row.get("is_switch_record")
                   and str(row.get("Similar_text") or "").strip()]

    def effective_dates(row):
        dates = [date.fromisoformat(item["to_date"]) for item in changes if item["id"] == row["id"]]
        moved_hours_for_row = sum(float(item.get("hours") or 0) for item in changes if item["id"] == row["id"])
        total_hours = _row_hours(row)
        if total_hours - moved_hours_for_row > 1e-6:
            dates.append(row["prod_date"])
        return dates or [row["prod_date"]]

    # 同一 order_id + Similar_text 只需一筆換款事件；同款以 Similar_text 判斷。
    event_groups = {}
    for row in normal_rows:
        key = (str(row.get("order_id") or ""), str(row.get("Similar_text") or "").strip())
        event_groups.setdefault(key, []).append(row)
    events = []
    for (order_id, event_style), event_rows in event_groups.items():
        event_date = min(day for item in event_rows for day in effective_dates(item))
        first_row = min(event_rows, key=lambda item: (min(effective_dates(item)), int(item.get("sequence") or 0), item["id"]))
        events.append((event_date, int(first_row.get("sequence") or 0), order_id, event_style, first_row))

    events.sort(key=lambda item: (item[0], item[1], item[2]))

    def transition_summary(event_items):
        current = initial_current_style
        seen = set(historical_styles)
        transitions = 0
        new_count = 0
        co_count = 0
        estimated_hours = 0.0
        for _, _, _, event_similar, event_row in event_items:
            if current != event_similar:
                transitions += 1
                switch_kind = "NEW" if event_similar not in seen else "CO"
                if switch_kind == "NEW":
                    new_count += 1
                else:
                    co_count += 1
                related_switch_setting = next((item for item in rows
                    if item.get("is_switch_record")
                    and str(item.get("order_id") or "") == str(event_row.get("order_id") or "")
                    and str(item.get("Similar_text") or "").strip() == event_similar), {})
                switch_time_value = float(related_switch_setting.get("switch_time") or event_row.get("switch_time") or 0)
                capacity_value = float(related_switch_setting.get("capacity_per_hour") or event_row.get("capacity_per_hour") or 0)
                if switch_time_value > 0 and capacity_value > 0:
                    estimated_hours += (
                        switch_time_value / capacity_value
                        if switch_kind == "NEW"
                        else switch_time_value / 4.0 / capacity_value
                    )
            current = event_similar
            seen.add(event_similar)
        return {
            "count": transitions,
            "new_count": new_count,
            "co_count": co_count,
            "estimated_hours": round(estimated_hours, 2),
        }

    before_event_groups = {}
    for row in normal_rows:
        key = (str(row.get("order_id") or ""), str(row.get("Similar_text") or "").strip())
        before_event_groups.setdefault(key, []).append(row)
    before_events = []
    for (before_order, before_similar), event_rows in before_event_groups.items():
        first_before = min(event_rows, key=lambda item: (
            item["prod_date"], int(item.get("sequence") or 0), item["id"]
        ))
        before_events.append((
            first_before["prod_date"], int(first_before.get("sequence") or 0),
            before_order, before_similar, first_before,
        ))
    before_events.sort(key=lambda item: (item[0], item[1], item[2]))
    switch_summary_before = transition_summary(before_events)
    switch_summary_after = transition_summary(events)

    switch_rows = [row for row in rows if row.get("is_switch_record")]
    switches_by_event = {}
    for switch_row in switch_rows:
        key = (str(switch_row.get("order_id") or ""), str(switch_row.get("Similar_text") or "").strip())
        switches_by_event.setdefault(key, []).append(switch_row)

    previous_style = initial_current_style
    seen_styles = set(historical_styles)
    processed_events = set()
    for event_date, _, order_id, event_style, production_row in events:
        event_key = (order_id, event_style)
        if event_key in processed_events:
            continue
        processed_events.add(event_key)
        related_switches = switches_by_event.get(event_key, [])
        expected_switch_type = ("NEW" if event_style not in seen_styles else "CO") if previous_style != event_style else None
        if previous_style == event_style:
            for switch_row in related_switches:
                switch_similar = str(switch_row.get("Similar_text") or "").strip()
                if (bool(switch_row.get("locked_bool"))
                        or bool(style_locks.get(switch_similar, False))
                        or (locked_only and not bool(switch_row.get("locked_bool")))):
                    switch_warnings.append(f"{event_style}：NEW／CO 已鎖定，保留原記錄。")
                    continue
                old_day = switch_row["prod_date"]
                old_hours = _row_hours(switch_row)
                loads[old_day] = max(0.0, loads.get(old_day, 0.0) - old_hours)
                switch_changes.append({
                    "style": event_style, "order_id": order_id,
                    "switch_type": switch_row.get("switch_type") or "",
                    "from_date": old_day.isoformat(), "to_date": "",
                    "hours": round(old_hours, 4), "action": "REMOVE_REDUNDANT",
                })
            continue

        previous_style = event_style
        seen_styles.add(event_style)
        if not related_switches:
            switch_warnings.append(f"{event_style}：產生款式轉換，但找不到對應 NEW／CO 記錄，需核對 ASP_CONFIRM。")
            continue

        target_day = event_date
        crd = production_row.get("latest_crd_date") or production_row.get("pocrd_date")
        if not crd:
            switch_warnings.append(f"{event_style}：缺少 CRD，無法安全安排 NEW／CO。")
            continue

        for switch_row in related_switches:
            switch_similar = str(switch_row.get("Similar_text") or "").strip()
            if (bool(switch_row.get("locked_bool"))
                    or bool(style_locks.get(switch_similar, False))
                    or (locked_only and not bool(switch_row.get("locked_bool")))):
                switch_warnings.append(f"{event_style}：NEW／CO 已鎖定，保留原日期。")
                continue
            old_day = switch_row["prod_date"]
            old_hours = _row_hours(switch_row)
            old_switch_type = str(switch_row.get("switch_type") or "").upper()
            switch_type = expected_switch_type or old_switch_type
            raw_switch_time = float(switch_row.get("switch_time") or 0)
            capacity_per_hour = float(switch_row.get("capacity_per_hour") or production_row.get("capacity_per_hour") or 0)
            divisor = raw_switch_time / 4.0 if switch_type == "CO" else raw_switch_time
            required_hours = divisor / capacity_per_hour if capacity_per_hour > 0 and divisor > 0 else old_hours
            if required_hours <= 1e-6:
                required_hours = old_hours

            # 先釋放原換款日期，再在關聯 PO 最早生產日預留換款工時。
            loads[old_day] = max(0.0, loads.get(old_day, 0.0) - old_hours)
            loads[target_day] = loads.get(target_day, 0.0) + required_hours
            overflow = max(0.0, loads[target_day] - daily_capacity)
            moved_back = []

            # 只推後目標日未鎖定的正常生產；優先推後 sequence 較大的生產段。
            if overflow > 1e-6:
                candidates = []
                for item in changes:
                    if item["to_date"] == target_day.isoformat():
                        source = row_by_id.get(item["id"])
                        if source and item["id"] not in fixed_ids:
                            candidates.append(("piece", item, source))
                for source in normal_rows:
                    if source["prod_date"] == target_day and source["id"] not in fixed_ids:
                        moved_hours_for_row = sum(float(item.get("hours") or 0) for item in changes if item["id"] == source["id"])
                        residual = max(0.0, _row_hours(source) - moved_hours_for_row)
                        if residual > 1e-6 and not any(kind == "row" and obj["id"] == source["id"] for kind, obj, _ in candidates):
                            candidates.append(("row", source, source))
                candidates.sort(key=lambda entry: (int(entry[2].get("sequence") or 0), int(entry[2]["id"])), reverse=True)

                for kind, obj, source in candidates:
                    if overflow <= 1e-6:
                        break
                    if kind == "piece":
                        segment_hours = float(obj.get("hours") or 0)
                        segment_qty = float(obj.get("qty") or 0)
                        from_day = date.fromisoformat(obj["from_date"])
                    else:
                        already_moved = sum(float(item.get("hours") or 0) for item in changes if item["id"] == source["id"])
                        segment_hours = max(0.0, _row_hours(source) - already_moved)
                        segment_qty = max(0.0, float(source.get("qty_int") or 0) - sum(float(item.get("qty") or 0) for item in changes if item["id"] == source["id"]))
                        from_day = source["prod_date"]
                    if segment_hours <= 1e-6:
                        continue
                    # 推到最早可用工作日；不得超過 CRD、FILTER 結束日或材料／款式可生產日。
                    material = source.get("standard_arrival_date")
                    available = available_dates.get(str(source.get("Similar_text") or "").strip())
                    earliest_later = max(target_day + timedelta(days=1), (material + timedelta(days=pre_leadtime_days)) if material else target_day + timedelta(days=1), available or target_day + timedelta(days=1))
                    latest_later = min(end, source.get("latest_crd_date") or source.get("pocrd_date") or end)
                    cursor = earliest_later
                    destination = None
                    while cursor <= latest_later:
                        if _workday(cursor, holidays) and loads.get(cursor, 0.0) + segment_hours <= daily_capacity + 1e-6:
                            destination = cursor
                            break
                        cursor += timedelta(days=1)
                    if destination is None:
                        continue
                    loads[target_day] = max(0.0, loads.get(target_day, 0.0) - segment_hours)
                    loads[destination] = loads.get(destination, 0.0) + segment_hours
                    overflow = max(0.0, loads[target_day] - daily_capacity)
                    if kind == "piece":
                        obj["to_date"] = destination.isoformat()
                        moved_back.append(("piece", obj, destination, segment_hours))
                    else:
                        pushed_change = {
                            "id": source["id"], "style": source.get("style_text") or "",
                            "similar": source.get("Similar_text") or "", "buy": source.get("buy_text") or "",
                            "mpo": source.get("mpo_text") or "", "qty": round(segment_qty, 4),
                            "from_date": from_day.isoformat(), "to_date": destination.isoformat(),
                            "material_date": material.isoformat() if material else "",
                            "available_date": available.isoformat() if available else "",
                            "crd_date": latest_later.isoformat(), "hours": round(segment_hours, 4),
                            "split": False, "reason": "NEW_CO_PUSH_BACK",
                        }
                        changes.append(pushed_change)
                        moved_back.append(("row", pushed_change, destination, segment_hours))

            if overflow > 1e-6:
                # LOCK 或後續日期容量阻擋時，完整回復本次已推後的生產段及換款日期。
                for move_kind, moved_item, moved_day, moved_hours in reversed(moved_back):
                    loads[moved_day] = max(0.0, loads.get(moved_day, 0.0) - moved_hours)
                    loads[target_day] = loads.get(target_day, 0.0) + moved_hours
                    if move_kind == "piece":
                        moved_item["to_date"] = target_day.isoformat()
                    elif moved_item in changes:
                        changes.remove(moved_item)
                loads[target_day] = max(0.0, loads.get(target_day, 0.0) - required_hours)
                loads[old_day] = loads.get(old_day, 0.0) + old_hours
                switch_warnings.append(
                    f"{event_style} {switch_type}：最早生產日 {target_day.isoformat()} 無法容納換款工時，已保留原日期（可能受 LOCK／後續產能限制）。"
                )
                continue

            switch_changes.append({
                "style": event_style, "order_id": order_id,
                "switch_type": switch_type, "from_date": old_day.isoformat(),
                "to_date": target_day.isoformat(), "hours": round(required_hours, 4),
                "action": ("RECLASSIFY_AND_MOVE" if switch_type != old_switch_type else "MOVE_TO_FIRST_PRODUCTION_DAY"),
            })

    changed_count = len(changed_ids)
    # 以有 PO 排程記錄的工作日計算前段空檔；BLANK placeholder 不視為生產。
    before_occupied = {}
    after_occupied = {}
    for row in rows:
        if is_blank(row):
            continue
        day = row["prod_date"]
        before_occupied[day] = before_occupied.get(day, 0) + 1
        after_occupied[day] = after_occupied.get(day, 0) + 1
    fully_moved_ids = set()
    for item in changes:
        old_date = date.fromisoformat(item["from_date"])
        new_date = date.fromisoformat(item["to_date"])
        # 部分拆分時，原日期仍保留剩餘數量；只有整筆移走才釋放原日期。
        if not item.get("split") and item["id"] not in fully_moved_ids:
            after_occupied[old_date] = max(0, after_occupied.get(old_date, 0) - 1)
            fully_moved_ids.add(item["id"])
        after_occupied[new_date] = after_occupied.get(new_date, 0) + 1

    # NEW／CO 在預覽中移動或移除後，同步修正每日是否有排程的統計。
    for item in switch_changes:
        old_day = date.fromisoformat(item["from_date"])
        after_occupied[old_day] = max(0, after_occupied.get(old_day, 0) - 1)
        if item["action"] == "MOVE_TO_FIRST_PRODUCTION_DAY":
            new_day = date.fromisoformat(item["to_date"])
            after_occupied[new_day] = after_occupied.get(new_day, 0) + 1

    work_dates = []
    current = start
    while current <= end:
        if _workday(current, holidays):
            work_dates.append(current)
        current += timedelta(days=1)
    def leading_blank_days(day_loads):
        count = 0
        for day in work_dates:
            if day_loads.get(day, 0.0) > 1e-6:
                break
            count += 1
        return count

    before_blank_days = leading_blank_days(before_occupied)
    after_blank_days = leading_blank_days(after_occupied)

    # 每日工時對照：原排程使用 before_loads；優化後使用最終 loads。
    capacity_dates = set(work_dates)
    capacity_dates.update(day for day, hours in before_loads.items() if hours > 1e-6)
    capacity_dates.update(day for day, hours in loads.items() if hours > 1e-6)
    daily_capacity_rows = []
    for day in sorted(capacity_dates):
        before_hours = round(before_loads.get(day, 0.0), 2)
        after_hours = round(loads.get(day, 0.0), 2)
        before_over = before_hours > daily_capacity + 1e-6
        after_over = after_hours > daily_capacity + 1e-6
        daily_capacity_rows.append({
            "date": day.isoformat(),
            "before_hours": before_hours,
            "before_remaining": round(daily_capacity - before_hours, 2),
            "before_utilization": round(before_hours / daily_capacity * 100, 1),
            "after_hours": after_hours,
            "after_remaining": round(daily_capacity - after_hours, 2),
            "after_utilization": round(after_hours / daily_capacity * 100, 1),
            "before_over_capacity": before_over,
            "after_over_capacity": after_over,
            "status": ("優化後超產能" if after_over else
                       "原排程超產能" if before_over else "正常"),
        })
    before_over_capacity_days = sum(1 for item in daily_capacity_rows if item["before_over_capacity"])
    after_over_capacity_days = sum(1 for item in daily_capacity_rows if item["after_over_capacity"])

    return {
        "factory": factory,
        "group": group,
        "date_from": start.isoformat(),
        "date_to": end.isoformat(),
        "daily_capacity_hours": daily_capacity,
        "pre_leadtime_days": pre_leadtime_days,
        "total_rows": len(rows),
        "movable_rows": len(movable),
        "fixed_rows": len(fixed_ids),
        "changed_count": changed_count,
        "moved_piece_count": len(changes),
        "moved_qty": round(moved_qty_total, 2),
        "moved_hours": round(moved_hours_total, 2),
        "unchanged_count": unchanged,
        "blocked_count": blocked,
        "blank_days_before": before_blank_days,
        "blank_days_after": after_blank_days,
        "before_over_capacity_days": before_over_capacity_days,
        "after_over_capacity_days": after_over_capacity_days,
        "after_full_days": sum(1 for item in daily_capacity_rows if abs(item["after_hours"] - daily_capacity) <= 0.01),
        "daily_capacity": daily_capacity_rows,
        "changes": changes,
        "switch_changes": switch_changes,
        "switch_warnings": switch_warnings,
        "switch_moved_count": sum(1 for item in switch_changes if item["action"] in {"MOVE_TO_FIRST_PRODUCTION_DAY", "RECLASSIFY_AND_MOVE"}),
        "stage2_grouped_count": stage2_moved_count,
        "stage2_grouped_qty": round(stage2_moved_qty, 2),
        "stage2_grouped_hours": round(stage2_moved_hours, 2),
        "stage2_warnings": stage2_warnings,
        "switch_summary_before": switch_summary_before,
        "switch_summary_after": switch_summary_after,
        "switch_removed_count": sum(1 for item in switch_changes if item["action"] == "REMOVE_REDUNDANT"),
        "write_back": False,
        "note": f"APS 上線前置 {pre_leadtime_days} 日曆天（標準到廠日 + 前置天數）；第二階段會先撤銷第一階段暫存移動，再將整個可調度範圍的未鎖定 PO 按 Similar_text 集中排產，允許提前或延後但遵守材料期、可生產日、CRD、每日產能及 LOCK；最後按歷史目前款式及歷史款式集合核對 NEW／CO。只預覽，不會寫入 Fcs_Dialy。",
    }
