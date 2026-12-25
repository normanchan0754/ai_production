import json

from django.apps import apps
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from datetime import date, datetime, timedelta
import calendar
from django.views.decorators.http import require_GET, require_POST


def _fcs_model():
    return apps.get_model("pki", "Fcs_Dialy")


@require_GET
def fcs_daily_page(request):
    APSFile = apps.get_model("pki", "APS_File")
    aps_file_id = request.GET.get("aps_file_id")
    record = get_object_or_404(APSFile, pk=aps_file_id) if aps_file_id else None
    return render(request, "ai_production/fcs_daily.html", {
        "factory": record.fty_text if record else "",
        "aps_file_id": record.pk if record else "",
        "aps_planstart_date": record.planstart_date.isoformat() if record and record.planstart_date else "",
        "aps_planend_date": record.planend_date.isoformat() if record and record.planend_date else "",
        "aps_hours_per_day": record.hours_per_day_int if record else 9,
        "aps_pre_leadtime": record.pre_leadtime_int if record else 7,
        "aps_ascending": record.ascending_int if record else 1,
        "aps_material_priority": record.material_priority_int if record else 1,
        # capacities、holiday、Sewing 都直接更新同一個 F_file，
        # 因此這個 URL 永遠指向目前 APS FILE 最新保存的 Excel。
        "aps_file_excel_url": record.F_file.url if record and record.F_file else "",
        "aps_file_excel_name": (
            record.F_file.name.rsplit("/", 1)[-1]
            if record and record.F_file else ""
        ),
    })


@require_GET
def fcs_daily_rows_api(request):
    FcsDaily = _fcs_model()
    qs = FcsDaily.objects.all()
    factory = request.GET.get("fty_text", "").strip()
    group = request.GET.get("group_text", "").strip()
    style = request.GET.get("style_text", "").strip()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    locked_only = request.GET.get("locked_only", "") == "1"
    aps_file_id = request.GET.get("aps_file_id", "").strip()

    if factory:
        qs = qs.filter(fty_text=factory)
    if group:
        qs = qs.filter(group_text=group)
    if style:
        qs = qs.filter(style_text__icontains=style)
    if date_from:
        qs = qs.filter(prod_date__gte=date_from)
    if date_to:
        qs = qs.filter(prod_date__lte=date_to)
    if locked_only:
        qs = qs.filter(locked_bool=True)

    qs = qs.order_by("fty_text", "group_text", "prod_date", "sequence", "id")
    total = qs.count()
    # 每條生產線只計算一次人數，避免同一 LINE 多個 STYLE 重複加總。
    ProductionLineStyle = apps.get_model("ai_production", "ProductionLineStyle")
    line_qs = ProductionLineStyle.objects.filter(fty_text=factory) if factory else ProductionLineStyle.objects.none()
    if group:
        line_qs = line_qs.filter(line_name=group)
    line_workers = {}
    for line_name, workers in line_qs.values_list("line_name", "workers"):
        line_workers[line_name] = max(line_workers.get(line_name, 0), int(workers or 0))
    sewing_workers = sum(line_workers.values())

    # SUMMARY 使用完整篩選結果，不受 GRID 最多顯示 2,000 筆限制。
    monthly = {}
    summary_records = qs.exclude(group_text__iexact="unplan").values_list(
        "group_text", "prod_date", "style_text", "qty_int", "fob_float", "hours_used"
    )
    for line_name, prod_date, style_text, qty, fob_unit, hours in summary_records:
        if not prod_date:
            continue
        month = prod_date.strftime("%Y%m")
        item = monthly.setdefault(month, {
            "month": month, "qty": 0.0, "amount": 0.0,
            "planned_hours": 0.0, "sewing_workers": sewing_workers,
        })
        if str(style_text or "").strip().upper() != "BLANK":
            planned_qty = float(qty or 0)
            item["qty"] += planned_qty
            item["amount"] += planned_qty * float(fob_unit or 0)
            item["planned_hours"] += float(hours or 0) * line_workers.get(line_name, 0)

    for item in monthly.values():
        item["average_per_hour"] = (
            item["amount"] / item["planned_hours"]
            if item["planned_hours"] else 0
        )

    # 可用工時按不同 GROUP 數、APS 每日工時及工作日計算。
    if factory and aps_file_id:
        APSFile = apps.get_model("pki", "APS_File")
        aps_record = APSFile.objects.filter(pk=aps_file_id, fty_text=factory).first()
    else:
        aps_record = None

    if aps_record:
        daily_hours = float(aps_record.hours_per_day_int or 0)
        Holiday = apps.get_model("pki", "Holiday")
        for month, item in monthly.items():
            month_start = datetime.strptime(month, "%Y%m").date().replace(day=1)
            month_end = month_start.replace(day=calendar.monthrange(month_start.year, month_start.month)[1])
            start_date = max(month_start, aps_record.planstart_date or month_start)
            end_date = min(month_end, aps_record.planend_date or month_end)
            if date_from:
                start_date = max(start_date, datetime.strptime(date_from, "%Y-%m-%d").date())
            if date_to:
                end_date = min(end_date, datetime.strptime(date_to, "%Y-%m-%d").date())
            holiday_dates = set()
            if start_date <= end_date:
                holiday_dates = set(Holiday.objects.filter(
                    hdate_date__range=(start_date, end_date)
                ).values_list("hdate_date", flat=True))
            workdays = 0
            current_date = start_date
            while current_date <= end_date:
                if current_date.weekday() < 6 and current_date not in holiday_dates:
                    workdays += 1
                current_date += timedelta(days=1)
            item["available_hours"] = sewing_workers * daily_hours * workdays
            item["remaining_hours"] = item["available_hours"] - item["planned_hours"]
            item["utilization"] = (
                item["planned_hours"] / item["available_hours"] * 100
                if item["available_hours"] else 0
            )
    else:
        for item in monthly.values():
            item["available_hours"] = 0
            item["remaining_hours"] = -item["planned_hours"]

    rows = list(qs.values(
        "id", "fty_text", "group_text", "style_text", "Similar_text",
        "buy_text", "mpo_text", "prod_date", "pocrd_date",
        "sequence", "qty_int", "dailyqty_int", "is_switch_record",
        "switch_type", "switch_time", "hours_used",
        "order_id", "locked_bool", "locked_at", "locked_by",
    )[:2000])

    # 對應到已鎖定生產列的 NEW／CO 也標示為固定。
    source_groups = {row["group_text"] for row in rows if row.get("group_text")}
    source_factories = {row["fty_text"] for row in rows if row.get("fty_text")}
    source_order_ids = {row["order_id"] for row in rows if row.get("order_id")}
    paired_switch_ids = set()
    if source_groups and source_factories and source_order_ids:
        context_rows = FcsDaily.objects.filter(
            fty_text__in=source_factories,
            group_text__in=source_groups,
            order_id__in=source_order_ids,
        ).order_by("prod_date", "sequence", "id").values(
            "id", "fty_text", "group_text", "style_text", "order_id",
            "prod_date", "sequence", "is_switch_record", "locked_bool",
        )
        pending_switches = {}
        for item in context_rows:
            key = (
                (item["fty_text"] or "").strip(),
                (item["group_text"] or "").strip(),
                (item["order_id"] or "").strip(),
                (item["style_text"] or "").strip(),
            )
            if not key[2]:
                continue
            if item["is_switch_record"]:
                pending_switches.setdefault(key, []).append(item["id"])
            else:
                if item["locked_bool"]:
                    paired_switch_ids.update(pending_switches.get(key, []))
                pending_switches.clear()
    for row in rows:
        if row["is_switch_record"]:
            row["status"] = (
                "🔒 NEW / CO（隨 LOCK 固定）"
                if row["locked_bool"] or row["id"] in paired_switch_ids
                else "NEW / CO"
            )
        else:
            row["status"] = "🔒 LOCK" if row["locked_bool"] else "UNLOCK"

    # SUMMARY 下方兩個唯讀 GRID 依相同篩選範圍彙整完整 FCS DAILY 結果。
    summary_source = qs.exclude(group_text__iexact="unplan").exclude(
        style_text__iexact="blank"
    ).exclude(is_switch_record=True).exclude(Similar_text="").values(
        "Similar_text", "prod_date", "qty_int", "locked_bool"
    )
    similar_summary_map = {}
    similar_values = set()
    for item in summary_source:
        similar = str(item.get("Similar_text") or "").strip()
        if not similar:
            continue
        similar_values.add(similar)
        entry = similar_summary_map.setdefault(similar, {
            "similar": similar, "start_date": None, "end_date": None,
            "total_qty": 0.0, "locked_qty": 0.0, "unlocked_qty": 0.0,
            "production_rows": 0,
        })
        prod_date = item.get("prod_date")
        if prod_date:
            date_value = prod_date.isoformat()
            if entry["start_date"] is None or date_value < entry["start_date"]:
                entry["start_date"] = date_value
            if entry["end_date"] is None or date_value > entry["end_date"]:
                entry["end_date"] = date_value
        qty = float(item.get("qty_int") or 0)
        entry["total_qty"] += qty
        entry["locked_qty" if item.get("locked_bool") else "unlocked_qty"] += qty
        entry["production_rows"] += 1

    line_query = qs.exclude(group_text__isnull=True).exclude(group_text="").exclude(
        group_text__iexact="unplan"
    )
    line_names = {
        value.strip()
        for value in line_query.values_list("group_text", flat=True).distinct()
        if value and value.strip()
    }
    line_settings = []
    if factory and line_names and similar_values:
        line_settings = list(ProductionLineStyle.objects.filter(
            fty_text=factory,
            line_name__in=line_names,
            Similar_text__in=similar_values,
        ).order_by("line_name", "LINE_PRIORITY", "Similar_text", "id").values(
            "line_name", "Similar_text", "capacity_per_hour", "switch_time",
            "style_available_date", "workers", "LINE_PRIORITY",
        ))
        for item in line_settings:
            item["capacity_per_hour"] = float(item["capacity_per_hour"] or 0)
            item["style_available_date"] = (
                item["style_available_date"].isoformat()
                if item["style_available_date"] else None
            )

    # 以 POAPS 的 order_id（工廠、MPO、CRD、STYLE、季別、BUY 組合鍵）
    # 對應 POUNPLAN 的標準到廠期，讓 FCS DAILY 每筆排程顯示原 PO 日期。
    POUNPLAN = apps.get_model("ai_production", "POUNPLAN")
    material_dates = {}
    po_rows = POUNPLAN.objects.filter(fty_text=factory).values(
        "fty_text", "mpo_text", "pocrd_date", "style_text",
        "season_text", "buy_text", "Material_date",
    ) if factory else []
    for po in po_rows:
        due_date = po.get("pocrd_date")
        due_key = due_date.strftime("%Y%m%d") if due_date else ""
        order_key = "|".join(str(value or "").strip() for value in (
            po.get("fty_text"), po.get("mpo_text"), due_key,
            po.get("style_text"), po.get("season_text"), po.get("buy_text"),
        ))
        material_date = po.get("Material_date")
        if material_date and (
            order_key not in material_dates or material_date < material_dates[order_key]
        ):
            material_dates[order_key] = material_date
    for row in rows:
        material_date = material_dates.get(str(row.get("order_id") or "").strip())
        row["material_date"] = material_date.isoformat() if material_date else ""

    # 可生產日期取自 LINE_STYLE（工廠 + 同款 + GROUP/生產線）。
    line_available_dates = {}
    line_items = ProductionLineStyle.objects.filter(
        fty_text=factory
    ).order_by("LINE_PRIORITY", "line_name", "id") if factory else []
    for line_item in line_items:
        key = (
            str(line_item.fty_text or "").strip(),
            str(line_item.Similar_text or "").strip(),
            str(line_item.line_name or "").strip(),
        )
        line_available_dates.setdefault(key, line_item.style_available_date)
    for row in rows:
        available_date = line_available_dates.get((
            str(row.get("fty_text") or "").strip(),
            str(row.get("Similar_text") or "").strip(),
            str(row.get("group_text") or "").strip(),
        ))
        row["available_date"] = available_date.isoformat() if available_date else ""

    # LINE_STYLE LOCK 的識別範圍是工廠 + Similar_text，不包含 GROUP。
    StyleSetting = apps.get_model("ai_production", "StyleSchedulingSetting")
    lock_settings = {
        (item["fty_text"], item["Similar_text"]): item["locked_bool"]
        for item in StyleSetting.objects.filter(
            fty_text__in={row["fty_text"] for row in rows},
            Similar_text__in={row["Similar_text"] for row in rows},
        ).values("fty_text", "Similar_text", "locked_bool")
    }
    for row in rows:
        row["line_style_locked_bool"] = lock_settings.get(
            (row["fty_text"], row["Similar_text"]), False
        )

    for row in rows:
        if row["prod_date"]:
            row["prod_date"] = row["prod_date"].isoformat()
        if row["pocrd_date"]:
            row["pocrd_date"] = row["pocrd_date"].isoformat()
        if row["locked_at"]:
            row["locked_at"] = row["locked_at"].isoformat()

    groups = []
    if factory:
        groups = list(
            FcsDaily.objects.filter(fty_text=factory)
            .exclude(group_text="").order_by("group_text")
            .values_list("group_text", flat=True).distinct()
        )
    filtered_groups = list(
        qs.exclude(group_text="").exclude(group_text__iexact="unplan")
        .order_by("group_text").values_list("group_text", flat=True).distinct()
    )
    return JsonResponse({
        "rows": rows,
        "total": total,
        "truncated": total > len(rows),
        "groups": groups,
        "filtered_groups": filtered_groups,
        "monthly_summary": [monthly[key] for key in sorted(monthly)],
        "similar_summary": [similar_summary_map[key] for key in sorted(similar_summary_map)],
        "line_settings": line_settings,
    }, json_dumps_params={"ensure_ascii": False})


@require_POST
def fcs_daily_lock_api(request):
    try:
        payload = json.loads(request.body or "{}")
        row_id = int(payload.get("id"))
        locked = payload.get("locked_bool")
        if not isinstance(locked, bool):
            raise ValueError("locked_bool must be boolean")
        factory = str(payload.get("fty_text") or "").strip()
        if not factory:
            raise ValueError("factory is required")
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        return JsonResponse({"ok": False, "error": f"參數錯誤：{exc}"}, status=400)

    FcsDaily = _fcs_model()
    StyleSetting = apps.get_model("ai_production", "StyleSchedulingSetting")
    with transaction.atomic():
        row_key = FcsDaily.objects.filter(
            pk=row_id, fty_text=factory
        ).values("fty_text", "Similar_text").first()
        if row_key is None:
            return JsonResponse({"ok": False, "error": "找不到這筆 FCS DAILY 記錄。"}, status=404)

        # 固定先鎖 LINE_STYLE 設定，再鎖 FCS row，與 LINE_STYLE UNLOCK 的鎖定順序一致。
        setting = StyleSetting.objects.select_for_update().filter(
            fty_text=row_key["fty_text"],
            Similar_text=row_key["Similar_text"],
        ).first()
        line_style_locked = bool(setting and setting.locked_bool)

        row = FcsDaily.objects.select_for_update().filter(
            pk=row_id, fty_text=factory
        ).first()
        if row is None:
            return JsonResponse({"ok": False, "error": "找不到這筆 FCS DAILY 記錄。"}, status=404)

        # FCS DAILY LOCK 必須建立在同工廠 + Similar_text 的 LINE_STYLE LOCK 之上。
        if locked and not line_style_locked:
            return JsonResponse({
                "ok": False,
                "error": "必須先啟用此款式的 LINE_STYLE LOCK，才能 LOCK FCS DAILY。",
            }, status=409)

        row.locked_bool = locked
        row.locked_at = datetime.now() if locked else None
        row.locked_by = (
            request.user.get_username() if locked and request.user.is_authenticated else ""
        )
        row.save(update_fields=["locked_bool", "locked_at", "locked_by"])

    return JsonResponse({
        "ok": True,
        "id": row.pk,
        "locked_bool": row.locked_bool,
        "locked_at": row.locked_at.isoformat() if row.locked_at else None,
        "locked_by": row.locked_by,
    }, json_dumps_params={"ensure_ascii": False})


@require_GET
def fcs_daily_group_optimize_api(request):
    """FCS DAILY 獨立 GROUP OPTIMIZE 預覽 API；只讀取，不寫回排程。"""
    from django.core.exceptions import ValidationError
    from .fcs_group_optimizer import build_fcs_group_optimize_preview

    try:
        result = build_fcs_group_optimize_preview(
            factory=request.GET.get("fty_text", ""),
            group=request.GET.get("group_text", ""),
            style=request.GET.get("style_text", ""),
            date_from=request.GET.get("date_from", ""),
            date_to=request.GET.get("date_to", ""),
            locked_only=request.GET.get("locked_only", "") == "1",
            aps_file_id=request.GET.get("aps_file_id", ""),
        )
        return JsonResponse({"ok": True, **result}, json_dumps_params={"ensure_ascii": False})
    except ValidationError as exc:
        return JsonResponse({"ok": False, "error": "；".join(exc.messages)}, status=400)
    except Exception as exc:
        return JsonResponse({"ok": False, "error": f"GROUP OPTIMIZE 預覽失敗：{exc}"}, status=500)


@require_GET
def fcs_material_delay_report_api(request):
    """Read-only report for PO quantity not scheduled by the selected schedule deadline."""
    from .fcs_material_delay_service import build_fcs_material_delay_report

    factory = request.GET.get("fty_text", "").strip()
    try:
        summary, rows, filter_options = build_fcs_material_delay_report(
            factory,
            schedule_deadline=request.GET.get("schedule_deadline", ""),
            customer_filter=request.GET.get("customer_text", ""),
            buy_filter=request.GET.get("buy_text", ""),
            material_date_to=request.GET.get("material_date_to", ""),
            search_text=request.GET.get("search_text", ""),
        )
    except Exception as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    return JsonResponse({
        "ok": True,
        "summary": summary,
        "filter_options": filter_options,
        "rows": rows[:5000],
        "total": len(rows),
        "truncated": len(rows) > 5000,
    }, json_dumps_params={"ensure_ascii": False})



@require_GET
def fcs_early_production_report_api(request):
    """Read-only report for FCS DAILY quantities scheduled before each order CRD."""
    from .fcs_early_production_service import build_fcs_early_production_report

    factory = request.GET.get("fty_text", "").strip()
    try:
        summary, rows, filter_options = build_fcs_early_production_report(
            factory,
            customer_filter=request.GET.get("customer_text", ""),
            buy_filter=request.GET.get("buy_text", ""),
            search_text=request.GET.get("search_text", ""),
            early_days_min=request.GET.get("early_days_min", ""),
            crd_date_to=request.GET.get("crd_date_to", ""),
        )
    except Exception as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    return JsonResponse({
        "ok": True,
        "summary": summary,
        "filter_options": filter_options,
        "rows": rows[:5000],
        "total": len(rows),
        "truncated": len(rows) > 5000,
    }, json_dumps_params={"ensure_ascii": False})


@require_GET
def fcs_unplan_report_api(request):
    """依 POUNPLAN + FCS_DAILY 即時計算工廠未排數量及 FOB。"""
    from .fcs_unplan_service import build_fcs_unplan_report

    factory = request.GET.get("fty_text", "").strip()
    style_filter = request.GET.get("style_text", "").strip()
    customer_filter = request.GET.get("customer_text", "").strip()
    due_month = request.GET.get("due_month", "").strip()
    only_unplan = request.GET.get("only_unplan", "1") == "1"

    if not factory:
        return JsonResponse({"ok": False, "error": "請先指定工廠。"}, status=400)

    try:
        summary, result, filter_options = build_fcs_unplan_report(
            factory,
            style_filter=style_filter,
            only_unplan=only_unplan,
            customer_filter=customer_filter,
            due_month=due_month,
            buy_filter=request.GET.get("buy_text", "").strip(),
            include_filter_options=True,
        )
    except Exception as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    return JsonResponse({
        "ok": True,
        "summary": summary,
        "filter_options": filter_options,
        "rows": result[:5000],
        "total": len(result),
        "truncated": len(result) > 5000,
    }, json_dumps_params={"ensure_ascii": False})



@require_GET
def fcs_capacity_heatmap_api(request):
    """Return all GROUP/month capacity and labor-hour utilization for one APS FILE."""
    APSFile = apps.get_model("pki", "APS_File")
    Holiday = apps.get_model("pki", "Holiday")
    ProductionLineStyle = apps.get_model("ai_production", "ProductionLineStyle")
    FcsDaily = _fcs_model()

    factory = request.GET.get("fty_text", "").strip()
    aps_file_id = request.GET.get("aps_file_id", "").strip()
    if not factory or not aps_file_id:
        return JsonResponse({"ok": False, "error": "缺少工廠或 APS FILE。"}, status=400)

    aps = APSFile.objects.filter(pk=aps_file_id, fty_text=factory).first()
    if aps is None:
        return JsonResponse({"ok": False, "error": "找不到 APS FILE。"}, status=404)

    start_date = aps.planstart_date
    end_date = aps.planend_date
    if not start_date or not end_date or start_date > end_date:
        return JsonResponse({"ok": False, "error": "APS FILE 日期範圍不正確。"}, status=400)

    daily_hours = float(aps.hours_per_day_int or 0)

    # One worker count per line; ProductionLineStyle can contain multiple STYLE rows.
    workers_by_group = {}
    line_rows = ProductionLineStyle.objects.filter(
        fty_text=factory
    ).exclude(line_name="").values_list("line_name", "workers")
    for group, workers in line_rows:
        workers_by_group[group] = max(
            workers_by_group.get(group, 0), int(workers or 0)
        )
    groups = sorted(
        group for group, workers in workers_by_group.items() if workers > 0
    )

    months = []
    current_month = start_date.replace(day=1)
    while current_month <= end_date:
        months.append(current_month.strftime("%Y%m"))
        if current_month.month == 12:
            current_month = current_month.replace(
                year=current_month.year + 1, month=1
            )
        else:
            current_month = current_month.replace(month=current_month.month + 1)

    available_map = {}
    for group in groups:
        workers = workers_by_group[group]
        for month in months:
            month_start = datetime.strptime(month, "%Y%m").date().replace(day=1)
            month_end = month_start.replace(
                day=calendar.monthrange(month_start.year, month_start.month)[1]
            )
            period_start = max(start_date, month_start)
            period_end = min(end_date, month_end)
            holiday_dates = set()
            if period_start <= period_end:
                holiday_dates = set(Holiday.objects.filter(
                    hdate_date__range=(period_start, period_end)
                ).values_list("hdate_date", flat=True))

            workdays = 0
            current_date = period_start
            while current_date <= period_end:
                if current_date.weekday() < 6 and current_date not in holiday_dates:
                    workdays += 1
                current_date += timedelta(days=1)

            available_map[(group, month)] = workers * daily_hours * workdays

    planned_map = {
        (group, month): 0.0 for group in groups for month in months
    }
    planned_rows = FcsDaily.objects.filter(
        fty_text=factory,
        prod_date__range=(start_date, end_date),
    ).exclude(
        group_text__iexact="unplan"
    ).exclude(
        style_text__iexact="BLANK"
    ).values_list(
        "group_text", "prod_date", "style_text", "Similar_text",
        "qty_int", "fob_float", "hours_used",
    )

    detail_map = {}
    for group, prod_date, style, similar, qty, fob_unit, hours in planned_rows:
        if group not in workers_by_group or not prod_date:
            continue
        month = prod_date.strftime("%Y%m")
        key = (group, month)
        if key in planned_map:
            workers = workers_by_group[group]
            planned_map[key] += float(hours or 0) * workers

            detail_key = (group, month, str(style or "").strip(), str(similar or "").strip())
            item = detail_map.setdefault(detail_key, {
                "group": group,
                "month": month,
                "style": str(style or "").strip(),
                "similar": str(similar or "").strip(),
                "qty": 0.0,
                "amount": 0.0,
                "planned_hours": 0.0,
            })
            row_qty = float(qty or 0)
            row_amount = row_qty * float(fob_unit or 0)
            item["qty"] += row_qty
            item["amount"] += row_amount
            item["planned_hours"] += float(hours or 0) * workers

    detail_rows = []
    for item in detail_map.values():
        item["fob"] = item["amount"] / item["qty"] if item["qty"] else 0
        item["average_per_hour"] = (
            item["amount"] / item["planned_hours"]
            if item["planned_hours"] else 0
        )
        detail_rows.append({
            **item,
            "qty": round(item["qty"], 2),
            "fob": round(item["fob"], 2),
            "planned_hours": round(item["planned_hours"], 2),
            "amount": round(item["amount"], 2),
            "average_per_hour": round(item["average_per_hour"], 2),
        })
    detail_rows.sort(key=lambda row: (
        row["group"], row["month"], row["style"], row["similar"]
    ))

    rows = []
    for group in groups:
        for month in months:
            available = available_map[(group, month)]
            planned = planned_map[(group, month)]
            remaining = available - planned
            utilization = planned / available * 100 if available else 0
            rows.append({
                "group": group,
                "month": month,
                "available_hours": round(available, 2),
                "planned_hours": round(planned, 2),
                "remaining_hours": round(remaining, 2),
                "utilization": round(utilization, 1),
            })

    return JsonResponse({
        "ok": True,
        "months": months,
        "groups": groups,
        "rows": rows,
        "detail_rows": detail_rows,
    }, json_dumps_params={"ensure_ascii": False})



@require_GET
def fcs_cross_line_unplan_preview_api(request):
    """
    Read-only preview: rank C08 (or selected GROUP) schedules that are also
    being produced on other lines. Lower STYLE_IMPORTANCE means higher APS
    priority, so larger values are considered later and listed first.
    No FCS_DAILY or POUNPLAN rows are changed.
    """
    from django.core.exceptions import ValidationError

    FcsDaily = _fcs_model()
    StyleSetting = apps.get_model("ai_production", "StyleSchedulingSetting")

    factory = request.GET.get("fty_text", "").strip()
    target_group = request.GET.get("group_text", "").strip()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    if not factory or not target_group:
        return JsonResponse(
            {"ok": False, "error": "請提供 fty_text 及 group_text。"},
            status=400, json_dumps_params={"ensure_ascii": False},
        )
    if date_from and date_to and date_from > date_to:
        return JsonResponse(
            {"ok": False, "error": "date_to 不可早於 date_from。"},
            status=400, json_dumps_params={"ensure_ascii": False},
        )

    qs = FcsDaily.objects.filter(fty_text=factory).exclude(
        group_text__iexact="unplan"
    ).exclude(style_text__iexact="BLANK")
    if date_from:
        qs = qs.filter(prod_date__gte=date_from)
    if date_to:
        qs = qs.filter(prod_date__lte=date_to)

    source = list(qs.values(
        "id", "group_text", "style_text", "Similar_text", "prod_date",
        "qty_int", "hours_used", "locked_bool", "is_switch_record",
    ))
    production = [
        row for row in source
        if not row["is_switch_record"]
        and str(row["Similar_text"] or "").strip()
        and float(row["qty_int"] or 0) > 0
    ]

    line_groups = {}
    target_rows = {}
    for row in production:
        similar = str(row["Similar_text"] or "").strip()
        line_name = str(row["group_text"] or "").strip()
        if not similar or not line_name:
            continue
        line_groups.setdefault(similar, set()).add(line_name)
        if line_name == target_group:
            target_rows.setdefault(similar, []).append(row)

    settings = {
        str(row["Similar_text"] or "").strip(): row
        for row in StyleSetting.objects.filter(fty_text=factory).values(
            "Similar_text", "STYLE_IMPORTANCE", "locked_bool"
        )
    }

    candidates = []
    for similar, groups in line_groups.items():
        if target_group not in groups or len(groups) < 2:
            continue
        rows = target_rows.get(similar, [])
        if not rows:
            continue
        setting = settings.get(similar, {})
        style_locked = bool(setting.get("locked_bool", False))
        movable = [
            row for row in rows
            if not bool(row.get("locked_bool")) and not style_locked
        ]
        locked = [row for row in rows if bool(row.get("locked_bool"))]
        importance = int(setting.get("STYLE_IMPORTANCE") or 0)
        candidates.append({
            "similar": similar,
            "style_importance": importance,
            "producing_groups": sorted(groups),
            "other_groups": sorted(groups - {target_group}),
            "target_group": target_group,
            "target_rows": len(rows),
            "target_qty": round(sum(float(x.get("qty_int") or 0) for x in rows), 2),
            "target_hours": round(sum(float(x.get("hours_used") or 0) for x in rows), 2),
            "locked_rows": len(locked),
            "locked_qty": round(sum(float(x.get("qty_int") or 0) for x in locked), 2),
            "releasable_rows": len(movable),
            "releasable_qty": round(sum(float(x.get("qty_int") or 0) for x in movable), 2),
            "releasable_hours": round(sum(float(x.get("hours_used") or 0) for x in movable), 2),
            "line_style_locked": style_locked,
            "release_row_ids": [int(x["id"]) for x in movable],
            "first_prod_date": min(x["prod_date"] for x in rows if x["prod_date"]).isoformat()
                if any(x["prod_date"] for x in rows) else "",
            "last_prod_date": max(x["prod_date"] for x in rows if x["prod_date"]).isoformat()
                if any(x["prod_date"] for x in rows) else "",
        })

    # APS: STYLE_IMPORTANCE 數值越小越優先；越大的數值越靠後。
    candidates.sort(key=lambda item: (-item["style_importance"], item["similar"]))
    return JsonResponse({
        "ok": True,
        "factory": factory,
        "target_group": target_group,
        "date_from": date_from,
        "date_to": date_to,
        "rule": "只列出同一 Similar 在至少兩條產線有實際生產的款式；STYLE_IMPORTANCE 越大越靠後；只計算目標 GROUP 非 LOCK 且非 LINE_STYLE LOCK 的可釋放列。",
        "candidate_count": len(candidates),
        "releasable_qty_total": round(sum(x["releasable_qty"] for x in candidates), 2),
        "releasable_hours_total": round(sum(x["releasable_hours"] for x in candidates), 2),
        "candidates": candidates,
    }, json_dumps_params={"ensure_ascii": False})

@require_GET
def fcs_cross_line_replenishment_preview_api(request):
    """
    Read-only APS simulation: release cross-line Similar schedules dynamically
    and preview replenishment of other unplanned POs into one target GROUP.
    """
    from django.core.exceptions import ValidationError
    from django.utils.dateparse import parse_date

    APSFile = apps.get_model("pki", "APS_File")
    aps_file_id = request.GET.get("aps_file_id", "").strip()
    target_group = request.GET.get("group_text", "").strip()
    date_from_text = request.GET.get("date_from", "").strip()
    date_to_text = request.GET.get("date_to", "").strip()

    if not aps_file_id or not target_group:
        return JsonResponse(
            {"ok": False, "error": "請提供 aps_file_id 及 group_text。"},
            status=400, json_dumps_params={"ensure_ascii": False},
        )

    date_from = parse_date(date_from_text) if date_from_text else None
    date_to = parse_date(date_to_text) if date_to_text else None
    if (date_from_text and date_from is None) or (date_to_text and date_to is None):
        return JsonResponse(
            {"ok": False, "error": "date_from / date_to 必須使用 YYYY-MM-DD。"},
            status=400, json_dumps_params={"ensure_ascii": False},
        )
    if date_from and date_to and date_from > date_to:
        return JsonResponse(
            {"ok": False, "error": "date_to 不可早於 date_from。"},
            status=400, json_dumps_params={"ensure_ascii": False},
        )

    try:
        aps_file = get_object_or_404(APSFile, pk=aps_file_id)
        from .poaps_replan_service import preview_cross_line_replenishment

        result = preview_cross_line_replenishment(
            aps_file=aps_file,
            target_group=target_group,
            date_from=date_from,
            date_to=date_to,
        )
        return JsonResponse(result, json_dumps_params={"ensure_ascii": False})
    except ValidationError as exc:
        return JsonResponse(
            {"ok": False, "error": str(exc)},
            status=400, json_dumps_params={"ensure_ascii": False},
        )
    except Exception as exc:
        return JsonResponse(
            {"ok": False, "error": f"APS PREVIEW 執行失敗：{exc}"},
            status=500, json_dumps_params={"ensure_ascii": False},
        )
