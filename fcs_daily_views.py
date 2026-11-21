import json

from django.apps import apps
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from datetime import datetime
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
    only_order = request.GET.get("only_order", "") == "1"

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
    if only_order:
        qs = qs.exclude(order_id__isnull=True).exclude(order_id="")

    qs = qs.order_by("fty_text", "group_text", "prod_date", "sequence", "id")
    total = qs.count()
    # SUMMARY 使用完整篩選結果，不受 GRID 最多顯示 2,000 筆限制。
    monthly = {}
    summary_records = qs.exclude(group_text__iexact="unplan").values_list(
        "prod_date", "style_text", "qty_int", "fob_float", "hours_used"
    )
    for prod_date, style_text, qty, fob_unit, hours in summary_records:
        if not prod_date:
            continue
        month = prod_date.strftime("%Y%m")
        item = monthly.setdefault(month, {
            "month": month, "qty": 0.0, "amount": 0.0, "blank_hours": 0.0,
        })
        if str(style_text or "").strip().upper() == "BLANK":
            item["blank_hours"] += float(hours or 0)
        else:
            planned_qty = float(qty or 0)
            item["qty"] += planned_qty
            item["amount"] += planned_qty * float(fob_unit or 0)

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
