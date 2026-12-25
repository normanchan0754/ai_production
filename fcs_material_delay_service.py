from datetime import date, timedelta

from django.apps import apps


def build_fcs_material_delay_report(factory, schedule_deadline="", customer_filter="", buy_filter="", material_date_to="", search_text=""):
    """
    Build MATERIAL DELAY rows using the exact unplanned-quantity rule from
    FCS UNPLAN REPORT: max(0, POUNPLAN.unplanqty_int - all scheduled FCS DAILY qty).
    Production dates are not used to limit the FCS DAILY deduction.
    """
    POUNPLAN = apps.get_model("ai_production", "POUNPLAN")
    FcsDaily = apps.get_model("pki", "Fcs_Dialy")

    factory = str(factory or "").strip()
    if not factory:
        raise ValueError("請先指定工廠。")

    # 保留排程截止欄位作報表參考；未排數量不再受此日期限制。
    try:
        schedule_deadline_date = date.fromisoformat(str(schedule_deadline).strip()) if schedule_deadline else date.today() + timedelta(days=60)
    except ValueError:
        schedule_deadline_date = date.today() + timedelta(days=60)

    def order_key(item):
        due = item.get("pocrd_date")
        due_key = due.strftime("%Y%m%d") if due else ""
        return "|".join(str(value or "").strip() for value in (
            item.get("fty_text"), item.get("mpo_text"), due_key,
            item.get("style_text"), item.get("season_text"), item.get("buy_text"),
        ))

    orders = {}
    po_rows = POUNPLAN.objects.filter(
        fty_text=factory, Material_date__isnull=False
    ).values(
        "fty_text", "mpo_text", "pocrd_date", "style_text", "season_text",
        "buy_text", "Similar_text", "customer_text", "poqty_int",
        "unplanqty_int", "Material_date",
    )
    for item in po_rows:
        key = order_key(item)
        order = orders.get(key)
        if order is None:
            order = {
                **item, "order_key": key, "po_qty": 0,
                "unplan_base_qty": 0, "fcs_qty": 0,
                "material_date": item["Material_date"],
                "groups": set(),
            }
            orders[key] = order
        order["po_qty"] += int(item.get("poqty_int") or 0)
        order["unplan_base_qty"] += int(item.get("unplanqty_int") or 0)
        if item["Material_date"] < order["material_date"]:
            order["material_date"] = item["Material_date"]

    mpo_values = sorted({
        str(row.get("mpo_text") or "").strip()
        for row in orders.values() if row.get("mpo_text")
    })
    if mpo_values:
        # 與 02 FCS UNPLAN REPORT 完全一致：不限制 prod_date 範圍，
        # 不另外排除 switch record，只排除 UNPLAN GROUP。
        fcs_rows = FcsDaily.objects.filter(
            fty_text=factory, mpo_text__in=mpo_values, prod_date__isnull=False
        ).exclude(group_text__icontains="unplan").values(
            "order_id", "fty_text", "mpo_text", "pocrd_date", "style_text",
            "season_text", "buy_text", "prod_date", "qty_int", "group_text",
        )
        for row in fcs_rows:
            key = str(row.get("order_id") or "").strip() or order_key(row)
            order = orders.get(key)
            if order is None:
                continue
            order["fcs_qty"] += int(row.get("qty_int") or 0)
            group = str(row.get("group_text") or "").strip()
            if group:
                order["groups"].add(group)

    customer_filter = str(customer_filter or "").strip()
    buy_filter = str(buy_filter or "").strip()
    if material_date_to:
        try:
            material_date_cutoff = date.fromisoformat(str(material_date_to).strip())
        except ValueError:
            material_date_cutoff = date.today() + timedelta(days=60)
    else:
        material_date_cutoff = date.today() + timedelta(days=60)
    search_text = str(search_text or "").strip().casefold()
    today = date.today()
    rows = []
    for item in orders.values():
        customer = str(item.get("customer_text") or "").strip()
        buy = str(item.get("buy_text") or "").strip()
        style = str(item.get("style_text") or "").strip()
        mpo = str(item.get("mpo_text") or "").strip()
        if customer_filter and customer != customer_filter:
            continue
        if buy_filter and buy != buy_filter:
            continue
        if item["material_date"] > material_date_cutoff:
            continue
        if search_text and search_text not in style.casefold() and search_text not in mpo.casefold():
            continue

        po_qty = int(item["po_qty"])
        fcs_qty = int(item["fcs_qty"])
        delay_qty = max(0, int(item["unplan_base_qty"]) - fcs_qty)
        if delay_qty <= 0:
            continue
        material_date = item["material_date"]
        rows.append({
            "fty_text": factory,
            "style_text": style,
            "mpo_text": mpo,
            "customer_text": customer,
            "buy_text": buy,
            "similar_text": str(item.get("Similar_text") or "").strip(),
            "crd_date": item["pocrd_date"].isoformat() if item.get("pocrd_date") else "",
            "material_date": material_date.isoformat(),
            "deadline_date": schedule_deadline_date.isoformat(),
            "first_prod_date": "",
            "delay_days": max(0, (today - schedule_deadline_date).days),
            "po_qty": po_qty,
            "fcs_qty": fcs_qty,
            "delay_qty": delay_qty,
            "groups": ", ".join(sorted(item["groups"], key=str.casefold)),
            "status": "NO PRODUCTION" if fcs_qty <= 0 else "PARTIAL",
        })

    rows.sort(key=lambda row: (row["material_date"], row["style_text"], row["mpo_text"]))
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
        "no_production": sum(1 for row in rows if row["status"] == "NO PRODUCTION"),
        "partial": sum(1 for row in rows if row["status"] == "PARTIAL"),
        "delay_qty": sum(row["delay_qty"] for row in rows),
    }
    return summary, rows, {
        "customers": customers, "buys": buys,
        "material_date_to": material_date_cutoff.isoformat(),
        "schedule_deadline": schedule_deadline_date.isoformat(),
    }
