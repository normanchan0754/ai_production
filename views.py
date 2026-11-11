from io import BytesIO

from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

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
