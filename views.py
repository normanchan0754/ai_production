from io import BytesIO
import json

from django.http import HttpResponse, JsonResponse
from django.shortcuts import render, redirect
from django.views.decorators.http import require_GET, require_POST
from django.db import transaction
from django.contrib import messages

from .models import CMTMaintenance
from .cmt_maintenance import build_cmt_preview

from .learning_curve import build_learning_curve, get_filter_options
from .production_analysis import build_production_analysis, build_active_learning_matrix, get_production_options


def index(request):
    return render(request, "ai_production/index.html")


def learning_curve_page(request):
    return render(request, "ai_production/learning_curve.html")


def production_analysis_page(request):
    return render(request, "ai_production/production_analysis.html")


@require_GET
def learning_curve_options(request):
    return JsonResponse(get_filter_options(), json_dumps_params={"ensure_ascii": False})


@require_GET
def learning_curve_report(request):
    return JsonResponse(build_learning_curve(request.GET), json_dumps_params={"ensure_ascii": False})


@require_GET
def learning_curve_export(request):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    result = build_learning_curve(request.GET)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Learning Curve"
    headers = [column["title"] for column in result["columns"]]
    fields = [column["field"] for column in result["columns"]]
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="305496")
    for row in result["rows"]:
        sheet.append([row.get(field, "") for field in fields])
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column_cells in sheet.columns:
        width = min(max(max(len(str(cell.value or "")) for cell in column_cells) + 2, 12), 28)
        sheet.column_dimensions[get_column_letter(column_cells[0].column)].width = width
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="Learning_Curve_Analysis.xlsx"'
    return response


@require_GET
def production_analysis_options(request):
    return JsonResponse(get_production_options(), json_dumps_params={"ensure_ascii": False})


@require_GET
def production_analysis_report(request):
    return JsonResponse(build_production_analysis(request.GET), json_dumps_params={"ensure_ascii": False})


@require_GET
def active_learning_matrix(request):
    return JsonResponse(build_active_learning_matrix(request.GET), json_dumps_params={"ensure_ascii": False})


@require_GET
def production_analysis_export(request):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    grid = request.GET.get("grid", "")
    if grid == "matrix":
        from .production_analysis import build_active_learning_matrix
        result = build_active_learning_matrix(request.GET)
        headers = ["FTY", "GROUP", "FTYSTYLE", "Day", "Total Qty",
                   "Style IE (sec)", "Labor Hours", "Efficiency"]
        headers += result["days"]
        rows = []
        for item in result["rows"]:
            row = [item.get("FACTORY"), item.get("GROUP"), item.get("FACTORY_STYLE"),
                   item.get("LEARNING_DAY"), item.get("QTY"), item.get("STYLE_IE"),
                   item.get("LABOR_HOURS"), item.get("EFFICIENCY")]
            for day in result["days"]:
                cell = item.get("DAYS", {}).get(day, {})
                row.append(
                    f'{cell.get("EFFICIENCY")}% / {cell.get("QTY")} pcs'
                    if cell else ""
                )
            rows.append(row)
        sheet_name = "Active Learning Matrix"
    else:
        result = build_production_analysis(request.GET)
        configs = {
            "factory": ("Factory Performance", "factory_rows",
                        [("FACTORY", "Factory")]),
            "group": ("GROUP Performance", "group_rows",
                      [("FACTORY", "Factory"), ("GROUP", "GROUP")]),
            "style": ("STYLE Analysis", "style_rows",
                      [("FACTORY", "Factory"), ("CUSTOMER", "Customer"),
                       ("SEASON", "Season"), ("STYLE", "STYLE"),
                       ("FACTORY_STYLE", "Factory Style")]),
            "compare": ("Same Style Comparison", "same_style_rows",
                        [("FACTORY", "Factory"), ("SAMPLE_STYLE", "Sample Style"),
                         ("FACTORY_STYLE", "Factory Style"), ("GROUP", "GROUP")]),
        }
        if grid not in configs:
            return JsonResponse({"error": "Invalid grid"}, status=400)
        sheet_name, result_key, dimensions = configs[grid]
        metrics = [
            ("QTY", "Quantity"), ("EFFICIENCY", "Efficiency"),
            ("IE_HOURS", "IE Hours"), ("LABOR_HOURS", "Labor Hours"),
            ("AVG_FOB", "AVG FOB"), ("FOB_H", "FOB/H"),
            ("AVG_CMT", "AVG CMT"), ("CMT_H", "CMT/H"),
            ("TTL_FOB", "TTL FOB"), ("TTL_CMT", "TTL CMT"),
            ("PRODUCTION_DAYS", "Active Production Days"),
        ]
        columns = dimensions + metrics
        headers = [label for _, label in columns]
        rows = [[item.get(field) for field, _ in columns]
                for item in result[result_key]]

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_name[:31]
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="305496")
    for row in rows:
        sheet.append(row)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column_cells in sheet.columns:
        width = min(max(max(len(str(cell.value or "")) for cell in column_cells) + 2, 12), 30)
        sheet.column_dimensions[get_column_letter(column_cells[0].column)].width = width
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    filename = grid.replace("_", "-")
    response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
    return response



def cmt_maintenance_page(request):
    preview = request.session.get("cmt_maintenance_preview")
    errors = request.session.get("cmt_maintenance_errors", [])
    return render(request, "ai_production/cmt_maintenance.html", {
        "preview": preview,
        "errors": errors,
    })


@require_POST
def cmt_maintenance_upload(request):
    uploaded = request.FILES.get("excel_file")
    if not uploaded:
        messages.error(request, "請選擇 Excel 檔案。")
        return redirect("ai_production:cmt_maintenance")
    if not uploaded.name.lower().endswith(".xlsx"):
        messages.error(request, "目前只接受 .xlsx 格式。")
        return redirect("ai_production:cmt_maintenance")
    if uploaded.size > 10 * 1024 * 1024:
        messages.error(request, "檔案不可超過 10 MB。")
        return redirect("ai_production:cmt_maintenance")
    try:
        result = build_cmt_preview(uploaded)
    except Exception as exc:
        messages.error(request, f"Excel 讀取失敗：{exc}")
        return redirect("ai_production:cmt_maintenance")
    request.session["cmt_maintenance_preview"] = result["rows"]
    request.session["cmt_maintenance_errors"] = result["errors"]
    request.session["cmt_maintenance_stats"] = {
        "source_count": result["source_count"],
        "mapped_count": result["mapped_count"],
        "fallback_count": result["fallback_count"],
    }
    return redirect("ai_production:cmt_maintenance")


@require_POST
def cmt_maintenance_confirm(request):
    rows = request.session.get("cmt_maintenance_preview") or []
    if not rows:
        messages.error(request, "沒有可確認的匯入資料，請先上傳 Excel。")
        return redirect("ai_production:cmt_maintenance")

    try:
        selections = json.loads(request.POST.get("selection_payload", "{}"))
    except (TypeError, ValueError):
        selections = {}

    selected = []
    for index, item in enumerate(rows):
        choice = selections.get(str(index), {}).get("option")
        if not isinstance(choice, int) or choice < 0 or choice >= len(item.get("options", [])):
            messages.error(request, f"請選擇 {item['factory_style']} 的 CMT。")
            return redirect("ai_production:cmt_maintenance")
        selected.append({
            "cmt": float(item["options"][choice]["cmt"]),
            "overwrite": bool(selections.get(str(index), {}).get("overwrite", False)),
        })

    created = updated = unchanged = 0
    with transaction.atomic():
        for item, selection in zip(rows, selected):
            selected_cmt = selection["cmt"]
            overwrite = selection["overwrite"]
            record = CMTMaintenance.objects.select_for_update().filter(
                season_text=item["season_text"],
                factory_style=item["factory_style"],
            ).first()
            if record is None:
                CMTMaintenance.objects.create(
                    season_text=item["season_text"],
                    factory_style=item["factory_style"],
                    cmt_float=selected_cmt,
                )
                created += 1
            elif overwrite:
                if record.cmt_float != selected_cmt:
                    record.cmt_float = selected_cmt
                    record.save(update_fields=["cmt_float", "updated_at"])
                    updated += 1
                else:
                    unchanged += 1
            else:
                unchanged += 1

    request.session.pop("cmt_maintenance_preview", None)
    request.session.pop("cmt_maintenance_errors", None)
    request.session.pop("cmt_maintenance_stats", None)
    messages.success(
        request,
        f"匯入完成：新增 {created} 筆、覆蓋更新 {updated} 筆、保留現有值 {unchanged} 筆。"
    )
    return redirect("ai_production:cmt_maintenance")
