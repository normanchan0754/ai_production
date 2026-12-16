from collections import defaultdict
from datetime import date

from django.apps import apps
from django.db.models import Max, Q, Sum
from django.http import QueryDict


def _text(value):
    return str(value or "").strip()


def _float(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _image_url(field):
    try:
        return field.url if field and field.name else ""
    except (ValueError, AttributeError):
        return ""


def _layout_summary(layout):
    """Use the same CHINH/PHU definitions and formulas as Layout Management."""
    OperationGroup = apps.get_model("pki", "OperationGroup")
    OperationGroupDetail = apps.get_model("pki", "OperationGroupDetail")

    groups = list(
        OperationGroup.objects.filter(layout=layout)
        .select_related("workstation")
        .annotate(total_ie_aggregate=Sum("details__operation__ie_time"))
        .filter(total_ie_aggregate__gt=0)
    )

    ch_ie = phu_ie = ch_max = phu_max = max_ie = 0.0
    ch_group = phu_group = None
    ws_count = 0

    for group in groups:
        total_ie = _float(group.total_ie_aggregate)
        if total_ie <= 0:
            continue
        ws_count += 1
        max_ie = max(max_ie, total_ie)
        section = _text(group.workstation.section if group.workstation else "").upper()
        if section == "CHINH":
            ch_ie += total_ie
            if total_ie > ch_max:
                ch_max, ch_group = total_ie, group
        elif section == "PHU":
            phu_ie += total_ie
            if total_ie > phu_max:
                phu_max, phu_group = total_ie, group

    total_ie = ch_ie + phu_ie
    ch_pcs_hour = 3600 / ch_max if ch_max > 0 else 0
    ie_pcs_hour = ws_count / (total_ie / 3600) if total_ie > 0 else 0
    ie_ratio = (phu_ie / ch_ie - 1) * 100 if ch_ie > 0 else 0
    # P v C follows the requested PHU MAX TT / CH MAX TT ratio.
    p_vs_c = phu_max / ch_max if phu_max > 0 and ch_max > 0 else 0
    balance = total_ie / (max_ie * ws_count) * 100 if max_ie > 0 and ws_count else 0

    def max_details(group):
        if not group:
            return []
        details = (
            OperationGroupDetail.objects.filter(group=group)
            .select_related("operation", "machine_model")
            .order_by("sort_no", "id")
        )
        return [{
            "card": group.group_name or "",
            "ws": group.workstation.ws_name if group.workstation else "",
            "process_code": detail.operation.op_code if detail.operation else "",
            "process_name": detail.operation.op_name if detail.operation else "",
            "ie_seconds": _float(detail.operation.ie_time if detail.operation else 0),
            "machine": (
                detail.machine_model.name if detail.machine_model
                else (detail.machine_type or (detail.operation.machine_type if detail.operation else ""))
            ),
        } for detail in details]

    return {
        "ws": ws_count,
        "total_ie": round(total_ie),
        "ie_pcs_hour": round(ie_pcs_hour, 1),
        "ch_ie": round(ch_ie),
        "ch_tt": round(ch_max),
        "pcs_hour_ch": round(ch_pcs_hour, 1),
        "pcs_8h": round(ch_pcs_hour * 8),
        "phu_ie": round(phu_ie),
        "ie_ratio": round(ie_ratio, 1),
        "balance": round(balance, 1),
        "p_vs_c": round(p_vs_c, 1),
        "ch_max_tt": max_details(ch_group),
        "phu_max_tt": max_details(phu_group),
    }


def build_group_dashboard(factory, group_name, factory_style=""):
    """Read-only dashboard data keyed by FACTORY + GROUP, optionally filtered by FTY STYLE."""
    DialyFob = apps.get_model("pki", "DialyFob")
    PlanERP = apps.get_model("pki", "Plan_erp")
    POProg = apps.get_model("pki", "PO_prog_cal")
    StyleFty = apps.get_model("pki", "Style_fty")
    Layout = apps.get_model("pki", "Layout")
    Basedata = apps.get_model("pki", "Basedata")

    factory = _text(factory).upper()
    group_name = _text(group_name).upper()
    factory_style = _text(factory_style).upper()
    if not factory or not group_name:
        raise ValueError("FACTORY and GROUP are required.")

    matrix_params = QueryDict("", mutable=True)
    matrix_params.setlist("factory", [factory])
    matrix_params.setlist("group", [group_name])

    # Reuse the Active Learning Matrix implementation without changing its rules.
    from .production_analysis import build_active_learning_matrix
    matrix = build_active_learning_matrix(matrix_params)
    # Apply a second, explicit identity guard here. The dashboard must never
    # inherit rows belonging to another GROUP in the same factory.
    matrix_rows = [
        row for row in matrix.get("rows", [])
        if _text(row.get("FACTORY")).casefold() == factory.casefold()
        and _text(row.get("GROUP")).casefold() == group_name.casefold()
        and (not factory_style or _text(row.get("FACTORY_STYLE")).casefold() == factory_style.casefold())
    ]

    mpo_eligible = Q(mpo_text__isnull=True) | ~Q(mpo_text__iendswith="S")
    fob_rows = (
        DialyFob.objects.filter(fty_text__iexact=factory, group_text__iexact=group_name, qty_int__gt=0)
        .filter(mpo_eligible)
        .filter(**({"ftystyle_text__iexact": factory_style} if factory_style else {}))
        .values("ftystyle_text")
        .annotate(fob=Sum("fob_float"))
    )
    fob_by_style = {
        _text(row["ftystyle_text"]).upper(): _float(row["fob"])
        for row in fob_rows
    }

    # Daily FOB/QTY timeline uses the same D01-D20 clock as Active Learning Matrix.
    fob_daily_rows = []
    learning_efficiency = {}
    if matrix_rows:
        for day, cell in (matrix_rows[0].get("DAYS") or {}).items():
            if cell and cell.get("EFFICIENCY") is not None:
                learning_efficiency[_text(day).upper()] = cell.get("EFFICIENCY")
    if factory_style:
        daily_source = DialyFob.objects.filter(
            fty_text__iexact=factory, group_text__iexact=group_name,
            ftystyle_text__iexact=factory_style, qty_int__gt=0,
        ).filter(mpo_eligible)
        learning_dates = sorted(d for d in daily_source.values_list("prod_date", flat=True).distinct() if d)
        daily_totals = {
            row["prod_date"]: row for row in daily_source.values("prod_date").annotate(
                qty=Sum("qty_int"), fob=Sum("fob_float")
            )
        }
        for day_no, prod_date in enumerate(learning_dates, start=1):
            if day_no > 20:
                break
            learning_day = f"D{day_no:02d}"
            totals = daily_totals.get(prod_date, {})
            fob_daily_rows.append({
                "learning_day": learning_day,
                "production_date": prod_date.isoformat(),
                "qty": int(totals.get("qty") or 0),
                "fob": round(_float(totals.get("fob"))),
                "efficiency": learning_efficiency.get(learning_day),
            })

    plan_rows = (
        PlanERP.objects.filter(ftyname_text__iexact=factory, group_text__iexact=group_name)
        .filter(**({"ftystyle_text__iexact": factory_style} if factory_style else {}))
        .exclude(ftystyle_text="")
        .values("ftystyle_text", "proctype_text")
        .annotate(offline_date=Max("plandate_date"))
    )
    plan_by_style = {}
    for row in plan_rows:
        key = _text(row["ftystyle_text"]).upper()
        if not key:
            continue
        current = plan_by_style.setdefault(key, {
            "proctype": _text(row["proctype_text"]),
            "offline_date": row["offline_date"],
        })
        if row["offline_date"] and (not current["offline_date"] or row["offline_date"] > current["offline_date"]):
            current["offline_date"] = row["offline_date"]
        if row["proctype_text"] and not current["proctype"]:
            current["proctype"] = _text(row["proctype_text"])

    # Only include styles proven to belong to this exact factory + GROUP.
    group_style_rows = (
        DialyFob.objects.filter(
            fty_text__iexact=factory,
            group_text__iexact=group_name,
            qty_int__gt=0,
        ).filter(mpo_eligible)
        .values_list("ftystyle_text", flat=True)
        .distinct()
    )
    group_styles = {_text(style).upper() for style in group_style_rows if _text(style)}
    matrix_styles = {
        _text(row.get("FACTORY_STYLE")).upper()
        for row in matrix_rows if _text(row.get("FACTORY_STYLE"))
    }
    group_styles = (set(plan_by_style) | matrix_styles | group_styles)
    styles = (
        {style for style in group_styles if style.casefold() == factory_style.casefold()}
        if factory_style else set(group_styles)
    )

    po_rows = (
        POProg.objects.filter(fty_text__iexact=factory, ftystyle_text__in=list(styles))
        .values("ftystyle_text")
        .annotate(dispatch=Sum("prd_f_int"), complete=Sum("qc_int"))
    )
    po_by_style = {
        _text(row["ftystyle_text"]).upper(): {
            "dispatch": int(row["dispatch"] or 0),
            "complete": int(row["complete"] or 0),
        }
        for row in po_rows
    }

    style_images = {}
    if styles:
        image_rows = (
            StyleFty.objects.filter(factoryname_text__name__iexact=factory, style_text__in=list(styles))
            .order_by("style_text", "-id")
        )
        for item in image_rows:
            key = _text(item.style_text).upper()
            if key and key not in style_images:
                style_images[key] = {
                    "photo": _image_url(item.photo),
                    "large": _image_url(item.photolarge) or _image_url(item.photo),
                    "proctype": _text(item.proctype_text),
                }

    qty_by_style = {
        _text(row.get("FACTORY_STYLE")).upper(): int(row.get("QTY") or 0)
        for row in matrix_rows
    }
    style_rows = []
    for style in sorted(styles):
        plan = plan_by_style.get(style, {})
        po = po_by_style.get(style, {})
        image = style_images.get(style, {})
        style_rows.append({
            "group": group_name,
            "factory_style": style,
            "process_type": plan.get("proctype") or image.get("proctype", ""),
            "offline_date": plan.get("offline_date").isoformat() if plan.get("offline_date") else "",
            "dispatch_qty": po.get("dispatch", 0),
            "complete_qty": po.get("complete", 0),
            "qty": qty_by_style.get(style, 0),
            "fob": round(fob_by_style.get(style, 0)),
            "photo": image.get("photo", ""),
            "large_photo": image.get("large", ""),
        })

    # Layout.version stores LINE in Layout Management; match it to the current GROUP.
    # Among matching styles and LINE=GROUP, use only the single newest Layout.
    latest_layout = (
        Layout.objects.filter(style_no__in=list(group_styles), version__iexact=group_name)
        .order_by("-update_date", "-id")
        .first()
    )

    layout_rows = []
    if latest_layout:
        summary = _layout_summary(latest_layout)
        summary.update({
            "factory_style": _text(latest_layout.style_no).upper(),
            "version": latest_layout.version or "",
            "layout_id": latest_layout.id,
            "updated": latest_layout.update_date.strftime("%Y-%m-%d") if latest_layout.update_date else "",
        })
        layout_rows.append(summary)

    learning_rows = []
    for row in matrix_rows:
        points = []
        for day in matrix.get("days", []):
            cell = row.get("DAYS", {}).get(day)
            if cell and cell.get("EFFICIENCY") is not None:
                points.append({"day": day, "efficiency": cell["EFFICIENCY"], "qty": cell.get("QTY", 0)})
        learning_rows.append({
            "factory_style": row.get("FACTORY_STYLE", ""),
            "learning_day": row.get("LEARNING_DAY", 0),
            "points": points,
        })

    factory_code = factory[3:] if factory.upper().startswith("SUN") else factory
    hanging_factory = factory if factory.upper().startswith("SUN") else f"SUN{factory}"
    # Sunrise 的「班」不是 WorkLine：
    # pki.sunrise.gensunrise() 以 Group.dept_text 限定工廠，
    # 再用 Group.sunriseline_text = WorkLine 對應資料，
    # 並把 Group.name 顯示為「班」。
    Group = apps.get_model("pki", "Group")
    workline = (
        Group.objects.filter(
            dept_text__iexact=factory_code,
            name__iexact=group_name,
        )
        .values_list("sunriseline_text", flat=True)
        .first()
    )
    chart_base = (
        Basedata.objects.filter(myname__iexact=f"SUN{factory_code}CHART")
        .values_list("mydesc", flat=True).first()
    )
    hanging_url = ""
    if workline and _text(chart_base).startswith(("http://", "https://")):
        # Same as pki/templates/sunrise4.html:
        # chart_url + record.WorkLine, where WorkLine is Group.sunriseline_text.
        from urllib.parse import quote
        hanging_url = f"{_text(chart_base)}{quote(_text(workline), safe='')}"

    return {
        "factory": factory,
        "hanging_url": hanging_url,
        "hanging_factory": hanging_factory,
        "hanging_workline": _text(workline),
        "group": group_name,
        "factory_style_filter": factory_style,
        "fob_daily_rows": fob_daily_rows,
        "matrix_days": matrix.get("days", []),
        "matrix_total": matrix.get("total", 0),
        "matrix_qty": sum(int(row.get("QTY") or 0) for row in matrix_rows),
        "matrix_efficiency": (
            round(sum(_float(row.get("EFFICIENCY")) for row in matrix_rows if row.get("EFFICIENCY") is not None)
                  / len([row for row in matrix_rows if row.get("EFFICIENCY") is not None]), 1)
            if any(row.get("EFFICIENCY") is not None for row in matrix_rows) else None
        ),
        "styles": style_rows,
        "learning_rows": learning_rows,
        "layouts": layout_rows,
        "updated_on": date.today().isoformat(),
    }
