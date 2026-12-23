from django.apps import apps
from django.db.models import Q


def build_fcs_unplan_photo_maps(style_text=None, similar_text=None):
    """Build STYLE and Similar image maps using FCS UNPLAN REPORT's lookup rule."""
    StyleFty = apps.get_model("pki", "Style_fty")
    style_photos = StyleFty.objects.exclude(photo__isnull=True).exclude(photo="")
    if style_text or similar_text:
        photo_filter = Q()
        if style_text:
            photo_filter |= Q(style_text=str(style_text).strip())
        if similar_text:
            photo_filter |= Q(Similar_text=str(similar_text).strip())
        style_photos = style_photos.filter(photo_filter)
    style_photos = style_photos.only("style_text", "Similar_text", "photo")

    style_photo_map = {}
    similar_photo_map = {}
    photo_field = StyleFty._meta.get_field("photo")
    for style_item in style_photos:
        try:
            photo_url = photo_field.storage.url(style_item.photo.name) if style_item.photo else ""
        except Exception:
            photo_url = ""
        if photo_url:
            style_photo_map.setdefault(str(style_item.style_text or "").strip(), photo_url)
            similar_photo_map.setdefault(str(style_item.Similar_text or "").strip(), photo_url)
    return style_photo_map, similar_photo_map


def build_fcs_unplan_report(factory, style_filter="", only_unplan=True, customer_filter="", due_month="", buy_filter="", include_filter_options=False):
    """Build the same live PO + FCS report used by FCS UNPLAN REPORT."""
    POUNPLAN = apps.get_model("ai_production", "POUNPLAN")
    FcsDaily = apps.get_model("pki", "Fcs_Dialy")

    factory = str(factory or "").strip()
    style_filter = str(style_filter or "").strip()
    if not factory:
        raise ValueError("請先指定工廠。")

    def build_order_key(item):
        due_date = item.get("pocrd_date")
        if hasattr(due_date, "strftime"):
            due_key = due_date.strftime("%Y%m%d")
        else:
            due_key = str(due_date or "").replace("-", "")[:8]
        values = (
            item.get("fty_text"),
            item.get("mpo_text"),
            due_key,
            item.get("style_text"),
            item.get("season_text"),
            item.get("buy_text"),
        )
        return "|".join(str(value or "").strip() for value in values)

    po_rows = POUNPLAN.objects.filter(fty_text=factory).values(
        "fty_text", "mpo_text", "pocrd_date", "style_text",
        "season_text", "buy_text", "customer_text", "poqty_int",
        "unplanqty_int", "fob_float", "Similar_text", "Material_date",
    )

    # 以款號／同款查找款式小圖片，供 FCS 未排明細顯示。
    style_photo_map, similar_photo_map = build_fcs_unplan_photo_maps()

    orders = {}
    for item in po_rows:
        key = build_order_key(item)
        order = orders.get(key)
        if order is None:
            order = {
                **item,
                "order_key": key,
                "po_qty": 0,
                "unplan_base_qty": 0,
                "fcs_qty": 0,
                "material_date": item.get("Material_date"),
                "groups": set(),
            }
            orders[key] = order
        order["po_qty"] += int(item.get("poqty_int") or 0)
        order["unplan_base_qty"] += int(item.get("unplanqty_int") or 0)
        material_date = item.get("Material_date")
        if material_date and (
            not order.get("material_date") or material_date < order["material_date"]
        ):
            order["material_date"] = material_date

    mpo_list = list({
        str(item["mpo_text"] or "").strip()
        for item in orders.values()
        if item.get("mpo_text")
    })

    if mpo_list:
        fcs_rows = FcsDaily.objects.filter(
            fty_text=factory,
            mpo_text__in=mpo_list,
            prod_date__isnull=False,
        ).exclude(
            group_text__icontains="unplan"
        ).values(
            "fty_text", "mpo_text", "pocrd_date", "style_text",
            "season_text", "buy_text", "order_id", "qty_int", "group_text",
        )

        for item in fcs_rows:
            order_id = str(item.get("order_id") or "").strip()
            if not order_id:
                order_id = build_order_key(item)
            order = orders.get(order_id)
            if order is None:
                continue
            order["fcs_qty"] += int(item.get("qty_int") or 0)
            group_name = (item.get("group_text") or "").strip()
            if group_name:
                order["groups"].add(group_name)

    filter_options = {
        "customers": sorted({
            str(item.get("customer_text") or "").strip()
            for item in orders.values()
            if str(item.get("customer_text") or "").strip()
        }, key=str.casefold),
        "due_months": sorted({
            item.get("pocrd_date").strftime("%Y-%m")
            for item in orders.values()
            if item.get("pocrd_date")
        }, reverse=True),
        "buys": sorted({
            str(item.get("buy_text") or "").strip()
            for item in orders.values()
            if str(item.get("buy_text") or "").strip()
        }, key=str.casefold),
    }

    customer_filter = str(customer_filter or "").strip()
    due_month = str(due_month or "").strip()
    buy_filter = str(buy_filter or "").strip()

    summary = {
        "po_qty": 0,
        "fcs_qty": 0,
        "fcs_fob": 0.0,
        "unplan_qty": 0,
        "unplan_fob": 0.0,
    }
    result = []

    for item in orders.values():
        due_date = item.get("pocrd_date")
        due_key = due_date.isoformat() if due_date else ""
        if style_filter and style_filter.casefold() not in str(
            item.get("style_text") or ""
        ).casefold():
            continue
        if customer_filter and str(item.get("customer_text") or "").strip() != customer_filter:
            continue
        if due_month and (not due_key or due_key[:7] != due_month):
            continue
        if buy_filter and str(item.get("buy_text") or "").strip() != buy_filter:
            continue

        po_qty = item["po_qty"]
        fcs_qty = item["fcs_qty"]
        unplan_qty = max(0, item["unplan_base_qty"] - fcs_qty)
        fob_unit = float(item.get("fob_float") or 0)
        unplan_fob = unplan_qty * fob_unit

        summary["po_qty"] += po_qty
        summary["fcs_qty"] += fcs_qty
        summary["fcs_fob"] += fcs_qty * fob_unit
        summary["unplan_qty"] += unplan_qty
        summary["unplan_fob"] += unplan_fob

        if only_unplan and unplan_qty <= 0:
            continue

        due_date = item.get("pocrd_date")
        result.append({
            "fty_text": item.get("fty_text"),
            "Similar_text": item.get("Similar_text"),
            "style_text": item.get("style_text"),
            "photo_url": (
                style_photo_map.get(str(item.get("style_text") or "").strip())
                or similar_photo_map.get(str(item.get("Similar_text") or "").strip())
                or ""
            ),
            "customer_text": item.get("customer_text"),
            "buy_text": item.get("buy_text"),
            "season_text": item.get("season_text"),
            "pocrd_date": due_date.isoformat() if due_date else "",
            "material_date": (
                item["material_date"].isoformat()
                if item.get("material_date") else ""
            ),
            "mpo_text": item.get("mpo_text"),
            "po_qty": po_qty,
            "fcs_qty": fcs_qty,
            "unplan_qty": unplan_qty,
            "fob_unit": round(fob_unit),
            "unplan_fob": round(unplan_fob),
            "fcs_group_text": ", ".join(sorted(item["groups"], key=str.casefold)),
        })

    result.sort(key=lambda row: (
        row["pocrd_date"] or "9999-12-31",
        row["style_text"] or "",
        row["mpo_text"] or "",
    ))
    summary["fcs_fob"] = round(summary["fcs_fob"])
    summary["unplan_fob"] = round(summary["unplan_fob"])
    if include_filter_options:
        return summary, result, filter_options
    return summary, result
