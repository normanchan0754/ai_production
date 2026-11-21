from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from django.apps import apps
from django.core.exceptions import ValidationError


EPSILON = 1e-8


def build_group_optimization_preview(aps_file, group):
    """
    Read-only POAPS optimizer for one GROUP.
    LOCK handling is intentionally skipped at this stage: any DAILY LOCK
    in the selected GROUP stops the preview rather than being moved.
    """
    factory = (aps_file.fty_text or "").strip()
    group = str(group or "").strip()
    seasons = [
        value.strip()
        for value in (aps_file.season_text or "").split(",")
        if value.strip()
    ]
    if not factory or not group:
        raise ValidationError("缺少工廠或 GROUP。")

    FcsDaily = apps.get_model("pki", "Fcs_Dialy")
    ProductionLineStyle = apps.get_model("ai_production", "ProductionLineStyle")
    FactoryCalendar = apps.get_model("pki", "FactoryCalendar")

    qs = FcsDaily.objects.filter(
        fty_text=factory, group_text=group, prod_date__isnull=False
    )
    if seasons:
        qs = qs.filter(season_text__in=seasons)

    source = list(qs.order_by("prod_date", "sequence", "id").values(
        "id", "group_text", "style_text", "Similar_text", "buy_text",
        "mpo_text", "season_text", "prod_date", "qty_int", "pocrd_date",
        "sequence", "order_id", "hours_used", "switch_time",
        "is_switch_record", "switch_type", "locked_bool",
    ))
    if not source:
        raise ValidationError("所選 GROUP 沒有 FCS_DAILY 排產資料。")

    locked_count = sum(1 for row in source if row["locked_bool"])
    if locked_count:
        raise ValidationError(
            f"所選 GROUP 尚有 {locked_count} 筆 DAILY LOCK；"
            "目前階段只支援全部沒有 DAILY LOCK 的 GROUP。"
        )

    production = [
        row for row in source
        if not row["is_switch_record"]
        and str(row["style_text"] or "").strip().upper() != "BLANK"
        and str(row["Similar_text"] or "").strip()
        and float(row["qty_int"] or 0) > EPSILON
    ]
    if not production:
        raise ValidationError("所選 GROUP 沒有可優化的實際生產數量。")

    # Each order remains an independent demand bucket. The extra fields in
    # the key protect older data where order_id may have been reused.
    orders = {}
    date_ranges = defaultdict(list)
    for row in production:
        order_id = str(row["order_id"] or "").strip()
        if not order_id:
            raise ValidationError(
                f"FCS_DAILY ID {row['id']} 缺少 ORDER_ID；"
                "為避免把不同訂單合併，已停止優化。"
            )
        similar = str(row["Similar_text"] or "").strip()
        style = str(row["style_text"] or "").strip()
        key = (
            order_id, str(row["season_text"] or "").strip(),
            str(row["buy_text"] or "").strip(),
            str(row["mpo_text"] or "").strip(), style, similar,
        )
        crd = row["pocrd_date"]
        if key not in orders:
            orders[key] = {
                "order_id": order_id,
                "season": str(row["season_text"] or "").strip(),
                "buy": str(row["buy_text"] or "").strip(),
                "mpo": str(row["mpo_text"] or "").strip(),
                "style": style,
                "similar": similar,
                "crd": crd,
                "qty": 0.0,
                "remaining": 0.0,
            }
        elif orders[key]["crd"] != crd:
            raise ValidationError(
                f"ORDER_ID {order_id} 的 CRD 不一致，不能安全合併。"
            )
        orders[key]["qty"] += float(row["qty_int"] or 0)
        date_ranges[similar].append(row["prod_date"])

    for order in orders.values():
        order["remaining"] = order["qty"]
    ranges = {
        similar: (min(values), max(values))
        for similar, values in date_ranges.items()
    }

    settings = list(
        ProductionLineStyle.objects.filter(
            fty_text=factory, line_name=group,
            Similar_text__in=list(ranges.keys()),
        ).order_by("Similar_text", "LINE_PRIORITY", "id").values(
            "Similar_text", "capacity_per_hour", "switch_time",
            "style_available_date", "LINE_PRIORITY",
        )
    )
    setting_map = defaultdict(list)
    for item in settings:
        setting_map[item["Similar_text"]].append(item)

    for similar in ranges:
        matched = setting_map.get(similar, [])
        if len(matched) != 1:
            reason = "缺少" if not matched else "重複"
            raise ValidationError(
                f"GROUP {group} / SIMILAR {similar} 的 LINE_STYLE 產能設定{reason}，"
                "請先修正設定。"
            )
        if float(matched[0]["capacity_per_hour"] or 0) <= 0:
            raise ValidationError(
                f"GROUP {group} / SIMILAR {similar} 的時產能必須大於 0。"
            )

    first_date = min(start for start, end in ranges.values())
    last_date = max(end for start, end in ranges.values())
    calendar_rows = {
        item.work_date: {
            "is_workday": item.is_workday,
            "work_hours": float(item.work_hours or 0),
            "ot_hours": float(item.ot_hours or 0),
        }
        for item in FactoryCalendar.objects.filter(
            factory_text=factory,
            work_date__gte=first_date,
            work_date__lte=last_date,
        )
    }

    Holiday = apps.get_model("pki", "Holiday")
    holiday_dates = set(Holiday.objects.filter(
        hdate_date__gte=first_date,
        hdate_date__lte=last_date,
    ).values_list("hdate_date", flat=True))

    defaulted_calendar_days = 0
    day = first_date
    while day <= last_date:
        if day not in calendar_rows:
            defaults = FactoryCalendar.default_for_date(day)
            is_workday = defaults["is_workday"] and day not in holiday_dates
            calendar_rows[day] = {
                "is_workday": is_workday,
                "work_hours": float(defaults["work_hours"]) if is_workday else 0.0,
                "ot_hours": 0.0,
            }
            defaulted_calendar_days += 1
        day += timedelta(days=1)

    # Existing CO records prove that the style already existed on this line.
    # The first appearance of any other style follows the APS NEW rule.
    history_styles = {
        str(row["style_text"] or "").strip()
        for row in source
        if row["is_switch_record"]
        and str(row["switch_type"] or "").strip().upper() == "CO"
        and str(row["style_text"] or "").strip()
    }

    pending = list(orders.values())
    optimized_rows = []
    daily_summary = []
    current_style = ""
    sequence_by_date = defaultdict(int)
    day = first_date

    while day <= last_date:
        calendar = calendar_rows[day]
        day_capacity = (
            float(calendar["work_hours"] or 0) + float(calendar["ot_hours"] or 0)
            if calendar["is_workday"] else 0.0
        )
        available_hours = max(0.0, day_capacity)
        used_production_hours = 0.0
        used_switch_hours = 0.0
        day_start_count = len(optimized_rows)

        # CRD is the primary priority. Keeping the current style is only a
        # tie-breaker, so it cannot overtake an earlier CRD.
        while available_hours > EPSILON:
            eligible = [
                order for order in pending
                if order["remaining"] > EPSILON
                and ranges[order["similar"]][0] <= day <= ranges[order["similar"]][1]
                and (
                    not setting_map[order["similar"]][0]["style_available_date"]
                    or setting_map[order["similar"]][0]["style_available_date"] <= day
                )
            ]
            if not eligible:
                break
            eligible.sort(key=lambda order: (
                order["crd"] is None,
                order["crd"] or day,
                0 if order["style"] == current_style else 1,
                order["order_id"], order["buy"], order["mpo"],
            ))
            allocated = False
            for order in eligible:
                setting = setting_map[order["similar"]][0]
                capacity_per_hour = float(setting["capacity_per_hour"])
                switch_hours = 0.0
                switch_type = ""
                if current_style != order["style"]:
                    switch_type = "CO" if order["style"] in history_styles else "NEW"
                    switch_basis = float(setting["switch_time"] or 0)
                    if switch_type == "CO":
                        switch_basis /= 4.0
                    switch_hours = switch_basis / capacity_per_hour if switch_basis > 0 else 0.0
                if switch_hours >= available_hours - EPSILON:
                    continue

                production_hours = available_hours - switch_hours
                possible_qty = production_hours * capacity_per_hour
                quantity = min(order["remaining"], possible_qty)
                if quantity <= EPSILON:
                    continue

                if switch_hours > EPSILON:
                    sequence_by_date[day] += 1
                    optimized_rows.append({
                        "date": day.isoformat(),
                        "sequence": sequence_by_date[day],
                        "style": order["style"],
                        "similar": order["similar"],
                        "buy": order["buy"],
                        "mpo": order["mpo"],
                        "season": order["season"],
                        "crd": order["crd"].isoformat() if order["crd"] else None,
                        "order_id": order["order_id"],
                        "qty": 0.0,
                        "hours_used": switch_hours,
                        "is_switch": True,
                        "switch_type": switch_type,
                    })
                    available_hours -= switch_hours
                    used_switch_hours += switch_hours

                actual_hours = quantity / capacity_per_hour
                available_hours -= actual_hours
                used_production_hours += actual_hours
                sequence_by_date[day] += 1
                optimized_rows.append({
                    "date": day.isoformat(),
                    "sequence": sequence_by_date[day],
                    "style": order["style"],
                    "similar": order["similar"],
                    "buy": order["buy"],
                    "mpo": order["mpo"],
                    "season": order["season"],
                    "crd": order["crd"].isoformat() if order["crd"] else None,
                    "order_id": order["order_id"],
                    "qty": quantity,
                    "hours_used": actual_hours,
                    "is_switch": False,
                    "switch_type": "",
                })
                order["remaining"] -= quantity
                current_style = order["style"]
                history_styles.add(order["style"])
                allocated = True
                break
            if not allocated:
                break

        daily_summary.append({
            "date": day.isoformat(),
            "capacity_hours": day_capacity,
            "production_hours": used_production_hours,
            "switch_hours": used_switch_hours,
            "used_hours": used_production_hours + used_switch_hours,
            "available_hours": max(0.0, available_hours),
            "production_rows": sum(
                1 for row in optimized_rows[day_start_count:]
                if not row["is_switch"]
            ),
            "switch_rows": sum(
                1 for row in optimized_rows[day_start_count:]
                if row["is_switch"]
            ),
        })
        day += timedelta(days=1)

    order_summary = []
    for order in sorted(orders.values(), key=lambda item: (
        item["crd"] is None, item["crd"] or last_date,
        item["order_id"], item["buy"], item["mpo"],
    )):
        scheduled = order["qty"] - order["remaining"]
        order_summary.append({
            "order_id": order["order_id"],
            "style": order["style"],
            "similar": order["similar"],
            "buy": order["buy"],
            "mpo": order["mpo"],
            "crd": order["crd"].isoformat() if order["crd"] else None,
            "original_qty": order["qty"],
            "scheduled_qty": scheduled,
            "unscheduled_qty": max(0.0, order["remaining"]),
        })

    baseline_rows = [{
        "id": row["id"],
        "date": row["prod_date"].isoformat(),
        "sequence": row["sequence"],
        "style": row["style_text"],
        "similar": row["Similar_text"],
        "buy": row["buy_text"],
        "mpo": row["mpo_text"],
        "crd": row["pocrd_date"].isoformat() if row["pocrd_date"] else None,
        "order_id": row["order_id"],
        "qty": float(row["qty_int"] or 0),
        "hours_used": float(row["hours_used"] or 0),
    } for row in sorted(production, key=lambda item: (
        item["prod_date"], item["sequence"], item["id"]
    ))]

    original_qty = sum(item["qty"] for item in orders.values())
    scheduled_qty = sum(item["qty"] for item in orders.values()) - sum(
        item["remaining"] for item in orders.values()
    )
    unscheduled_qty = sum(item["remaining"] for item in orders.values())
    return {
        "factory": factory,
        "group": group,
        "start_date": first_date.isoformat(),
        "end_date": last_date.isoformat(),
        "original_qty": original_qty,
        "scheduled_qty": scheduled_qty,
        "unscheduled_qty": unscheduled_qty,
        "order_count": len(orders),
        "baseline_rows": baseline_rows,
        "optimized_rows": optimized_rows,
        "daily_summary": daily_summary,
        "order_summary": order_summary,
        "confirmable": unscheduled_qty <= 0.01,
        "read_only": True,
        "lock_mode": "NO_DAILY_LOCK_ONLY",
        "defaulted_calendar_days": defaulted_calendar_days,
    }
