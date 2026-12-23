from io import BytesIO

from django.http import HttpResponse, JsonResponse
from django.shortcuts import render, redirect
from django.views.decorators.http import require_GET, require_POST
from django.db import transaction
from django.contrib import messages

from .models import CMTMaintenance
from .cmt_maintenance import build_cmt_preview, build_uph_preview

from .learning_curve import build_learning_curve, get_filter_options
from .production_analysis import build_production_analysis, build_active_learning_matrix, get_production_options
from .aps_file_views import aps_file_list, aps_file_create, aps_file_edit, aps_file_delete, aps_file_update_pounplan, aps_file_confirm, aps_file_update_capacities, aps_file_update_holiday, aps_file_update_line, aps_file_update_sewing
from .fcs_daily_views import fcs_daily_page, fcs_daily_rows_api, fcs_daily_lock_api, fcs_daily_group_optimize_api, fcs_unplan_report_api, fcs_material_delay_report_api, fcs_early_production_report_api, fcs_capacity_heatmap_api, fcs_cross_line_unplan_preview_api, fcs_cross_line_replenishment_preview_api
from .unplan_views import (
    unplan_management_page,
    unplan_management_rows_api,
    unplan_management_bulk_update_api,
)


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
    return render(request, "ai_production/cmt_maintenance.html", {
        "preview": request.session.get("cmt_maintenance_preview"),
        "uph_preview": request.session.get("uph_maintenance_preview"),
        "errors": request.session.get("cmt_maintenance_errors", []),
        "uph_errors": request.session.get("uph_maintenance_errors", []),
    })


@require_POST
def cmt_maintenance_upload(request):
    cmt_file = request.FILES.get("excel_file")
    uph_file = request.FILES.get("uph_excel_file")
    if not cmt_file and not uph_file:
        messages.error(request, "請至少選擇一份 CMT 或 UPH Excel 檔案。")
        return redirect("ai_production:cmt_maintenance")

    for uploaded in (cmt_file, uph_file):
        if uploaded and not uploaded.name.lower().endswith(".xlsx"):
            messages.error(request, "目前只接受 .xlsx 格式。")
            return redirect("ai_production:cmt_maintenance")
        if uploaded and uploaded.size > 10 * 1024 * 1024:
            messages.error(request, "每個 Excel 檔案不可超過 10 MB。")
            return redirect("ai_production:cmt_maintenance")

    try:
        if cmt_file:
            result = build_cmt_preview(cmt_file)
            request.session["cmt_maintenance_preview"] = result["rows"]
            request.session["cmt_maintenance_errors"] = result["errors"]
        else:
            request.session["cmt_maintenance_preview"] = []
            request.session["cmt_maintenance_errors"] = []

        if uph_file:
            result = build_uph_preview(uph_file)
            request.session["uph_maintenance_preview"] = result["rows"]
            request.session["uph_maintenance_errors"] = result["errors"]
        else:
            request.session["uph_maintenance_preview"] = []
            request.session["uph_maintenance_errors"] = []
    except Exception as exc:
        messages.error(request, f"Excel 讀取失敗：{exc}")
        return redirect("ai_production:cmt_maintenance")

    return redirect("ai_production:cmt_maintenance")


@require_POST
def cmt_maintenance_confirm(request):
    cmt_rows = request.session.get("cmt_maintenance_preview") or []
    uph_rows = request.session.get("uph_maintenance_preview") or []
    if not cmt_rows and not uph_rows:
        messages.error(request, "沒有可確認的匯入資料，請先上傳 Excel。")
        return redirect("ai_production:cmt_maintenance")

    cmt_selected = []
    for index, item in enumerate(cmt_rows):
        choice = request.POST.get(f"selected_{index}")
        if choice is None or not choice.isdigit() or int(choice) >= len(item.get("options", [])):
            messages.error(request, f"請選擇 {item['factory_style']} 的 CMT。")
            return redirect("ai_production:cmt_maintenance")
        cmt_selected.append(float(item["options"][int(choice)]["cmt"]))

    uph_selected = []
    for index, item in enumerate(uph_rows):
        choice = request.POST.get(f"uph_selected_{index}")
        if choice is None or not choice.isdigit() or int(choice) >= len(item.get("options", [])):
            messages.error(request, f"請選擇 {item['factory_style']} 的 UPH。")
            return redirect("ai_production:cmt_maintenance")
        uph_selected.append(float(item["options"][int(choice)]["uph"]))

    created = cmt_updated = uph_updated = unchanged = 0
    with transaction.atomic():
        for index, (item, selected_cmt) in enumerate(zip(cmt_rows, cmt_selected)):
            record = CMTMaintenance.objects.select_for_update().filter(
                season_text=item["season_text"], factory_style=item["factory_style"]
            ).first()
            overwrite = request.POST.get(f"overwrite_{index}") == "on"
            if record is None:
                CMTMaintenance.objects.create(
                    season_text=item["season_text"], factory_style=item["factory_style"],
                    cmt_float=selected_cmt,
                )
                created += 1
            elif overwrite:
                if record.cmt_float != selected_cmt:
                    record.cmt_float = selected_cmt
                    record.save(update_fields=["cmt_float", "updated_at"])
                    cmt_updated += 1
                else:
                    unchanged += 1
            else:
                unchanged += 1

        for index, (item, selected_uph) in enumerate(zip(uph_rows, uph_selected)):
            record = CMTMaintenance.objects.select_for_update().filter(
                season_text=item["season_text"], factory_style=item["factory_style"]
            ).first()
            overwrite = request.POST.get(f"uph_overwrite_{index}") == "on"
            if record is None:
                CMTMaintenance.objects.create(
                    season_text=item["season_text"], factory_style=item["factory_style"],
                    uph_float=selected_uph,
                )
                created += 1
            elif record.uph_float is None or overwrite:
                if record.uph_float != selected_uph:
                    record.uph_float = selected_uph
                    record.save(update_fields=["uph_float", "updated_at"])
                    uph_updated += 1
                else:
                    unchanged += 1
            else:
                unchanged += 1

    for key in ("cmt_maintenance_preview", "uph_maintenance_preview",
                "cmt_maintenance_errors", "uph_maintenance_errors", "cmt_maintenance_stats"):
        request.session.pop(key, None)
    messages.success(
        request,
        f"匯入完成：新增 {created} 筆、更新 CMT {cmt_updated} 筆、更新 UPH {uph_updated} 筆、保留現有值 {unchanged} 筆。"
    )
    return redirect("ai_production:cmt_maintenance")

from .line_style_views import (
    line_style_page,
    line_style_styles_api,
    line_style_refresh_style_api,
    line_style_save_style_api,
    line_style_delete_style_api,
    line_style_lines_api,
    line_style_save_line_api,
    line_style_delete_line_api,
    line_style_groups_api,
    line_style_bulk_add_lines_api,
    line_style_reorder_styles_api,
    line_style_reorder_lines_api,
    line_style_lock_api,
    line_style_fcs_summary_api,
    line_style_recall_api,
    line_style_replan_api,
)

from .fcs_daily_optimizer_v2_views import (
    fcs_daily_group_optimize_v2_api,
    fcs_daily_group_optimize_v2_confirm_api,
)

from .fcs_daily_optimizer_v3_views import (
    fcs_daily_group_optimize_v3_api,
    fcs_daily_group_optimize_v3_confirm_api,
)


from .group_dashboard import build_group_dashboard


def group_dashboard_page(request):
    factory = str(request.GET.get("factory", "")).strip().upper()
    group_name = str(request.GET.get("group", "")).strip().upper()
    factory_style = str((request.GET.get("factory_style") or request.GET.get("style", ""))).strip().upper()
    return render(request, "ai_production/group_dashboard.html", {
        "factory": factory,
        "group": group_name,
        "factory_style": factory_style,
    })


@require_GET
def group_dashboard_api(request):
    factory = str(request.GET.get("factory", "")).strip().upper()
    group_name = str(request.GET.get("group", "")).strip().upper()
    factory_style = str((request.GET.get("factory_style") or request.GET.get("style", ""))).strip().upper()
    try:
        data = build_group_dashboard(factory, group_name, factory_style)
        return JsonResponse(data, json_dumps_params={"ensure_ascii": False})
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=400, json_dumps_params={"ensure_ascii": False})
    except Exception as error:
        return JsonResponse({"error": str(error)}, status=500, json_dumps_params={"ensure_ascii": False})
