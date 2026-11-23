import json

from django.apps import apps
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.db.models import Sum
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

    # 每次開啟／重新載入時，直接按目前 FCS_DAILY 資料計算，不寫回 POUNPLAN。
    unplan_qty_by_mpo = {}
    fcs_qty_by_mpo = {}
    fcs_groups_by_mpo = {}
    if factory:
        all_unplan = POUNPLAN.objects.filter(fty_text=factory)
        unplan_qty_by_mpo = {
            item["mpo_text"]: item["total"] or 0
            for item in all_unplan.values("mpo_text").annotate(total=Sum("unplanqty_int"))
        }
        mpo_list = list(unplan_qty_by_mpo)
        if mpo_list:
            Fcs_Dialy = apps.get_model("pki", "Fcs_Dialy")
            fcs_queryset = Fcs_Dialy.objects.filter(
                fty_text=factory,
                mpo_text__in=mpo_list,
                prod_date__isnull=False,
            ).exclude(group_text__icontains="unplan")
            for item in fcs_queryset.values("mpo_text").annotate(total=Sum("qty_int")):
                fcs_qty_by_mpo[item["mpo_text"]] = item["total"] or 0
            for item in fcs_queryset.values_list("mpo_text", "group_text").distinct():
                mpo, group_name = item
                group_name = (group_name or "").strip()
                if group_name:
                    fcs_groups_by_mpo.setdefault(mpo, set()).add(group_name)

    for row in rows:
        mpo = row["mpo_text"]
        latest_fcs_qty = fcs_qty_by_mpo.get(mpo, 0)
        row["latest_fcs_planqty_int"] = latest_fcs_qty
        row["latest_fcs_unplanqty_int"] = (
            unplan_qty_by_mpo.get(mpo, 0) - latest_fcs_qty
        )
        row["latest_fcs_group_text"] = ", ".join(
            sorted(fcs_groups_by_mpo.get(mpo, set()))
        )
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
