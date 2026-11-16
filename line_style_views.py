import json
from datetime import date
from decimal import Decimal, InvalidOperation

from django.apps import apps
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from .models import POUNPLAN, ProductionLineStyle, StyleSchedulingSetting


def line_style_page(request):
    factory_text = (request.GET.get("fty_text") or "").strip()
    return render(request, "ai_production/line_style.html", {"factory_text": factory_text})


def _json_body(request):
    try:
        return json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _style_model():
    return apps.get_model("pki", "Style_fty")


@require_GET
def line_style_styles_api(request):
    factory_text = (request.GET.get("fty_text") or "").strip()
    if not factory_text:
        return JsonResponse({"error": "缺少工廠條件，請從 APS Configuration 進入 LINE_STYLE"}, status=400)

    source_styles = set(
        POUNPLAN.objects.filter(fty_text=factory_text)
        .exclude(style_text__isnull=True)
        .exclude(style_text="")
        .values_list("style_text", flat=True)
        .distinct()
    )
    settings_map = {
        row.style_text: row
        for row in StyleSchedulingSetting.objects.filter(style_text__in=source_styles)
    }
    rows = []
    for style_text in sorted(source_styles):
        setting = settings_map.get(style_text)
        rows.append({
            "style_text": style_text,
            "IE": str(setting.IE) if setting and setting.IE is not None else "",
            "STYLE_IMPORTANCE": setting.STYLE_IMPORTANCE if setting else 0,
            "IS_CAPACITY_PRIORITY": setting.IS_CAPACITY_PRIORITY if setting else False,
            "IS_ASCENDING": setting.IS_ASCENDING if setting else False,
            "grace_period": setting.grace_period if setting else 0,
            "exists": setting is not None,
        })
    return JsonResponse({"factory": factory_text, "rows": rows}, json_dumps_params={"ensure_ascii": False})

@require_POST
def line_style_save_style_api(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)
    factory_text = str(data.get("fty_text") or "").strip()
    style_text = str(data.get("style_text") or "").strip()
    if not factory_text:
        return JsonResponse({"error": "缺少工廠條件"}, status=400)
    if not style_text:
        return JsonResponse({"error": "款號不可空白"}, status=400)
    if not POUNPLAN.objects.filter(fty_text=factory_text, style_text=style_text).exists():
        return JsonResponse({"error": "此款號不屬於目前工廠的 POUNPLAN"}, status=404)
    try:
        ie_value = data.get("IE")
        ie_value = None if ie_value in (None, "") else Decimal(str(ie_value))
        importance = int(data.get("STYLE_IMPORTANCE", 0))
        grace_period = int(data.get("grace_period", 0))
        if importance < 0 or grace_period < 0:
            raise ValueError
    except (InvalidOperation, TypeError, ValueError):
        return JsonResponse({"error": "IE、重要性及寬限期必須是有效數值，且整數欄位不可小於 0"}, status=400)

    with transaction.atomic():
        StyleSchedulingSetting.objects.update_or_create(
            style_text=style_text,
            defaults={
                "IE": ie_value,
                "STYLE_IMPORTANCE": importance,
                "IS_CAPACITY_PRIORITY": bool(data.get("IS_CAPACITY_PRIORITY")),
                "IS_ASCENDING": bool(data.get("IS_ASCENDING")),
                "grace_period": grace_period,
            },
        )
    return JsonResponse({"ok": True, "message": f"{style_text} 款號設定已儲存"})


@require_GET
def line_style_lines_api(request):
    style_text = (request.GET.get("style_text") or "").strip()
    if not style_text:
        return JsonResponse({"rows": [], "seasons": []})
    StyleFty = _style_model()
    style_options = list(
        StyleFty.objects.filter(style_text=style_text)
        .order_by("season_text_id", "id")
        .values("id", "season_text_id")
    )
    rows = []
    for item in (
        ProductionLineStyle.objects.filter(style__style_text=style_text)
        .select_related("style")
        .order_by("line_name", "style__season_text_id", "id")
    ):
        rows.append({
            "id": item.pk,
            "style_id": item.style_id,
            "season": item.style.season_text_id or "",
            "line_name": item.line_name,
            "workers": item.workers,
            "style_available_date": item.style_available_date.isoformat() if item.style_available_date else "",
            "capacity_per_hour": item.capacity_per_hour,
            "capacity_per_day": item.capacity_per_day,
            "capacity_per_dayOT": item.capacity_per_dayOT,
            "ie_rate": str(item.ie_rate),
            "switch_time": item.switch_time,
            "LINE_PRIORITY": item.LINE_PRIORITY,
            "optimize": item.optimize,
        })
    return JsonResponse({
        "rows": rows,
        "seasons": [
            {"id": item["id"], "season": item["season_text_id"] or ""}
            for item in style_options
        ],
    }, json_dumps_params={"ensure_ascii": False})


def _line_payload(data, style_text=None):
    StyleFty = _style_model()
    try:
        style_id = int(data.get("style_id"))
        style = StyleFty.objects.get(pk=style_id)
        if style_text and style.style_text != style_text:
            return None, "所選季節款號與目前款號不符"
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
        available_date = date.fromisoformat(raw_date) if raw_date else None
    except StyleFty.DoesNotExist:
        return None, "找不到所選季節款號"
    except (TypeError, ValueError, InvalidOperation):
        return None, "請檢查日期及數值欄位格式"

    return {
        "style": style,
        "line_name": line_name,
        "workers": workers,
        "style_available_date": available_date,
        "capacity_per_hour": capacity,
        "ie_rate": ie_rate,
        "switch_time": switch_time,
        "LINE_PRIORITY": priority,
        "optimize": bool(data.get("optimize")),
    }, None


@require_POST
def line_style_save_line_api(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)
    style_text = str(data.get("style_text") or "").strip()
    values, error = _line_payload(data, style_text)
    if error:
        return JsonResponse({"error": error}, status=400)
    try:
        with transaction.atomic():
            record_id = data.get("id")
            if record_id:
                record = ProductionLineStyle.objects.select_for_update().get(pk=int(record_id))
                if record.style.style_text != style_text:
                    return JsonResponse({"error": "不可修改其他款號的產線設定"}, status=400)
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
    style_text = str(data.get("style_text") or "").strip()
    try:
        record = ProductionLineStyle.objects.get(pk=int(data.get("id")))
    except (ProductionLineStyle.DoesNotExist, TypeError, ValueError):
        return JsonResponse({"error": "找不到要刪除的產線設定"}, status=404)
    if record.style.style_text != style_text:
        return JsonResponse({"error": "不可刪除其他款號的產線設定"}, status=400)
    record.delete()
    return JsonResponse({"ok": True, "message": "產線設定已刪除"})


@require_GET
def line_style_new_styles_api(request):
    factory_text = (request.GET.get("fty_text") or "").strip()
    if not factory_text:
        return JsonResponse({"error": "缺少工廠條件，無法查詢 NEW 款號"}, status=400)

    # NEW 的排除條件只看款號設定表；Style_fty 是季節款式主檔，
    # 款號即使已存在於 Style_fty，仍可能尚未建立 StyleSchedulingSetting。
    existing_styles = set(
        StyleSchedulingSetting.objects.values_list("style_text", flat=True)
    )
    candidates = (
        POUNPLAN.objects.filter(fty_text=factory_text)
        .exclude(style_text__isnull=True)
        .exclude(style_text="")
        .values_list("style_text", flat=True)
        .distinct()
        .order_by("style_text")
    )
    rows = [style for style in candidates if style not in existing_styles]
    return JsonResponse({"factory": factory_text, "rows": rows}, json_dumps_params={"ensure_ascii": False})


@require_POST
def line_style_add_new_styles_api(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)
    factory_text = str(data.get("fty_text") or "").strip()
    if not factory_text:
        return JsonResponse({"error": "缺少工廠條件，不能新增款號"}, status=400)

    requested = data.get("styles")
    if not isinstance(requested, list) or not requested:
        return JsonResponse({"error": "沒有選擇要新增的款號"}, status=400)

    requested = sorted({str(style).strip() for style in requested if str(style).strip()})
    # 只排除已建立款號排程設定的款號，不以 Style_fty 主檔作為已新增判斷。
    existing_styles = set(
        StyleSchedulingSetting.objects.values_list("style_text", flat=True)
    )
    valid_unplan_styles = set(
        POUNPLAN.objects.filter(fty_text=factory_text)
        .exclude(style_text__isnull=True)
        .exclude(style_text="")
        .filter(style_text__in=requested)
        .values_list("style_text", flat=True)
        .distinct()
    )
    to_create = [style for style in requested if style in valid_unplan_styles and style not in existing_styles]
    with transaction.atomic():
        StyleSchedulingSetting.objects.bulk_create(
            [StyleSchedulingSetting(style_text=style) for style in to_create],
            ignore_conflicts=True,
        )
    return JsonResponse({
        "ok": True,
        "added": to_create,
        "count": len(to_create),
        "message": f"{factory_text} 已新增 {len(to_create)} 個款號",
    }, json_dumps_params={"ensure_ascii": False})
