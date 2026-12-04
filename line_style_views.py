import json
import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from django.apps import apps
from django.db import transaction
from django.db.models import Sum, Max, Q
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from .models import POUNPLAN, ProductionLineStyle, StyleSchedulingSetting
from .poaps_replan_service import replan_style

logger = logging.getLogger(__name__)


def line_style_page(request):
    factory = (request.GET.get("fty_text") or "").strip()
    aps_file_id = request.GET.get("aps_file_id", "").strip()
    crd_month_from = ""
    crd_month_to = ""
    buy_month = ""
    aps_seasons = []
    aps_record = None
    if aps_file_id:
        try:
            APSFile = apps.get_model("pki", "APS_FILE")
            aps_record = APSFile.objects.get(pk=int(aps_file_id))
            # APS FILE 是工廠及篩選條件的權威來源。
            factory = (aps_record.fty_text or "").strip()
            crd_month_from = aps_record.planstart_date.strftime("%Y-%m") if aps_record.planstart_date else ""
            crd_month_to = aps_record.pocrd_last_date.strftime("%Y-%m") if aps_record.pocrd_last_date else ""
            buy_month = aps_record.buydate_last_date.strftime("%Y-%m") if aps_record.buydate_last_date else ""
            aps_seasons = list(dict.fromkeys(
                item.strip() for item in (aps_record.season_text or "").split(",") if item.strip()
            ))
        except (APSFile.DoesNotExist, TypeError, ValueError):
            pass
    orders = POUNPLAN.objects.filter(fty_text=factory) if factory else POUNPLAN.objects.none()
    # 有 APS FILE 時，季度選項必須跟隨該 APS FILE 的 season_text；
    # 沒有 aps_file_id（直接進入頁面）才退回使用工廠訂單中的季度。
    seasons = aps_seasons or list(
        orders.exclude(season_text="").values_list("season_text", flat=True).distinct().order_by("season_text")
    )
    customers = list(orders.exclude(customer_text="").values_list("customer_text", flat=True).distinct().order_by("customer_text"))
    return render(request, "ai_production/line_style.html", {
        "factory_text": factory, "seasons": seasons,
        "customers": customers, "aps_file_id": aps_file_id, "aps_record": aps_record,
        "crd_month_from": crd_month_from, "crd_month_to": crd_month_to,
        "buy_month": buy_month,
    })


def _json_body(request):
    try:
        return json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _style_model():
    return apps.get_model("pki", "Style_fty")


def _season_sort_key(item):
    season = str(item.season_text_id or "").upper()
    match = re.match(r"^(SP|SU|FA|HO)(\d{2,4})$", season)
    if match:
        year = int(match.group(2))
        if year < 100:
            year += 2000
        order = {"SP": 1, "SU": 2, "FA": 3, "HO": 4}[match.group(1)]
        return (year, order, item.pk)
    return (0, season, item.pk)


def _latest_photo(similar):
    StyleFty = _style_model()
    candidates = list(
        StyleFty.objects.filter(Similar_text=similar)
        .exclude(photo__isnull=True).exclude(photo="")
        .only("id", "season_text", "photo")
    )
    for item in sorted(candidates, key=_season_sort_key, reverse=True):
        try:
            if (item.photo and item.photo.name and item.photo.name.lower() != "user.jpg"
                    and item.photo.storage.exists(item.photo.name)):
                return item.photo.url, (item.season_text_id or "")
        except (OSError, ValueError):
            continue
    return "", ""

def _latest_sewing_ie(similar):
    """先按 Similar_text 找出最新季度的實際 STYLE，再逐款查 Style_FOBIE.ie_float。"""
    StyleFty = _style_model()
    style_rows = list(
        StyleFty.objects.filter(Similar_text=similar)
        .exclude(style_text__isnull=True).exclude(style_text="")
        .only("id", "season_text", "style_text")
    )
    # 同一個 STYLE 可能出現在多個季度，只保留其最新季度位置。
    latest_style_season = {}
    for item in sorted(style_rows, key=_season_sort_key, reverse=True):
        latest_style_season.setdefault(item.style_text.strip(), item)

    StyleFOBIE = apps.get_model("pki", "Style_FOBIE")
    # 依 Similar STYLE 對應的季度由新到舊逐款查找；
    # 某款在 FOBIE 沒有有效 IE，便繼續嘗試下一款。
    ordered_styles = sorted(
        latest_style_season.values(),
        key=_season_sort_key,
        reverse=True,
    )
    for style_item in ordered_styles:
        candidates = list(
            StyleFOBIE.objects.filter(style_text=style_item.style_text, ie_float__gt=0)
            .only("id", "season_text", "ie_float")
        )
        if candidates:
            candidates.sort(key=_season_sort_key, reverse=True)
            return Decimal(str(candidates[0].ie_float))
    return None

def _line_queryset(factory, similar):
    return ProductionLineStyle.objects.filter(fty_text=factory, Similar_text=similar).select_related("style")


@require_GET
def line_style_styles_api(request):
    qs = POUNPLAN.objects.exclude(Similar_text__isnull=True).exclude(Similar_text="")
    factory = (request.GET.get("fty_text") or "").strip()
    if not factory:
        return JsonResponse({"rows": []}, json_dumps_params={"ensure_ascii": False})
    seasons = [value.strip() for value in request.GET.getlist("season_text") if value.strip()]
    customer = (request.GET.get("customer_text") or "").strip()
    crd_month_from = (request.GET.get("crd_month_from") or "").strip()
    crd_month_to = (request.GET.get("crd_month_to") or "").strip()
    buy_month = (request.GET.get("buy_month") or "").strip()
    qs = qs.filter(fty_text=factory)
    if customer:
        qs = qs.filter(customer_text=customer)
    if seasons:
        qs = qs.filter(season_text__in=seasons)
    try:
        if crd_month_from:
            qs = qs.filter(pocrd_date__gte=date.fromisoformat(crd_month_from + "-01"))
        if crd_month_to:
            month_start = date.fromisoformat(crd_month_to + "-01")
            next_month = date(month_start.year + (month_start.month == 12), 1 if month_start.month == 12 else month_start.month + 1, 1)
            qs = qs.filter(pocrd_date__lt=next_month)
    except ValueError:
        return JsonResponse({"error": "貨期月份格式錯誤"}, status=400)
    try:
        if buy_month:
            month_start = date.fromisoformat(buy_month + "-01")
            next_month = date(month_start.year + (month_start.month == 12), 1 if month_start.month == 12 else month_start.month + 1, 1)
            qs = qs.filter(buy_date__lt=next_month)
    except ValueError:
        return JsonResponse({"error": "下單月份格式錯誤"}, status=400)
    aggregates = list(qs.values("Similar_text").annotate(
        unplan_qty=Sum("unplanqty_int"),
        latest_crd=Max("pocrd_date"),
        latest_buy_date=Max("buy_date"),
    ).order_by("Similar_text"))
    if request.GET.get("unassigned_only") == "1":
        assigned = set(ProductionLineStyle.objects.filter(fty_text=factory, Similar_text__in=[item["Similar_text"] for item in aggregates]).values_list("Similar_text", flat=True))
        aggregates = [item for item in aggregates if item["Similar_text"] not in assigned]
    values = [item["Similar_text"] for item in aggregates]

    # IMP 必須使用正整數。缺少設定或仍為 0 的款號，按款號清單順序補上新序號；
    # 已有正數 IMP 保持不變，避免篩選或重新載入時重新編號。
    with transaction.atomic():
        setting_rows = list(
            StyleSchedulingSetting.objects.select_for_update().filter(
                fty_text=factory, Similar_text__in=values
            )
        )
        setting_map = {row.Similar_text: row for row in setting_rows}
        next_importance = max(
            (row.STYLE_IMPORTANCE for row in setting_rows if row.STYLE_IMPORTANCE > 0),
            default=0,
        ) + 1
        rows_to_update = []
        rows_to_create = []
        for similar in values:
            setting = setting_map.get(similar)
            if setting is None:
                rows_to_create.append(StyleSchedulingSetting(
                    fty_text=factory, Similar_text=similar,
                    IE=_latest_sewing_ie(similar),
                    STYLE_IMPORTANCE=next_importance,
                ))
                next_importance += 1
            elif setting.STYLE_IMPORTANCE <= 0:
                setting.STYLE_IMPORTANCE = next_importance
                rows_to_update.append(setting)
                next_importance += 1
        if rows_to_create:
            StyleSchedulingSetting.objects.bulk_create(rows_to_create, ignore_conflicts=True)
        if rows_to_update:
            StyleSchedulingSetting.objects.bulk_update(rows_to_update, ["STYLE_IMPORTANCE"])

    setting_map = {
        row.Similar_text: row
        for row in StyleSchedulingSetting.objects.filter(fty_text=factory, Similar_text__in=values)
    }
    PlanERP = apps.get_model("pki", "Plan_erp")
    FcsDaily = apps.get_model("pki", "Fcs_Dialy")
    old_group_map = {}
    for similar, group in PlanERP.objects.filter(
        ftyname_text=factory, Similar_text__in=values
    ).exclude(group_text="").values_list("Similar_text", "group_text").distinct().order_by("group_text"):
        old_group_map.setdefault(similar, []).append(group)
    new_group_map = {}
    for similar, group in FcsDaily.objects.filter(
        fty_text=factory, Similar_text__in=values
    ).exclude(group_text="").values_list("Similar_text", "group_text").distinct().order_by("group_text"):
        new_group_map.setdefault(similar, []).append(group)
    configured_styles = set()
    configured_styles = set(ProductionLineStyle.objects.filter(fty_text=factory, Similar_text__in=values).values_list("Similar_text", flat=True))
    groups_by_similar = {}
    for similar, line_name in ProductionLineStyle.objects.filter(
        fty_text=factory, Similar_text__in=values
    ).exclude(line_name="").values_list("Similar_text", "line_name").distinct().order_by("line_name"):
        groups_by_similar.setdefault(similar, []).append(line_name)
    rows = []
    for item in aggregates:
        key = item["Similar_text"]
        setting = setting_map.get(key)
        photo_url, photo_season = _latest_photo(key)
        old_groups = old_group_map.get(key, [])
        new_groups = new_group_map.get(key, [])
        rows.append({
            "Similar_text": key,
            "old_groups": old_groups,
            "new_groups": new_groups,
            "groups": groups_by_similar.get(key, []),
            "has_line": key in configured_styles,
            "unplan_qty": item["unplan_qty"] or 0,
            "latest_crd": item["latest_crd"].isoformat() if item["latest_crd"] else "",
            "latest_buy_date": item["latest_buy_date"].isoformat() if item["latest_buy_date"] else "",
            "IE": str(setting.IE) if setting and setting.IE is not None else "",
            "STYLE_IMPORTANCE": setting.STYLE_IMPORTANCE if setting else 0,
            "IS_CAPACITY_PRIORITY": setting.IS_CAPACITY_PRIORITY if setting else False,
            "IS_ASCENDING": setting.IS_ASCENDING if setting else False,
            "locked_bool": setting.locked_bool if setting else False,
            "grace_period": setting.grace_period if setting else 0,
            "sort_order": setting.sort_order if setting and setting.sort_order > 0 else None,
            "photo_url": photo_url,
            "photo_season": photo_season,
            "exists": setting is not None,
        })
    rows.sort(key=lambda row: (row["STYLE_IMPORTANCE"], row["Similar_text"].casefold()))
    return JsonResponse({
        "rows": rows,
    }, json_dumps_params={"ensure_ascii": False})


@require_POST
def line_style_refresh_style_api(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)
    factory = str(data.get("fty_text") or "").strip()
    similar = str(data.get("Similar_text") or "").strip()
    if not factory or not similar:
        return JsonResponse({"error": "缺少工廠或 Similar_text"}, status=400)
    if not POUNPLAN.objects.filter(fty_text=factory, Similar_text=similar).exists():
        return JsonResponse({"error": "款號不在目前工廠訂單範圍"}, status=400)

    # IE 按 Similar_text 對應的實際 STYLE 及最新季度重新查找；
    # OLD GROUP / FCS GROUP 由前端重新讀取來源資料。
    ie = _latest_sewing_ie(similar)
    with transaction.atomic():
        setting, created = StyleSchedulingSetting.objects.get_or_create(
            fty_text=factory,
            Similar_text=similar,
            defaults={"IE": ie},
        )
        if not created:
            setting.IE = ie
            setting.save(update_fields=["IE", "updated_at"])

    return JsonResponse({
        "ok": True,
        "IE": str(ie) if ie is not None else "",
        "message": f"{similar} 的 IE 已更新",
    })


@require_POST
def line_style_reorder_styles_api(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "排序資料格式錯誤"}, status=400)

    factory = str(data.get("fty_text") or "").strip()
    action = str(data.get("action") or "").strip().lower()

    if action in {"top", "bottom"}:
        similar = str(data.get("Similar_text") or "").strip()
        if not similar or not factory:
            return JsonResponse({"error": "款號或工廠資料錯誤"}, status=400)
        if not POUNPLAN.objects.filter(fty_text=factory, Similar_text=similar).exists():
            return JsonResponse({"error": "款號不在目前工廠訂單範圍"}, status=400)

        with transaction.atomic():
            factory_styles = list(
                POUNPLAN.objects.filter(fty_text=factory)
                .exclude(Similar_text__isnull=True).exclude(Similar_text="")
                .values_list("Similar_text", flat=True).distinct()
            )
            settings = list(
                StyleSchedulingSetting.objects.select_for_update().filter(
                    fty_text=factory, Similar_text__in=factory_styles
                )
            )
            setting_map = {row.Similar_text: row for row in settings}
            # 將尚未有設定的款號一併納入，避免 MOVE 後再次載入被初始化到列表尾端。
            ordered = sorted(
                factory_styles,
                key=lambda name: (
                    setting_map[name].STYLE_IMPORTANCE if name in setting_map else 10**12,
                    name.casefold(),
                ),
            )
            ordered = [name for name in ordered if name != similar]
            if action == "top":
                ordered.insert(0, similar)
            else:
                ordered.append(similar)

            to_create = []
            to_update = []
            for index, name in enumerate(ordered, start=1):
                setting = setting_map.get(name)
                if setting is None:
                    to_create.append(StyleSchedulingSetting(
                        fty_text=factory, Similar_text=name, STYLE_IMPORTANCE=index
                    ))
                elif setting.STYLE_IMPORTANCE != index:
                    setting.STYLE_IMPORTANCE = index
                    to_update.append(setting)
            if to_create:
                StyleSchedulingSetting.objects.bulk_create(to_create, ignore_conflicts=True)
            if to_update:
                StyleSchedulingSetting.objects.bulk_update(to_update, ["STYLE_IMPORTANCE"])
        return JsonResponse({"ok": True, "message": "款號已移至" + ("最前" if action == "top" else "最後")})

    dragged = str(data.get("dragged") or "").strip()
    target = str(data.get("target") or "").strip()
    if not dragged or not target or dragged == target or not factory:
        return JsonResponse({"error": "款號或工廠資料錯誤"}, status=400)
    with transaction.atomic():
        valid_styles = set(POUNPLAN.objects.filter(
            fty_text=factory, Similar_text__in=[dragged, target]
        ).values_list("Similar_text", flat=True).distinct())
        if valid_styles != {dragged, target}:
            return JsonResponse({"error": "款號不在目前工廠訂單範圍"}, status=400)
        settings = {
            row.Similar_text: row
            for row in StyleSchedulingSetting.objects.select_for_update().filter(
                fty_text=factory, Similar_text__in=[dragged, target]
            )
        }
        first = settings.get(dragged)
        second = settings.get(target)
        first_value = first.STYLE_IMPORTANCE if first else 0
        second_value = second.STYLE_IMPORTANCE if second else 0
        if first:
            first.STYLE_IMPORTANCE = second_value
            first.save(update_fields=["STYLE_IMPORTANCE"])
        else:
            StyleSchedulingSetting.objects.create(
                fty_text=factory, Similar_text=dragged, STYLE_IMPORTANCE=second_value
            )
        if second:
            second.STYLE_IMPORTANCE = first_value
            second.save(update_fields=["STYLE_IMPORTANCE"])
        else:
            StyleSchedulingSetting.objects.create(
                fty_text=factory, Similar_text=target, STYLE_IMPORTANCE=first_value
            )
    return JsonResponse({"ok": True, "message": "IMPORTANCE 已互換"})

@require_POST
def line_style_save_style_api(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)
    factory = str(data.get("fty_text") or "").strip()
    rows = data.get("rows")
    if not factory:
        return JsonResponse({"error": "缺少工廠資料"}, status=400)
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
            StyleSchedulingSetting.objects.update_or_create(fty_text=factory, Similar_text=similar, defaults=defaults)

        # SAVE 後按目前 STYLE_IMPORTANCE 由小到大重新編號，確保工廠內從 1 開始連續排列。
        ordered_settings = list(
            StyleSchedulingSetting.objects.select_for_update()
            .filter(fty_text=factory)
            .order_by("STYLE_IMPORTANCE", "Similar_text", "pk")
        )
        for index, setting in enumerate(ordered_settings, start=1):
            if setting.STYLE_IMPORTANCE != index:
                setting.STYLE_IMPORTANCE = index
        changed_settings = [
            setting for index, setting in enumerate(ordered_settings, start=1)
            if setting.STYLE_IMPORTANCE == index
        ]
        if changed_settings:
            StyleSchedulingSetting.objects.bulk_update(changed_settings, ["STYLE_IMPORTANCE"])

    return JsonResponse({"ok": True, "count": len(parsed), "message": f"已儲存 {len(parsed)} 個 Similar_text 設定，IMPORTANCE 已由小到大重新編號"})


@require_POST
def line_style_delete_style_api(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)
    similar = str(data.get("Similar_text") or "").strip()
    if not similar:
        return JsonResponse({"error": "缺少 Similar_text"}, status=400)
    factory = str(data.get("fty_text") or "").strip()
    if not factory:
        return JsonResponse({"error": "缺少工廠資料"}, status=400)
    with transaction.atomic():
        # 刪除 STYLE 設定及 02 LINE 設定，但保留 POUNPLAN 訂單數量；
        # 下次 REFRESH 時，仍可由 POUNPLAN 重新建立 STYLE 設定。
        deleted_lines, _ = _line_queryset(factory, similar).delete()
        deleted_settings, _ = StyleSchedulingSetting.objects.filter(fty_text=factory, Similar_text=similar).delete()
    return JsonResponse({
        "ok": True,
        "deleted_lines": deleted_lines,
        "deleted_settings": deleted_settings,
        "message": f"{factory} 工廠 {similar} 的 STYLE／02 LINE 設定已刪除，POUNPLAN 訂單資料已保留",
    })


@require_GET
def line_style_groups_api(request):
    factory = (request.GET.get("fty_text") or "").strip()
    if not factory:
        return JsonResponse({"groups": []})
    FtyGroup = apps.get_model("pki", "FtyGroup")
    groups = list(
        FtyGroup.objects.filter(fty_text_id=factory)
        .exclude(group_text__isnull=True)
        .values_list("group_text_id", flat=True)
        .distinct().order_by("group_text_id")
    )
    similar = (request.GET.get("Similar_text") or "").strip()
    PlanERP = apps.get_model("pki", "Plan_erp")
    old_groups = set(
        PlanERP.objects.filter(ftyname_text=factory, Similar_text=similar)
        .exclude(group_text__isnull=True).exclude(group_text="")
        .values_list("group_text", flat=True).distinct()
    ) if similar else set()
    existing_groups = set(
        _line_queryset(factory, similar).values_list("line_name", flat=True)
    ) if similar else set()
    available = [
        {"name": group, "is_old": group in old_groups}
        for group in groups if group not in existing_groups
    ]
    return JsonResponse({"groups": available}, json_dumps_params={"ensure_ascii": False})


@require_POST
def line_style_bulk_add_lines_api(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)
    similar = str(data.get("Similar_text") or "").strip()
    factory = str(data.get("fty_text") or "").strip()
    groups = data.get("groups")
    if not similar or not factory or not isinstance(groups, list) or not groups:
        return JsonResponse({"error": "請選擇款號、工廠及至少一個 GROUP"}, status=400)
    groups = list(dict.fromkeys(str(group).strip() for group in groups if str(group).strip()))
    if not groups:
        return JsonResponse({"error": "請至少選擇一個 GROUP"}, status=400)
    if not POUNPLAN.objects.filter(Similar_text=similar, fty_text=factory).exists():
        return JsonResponse({"error": "所選款號不屬於目前工廠訂單"}, status=400)
    FtyGroup = apps.get_model("pki", "FtyGroup")
    allowed = set(
        FtyGroup.objects.filter(fty_text_id=factory)
        .exclude(group_text__isnull=True)
        .values_list("group_text_id", flat=True)
        .distinct()
    )
    invalid = [group for group in groups if group not in allowed]
    if invalid:
        return JsonResponse({"error": "以下 GROUP 不屬於所選工廠：" + ", ".join(invalid)}, status=400)
    Group = apps.get_model("pki", "Group")
    group_workers = dict(
        Group.objects.filter(dept_text=factory, name__in=groups)
        .values_list("name", "worker_int")
    )
    created = 0
    skipped = 0
    with transaction.atomic():
        existing = list(_line_queryset(factory, similar).order_by("LINE_PRIORITY", "id"))
        existing_names = {row.line_name for row in existing}
        next_priority = max((row.LINE_PRIORITY for row in existing), default=0) + 1
        for group in groups:
            if group in existing_names:
                skipped += 1
                continue
            ProductionLineStyle.objects.create(
                fty_text=factory, Similar_text=similar,
                style=None,
                line_name=group,
                workers=group_workers.get(group, 0),
                style_available_date=date.today(),
                capacity_per_hour=Decimal("9.9"),
                ie_rate=Decimal("60.00"),
                switch_time=350,
                LINE_PRIORITY=next_priority,
            )
            next_priority += 1
            created += 1
    return JsonResponse({
        "ok": True, "created": created, "skipped": skipped,
        "message": f"新增 {created} 條產線；略過已存在 {skipped} 條",
    })


@require_GET
def line_style_lines_api(request):
    factory = (request.GET.get("fty_text") or "").strip()
    similar = (request.GET.get("Similar_text") or "").strip()
    if not factory or not similar:
        return JsonResponse({"rows": []})
    style_setting = StyleSchedulingSetting.objects.filter(
        fty_text=factory, Similar_text=similar
    ).first()
    FcsDaily = apps.get_model("pki", "Fcs_Dialy")
    scheduled_by_group = {
        (item["group_text"] or "").strip(): item["scheduled_qty"] or 0
        for item in FcsDaily.objects.filter(
            fty_text=factory, Similar_text=similar
        ).exclude(
            group_text__iexact="unplan"
        ).values("group_text").annotate(scheduled_qty=Sum("qty_int"))
    }

    rows = []
    seen = set()
    for item in _line_queryset(factory, similar).order_by("LINE_PRIORITY", "line_name", "id"):
        if item.line_name in seen:
            continue
        seen.add(item.line_name)
        rows.append({
            "id": item.pk, "Similar_text": similar, "line_name": item.line_name,
            "scheduled_qty": scheduled_by_group.get(item.line_name, 0),
            "workers": item.workers,
            "style_available_date": item.style_available_date.isoformat() if item.style_available_date else "",
            "capacity_per_hour": str(item.capacity_per_hour), "capacity_per_day": item.capacity_per_day,
            "capacity_per_dayOT": item.capacity_per_dayOT, "ie_rate": str(item.ie_rate),
            "switch_time": item.switch_time, "LINE_PRIORITY": item.LINE_PRIORITY,
            "optimize": item.optimize,
        })
    return JsonResponse({
        "rows": rows,
        "IS_CAPACITY_PRIORITY": bool(style_setting.IS_CAPACITY_PRIORITY) if style_setting else False,
        "IS_ASCENDING": bool(style_setting.IS_ASCENDING) if style_setting else False,
    }, json_dumps_params={"ensure_ascii": False})


@require_POST
def line_style_reorder_lines_api(request):
    data = _json_body(request)
    factory = str(data.get("fty_text") or "").strip() if data else ""
    similar = str(data.get("Similar_text") or "").strip() if data else ""
    ids = data.get("ids") if data else None
    if not factory or not similar or not isinstance(ids, list) or len(ids) != len(set(ids)):
        return JsonResponse({"error": "產線排序資料格式錯誤"}, status=400)
    try:
        with transaction.atomic():
            rows = list(ProductionLineStyle.objects.filter(pk__in=ids, fty_text=factory, Similar_text=similar))
            if len(rows) != len(ids):
                return JsonResponse({"error": "產線清單已變更，請重新載入"}, status=409)
            row_map = {row.pk: row for row in rows}
            for priority, row_id in enumerate(ids, 1):
                row_map[int(row_id)].LINE_PRIORITY = priority
            ProductionLineStyle.objects.bulk_update(rows, ["LINE_PRIORITY"])
    except (TypeError, ValueError):
        return JsonResponse({"error": "產線 ID 無效"}, status=400)
    return JsonResponse({"ok": True, "message": "LINE_PRIORITY 排序已儲存"})


@require_POST
def line_style_save_line_api(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)
    if isinstance(data.get("rows"), list):
        factory = str(data.get("fty_text") or "").strip()
        similar = str(data.get("Similar_text") or "").strip()
        if not factory or not similar:
            return JsonResponse({"error": "缺少工廠或 Similar_text"}, status=400)
        parsed = []
        try:
            for item in data["rows"]:
                record_id = int(item.get("id"))
                values = {
                    "line_name": str(item.get("line_name") or "").strip(),
                    "workers": int(item.get("workers", 0)),
                    "capacity_per_hour": Decimal(str(item.get("capacity_per_hour", "9.9"))),
                    "switch_time": int(item.get("switch_time", 0)),
                    "ie_rate": Decimal(str(item.get("ie_rate") or "0")),
                    "style_available_date": date.fromisoformat(item["style_available_date"]) if item.get("style_available_date") else None,
                    "optimize": bool(item.get("optimize")),
                }
                if not values["line_name"] or len(values["line_name"]) > 20 or min(values["workers"], values["capacity_per_hour"], values["switch_time"]) < 0 or values["ie_rate"] < 0:
                    raise ValueError
                parsed.append((record_id, values))
        except (TypeError, ValueError, InvalidOperation):
            return JsonResponse({"error": "請檢查產線名稱、日期及數值欄位"}, status=400)
        try:
            with transaction.atomic():
                records = []
                for record_id, values in parsed:
                    records.append((_line_queryset(factory, similar).select_for_update().get(pk=record_id), values))
                for record, values in records:
                    for field, value in values.items():
                        setattr(record, field, value)
                    record.Similar_text = similar
                    record.style = None
                    record.save()
        except ProductionLineStyle.DoesNotExist:
            return JsonResponse({"error": "產線清單已變更，請重新載入"}, status=409)
        return JsonResponse({"ok": True, "count": len(parsed), "message": f"已儲存 {len(parsed)} 條產線設定"})

    factory = str(data.get("fty_text") or "").strip()
    similar = str(data.get("Similar_text") or "").strip()
    if not factory or not similar:
        return JsonResponse({"error": "缺少工廠或 Similar_text"}, status=400)
    try:
        line_name = str(data.get("line_name") or "").strip()
        workers = int(data.get("workers", 0))
        capacity = Decimal(str(data.get("capacity_per_hour", "9.9")))
        switch_time = int(data.get("switch_time", 350))
        priority = int(data.get("LINE_PRIORITY", 0))
        ie_rate = Decimal(str(data.get("ie_rate") or "0"))
        raw_date = str(data.get("style_available_date") or "").strip()
        available = date.fromisoformat(raw_date) if raw_date else date.today()
        if not line_name or len(line_name) > 20:
            raise ValueError
        if min(workers, capacity, switch_time, priority) < 0 or ie_rate < 0:
            raise ValueError
    except (TypeError, ValueError, InvalidOperation):
        return JsonResponse({"error": "請檢查產線名稱、日期及數值欄位"}, status=400)
    try:
        with transaction.atomic():
            record_id = data.get("id")
            if record_id:
                record = _line_queryset(factory, similar).select_for_update().get(pk=int(record_id))
            else:
                record = ProductionLineStyle(fty_text=factory, Similar_text=similar, style=None)
                if priority == 0:
                    priority = max((row.LINE_PRIORITY for row in _line_queryset(factory, similar)), default=0) + 1
            record.fty_text = factory
            record.Similar_text = similar
            record.style = None
            record.line_name = line_name
            record.workers = workers
            record.style_available_date = available
            record.capacity_per_hour = capacity
            record.ie_rate = ie_rate
            record.switch_time = switch_time
            record.LINE_PRIORITY = priority
            record.optimize = bool(data.get("optimize"))
            record.save()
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
    factory = str(data.get("fty_text") or "").strip()
    try:
        record_id = int(data.get("id"))
    except (TypeError, ValueError):
        return JsonResponse({"error": "產線設定 ID 無效"}, status=400)
    if not factory:
        return JsonResponse({"error": "缺少工廠資料"}, status=400)
    try:
        record = ProductionLineStyle.objects.get(pk=record_id, fty_text=factory)
    except ProductionLineStyle.DoesNotExist:
        return JsonResponse({"error": "找不到要刪除的產線設定"}, status=404)
    record.delete()
    return JsonResponse({"ok": True, "message": "該筆產線設定已刪除"})


@require_POST
def line_style_lock_api(request):
    """
    LINE_STYLE LOCK 是 FCS DAILY LOCK 的前提。
    UNLOCK LINE_STYLE 時，同工廠 + Similar_text 的所有 FCS DAILY LOCK 一併解除。
    """
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)
    factory = str(data.get("fty_text") or "").strip()
    similar = str(data.get("Similar_text") or "").strip()
    locked = data.get("locked_bool")
    if not factory or not similar or not isinstance(locked, bool):
        return JsonResponse({"error": "缺少工廠、Similar_text 或有效 LOCK 狀態"}, status=400)
    if not POUNPLAN.objects.filter(fty_text=factory, Similar_text=similar).exists():
        return JsonResponse({"error": "款式不屬於目前工廠訂單"}, status=404)

    FcsDaily = apps.get_model("pki", "Fcs_Dialy")
    unlocked_fcs_count = 0
    with transaction.atomic():
        setting, _ = StyleSchedulingSetting.objects.select_for_update().get_or_create(
            fty_text=factory,
            Similar_text=similar,
        )
        if setting.locked_bool != locked:
            setting.locked_bool = locked
            setting.save(update_fields=["locked_bool", "updated_at"])

        if not locked:
            unlocked_fcs_count = FcsDaily.objects.filter(
                fty_text=factory,
                Similar_text=similar,
                locked_bool=True,
            ).update(
                locked_bool=False,
                locked_at=None,
                locked_by="",
            )

    return JsonResponse({
        "ok": True,
        "fty_text": factory,
        "Similar_text": similar,
        "locked_bool": setting.locked_bool,
        "unlocked_fcs_count": unlocked_fcs_count,
    }, json_dumps_params={"ensure_ascii": False})


@require_GET
def line_style_fcs_summary_api(request):
    """回傳同款 FCS 排產摘要及 POUNPLAN 訂單明細。"""
    factory = (request.GET.get("fty_text") or "").strip()
    similar = (request.GET.get("Similar_text") or "").strip()
    if not factory or not similar:
        return JsonResponse({"summary": {}})

    pounplan_totals = POUNPLAN.objects.filter(
        fty_text=factory,
        Similar_text=similar,
    ).aggregate(
        pending_qty=Sum("unplanqty_int"),
        total_qty=Sum("poqty_int"),
        total_fob=Sum("fobamt_float"),
    )
    pending_qty = pounplan_totals["pending_qty"] or 0
    pounplan_qty = pounplan_totals["total_qty"] or 0
    pounplan_fob = pounplan_totals["total_fob"] or 0
    pounplan_price = float(pounplan_fob) / float(pounplan_qty) if pounplan_qty else None

    FcsDaily = apps.get_model("pki", "Fcs_Dialy")
    records = list(FcsDaily.objects.filter(
        fty_text=factory,
        Similar_text=similar,
    ).exclude(
        group_text__iexact="unplan"
    ).values_list("qty_int", "locked_bool", "group_text", "prod_date", "mpo_text"))

    total_qty = 0.0
    locked_qty = 0.0
    groups = set()
    groups_by_mpo = {}
    dates = []
    for qty, locked, group, prod_date, mpo in records:
        qty_value = float(qty or 0)
        total_qty += qty_value
        if locked:
            locked_qty += qty_value
        group_name = str(group or "").strip()
        if group_name and group_name.casefold() != "unplan":
            groups.add(group_name)
            mpo_key = str(mpo or "").strip()
            if mpo_key:
                groups_by_mpo.setdefault(mpo_key, set()).add(group_name)
        if prod_date:
            dates.append(prod_date)

    movable_qty = total_qty - locked_qty
    unplanned_qty = float(pending_qty or 0) - total_qty
    po_rows = []
    for row in POUNPLAN.objects.filter(
        fty_text=factory,
        Similar_text=similar,
    ).order_by("pocrd_date", "style_text", "mpo_text").values(
        "style_text", "fty_text", "mpo_text", "pocrd_date", "poqty_int", "Material_date",
    ):
        mpo_key = str(row.get("mpo_text") or "").strip()
        crd = row.get("pocrd_date")
        material_date = row.get("Material_date")
        po_rows.append({
            "style_text": row.get("style_text") or "",
            "fty_text": row.get("fty_text") or "",
            "mpo_text": row.get("mpo_text") or "",
            "crd": crd.isoformat() if crd else "",
            "qtl": row.get("poqty_int") or 0,
            "material_date": material_date.isoformat() if material_date else "",
            "groups_text": ", ".join(sorted(groups_by_mpo.get(mpo_key, set()))),
        })
    from .fcs_unplan_service import build_fcs_unplan_photo_maps
    first_po_style = po_rows[0]["style_text"] if po_rows else ""
    style_photo_map, similar_photo_map = build_fcs_unplan_photo_maps(
        style_text=first_po_style,
        similar_text=similar,
    )
    photo_url = (
        style_photo_map.get(str(first_po_style or "").strip())
        or similar_photo_map.get(similar)
        or ""
    )
    return JsonResponse({"summary": {
        "pending_qty": pending_qty,
        "unplanned_qty": unplanned_qty,
        "total_qty": total_qty,
        "locked_qty": locked_qty,
        "movable_qty": movable_qty,
        "row_count": len(records),
        "date_from": min(dates).isoformat() if dates else "",
        "date_to": max(dates).isoformat() if dates else "",
        "group_count": len(groups),
    }, "po_rows": po_rows, "photo_url": photo_url, "pounplan_price": pounplan_price}, json_dumps_params={"ensure_ascii": False})

@require_POST
def line_style_recall_api(request):
    """收回指定同款、指定生產線中未鎖定的 FCS_DAILY 排產資料。"""
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)

    factory = str(data.get("fty_text") or "").strip()
    similar = str(data.get("Similar_text") or "").strip()
    groups = data.get("groups")
    if not factory or not similar:
        return JsonResponse({"error": "缺少工廠或 Similar_text"}, status=400)
    if not isinstance(groups, list):
        return JsonResponse({"error": "請選擇要收回的生產線"}, status=400)
    groups = list(dict.fromkeys(
        str(group).strip() for group in groups if str(group).strip()
    ))
    if not groups:
        return JsonResponse({"error": "請至少選擇一條生產線"}, status=400)

    configured_groups = set(_line_queryset(factory, similar).values_list(
        "line_name", flat=True
    ))
    if not set(groups).issubset(configured_groups):
        return JsonResponse({"error": "所選生產線設定已變更，請重新載入"}, status=409)

    FcsDaily = apps.get_model("pki", "Fcs_Dialy")
    with transaction.atomic():
        rows = list(
            FcsDaily.objects.select_for_update().filter(
                fty_text=factory,
                Similar_text=similar,
                group_text__in=groups,
                locked_bool=False,
            ).values_list("pk", "qty_int")
        )
        row_ids = [row_id for row_id, _ in rows]
        recalled_qty = sum(float(qty or 0) for _, qty in rows)
        if row_ids:
            FcsDaily.objects.filter(pk__in=row_ids, locked_bool=False).delete()

    return JsonResponse({
        "ok": True,
        "deleted_rows": len(row_ids),
        "recalled_qty": recalled_qty,
        "protected_rows": FcsDaily.objects.filter(
            fty_text=factory,
            Similar_text=similar,
            group_text__in=groups,
            locked_bool=True,
        ).count(),
        "message": f"已收回 {len(row_ids)} 筆，數量 {recalled_qty:,.2f}",
    }, json_dumps_params={"ensure_ascii": False})


@require_POST
def line_style_replan_api(request):
    """獨立重排同款；保留 LOCK，清除該款所有 LINE 的非 LOCK 後只排入已選 LINE。"""
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "JSON 格式錯誤"}, status=400)

    factory = str(data.get("fty_text") or "").strip()
    similar = str(data.get("Similar_text") or "").strip()
    groups = data.get("groups")
    aps_file_id = data.get("aps_file_id")
    settings = data.get("settings") or {}
    if not factory or not similar:
        return JsonResponse({"error": "缺少工廠或同款"}, status=400)
    if not isinstance(groups, list):
        return JsonResponse({"error": "請選擇要重排的 LINE GROUP"}, status=400)
    if not isinstance(settings, dict):
        return JsonResponse({"error": "重排設定格式錯誤"}, status=400)
    groups = list(dict.fromkeys(
        str(group).strip() for group in groups if str(group).strip()
    ))
    if not groups:
        return JsonResponse({"error": "請至少選擇一條 LINE GROUP"}, status=400)
    if not aps_file_id:
        return JsonResponse({"error": "請從 APS FILE 開啟此窗口，才能取得排程日期及工時設定。"}, status=400)

    APSFile = apps.get_model("pki", "APS_File")
    try:
        aps_file = APSFile.objects.get(pk=int(aps_file_id))
    except (TypeError, ValueError, APSFile.DoesNotExist):
        return JsonResponse({"error": "APS FILE 不存在，請重新載入頁面。"}, status=404)
    if (aps_file.fty_text or "").strip() != factory:
        return JsonResponse({"error": "APS FILE 工廠與目前窗口不一致。"}, status=400)

    try:
        result = replan_style(
            aps_file=aps_file,
            similar=similar,
            groups=groups,
            settings=settings,
        )
    except Exception as exc:
        from django.core.exceptions import ValidationError
        if isinstance(exc, ValidationError):
            message = "; ".join(exc.messages)
            return JsonResponse({"error": message}, status=400)
        if isinstance(exc, ValueError):
            return JsonResponse({"error": str(exc)}, status=400)
        logger.exception("LINE GROUP 重排失敗：工廠=%s，同款=%s", factory, similar)
        return JsonResponse({"error": "重排發生系統錯誤，詳細資料已記錄。"}, status=500)

    return JsonResponse({"ok": True, **result}, json_dumps_params={"ensure_ascii": False})

