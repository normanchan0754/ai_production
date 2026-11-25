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
    else:
        for item in monthly.values():
            item["available_hours"] = 0
            item["remaining_hours"] = -item["planned_hours"]

    rows = list(qs.values(
        "id", "fty_text", "group_text", "style_text", "Similar_text",
        "buy_text", "mpo_text", "prod_date", "pocrd_date",
        "sequence", "qty_int", "dailyqty_int",
        "order_id", "locked_bool", "locked_at", "locked_by",
    )[:2000])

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
    return JsonResponse({
        "rows": rows,
        "total": total,
        "truncated": total > len(rows),
        "groups": groups,
        "monthly_summary": [monthly[key] for key in sorted(monthly)],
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
def fcs_unplan_report_api(request):
    """依 POUNPLAN + FCS_DAILY 即時計算工廠未排數量及 FOB。"""
    POUNPLAN = apps.get_model("ai_production", "POUNPLAN")
    FcsDaily = _fcs_model()

    factory = request.GET.get("fty_text", "").strip()
    style_filter = request.GET.get("style_text", "").strip()
    only_unplan = request.GET.get("only_unplan", "1") == "1"

    if not factory:
        return JsonResponse({"ok": False, "error": "請先指定工廠。"}, status=400)

    def build_order_key(item):
        due_date = item.get("pocrd_date")
        if hasattr(due_date, "strftime"):
            due_key = due_date.strftime("%Y%m%d")
        else:
            due_key = str(due_date or "").replace("-", "")[:8]
        values = (
            item.get("fty_text"),
            item.get("mpo_text"),
            due_key,
            item.get("style_text"),
            item.get("season_text"),
            item.get("buy_text"),
        )
        return "|".join(str(value or "").strip() for value in values)

    # 與 UNPLAN MANAGEMENT 使用相同的訂單 KEY，避免兩個頁面的統計口徑不同。
    po_rows = POUNPLAN.objects.filter(fty_text=factory).values(
        "fty_text", "mpo_text", "pocrd_date", "style_text",
        "season_text", "buy_text", "customer_text", "poqty_int",
        "unplanqty_int", "fob_float", "Similar_text",
    )

    orders = {}
    for item in po_rows:
        key = build_order_key(item)
        order = orders.get(key)
        if order is None:
            order = {
                **item,
                "order_key": key,
                "po_qty": 0,
                "unplan_base_qty": 0,
                "fcs_qty": 0,
                "groups": set(),
            }
            orders[key] = order
        order["po_qty"] += int(item.get("poqty_int") or 0)
        order["unplan_base_qty"] += int(item.get("unplanqty_int") or 0)

    mpo_list = list({
        str(item["mpo_text"] or "").strip()
        for item in orders.values()
        if item.get("mpo_text")
    })

    if mpo_list:
        fcs_rows = FcsDaily.objects.filter(
            fty_text=factory,
            mpo_text__in=mpo_list,
            prod_date__isnull=False,
        ).exclude(
            group_text__icontains="unplan"
        ).values(
            "fty_text", "mpo_text", "pocrd_date", "style_text",
            "season_text", "buy_text", "order_id", "qty_int", "group_text",
        )

        for item in fcs_rows:
            order_id = (item.get("order_id") or "").strip()
            if not order_id:
                order_id = build_order_key(item)
            order = orders.get(order_id)
            if order is None:
                continue
            order["fcs_qty"] += int(item.get("qty_int") or 0)
            group_name = (item.get("group_text") or "").strip()
            if group_name:
                order["groups"].add(group_name)

    summary = {
        "po_qty": 0,
        "fcs_qty": 0,
        "fcs_fob": 0.0,
        "unplan_qty": 0,
        "unplan_fob": 0.0,
    }
    result = []

    for item in orders.values():
        po_qty = item["po_qty"]
        fcs_qty = item["fcs_qty"]
        unplan_qty = max(0, item["unplan_base_qty"] - fcs_qty)
        fob_unit = float(item.get("fob_float") or 0)
        unplan_fob = unplan_qty * fob_unit

        summary["po_qty"] += po_qty
        summary["fcs_qty"] += fcs_qty
        summary["fcs_fob"] += fcs_qty * fob_unit
        summary["unplan_qty"] += unplan_qty
        summary["unplan_fob"] += unplan_fob

        if only_unplan and unplan_qty <= 0:
            continue
        if style_filter and style_filter.casefold() not in str(
            item.get("style_text") or ""
        ).casefold():
            continue

        due_date = item.get("pocrd_date")
        result.append({
            "fty_text": item.get("fty_text"),
            "Similar_text": item.get("Similar_text"),
            "style_text": item.get("style_text"),
            "customer_text": item.get("customer_text"),
            "buy_text": item.get("buy_text"),
            "season_text": item.get("season_text"),
            "pocrd_date": due_date.isoformat() if due_date else "",
            "mpo_text": item.get("mpo_text"),
            "po_qty": po_qty,
            "fcs_qty": fcs_qty,
            "unplan_qty": unplan_qty,
            "fob_unit": round(fob_unit),
            "unplan_fob": round(unplan_fob),
            "fcs_group_text": ", ".join(sorted(item["groups"], key=str.casefold)),
        })

    result.sort(key=lambda row: (
        row["pocrd_date"] or "9999-12-31",
        row["style_text"] or "",
        row["mpo_text"] or "",
    ))
    summary["fcs_fob"] = round(summary["fcs_fob"])
    summary["unplan_fob"] = round(summary["unplan_fob"])

    return JsonResponse({
        "ok": True,
        "summary": summary,
        "rows": result[:5000],
        "total": len(result),
        "truncated": len(result) > 5000,
    }, json_dumps_params={"ensure_ascii": False})
