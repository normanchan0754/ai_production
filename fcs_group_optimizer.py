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
        "capacity_per_hour",
    ))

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
        "changed_count": changed_count,\n        "moved_piece_count": len(changes),\n        "moved_qty": round(moved_qty_total, 2),\n        "moved_hours": round(moved_hours_total, 2),
        "unchanged_count": unchanged,
        "blocked_count": blocked,
        "blank_days_before": before_blank_days,
        "blank_days_after": after_blank_days,
        "before_over_capacity_days": before_over_capacity_days,
        "after_over_capacity_days": after_over_capacity_days,\n        "after_full_days": sum(1 for item in daily_capacity_rows if abs(item["after_hours"] - daily_capacity) <= 0.01),
        "daily_capacity": daily_capacity_rows,
        "changes": changes,
        "write_back": False,
        "note": f"APS 上線前置 {pre_leadtime_days} 日曆天（標準到廠日 + 前置天數）；允許按數量與工時比例拆分未鎖定 PO，以填補較早工作日剩餘產能；只預覽，不會寫入 Fcs_Dialy。",
    }
