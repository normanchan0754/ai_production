from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.views.decorators.http import require_GET


@require_GET
def fcs_daily_group_optimize_v3_api(request):
    """V3 CRD-near optimizer preview API; read-only and independent from V2."""
    from .fcs_group_optimizer_v3 import build_fcs_group_optimize_v3_preview

    try:
        result = build_fcs_group_optimize_v3_preview(
            factory=request.GET.get("fty_text", ""),
            group=request.GET.get("group_text", ""),
            style=request.GET.get("style_text", ""),
            date_from=request.GET.get("date_from", ""),
            date_to=request.GET.get("date_to", ""),
            locked_only=request.GET.get("locked_only", "") == "1",
            aps_file_id=request.GET.get("aps_file_id", ""),
            min_style_production_days=request.GET.get(
                "min_style_production_days", "15"
            ),
        )
        return JsonResponse(
            {"ok": True, **result},
            json_dumps_params={"ensure_ascii": False},
        )
    except ValidationError as exc:
        return JsonResponse(
            {"ok": False, "error": "；".join(exc.messages)}, status=400
        )
    except Exception as exc:
        return JsonResponse(
            {"ok": False, "error": f"GROUP OPTIMIZE V3 預覽失敗：{exc}"},
            status=500,
        )
