from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.db.models import Sum
from django.apps import apps
from django.views.decorators.http import require_POST

from .forms import APSFileForm, APSFile
from .models import ProductionLineStyle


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
    unplan_total = POUNPLAN.objects.filter(fty_text=record.fty_text).aggregate(
        total=Sum("unplanqty_int")
    )["total"] or 0
    line_style_rows = (
        ProductionLineStyle.objects.filter(fty_text=record.fty_text)
        .select_related("style")
        .order_by("line_name", "LINE_PRIORITY", "Similar_text", "id")
    )
    season_list = [
        item.strip() for item in (record.season_text or "").split(",") if item.strip()
    ]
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
    for line_style in line_style_rows:
        line_style.pounplan_unplan_qty = pounplan_qty_map.get(line_style.Similar_text, 0) or 0

    return render(request, "ai_production/aps_file_form.html", {
        "form": form,
        "record": record,
        "unplan_total": unplan_total,
        "line_style_rows": line_style_rows,
        "pounplan_qty_map": pounplan_qty_map,
        "is_create": False,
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
def aps_file_clear_fcs_aps(request, pk):
    from django.apps import apps

    record = get_object_or_404(APSFile, pk=pk)
    factory = (record.fty_text or "").strip()
    if not factory:
        messages.error(request, "APS FILE 尚未選擇工廠，無法清除 FCS_APS。")
        return redirect("ai_production:aps_file_edit", pk=record.pk)

    Fcs_Dialy_APS = apps.get_model("pki", "Fcs_Dialy_APS")
    deleted_count, _ = Fcs_Dialy_APS.objects.filter(fty_text=factory).delete()
    messages.success(
        request,
        f"已清除工廠 {factory} 的 Fcs_Dialy_APS 資料，共刪除 {deleted_count:,} 筆。",
    )
    return redirect("ai_production:aps_file_edit", pk=record.pk)
