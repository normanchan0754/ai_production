import json
import math
from datetime import date

from django.apps import apps
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.db import transaction
from django.db.models import Sum
from django.views.decorators.http import require_GET, require_POST


def _pounplan_model():
    return apps.get_model("ai_production", "POUNPLAN")


def _filtered_pounplan_queryset(request_data):
    qs = _pounplan_model().objects.all()
    factory = str(request_data.get("fty_text", "")).strip()
    style = str(request_data.get("style_text", "")).strip()
    date_from = str(request_data.get("date_from", "")).strip()
    date_to = str(request_data.get("date_to", "")).strip()

    if factory:
        qs = qs.filter(fty_text=factory)
    if style:
        qs = qs.filter(style_text__icontains=style)
    if date_from:
        qs = qs.filter(pocrd_date__gte=date_from)
    if date_to:
        qs = qs.filter(pocrd_date__lte=date_to)
    return qs


@require_GET
def unplan_management_page(request):
    APSFile = apps.get_model("pki", "APS_File")
    aps_file_id = request.GET.get("aps_file_id")
    record = get_object_or_404(APSFile, pk=aps_file_id) if aps_file_id else None
    return render(request, "ai_production/unplan_management.html", {
        "factory": record.fty_text if record else "",
        "aps_file_id": record.pk if record else "",
    })


@require_GET
def unplan_management_rows_api(request):
    POUNPLAN = _pounplan_model()
    qs = _filtered_pounplan_queryset(request.GET)
    factory = request.GET.get("fty_text", "").strip()

    qs = qs.order_by("fty_text", "pocrd_date", "style_text", "buy_text", "mpo_text")
    total = qs.count()
    fields = [
        "id", "fty_text", "style_text", "buy_text", "customer_text", "season_text",
        "crdmon_text", "pocrd_date", "unplanqty_int", "lt_text", "ierate_float",
        "poqty_int", "planqty_int", "mpo_text", "Similar_text", "Material_date",
        "MaterialPO_date", "upplanamt_float", "fobamt_float", "fob_float", "buy_date",
        "group_text", "fcs_planqty_int", "fcs_unplanqty_int", "fcs_group_text",
    ]
    rows = list(qs.values(*fields)[:5000])

    # 依工廠 + 款號取得款式圖片，供 UNPLAN GRID 縮圖顯示。
    style_photo_by_style = {}
    if factory and rows:
        Style_fty = apps.get_model("pki", "Style_fty")
        style_names = list({(row["style_text"] or "").strip() for row in rows if row["style_text"]})
        style_records = Style_fty.objects.filter(
            factoryname_text__name=factory,
            style_text__in=style_names,
        ).exclude(photo__isnull=True).exclude(photo="").only(
            "style_text", "photo", "id"
        ).order_by("id")
        for style_record in style_records:
            style_name = (style_record.style_text or "").strip()
            if style_name in style_photo_by_style:
                continue
            try:
                photo_url = style_record.photo.url if style_record.photo else ""
            except (ValueError, OSError):
                photo_url = ""
            if photo_url and not photo_url.endswith("/user.jpg"):
                style_photo_by_style[style_name] = photo_url

    for row in rows:
        row["style_photo_url"] = style_photo_by_style.get((row["style_text"] or "").strip(), "")

    # 最新 FCS 數量按 POAPS 完整訂單 KEY 統計；舊 FCS 若 order_id 空白，
    # 使用 Fcs_Dialy 已保存的訂單欄位重建相同 KEY。
    def build_order_key(item):
        due_date = item.get("pocrd_date")
        if hasattr(due_date, "strftime"):
            due_key = due_date.strftime("%Y%m%d")
        else:
            due_key = str(due_date or "").replace("-", "")[:8]
        values = [
            item.get("fty_text"),
            item.get("mpo_text"),
            due_key,
            item.get("style_text"),
            item.get("season_text"),
            item.get("buy_text"),
        ]
        return "|".join(str(value or "").strip() for value in values)

    unplan_qty_by_order = {}
    fcs_qty_by_order = {}
    fcs_groups_by_order = {}
    latest_style_groups_by_similar = {}
    if factory:
        all_unplan = POUNPLAN.objects.filter(fty_text=factory).values(
            "fty_text", "mpo_text", "pocrd_date", "style_text", "season_text",
            "buy_text", "unplanqty_int",
        )
        for item in all_unplan:
            order_key = build_order_key(item)
            unplan_qty_by_order[order_key] = (
                unplan_qty_by_order.get(order_key, 0) + (item["unplanqty_int"] or 0)
            )

        mpo_list = list(
            POUNPLAN.objects.filter(fty_text=factory)
            .exclude(mpo_text="")
            .values_list("mpo_text", flat=True)
            .distinct()
        )
        if mpo_list:
            Fcs_Dialy = apps.get_model("pki", "Fcs_Dialy")
            fcs_queryset = Fcs_Dialy.objects.filter(
                fty_text=factory,
                mpo_text__in=mpo_list,
                prod_date__isnull=False,
            ).exclude(group_text__icontains="unplan").values(
                "fty_text", "mpo_text", "pocrd_date", "style_text",
                "season_text", "buy_text", "order_id", "qty_int", "group_text",
            )
            for item in fcs_queryset:
                order_id = (item.get("order_id") or "").strip()
                if not order_id:
                    order_id = build_order_key(item)
                fcs_qty_by_order[order_id] = (
                    fcs_qty_by_order.get(order_id, 0) + (item["qty_int"] or 0)
                )
                group_name = (item.get("group_text") or "").strip()
                if group_name:
                    fcs_groups_by_order.setdefault(order_id, set()).add(group_name)

        similar_list = list({
            (row["Similar_text"] or "").strip()
            for row in rows
            if (row["Similar_text"] or "").strip()
        })
        if similar_list:
            ProductionLineStyle = apps.get_model("ai_production", "ProductionLineStyle")
            style_line_rows = ProductionLineStyle.objects.filter(
                fty_text=factory,
                Similar_text__in=similar_list,
            ).exclude(line_name__isnull=True).exclude(line_name="").order_by(
                "LINE_PRIORITY", "line_name", "id"
            ).values_list("Similar_text", "line_name")
            for similar, line_name in style_line_rows:
                name = (line_name or "").strip()
                if name:
                    latest_style_groups_by_similar.setdefault(similar, [])
                    if name not in latest_style_groups_by_similar[similar]:
                        latest_style_groups_by_similar[similar].append(name)

    for row in rows:
        order_key = build_order_key(row)
        similar = (row["Similar_text"] or "").strip()
        latest_fcs_qty = fcs_qty_by_order.get(order_key, 0)
        row["latest_fcs_planqty_int"] = latest_fcs_qty
        row["latest_fcs_unplanqty_int"] = (
            unplan_qty_by_order.get(order_key, 0) - latest_fcs_qty
        )
        row["fcs_scheduled_group_text"] = ", ".join(
            sorted(fcs_groups_by_order.get(order_key, set()), key=str.casefold)
        )
        row["latest_fcs_group_text"] = ", ".join(
            latest_style_groups_by_similar.get(similar, [])
        )
    date_fields = {"pocrd_date", "Material_date", "buy_date"}
    for row in rows:
        for field in date_fields:
            if row[field]:
                row[field] = row[field].isoformat()

    return JsonResponse({
        "rows": rows,
        "total": total,
        "truncated": total > len(rows),
    }, json_dumps_params={"ensure_ascii": False})


@require_POST
def unplan_management_bulk_update_api(request):
    """Update one allowed field for rows in the active UNPLAN filters."""
    try:
        payload = json.loads(request.body or "{}")
        if not isinstance(payload, dict):
            return JsonResponse({"ok": False, "error": "修改資料格式無效，請重新載入後再試。"}, status=400)
        field = str(payload.get("field") or "").strip()
        field_map = {
            "Material_date": "Material_date",
            "pocrd_date": "pocrd_date",
            "fob_float": "fob_float",
        }
        if field not in field_map:
            return JsonResponse({"ok": False, "error": "只可修改材料到廠期、最新交期或 FOBUNIT。"}, status=400)

        raw_ids = payload.get("ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            return JsonResponse({"ok": False, "error": "目前篩選結果沒有可修改的資料。"}, status=400)
        ids = list(dict.fromkeys(int(row_id) for row_id in raw_ids))
        if len(ids) > 5000:
            return JsonResponse({"ok": False, "error": "單次最多修改 5,000 筆資料。"}, status=400)

        raw_value = payload.get("value")
        if field in {"Material_date", "pocrd_date"}:
            try:
                value = date.fromisoformat(str(raw_value or ""))
            except ValueError:
                return JsonResponse({"ok": False, "error": "請選擇有效日期。"}, status=400)
        else:
            try:
                value = float(raw_value)
            except (TypeError, ValueError):
                return JsonResponse({"ok": False, "error": "請輸入有效 FOBUNIT 數值。"}, status=400)
            if not math.isfinite(value) or value < 0:
                return JsonResponse({"ok": False, "error": "FOBUNIT 必須是大於或等於 0 的有效數值。"}, status=400)

        POUNPLAN = _pounplan_model()
        with transaction.atomic():
            rows = list(
                _filtered_pounplan_queryset(payload)
                .filter(pk__in=ids)
                .select_for_update()
            )
            if len(rows) != len(ids):
                return JsonResponse({"ok": False, "error": "部分資料已不在目前篩選結果中，請重新載入後再修改。"}, status=409)
            updated = POUNPLAN.objects.filter(pk__in=ids).update(**{field_map[field]: value})

        return JsonResponse({"ok": True, "updated": updated})
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "修改資料格式無效，請重新載入後再試。"}, status=400)
