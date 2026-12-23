from django.apps import apps


def build_fcs_early_production_report(factory, customer_filter="", buy_filter="", search_text="", early_days_min="", crd_date_to=""):
    """List each POUNPLAN CRD order and sum FCS DAILY quantity scheduled before its CRD."""
    POUNPLAN = apps.get_model("ai_production", "POUNPLAN")
    FcsDaily = apps.get_model("pki", "Fcs_Dialy")

    factory = str(factory or "").strip()
    if not factory:
        raise ValueError("請先指定工廠。")

    def order_key(item):
        due = item.get("pocrd_date")
        due_key = due.strftime("%Y%m%d") if due else ""
        return "|".join(str(value or "").strip() for value in (
            item.get("fty_text"), item.get("mpo_text"), due_key,
            item.get("style_text"), item.get("season_text"), item.get("buy_text"),
        ))

    orders = {}
    po_rows = POUNPLAN.objects.filter(
        fty_text=factory, pocrd_date__isnull=False
    ).values(
        "fty_text", "mpo_text", "pocrd_date", "style_text", "season_text",
        "buy_text", "Similar_text", "customer_text", "poqty_int", "Material_date",
    )
    for item in po_rows:
        key = order_key(item)
        order = orders.get(key)
        if order is None:
            order = {
                **item, "order_key": key, "po_qty": 0, "early_qty": 0,
                "material_date": item.get("Material_date"),
                "first_prod_date": None, "groups": set(),
            }
            orders[key] = order
        order["po_qty"] += int(item.get("poqty_int") or 0)
        material_date = item.get("Material_date")
        if material_date and (order["material_date"] is None or material_date < order["material_date"]):
            order["material_date"] = material_date

    mpo_values = sorted({
        str(row.get("mpo_text") or "").strip()
        for row in orders.values() if row.get("mpo_text")
    })
    if mpo_values:
        fcs_rows = FcsDaily.objects.filter(
            fty_text=factory, mpo_text__in=mpo_values, prod_date__isnull=False
        ).exclude(group_text__icontains="unplan").values(
            "order_id", "fty_text", "mpo_text", "pocrd_date", "style_text",
            "season_text", "buy_text", "prod_date", "qty_int", "group_text",
            "is_switch_record",
        )
        for row in fcs_rows:
            key = str(row.get("order_id") or "").strip() or order_key(row)
            order = orders.get(key)
            if order is None or row.get("is_switch_record"):
                continue
            crd_date = order.get("pocrd_date")
            prod_date = row.get("prod_date")
            if not crd_date or not prod_date or prod_date >= crd_date:
                continue
            order["early_qty"] += int(row.get("qty_int") or 0)
            if order["first_prod_date"] is None or prod_date < order["first_prod_date"]:
                order["first_prod_date"] = prod_date
            group = str(row.get("group_text") or "").strip()
            if group:
                order["groups"].add(group)

    customer_filter = str(customer_filter or "").strip()
    buy_filter = str(buy_filter or "").strip()
    search_text = str(search_text or "").strip().casefold()
    early_days_min = str(early_days_min or "").strip()
    crd_date_to = str(crd_date_to or "").strip()
    try:
        early_days_min = int(early_days_min) if early_days_min else None
    except (TypeError, ValueError):
        raise ValueError("提前天數必須是 0 或以上的整數。")
    if early_days_min is not None and early_days_min < 0:
        raise ValueError("提前天數必須是 0 或以上的整數。")
    if crd_date_to:
        from datetime import date
        try:
            crd_date_to = date.fromisoformat(crd_date_to)
        except ValueError:
            raise ValueError("CRD 截止日期格式不正確。")
    rows = []
    for item in orders.values():
        customer = str(item.get("customer_text") or "").strip()
        buy = str(item.get("buy_text") or "").strip()
        style = str(item.get("style_text") or "").strip()
        mpo = str(item.get("mpo_text") or "").strip()
        early_qty = int(item["early_qty"])
        crd_date = item.get("pocrd_date")
        first_prod_date = item.get("first_prod_date")
        if early_qty <= 0 or not crd_date or not first_prod_date:
            continue
        early_days = (crd_date - first_prod_date).days
        if crd_date_to and crd_date > crd_date_to:
            continue
        if early_days_min is not None and early_days < early_days_min:
            continue
        if customer_filter and customer != customer_filter:
            continue
        if buy_filter and buy != buy_filter:
            continue
        if search_text and search_text not in style.casefold() and search_text not in mpo.casefold():
            continue
        rows.append({
            "fty_text": factory,
            "style_text": style,
            "similar_text": str(item.get("Similar_text") or "").strip(),
            "mpo_text": mpo,
            "customer_text": customer,
            "buy_text": buy,
            "crd_date": crd_date.isoformat(),
            "material_date": item["material_date"].isoformat() if item.get("material_date") else "",
            "first_prod_date": first_prod_date.isoformat(),
            "early_days": early_days,
            "po_qty": int(item["po_qty"]),
            "early_qty": early_qty,
            "groups": ", ".join(sorted(item["groups"], key=str.casefold)),
        })

    rows.sort(key=lambda row: (
        row["crd_date"], row["style_text"], row["mpo_text"], row["buy_text"]
    ))
    customers = sorted({
        str(row.get("customer_text") or "").strip()
        for row in orders.values() if str(row.get("customer_text") or "").strip()
    }, key=str.casefold)
    buys = sorted({
        str(row.get("buy_text") or "").strip()
        for row in orders.values() if str(row.get("buy_text") or "").strip()
    }, key=str.casefold)
    summary = {
        "orders": len(rows),
        "early_qty": sum(row["early_qty"] for row in rows),
        "crd_dates": len({row["crd_date"] for row in rows}),
    }
    return summary, rows, {"customers": customers, "buys": buys}
