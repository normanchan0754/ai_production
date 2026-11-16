import json
from datetime import date
from decimal import Decimal, InvalidOperation

from django.apps import apps
from django.db import transaction
from django.db.models import Sum, Max
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from .models import POUNPLAN, ProductionLineStyle, StyleSchedulingSetting


def line_style_page(request):
    factories = list(POUNPLAN.objects.exclude(fty_text="").values_list("fty_text", flat=True).distinct().order_by("fty_text"))
    seasons = list(POUNPLAN.objects.exclude(season_text="").values_list("season_text", flat=True).distinct().order_by("season_text"))
    crd_dates = list(POUNPLAN.objects.exclude(pocrd_date__isnull=True).values_list("pocrd_date", flat=True).distinct().order_by("pocrd_date"))
    buy_dates = list(POUNPLAN.objects.exclude(buy_date__isnull=True).values_list("buy_date", flat=True).distinct().order_by("buy_date"))
    return render(request, "ai_production/line_style.html", {
        "factory_text": (request.GET.get("fty_text") or "").strip(),
        "factories": factories, "seasons": seasons,
        "crd_dates": crd_dates, "buy_dates": buy_dates,
    })


def _json_body(request):
    try:
        return json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _style_model():
    return apps.get_model("pki", "Style_fty")


@require_GET
def line_style_styles_api(request):
    qs = POUNPLAN.objects.exclude(Similar_text__isnull=True).exclude(Similar_text="")
    factory = (request.GET.get("fty_text") or "").strip()
    season = (request.GET.get("season_text") or "").strip()
    crd = (request.GET.get("pocrd_date") or "").strip()
    buy = (request.GET.get("buy_date") or "").strip()
    if factory:
        qs = qs.filter(fty_text=factory)
    if season:
        qs = qs.filter(season_text=season)
    if crd:
        qs = qs.filter(pocrd_date=crd)
    if buy:
        qs = qs.filter(buy_date=buy)
    aggregates = qs.values("Similar_text").annotate(
        unplan_qty=Sum("unplanqty_int"),
        latest_crd=Max("pocrd_date"),
        latest_buy_date=Max("buy_date"),
    ).order_by("Similar_text")
    values = [item["Similar_text"] for item in aggregates]
    setting_map = {row.Similar_text: row for row in StyleSchedulingSetting.objects.filter(Similar_text__in=values)}
    rows = []
    for item in aggregates:
        key = item["Similar_text"]
        setting = setting_map.get(key)
        rows.append({
            "Similar_text": key,
            "unplan_qty": item["unplan_qty"] or 0,
            "latest_crd": item["latest_crd"].isoformat() if item["latest_crd"] else "",
            "latest_buy_date": item["latest_buy_date"].isoformat() if item["latest_buy_date"] else "",
            "IE": str(setting.IE) if setting and setting.IE is not None else "",
            "STYLE_IMPORTANCE": setting.STYLE_IMPORTANCE if setting else 0,
            "IS_CAPACITY_PRIORITY": setting.IS_CAPACITY_PRIORITY if setting else False,
            "IS_ASCENDING": setting.IS_ASCENDING if setting else False,
            "grace_period": setting.grace_period if setting else 0,
            "exists": setting is not None,
        })
    return JsonResponse({"rows": rows}, json_dumps_params={"ensure_ascii": False})


@require_POST
def line_style_save_style_api(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)
    factory = str(data.get("fty_text") or "").strip()
    rows = data.get("rows")
    if not isinstance(rows, list):
        return JsonResponse({"error": "STYLE 設定資料格式錯誤"}, status=400)
    parsed = []
    try:
        for item in rows:
            similar = str(item.get("Similar_text") or "").strip()
            if not similar:
                raise ValueError("Similar_text 不可空白")
            filters = {"Similar_text": similar}
            if factory:
                filters["fty_text"] = factory
            if not POUNPLAN.objects.filter(**filters).exists():
                raise ValueError(f"{similar} 已不在目前訂單範圍")
            raw_ie = item.get("IE")
            ie = None if raw_ie in (None, "") else Decimal(str(raw_ie))
            importance = int(item.get("STYLE_IMPORTANCE", 0))
            grace = int(item.get("grace_period", 0))
            if importance < 0 or grace < 0 or (ie is not None and ie < 0):
                raise ValueError("IE、重要性及寬限期不可小於 0")
            parsed.append((similar, {
                "IE": ie, "STYLE_IMPORTANCE": importance,
                "IS_CAPACITY_PRIORITY": bool(item.get("IS_CAPACITY_PRIORITY")),
                "IS_ASCENDING": bool(item.get("IS_ASCENDING")),
                "grace_period": grace,
            }))
    except (InvalidOperation, TypeError, ValueError) as exc:
        return JsonResponse({"error": str(exc) or "請檢查 STYLE 數值格式"}, status=400)
    with transaction.atomic():
        for similar, defaults in parsed:
            StyleSchedulingSetting.objects.update_or_create(Similar_text=similar, defaults=defaults)
    return JsonResponse({"ok": True, "count": len(parsed), "message": f"已儲存 {len(parsed)} 個 Similar_text 設定"})


@require_POST
def line_style_delete_style_api(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)
    similar = str(data.get("Similar_text") or "").strip()
    if not similar:
        return JsonResponse({"error": "缺少 Similar_text"}, status=400)
    deleted, _ = StyleSchedulingSetting.objects.filter(Similar_text=similar).delete()
    return JsonResponse({"ok": True, "deleted": deleted, "message": f"{similar} 的 STYLE 設定已刪除；POUNPLAN 訂單資料保留"})


@require_GET
def line_style_lines_api(request):
    similar = (request.GET.get("Similar_text") or "").strip()
    if not similar:
        return JsonResponse({"rows": [], "seasons": []})
    StyleFty = _style_model()
    options = list(StyleFty.objects.filter(Similar_text=similar).order_by("season_text_id", "id").values("id", "season_text_id"))
    rows = []
    for item in ProductionLineStyle.objects.filter(style__Similar_text=similar).select_related("style").order_by("line_name", "style__season_text_id", "id"):
        rows.append({
            "id": item.pk, "style_id": item.style_id,
            "season": item.style.season_text_id or "", "line_name": item.line_name,
            "workers": item.workers,
            "style_available_date": item.style_available_date.isoformat() if item.style_available_date else "",
            "capacity_per_hour": item.capacity_per_hour, "capacity_per_day": item.capacity_per_day,
            "capacity_per_dayOT": item.capacity_per_dayOT, "ie_rate": str(item.ie_rate),
            "switch_time": item.switch_time, "LINE_PRIORITY": item.LINE_PRIORITY,
            "optimize": item.optimize,
        })
    return JsonResponse({
        "rows": rows,
        "seasons": [{"id": x["id"], "season": x["season_text_id"] or ""} for x in options],
    }, json_dumps_params={"ensure_ascii": False})


def _line_payload(data, similar_text=None):
    StyleFty = _style_model()
    try:
        style = StyleFty.objects.get(pk=int(data.get("style_id")))
        if similar_text and style.Similar_text != similar_text:
            return None, "所選季節款號與目前 Similar_text 不符"
        line_name = str(data.get("line_name") or "").strip()
        if not line_name:
            return None, "生產線不可空白"
        workers = int(data.get("workers", 0))
        capacity = int(data.get("capacity_per_hour", 0))
        switch_time = int(data.get("switch_time", 0))
        priority = int(data.get("LINE_PRIORITY", 0))
        ie_rate = Decimal(str(data.get("ie_rate") or "0"))
        if min(workers, capacity, switch_time, priority) < 0 or ie_rate < 0:
            return None, "數值欄位不可小於 0"
        raw_date = str(data.get("style_available_date") or "").strip()
        available = date.fromisoformat(raw_date) if raw_date else None
    except StyleFty.DoesNotExist:
        return None, "找不到所選季節款號"
    except (TypeError, ValueError, InvalidOperation):
        return None, "請檢查日期及數值欄位格式"
    return {
        "style": style, "line_name": line_name, "workers": workers,
        "style_available_date": available, "capacity_per_hour": capacity,
        "ie_rate": ie_rate, "switch_time": switch_time,
        "LINE_PRIORITY": priority, "optimize": bool(data.get("optimize")),
    }, None


@require_POST
def line_style_save_line_api(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)
    similar = str(data.get("Similar_text") or "").strip()
    values, error = _line_payload(data, similar)
    if error:
        return JsonResponse({"error": error}, status=400)
    try:
        with transaction.atomic():
            record_id = data.get("id")
            if record_id:
                record = ProductionLineStyle.objects.select_for_update().get(pk=int(record_id))
                if record.style.Similar_text != similar:
                    return JsonResponse({"error": "不可修改其他 Similar_text 的產線設定"}, status=400)
                for key, value in values.items():
                    setattr(record, key, value)
                record.save()
            else:
                record = ProductionLineStyle.objects.create(**values)
    except ProductionLineStyle.DoesNotExist:
        return JsonResponse({"error": "找不到要修改的產線設定"}, status=404)
    except (TypeError, ValueError):
        return JsonResponse({"error": "產線設定 ID 無效"}, status=400)
    return JsonResponse({"ok": True, "message": "產線設定已儲存", "id": record.pk})


@require_POST
def line_style_delete_line_api(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)
    similar = str(data.get("Similar_text") or "").strip()
    try:
        record = ProductionLineStyle.objects.get(pk=int(data.get("id")))
    except (ProductionLineStyle.DoesNotExist, TypeError, ValueError):
        return JsonResponse({"error": "找不到要刪除的產線設定"}, status=404)
    if record.style.Similar_text != similar:
        return JsonResponse({"error": "不可刪除其他 Similar_text 的產線設定"}, status=400)
    record.delete()
    return JsonResponse({"ok": True, "message": "產線設定已刪除"})
