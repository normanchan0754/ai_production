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
