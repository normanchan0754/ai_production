import json

from django.apps import apps
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET


def _pounplan_model():
    return apps.get_model("ai_production", "POUNPLAN")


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
    qs = POUNPLAN.objects.all()
    factory = request.GET.get("fty_text", "").strip()
    group = request.GET.get("group_text", "").strip()
    style = request.GET.get("style_text", "").strip()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()

    if factory:
        qs = qs.filter(fty_text=factory)
    if group:
        qs = qs.filter(group_text=group)
    if style:
        qs = qs.filter(style_text__icontains=style)
    if date_from:
        qs = qs.filter(pocrd_date__gte=date_from)
    if date_to:
        qs = qs.filter(pocrd_date__lte=date_to)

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
    date_fields = {"pocrd_date", "Material_date", "buy_date"}
    for row in rows:
        for field in date_fields:
            if row[field]:
                row[field] = row[field].isoformat()

    groups = []
    if factory:
        groups = list(
            POUNPLAN.objects.filter(fty_text=factory)
            .exclude(group_text="")
            .order_by("group_text")
            .values_list("group_text", flat=True)
            .distinct()
        )
    return JsonResponse({
        "rows": rows,
        "total": total,
        "truncated": total > len(rows),
        "groups": groups,
    }, json_dumps_params={"ensure_ascii": False})
