from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.db.models import Sum, Max
from django.apps import apps
from django.views.decorators.http import require_GET, require_POST

from .forms import APSFileForm, APSFile
from .models import ProductionLineStyle, StyleSchedulingSetting


def aps_file_list(request):
    records = APSFile.objects.all().order_by("plan_text", "pk")
    return render(request, "ai_production/aps_file_list.html", {
        "records": records,
    })


def aps_file_create(request):
    if request.method == "POST":
        form = APSFileForm(request.POST, request.FILES)
        if form.is_valid():
            record = form.save()
            messages.success(request, f"APS FILE「{record.plan_text}」已建立。")
            return redirect("ai_production:aps_file_edit", pk=record.pk)
    else:
        form = APSFileForm()

    return render(request, "ai_production/aps_file_form.html", {
        "form": form,
        "is_create": True,
    })


def aps_file_edit(request, pk):
    record = get_object_or_404(APSFile, pk=pk)
    if request.method == "POST":
        form = APSFileForm(request.POST, request.FILES, instance=record)
        if form.is_valid():
            form.save()
            messages.success(request, "APS FILE 已儲存。")
            return redirect("ai_production:aps_file_edit", pk=record.pk)
    else:
        form = APSFileForm(instance=record)

    POUNPLAN = apps.get_model("ai_production", "POUNPLAN")
    season_list = [
        item.strip() for item in (record.season_text or "").split(",") if item.strip()
    ]
    season_count = len(season_list)
    pounplan_summary = POUNPLAN.objects.filter(fty_text=record.fty_text).aggregate(
        total_qty=Sum("poqty_int"),
        total_fob=Sum("fobamt_float"),
        planned_qty=Sum("planqty_int"),
        unplanned_qty=Sum("unplanqty_int"),
        unplanned_fob=Sum("upplanamt_float"),
    )
    total_qty = pounplan_summary["total_qty"] or 0
    total_fob = pounplan_summary["total_fob"] or 0
    planned_qty = pounplan_summary["planned_qty"] or 0
    unplan_total = pounplan_summary["unplanned_qty"] or 0
    unplanned_fob = pounplan_summary["unplanned_fob"] or 0
    plan_summary = [
        ("總數量", total_qty),
        ("總FOB", total_fob),
        ("季節數", season_count),
        ("已排數量", planned_qty),
        ("已排FOB", total_fob - unplanned_fob),
        ("未排數量", unplan_total),
        ("未排FOB", unplanned_fob),
    ]
    plan_summary = [
        {"label": label, "value": f"{float(value or 0):,.0f}"}
        for label, value in plan_summary
    ]
    line_style_rows = (
        ProductionLineStyle.objects.filter(fty_text=record.fty_text)
        .select_related("style")
        .order_by("line_name", "LINE_PRIORITY", "Similar_text", "id")
    )
    pounplan_qty_map = {}
    if season_list:
        pounplan_qty_map = dict(
            POUNPLAN.objects.filter(
                fty_text=record.fty_text,
                season_text__in=season_list,
            ).values("Similar_text").annotate(
                total=Sum("unplanqty_int")
            ).values_list("Similar_text", "total")
        )
    groups_by_similar = {}
    for similar, line_name in line_style_rows.values_list("Similar_text", "line_name").distinct().order_by("line_name"):
        if similar and line_name:
            groups_by_similar.setdefault(similar, []).append(line_name)

    # FCS DAILY：按工廠、同款、班組統計實際排產數量，並取得 FOB UNIT。
    Fcs_Dialy = apps.get_model("pki", "Fcs_Dialy")
    fcs_daily_rows = Fcs_Dialy.objects.filter(
        fty_text=record.fty_text,
        prod_date__isnull=False,
    )
    if season_list:
        fcs_daily_rows = fcs_daily_rows.filter(season_text__in=season_list)
    scheduled_map = {
        (item["Similar_text"], item["group_text"]): {
            "qty": item["total_qty"] or 0,
            "fob_unit": item["fob_unit"] or 0,
        }
        for item in fcs_daily_rows.values("Similar_text", "group_text").annotate(
            total_qty=Sum("qty_int"),
            fob_unit=Max("fob_float"),
        )
    }
    hours_per_day = float(record.hours_per_day_int or 0)
    ie_by_similar = dict(
        StyleSchedulingSetting.objects.filter(
            fty_text=record.fty_text,
            Similar_text__in=[item.Similar_text for item in line_style_rows],
        ).values_list("Similar_text", "IE")
    )
    def format_grid_number(value):
        try:
            return f"{float(value or 0):,.0f}"
        except (TypeError, ValueError):
            return "0"

    for line_style in line_style_rows:
        line_style.pounplan_unplan_qty = pounplan_qty_map.get(line_style.Similar_text, 0) or 0
        line_style.groups_text = ", ".join(groups_by_similar.get(line_style.Similar_text, []))
        fcs_values = scheduled_map.get((line_style.Similar_text, line_style.line_name), {})
        line_style.scheduled_qty = fcs_values.get("qty", 0) or 0
        line_style.fob_unit = fcs_values.get("fob_unit", 0) or 0
        ie_raw = ie_by_similar.get(line_style.Similar_text)
        ie_value = float(ie_raw or 0)
        ie_rate = float(line_style.ie_rate or 0) / 100
        line_style.ie_capacity = (
            ie_rate * 25 * 8 * 3600 / ie_value if ie_value > 0 else 0
        )
        # DAY FOB 使用 KEY IN 的時產能，不按 IE 推算。
        hourly_qty = float(line_style.capacity_per_hour or 0)
        line_style.day_fob = hourly_qty * hours_per_day * line_style.fob_unit
        line_style.mon_fob = line_style.day_fob * 25

        # GRID 顯示格式：千分位、整數。
        for field in (
            "workers", "pounplan_unplan_qty", "capacity_per_hour",
            "capacity_per_day", "capacity_per_dayOT", "ie_capacity",
            "scheduled_qty", "day_fob", "mon_fob", "switch_time",
            "LINE_PRIORITY",
        ):
            setattr(line_style, f"{field}_display", format_grid_number(getattr(line_style, field, 0)))
        line_style.ie_rate_display = format_grid_number(line_style.ie_rate) + "%"

    return render(request, "ai_production/aps_file_form.html", {
        "form": form,
        "record": record,
        "unplan_total": unplan_total,
        "plan_summary": plan_summary,
        "season_count": season_count,
        "line_style_rows": line_style_rows,
        "pounplan_qty_map": pounplan_qty_map,
        "is_create": False,
    })


@require_GET
def aps_file_groups_api(request, pk):
    from django.http import JsonResponse

    record = get_object_or_404(APSFile, pk=pk)
    Fcs_Dialy = apps.get_model("pki", "Fcs_Dialy")

    season_list = [
        item.strip() for item in (record.season_text or "").split(",") if item.strip()
    ]
    rows = Fcs_Dialy.objects.filter(
        fty_text=record.fty_text,
        prod_date__isnull=False,
        is_switch_record=False,
    ).exclude(style_text__iexact="BLANK").exclude(
        group_text__isnull=True,
    ).exclude(group_text="")

    if season_list:
        rows = rows.filter(season_text__in=season_list)

    groups = sorted({
        value.strip()
        for value in rows.values_list("group_text", flat=True).distinct()
        if value and value.strip()
    })

    return JsonResponse({
        "groups": [{"value": group, "label": group} for group in groups],
    }, json_dumps_params={"ensure_ascii": False})


@require_GET
def aps_file_group_source_api(request, pk):
    """POAPS GROUP PREVIEW source data; read-only, never writes FCS_Dialy."""
    from django.http import JsonResponse
    from collections import defaultdict

    record = get_object_or_404(APSFile, pk=pk)
    group = (request.GET.get("group") or "").strip()
    if not group:
        return JsonResponse({"error": "請先選擇一個 GROUP。"}, status=400)

    Fcs_Dialy = apps.get_model("pki", "Fcs_Dialy")
    season_list = [
        item.strip() for item in (record.season_text or "").split(",") if item.strip()
    ]
    base_rows = Fcs_Dialy.objects.filter(
        fty_text=record.fty_text,
        prod_date__isnull=False,
    )
    if season_list:
        base_rows = base_rows.filter(season_text__in=season_list)

    eligible_groups = {
        value.strip()
        for value in base_rows.filter(
            is_switch_record=False,
        ).exclude(style_text__iexact="BLANK").exclude(
            group_text__isnull=True,
        ).exclude(group_text="").values_list("group_text", flat=True).distinct()
        if value and value.strip()
    }
    if group not in eligible_groups:
        return JsonResponse({"error": "所選 GROUP 不在目前 APS FILE 的工廠／季節範圍內。"}, status=400)

    queryset = base_rows.filter(group_text=group).exclude(style_text__iexact="BLANK")
    source_rows = list(queryset.order_by("prod_date", "sequence", "pk").values(
        "id", "group_text", "style_text", "Similar_text", "buy_text", "mpo_text",
        "season_text", "prod_date", "qty_int", "dailyqty_int", "pocrd_date",
        "sequence", "order_id", "hours_used", "switch_time", "is_switch_record",
        "switch_type", "locked_bool",
    ))

    # 以實際排程順序配對：換款記錄只屬於其後第一段同訂單／同款生產，
    # 不可把更早已完成的 NEW／CO 一併鎖定。
    def row_order(item):
        return (item["prod_date"], int(item["sequence"] or 0), int(item["id"] or 0))

    paired_switch_ids = set()
    pending_switches = {}
    for item in sorted(source_rows, key=row_order):
        key = (
            (item["group_text"] or "").strip(),
            (item["order_id"] or "").strip(),
            (item["style_text"] or "").strip(),
        )
        if not key[1]:
            continue
        if item["is_switch_record"]:
            pending_switches.setdefault(key, []).append(item["id"])
        else:
            # 換款記錄只應配對排程序列中緊接的下一段生產。
            # 若中間已出現其他款式生產，前一組待配對換款即視為已結束。
            if item["locked_bool"]:
                paired_switch_ids.update(pending_switches.get(key, []))
            pending_switches.clear()

    def number(value):
        try:
            return float(value or 0)
        except (TypeError, ValueError):
            return 0.0

    rows = []
    production_by_similar = defaultdict(list)
    similar_values = set()
    line_names = set()
    for item in source_rows:
        date_value = item["prod_date"]
        similar = (item["Similar_text"] or "").strip()
        line_name = (item["group_text"] or "").strip()
        is_switch = bool(item["is_switch_record"])
        row = {
            "id": item["id"],
            "date": date_value.isoformat() if date_value else None,
            "group": line_name,
            "sequence": item["sequence"],
            "style": item["style_text"],
            "similar": similar,
            "buy": item["buy_text"],
            "mpo": item["mpo_text"],
            "season": item["season_text"],
            "qty": number(item["qty_int"]),
            "target_qty": number(item["dailyqty_int"]),
            "crd": item["pocrd_date"].isoformat() if item["pocrd_date"] else None,
            "order_id": item["order_id"],
            "hours_used": number(item["hours_used"]),
            "switch_time": number(item["switch_time"]),
            "is_switch": is_switch,
            "switch_type": item["switch_type"],
            "locked": bool(item["locked_bool"]),
            "optimization_locked": bool(
                item["locked_bool"] or item["id"] in paired_switch_ids
            ),
            "lock_reason": (
                "原始 LOCK" if item["locked_bool"]
                else "對應 LOCK 生產記錄的 NEW／CO" if item["id"] in paired_switch_ids
                else ""
            ),
        }
        rows.append(row)
        if similar:
            similar_values.add(similar)
        line_names.add(line_name)
        # 日期範圍只按實際生產記錄（LOCK + UNLOCK）計算，排除純 NEW / CO。
        if not is_switch and similar:
            production_by_similar[similar].append(row)

    style_summary = []
    for similar in sorted(production_by_similar):
        items = production_by_similar[similar]
        dates = [item["date"] for item in items if item["date"]]
        style_summary.append({
            "similar": similar,
            "start_date": min(dates) if dates else None,
            "end_date": max(dates) if dates else None,
            "total_qty": sum(item["qty"] for item in items),
            "locked_qty": sum(item["qty"] for item in items if item["locked"]),
            "unlocked_qty": sum(item["qty"] for item in items if not item["locked"]),
            "production_rows": len(items),
        })

    line_settings = list(
        ProductionLineStyle.objects.filter(
            fty_text=record.fty_text,
            line_name__in=line_names,
            Similar_text__in=similar_values,
        ).order_by("line_name", "LINE_PRIORITY", "Similar_text", "pk").values(
            "line_name", "Similar_text", "capacity_per_hour", "switch_time",
            "style_available_date", "workers", "LINE_PRIORITY",
        )
    )
    for item in line_settings:
        item["capacity_per_hour"] = number(item["capacity_per_hour"])
        item["switch_time"] = number(item["switch_time"])
        item["style_available_date"] = (
            item["style_available_date"].isoformat()
            if item["style_available_date"] else None
        )

    # 每日產能核算沿用 APS CONFIRM 的工作日規則：
    # 星期一至六工作、星期日及 Holiday 休息，每日工時使用 APS FILE 設定。
    # LOCK 工時仍只作唯讀核算，不寫入資料庫。
    from datetime import date as date_type, timedelta
    from .poaps_adapter import POAPSAdapter

    holiday_dates = {
        date_type.fromisoformat(value)
        for value in POAPSAdapter(record).build_holidays()
    }
    daily_hours = float(record.hours_per_day_int or 9)
    setting_map = defaultdict(list)
    for setting in line_settings:
        setting_map[(setting["line_name"], setting["Similar_text"])].append(setting)

    date_values = sorted({
        item["date"] for items in production_by_similar.values()
        for item in items if item.get("date")
    })
    calendar_map = {}
    if date_values:
        first_date = date_type.fromisoformat(date_values[0])
        last_date = date_type.fromisoformat(date_values[-1])
        current = first_date
        while current <= last_date:
            is_workday = current.weekday() != 6 and current not in holiday_dates
            calendar_map[current] = {
                "is_workday": is_workday,
                "work_hours": daily_hours if is_workday else 0.0,
                "ot_hours": 0.0,
                "total_hours": daily_hours if is_workday else 0.0,
            }
            current += timedelta(days=1)

    capacity_days = []
    for similar, items in sorted(production_by_similar.items()):
        dates = sorted({item["date"] for item in items if item.get("date")})
        if not dates:
            continue
        settings = setting_map.get((group, similar), [])
        capacity_per_hour = settings[0]["capacity_per_hour"] if settings else 0.0
        config_count = len(settings)
        locked_hours_by_date = defaultdict(float)
        for item in rows:
            if item["similar"] == similar and item["date"] and item["optimization_locked"]:
                locked_hours_by_date[item["date"]] += item["hours_used"]

        current = date_type.fromisoformat(dates[0])
        last = date_type.fromisoformat(dates[-1])
        while current <= last:
            calendar = calendar_map.get(current)
            total_hours = float(calendar["total_hours"])
            locked_hours = locked_hours_by_date.get(current.isoformat(), 0.0)
            available_hours = max(0.0, total_hours - locked_hours)
            capacity_days.append({
                "date": current.isoformat(),
                "group": group,
                "similar": similar,
                "capacity_per_hour": capacity_per_hour,
                "calendar_missing": False,
                "is_workday": calendar["is_workday"],
                "work_hours": calendar["work_hours"],
                "ot_hours": calendar["ot_hours"],
                "total_hours": total_hours,
                "daily_capacity_qty": capacity_per_hour * total_hours,
                "locked_hours": locked_hours,
                "available_hours": available_hours,
                "locked_over_capacity": locked_hours > total_hours,
                "line_setting_count": config_count,
                "capacity_setting_missing": config_count == 0,
                "capacity_setting_duplicated": config_count > 1,
            })
            current += timedelta(days=1)

    return JsonResponse({
        "factory": record.fty_text,
        "group": group,
        "seasons": season_list,
        "daily_hours": daily_hours,
        "row_count": len(rows),
        "production_row_count": sum(len(items) for items in production_by_similar.values()),
        "switch_row_count": sum(1 for item in rows if item["is_switch"]),
        "locked_row_count": sum(1 for item in rows if item["optimization_locked"]),
        "original_locked_row_count": sum(1 for item in rows if item["locked"]),
        "paired_switch_locked_count": len(paired_switch_ids),
        "styles": style_summary,
        "line_settings": line_settings,
        "capacity_days": capacity_days,
        "calendar_missing_count": sum(1 for item in capacity_days if item["calendar_missing"]),
        "capacity_setting_issue_count": sum(1 for item in capacity_days if item["capacity_setting_missing"] or item["capacity_setting_duplicated"]),
        "rows": rows,
        "read_only": True,
    }, json_dumps_params={"ensure_ascii": False})



@require_GET
def aps_file_group_preview_page(request, pk):
    record = get_object_or_404(APSFile, pk=pk)
    return render(request, "ai_production/aps_group_preview.html", {
        "record": record,
        "group": (request.GET.get("group") or "").strip(),
    })


@require_POST
def aps_file_delete(request, pk):
    record = get_object_or_404(APSFile, pk=pk)
    name = record.plan_text
    record.delete()
    messages.success(request, f"APS FILE「{name}」已刪除。")
    return redirect("ai_production:aps_file_list")


@require_POST
def aps_file_update_pounplan(request, pk):
    from django.core.exceptions import ValidationError
    from .pounplan_service import update_pounplan_from_aps_file

    record = get_object_or_404(APSFile, pk=pk)
    try:
        count = update_pounplan_from_aps_file(record)
    except ValidationError as exc:
        messages.error(request, f"更新 POUNPLAN 失敗：{exc}")
    except Exception as exc:
        messages.error(request, f"更新 POUNPLAN 失敗：{exc}")
    else:
        messages.success(
            request,
            f"POUNPLAN 已更新：工廠 {record.fty_text}，共寫入 {count:,} 筆。",
        )
    return redirect("ai_production:aps_file_edit", pk=record.pk)


@require_POST
def aps_file_preview(request, pk):
    from .poaps_runner import POAPSRunner

    record = get_object_or_404(APSFile, pk=pk)
    try:
        result = POAPSRunner(record).preview(request.user)
        daily = result["daily"]
        switch_summary = []
        if "switch_type" in daily.columns:
            grouped = daily.groupby("switch_type", dropna=False)["quantity"].agg(
                count="count", total="sum"
            ).reset_index()
            for item in grouped.to_dict("records"):
                switch_type = item.get("switch_type")
                switch_summary.append({
                    "switch_type": (
                        "BLANK"
                        if switch_type is None or str(switch_type).strip().lower() in ("", "nan", "none")
                        else str(switch_type)
                    ),
                    "count": int(item["count"]),
                    "total": float(item["total"] or 0),
                })

        def distinct_values(column):
            if column not in daily.columns:
                return []
            counts = daily[column].value_counts(dropna=False)
            result_rows = []
            for value, count in counts.items():
                is_empty = value is None or str(value).strip().lower() in ("", "nan", "none")
                result_rows.append({
                    "value": "(空白)" if is_empty else str(value),
                    "count": int(count),
                    "is_empty": is_empty,
                })
            return result_rows

        season_values = distinct_values("季節")
        customer_values = distinct_values("客戶")

        columns = [
            field for field in (
                "date", "班組", "款號", "BUY", "MPO", "quantity", "switch_type"
            ) if field in daily.columns
        ]
        rows = daily[columns].head(200).values.tolist()
        return render(request, "ai_production/aps_preview.html", {
            "record": record,
            "summary": result["summary"],
            "switch_summary": switch_summary,
            "season_values": season_values,
            "customer_values": customer_values,
            "columns": columns,
            "rows": rows,
            "total_rows": len(daily),
            "truncated": len(daily) > len(rows),
        })
    except Exception as exc:
        messages.error(request, f"APS PREVIEW 失敗：{exc}")
        return redirect("ai_production:aps_file_edit", pk=record.pk)


@require_POST
def aps_file_confirm(request, pk):
    from .poaps_runner import POAPSRunner

    record = get_object_or_404(APSFile, pk=pk)
    write_result = None
    try:
        runner = POAPSRunner(record)
        preview_result = runner.preview(request.user)
        write_result = runner.confirm(preview_result)
        switch_optimization_summary = ""
        if record.optimize_bool:
            import json
            from django.db.models import Max, Min
            from django.test import RequestFactory
            from .fcs_daily_optimizer_v3_views import (
                fcs_daily_group_optimize_v3_confirm_api,
            )

            FcsDaily = apps.get_model("pki", "Fcs_Dialy")
            target_rows = FcsDaily.objects.filter(
                fty_text=write_result["factory"],
                season_text__in=[*runner.adapter.seasons, "PKI", ""],
                group_text__isnull=False,
            ).exclude(group_text="").exclude(group_text__iexact="UNPLAN").exclude(
                style_text=""
            ).exclude(style_text__iexact="BLANK").exclude(is_switch_record=True)
            line_ranges = list(
                target_rows.values("group_text").annotate(
                    date_from=Min("prod_date"),
                    date_to=Max("prod_date"),
                ).order_by("group_text")
            )

            optimized_lines = []
            failed_lines = []
            request_factory = RequestFactory()
            for line_range in line_ranges:
                group = line_range["group_text"]
                start_date = record.planstart_date or line_range["date_from"]
                end_date = record.planend_date or line_range["date_to"]
                if not start_date or not end_date:
                    failed_lines.append(f"{group}: 找不到排程日期範圍")
                    continue

                payload = {
                    "fty_text": write_result["factory"],
                    "group_text": group,
                    "style_text": "",
                    "date_from": start_date.isoformat(),
                    "date_to": end_date.isoformat(),
                    "aps_file_id": str(record.pk),
                    "objective": "MIN_SWITCH",
                }
                optimize_request = request_factory.post(
                    "/fcs-daily/api/group-optimize-v3/confirm/",
                    data=json.dumps(payload),
                    content_type="application/json",
                )
                response = fcs_daily_group_optimize_v3_confirm_api(optimize_request)
                try:
                    result = json.loads(response.content.decode("utf-8"))
                except (TypeError, ValueError, UnicodeDecodeError):
                    result = {"error": "換款優化回傳無法讀取的結果。"}
                if response.status_code < 400 and result.get("ok"):
                    optimized_lines.append(group)
                else:
                    failed_lines.append(f"{group}: {result.get('error', '換款優化失敗')}")

            switch_optimization_summary = (
                f"換款優化完成 {len(optimized_lines)}/{len(line_ranges)} 條生產線。"
            )
            if failed_lines:
                switch_optimization_summary += " 未完成：" + "；".join(failed_lines[:5])
                if len(failed_lines) > 5:
                    switch_optimization_summary += f"；另有 {len(failed_lines) - 5} 條線未完成"

        messages.success(
            request,
            "APS CONFIRM 完成："
            f"工廠 {write_result['factory']}，"
            f"新增 {write_result['created_rows']:,} 筆，"
            f"取代舊資料 {write_result['deleted_rows']:,} 筆，"
            f"排程總數 {write_result['written_qty']:,.6f}。"
            + (f" {switch_optimization_summary}" if switch_optimization_summary else "")
        )
    except Exception as exc:
        if write_result is None:
            messages.error(request, f"APS CONFIRM 失敗，資料沒有完成更新：{exc}")
        else:
            messages.error(request, f"APS CONFIRM 已完成，但換款優化未完成：{exc}")

    return redirect("ai_production:aps_file_edit", pk=record.pk)



@require_POST
def aps_file_update_capacities(request, pk):
    import os
    from openpyxl import load_workbook
    from django.http import JsonResponse
    from .models import StyleSchedulingSetting

    record = get_object_or_404(APSFile, pk=pk)
    factory = (record.fty_text or "").strip()
    if not factory:
        return JsonResponse({"error": "APS FILE 尚未設定工廠。"}, status=400)
    if not record.F_file:
        return JsonResponse({"error": "APS FILE 尚未附加 Excel 文件。"}, status=400)
    try:
        file_path = record.F_file.path
        if not os.path.isfile(file_path):
            return JsonResponse({"error": "找不到 APS FILE 文件。"}, status=404)
        keep_vba = os.path.splitext(file_path)[1].lower() == ".xlsm"
        workbook = load_workbook(file_path, keep_vba=keep_vba)
        if "capacities" not in workbook.sheetnames:
            return JsonResponse({"error": "文件內找不到 capacities SHEET。"}, status=400)
        sheet = workbook["capacities"]
        expected_headers = [
            "line_name", "workers", "style", "style_available_date",
            "capacity_per_hour", "TBA", "capacity_per_day", "capacity_per_dayOT",
            "IE", "ie_rate", "LINE_PRIORITY", "switch_time", "STYLE_IMPORTANCE",
            "grace_period", "IS_CAPACITY_PRIORITY", "IS_ASCENDING", "GROUPS",
        ]
        # 舊版 capacities 只有 16 欄；GROUPS 固定新增在第 17 欄。
        if sheet.cell(row=2, column=17).value in (None, ""):
            sheet.cell(row=2, column=17, value="GROUPS")
        actual_headers = [sheet.cell(row=2, column=index).value for index in range(1, len(expected_headers) + 1)]
        # Excel 標題可能帶有前後空格、BOM 或換行；清理後再比對，但仍嚴格要求欄位順序及名稱。
        import unicodedata
        normalized_headers = [
            unicodedata.normalize(
                "NFKC",
                str(value).replace("\ufeff", "").replace("\u200b", "").replace("\u2060", "")
            ).replace("\r", " ").replace("\n", " ").strip()
            if value is not None else ""
            for value in actual_headers
        ]
        if normalized_headers != expected_headers:
            differences = [
                {
                    "column": index,
                    "expected": expected_headers[index - 1],
                    "actual": actual_headers[index - 1],
                }
                for index in range(1, len(expected_headers) + 1)
                if normalized_headers[index - 1] != expected_headers[index - 1]
            ]
            detail_text = "；".join(
                f"第{item['column']}欄：預期「{item['expected']}」，實際「{item['actual']}」"
                for item in differences
            )
            return JsonResponse({
                "error": (
                    "capacities 第二行欄位名稱與指定格式不一致，已停止更新。"
                    + (f" 詳情：{detail_text}" if detail_text else "")
                ),
                "header_differences": differences,
                "actual_headers": actual_headers,
            }, status=400)

        line_rows = list(
            ProductionLineStyle.objects.filter(fty_text=factory)
            .select_related("style")
            .order_by("line_name", "LINE_PRIORITY", "Similar_text", "pk")
        )
        similar_values = {item.Similar_text for item in line_rows if item.Similar_text}
        setting_map = {
            item.Similar_text: item
            for item in StyleSchedulingSetting.objects.filter(fty_text=factory, Similar_text__in=similar_values)
        }
        groups_by_similar = {}
        for line_item in line_rows:
            if line_item.Similar_text and line_item.line_name:
                groups_by_similar.setdefault(line_item.Similar_text, set()).add(line_item.line_name)

        if sheet.max_row >= 3:
            sheet.delete_rows(3, sheet.max_row - 2)
        for row_index, item in enumerate(line_rows, start=3):
            setting = setting_map.get(item.Similar_text)
            style_value = item.Similar_text or ""
            values = [
                item.line_name,
                item.workers,
                style_value,
                item.style_available_date,
                float(item.capacity_per_hour) if item.capacity_per_hour is not None else None,
                None,  # TBA 保持空白
                item.capacity_per_day,
                item.capacity_per_dayOT,
                float(setting.IE) if setting and setting.IE is not None else None,
                float(item.ie_rate) if item.ie_rate is not None else None,
                item.LINE_PRIORITY,
                item.switch_time,
                setting.STYLE_IMPORTANCE if setting else 0,
                setting.grace_period if setting else 0,
                1 if setting and setting.IS_CAPACITY_PRIORITY else 0,
                1 if setting and setting.IS_ASCENDING else 0,
                ",".join(sorted(groups_by_similar.get(item.Similar_text, set()))),
            ]
            for column_index, value in enumerate(values, start=1):
                sheet.cell(row=row_index, column=column_index, value=value)

        workbook.save(file_path)
        return JsonResponse({
            "ok": True,
            "count": len(line_rows),
            "message": f"capacities 已更新：工廠 {factory}，共 {len(line_rows)} 筆。",
        }, json_dumps_params={"ensure_ascii": False})
    except Exception as exc:
        return JsonResponse({"error": f"更新 capacities 失敗：{exc}"}, status=500)



@require_POST
def aps_file_update_holiday(request, pk):
    import os
    from django.http import JsonResponse
    from datetime import date
    from openpyxl import load_workbook

    record = get_object_or_404(APSFile, pk=pk)
    if not record.F_file:
        return JsonResponse({"error": "APS FILE 尚未附加 Excel 文件。"}, status=400)

    try:
        file_path = record.F_file.path
        if not os.path.isfile(file_path):
            return JsonResponse({"error": "找不到 APS FILE 文件。"}, status=404)

        keep_vba = os.path.splitext(file_path)[1].lower() == ".xlsm"
        workbook = load_workbook(file_path, keep_vba=keep_vba)
        # Excel 工作表名稱大小寫不敏感；兼容 Holiday / HOLIDAY / holiday。
        holiday_sheet_name = next(
            (
                name for name in workbook.sheetnames
                if str(name).strip().casefold() == "holiday"
            ),
            None,
        )
        if holiday_sheet_name is None:
            available_sheets = ", ".join(workbook.sheetnames)
            workbook.close()
            return JsonResponse({
                "error": f"文件內找不到 holiday SHEET。現有 SHEET：{available_sheets}"
            }, status=400)

        sheet = workbook[holiday_sheet_name]
        header = sheet.cell(row=1, column=1).value
        if str(header or "").strip() != "Holiday":
            return JsonResponse({
                "error": "holiday SHEET 第一格必須是 Holiday，為避免寫錯欄位已停止更新。"
            }, status=400)

        Holiday = apps.get_model("pki", "Holiday")
        today = date.today()
        dates = list(
            Holiday.objects.filter(hdate_date__gt=today)
            .order_by("-hdate_date")
            .values_list("hdate_date", flat=True)
        )

        if sheet.max_row > 1:
            sheet.delete_rows(2, sheet.max_row - 1)
        for row_index, holiday_date in enumerate(dates, start=2):
            sheet.cell(row=row_index, column=1, value=holiday_date)

        workbook.save(file_path)
        return JsonResponse({
            "ok": True,
            "count": len(dates),
            "message": f"holiday 已更新：只寫入 {today.isoformat()} 之後的假日，共 {len(dates)} 筆。",
        }, json_dumps_params={"ensure_ascii": False})
    except Exception as exc:
        return JsonResponse({"error": f"更新 holiday 失敗：{exc}"}, status=500)



@require_POST
def aps_file_update_line(request, pk):
    from django.db import transaction
    from django.http import JsonResponse

    record = get_object_or_404(APSFile, pk=pk)
    factory = (record.fty_text or "").strip()
    if not factory:
        return JsonResponse({"error": "APS FILE 尚未設定工廠。"}, status=400)

    Group = apps.get_model("pki", "Group")
    group_rows = Group.objects.all().values("name", "dept_text", "worker_int")
    workers_by_line = {}
    for item in group_rows:
        if (item["dept_text"] or "").strip() != factory:
            continue
        line_name = (item["name"] or "").strip()
        if line_name:
            workers_by_line[line_name] = int(item["worker_int"] or 0)

    line_rows = list(
        ProductionLineStyle.objects.filter(fty_text=factory).only("pk", "line_name")
    )
    updates_by_workers = {}
    matched_lines = set()
    unmatched_line_count = 0
    for item in line_rows:
        line_name = (item.line_name or "").strip()
        if line_name not in workers_by_line:
            unmatched_line_count += 1
            continue
        workers = workers_by_line[line_name]
        updates_by_workers.setdefault(workers, []).append(item.pk)
        matched_lines.add(line_name)

    updated_count = 0
    with transaction.atomic():
        for workers, ids in updates_by_workers.items():
            updated_count += ProductionLineStyle.objects.filter(pk__in=ids).update(
                workers=workers
            )

    unmatched_group_count = len(set(workers_by_line) - matched_lines)
    return JsonResponse({
        "ok": True,
        "updated_count": updated_count,
        "matched_group_count": len(matched_lines),
        "unmatched_group_count": unmatched_group_count,
        "unmatched_line_count": unmatched_line_count,
        "message": (
            f"UPDATE LINE 完成：工廠 {factory}，更新 {updated_count:,} 筆 LINE_STYLE；"
            f"對應班組 {len(matched_lines):,} 個；"
            f"未對應班組 {unmatched_group_count:,} 個；"
            f"未找到班組的 LINE_STYLE {unmatched_line_count:,} 筆。"
        ),
    }, json_dumps_params={"ensure_ascii": False})



@require_POST
def aps_file_update_sewing(request, pk):
    from django.core.exceptions import ValidationError
    from django.http import JsonResponse
    from .sewing_service import update_sewing_sheet

    record = get_object_or_404(APSFile, pk=pk)
    try:
        result = update_sewing_sheet(record)
    except ValidationError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except Exception as exc:
        return JsonResponse({"error": f"更新 Sewing 失敗：{exc}"}, status=500)

    return JsonResponse({
        "ok": True,
        "message": (
            f"Sewing 已更新：工廠 {record.fty_text}，"
            f"共 {result['rows']:,} 筆（含 UNPLAN {result['unplan_rows']:,} 筆），"
            f"安排數合計 {result['quantity']:,.6f}，"
            f"換款記錄 {result['switch_rows']:,} 筆。"
        ),
        "excel_url": record.F_file.url if record.F_file else "",
        **result,
    }, json_dumps_params={"ensure_ascii": False})


@require_GET
def aps_file_group_optimize_api(request, pk):
    """Run a read-only optimizer preview for exactly one GROUP."""
    from django.http import JsonResponse
    from django.core.exceptions import ValidationError
    from .poaps_group_optimizer import build_group_optimization_preview

    record = get_object_or_404(APSFile, pk=pk)
    group = (request.GET.get("group") or "").strip()
    try:
        result = build_group_optimization_preview(record, group)
    except ValidationError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except Exception as exc:
        return JsonResponse({"error": f"優化 PREVIEW 執行失敗：{exc}"}, status=500)
    return JsonResponse(result, json_dumps_params={"ensure_ascii": False})
