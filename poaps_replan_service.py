from __future__ import annotations

import math

import pandas as pd
from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction

from . import poplanaps
from .poaps_adapter import POAPSAdapter
from .poaps_runner import POAPSRunner


def replan_style(*, aps_file, similar, groups, settings):
    """獨立重排指定工廠、同款及勾選的 LINE GROUP。"""
    factory = (aps_file.fty_text or "").strip()
    similar = str(similar or "").strip()
    groups = list(dict.fromkeys(
        str(value).strip() for value in groups if str(value).strip()
    ))
    if not factory or not similar or not groups:
        raise ValidationError("缺少工廠、同款或 LINE GROUP。")

    POUNPLAN = apps.get_model("ai_production", "POUNPLAN")
    FcsDaily = apps.get_model("pki", "Fcs_Dialy")
    ProductionLineStyle = apps.get_model("ai_production", "ProductionLineStyle")

    configured_groups = set(
        ProductionLineStyle.objects.filter(
            fty_text=factory, Similar_text=similar
        ).values_list("line_name", flat=True)
    )
    if not set(groups).issubset(configured_groups):
        raise ValidationError("所選 LINE GROUP 設定已變更，請重新載入。")

    with transaction.atomic():
        old_rows = list(
            FcsDaily.objects.select_for_update().filter(
                fty_text=factory, Similar_text=similar
            ).values("id", "qty_int", "locked_bool", "order_id")
        )
        locked_rows = [row for row in old_rows if row["locked_bool"]]
        locked_qty = sum(float(row["qty_int"] or 0) for row in locked_rows)

        # 與 LINE GROUP SUMMARY 一致：同款在此工廠的全部季別均納入需求。
        pounplan_rows = list(
            POUNPLAN.objects.select_for_update().filter(
                fty_text=factory, Similar_text=similar
            ).values("season_text", "unplanqty_int")
        )
        seasons = sorted({
            str(row["season_text"] or "").strip()
            for row in pounplan_rows
            if str(row["season_text"] or "").strip()
        })
        if not seasons:
            raise ValidationError("POUNPLAN 找不到此工廠及同款的訂單。")

        pending_qty = sum(float(row["unplanqty_int"] or 0) for row in pounplan_rows)
        replan_qty = max(0.0, pending_qty - locked_qty)
        objects = []

        if replan_qty > 0:
            adapter = POAPSAdapter(aps_file)
            adapter.seasons = seasons
            engine_kwargs = adapter.build_engine_kwargs()

            orders = engine_kwargs["ORDERS"].copy()
            orders = orders.loc[
                orders["同款"].fillna("").astype(str).str.strip().eq(similar)
            ].copy()
            if orders.empty:
                raise ValidationError("APS 找不到此同款的有效未排訂單。")

            orders["未排件数"] = pd.to_numeric(
                orders["未排件数"], errors="coerce"
            ).fillna(0).astype(float)

            # 優先按 FCS_DAILY.order_id 扣除對應 LOCK；舊資料無法對應訂單時，
            # 再由訂單尾端扣除，確保 APS 收到的總需求不重複計入 LOCK。
            order_ids = set(orders["訂單號"].fillna("").astype(str))
            original_order_qty = (
                orders.groupby(orders["訂單號"].fillna("").astype(str))["未排件数"].sum().to_dict()
            )
            lock_by_order = {}
            unmatched_lock_qty = 0.0
            for row in locked_rows:
                qty = float(row["qty_int"] or 0)
                order_id = str(row["order_id"] or "").strip()
                if order_id and order_id in order_ids:
                    lock_by_order[order_id] = lock_by_order.get(order_id, 0.0) + qty
                else:
                    unmatched_lock_qty += qty

            for index in orders.index:
                order_id = str(orders.at[index, "訂單號"] or "")
                deduction = min(
                    float(orders.at[index, "未排件数"]),
                    lock_by_order.get(order_id, 0.0),
                )
                orders.at[index, "未排件数"] -= deduction

            remaining_lock_qty = unmatched_lock_qty + sum(
                max(0.0, qty - float(original_order_qty.get(order_id, 0)))
                for order_id, qty in lock_by_order.items()
            )
            # 若同一訂單的 LOCK 超過該訂單未排數量，超出部分也要扣除。
            if remaining_lock_qty:
                for index in reversed(list(orders.index)):
                    available_qty = max(0.0, float(orders.at[index, "未排件数"]))
                    deduction = min(available_qty, remaining_lock_qty)
                    orders.at[index, "未排件数"] -= deduction
                    remaining_lock_qty -= deduction
                    if remaining_lock_qty <= 0:
                        break

            orders = orders.loc[orders["未排件数"] > 0].copy()
            order_total = float(orders["未排件数"].sum())
            if not math.isclose(order_total, replan_qty, rel_tol=0, abs_tol=0.01):
                raise ValidationError(
                    f"訂單扣除 LOCK 後數量不一致：目標 {replan_qty:,.2f}，APS 訂單 {order_total:,.2f}。"
                )

            lines = engine_kwargs["LINES"].copy()
            lines = lines.loc[
                lines["style"].fillna("").astype(str).str.strip().eq(similar)
                & lines["line_name"].fillna("").astype(str).str.strip().isin(groups)
            ].copy()
            if lines.empty:
                raise ValidationError("所選 LINE GROUP 沒有此同款的有效產能設定。")

            # 同款的 IS_CAPACITY 設定來自 Style Scheduling。
            # 一般款（FALSE）使用本次窗口選擇的生產順序，覆蓋產線原有方向；
            # 有產能款（TRUE）保留原設定，仍由原有容量優先規則處理。
            is_capacity_style = (
                lines["IS_CAPACITY_PRIORITY"].fillna(False).astype(bool).any()
                if "IS_CAPACITY_PRIORITY" in lines.columns else False
            )

            try:
                schedule_hours = float(aps_file.hours_per_day_int or 9)
                lead_days = int(settings.get("lead", aps_file.pre_leadtime_int or 0))
                ascending = int(settings.get("ascending", aps_file.ascending_int or 0))
                material_priority = int(settings.get("material", aps_file.material_priority_int or 0))
            except (TypeError, ValueError):
                raise ValidationError("工作時數、前置天數及排序設定必須是有效數值。")
            if schedule_hours <= 0 or lead_days < 0 or ascending not in (0, 1) or material_priority not in (0, 1):
                raise ValidationError("重排設定超出有效範圍。")

            # APS Engine 的 FCSAPS 篩選使用「季別」欄位；
            # Adapter 輸出欄位為「季節」，送入引擎前統一轉成引擎原有欄名。
            # poplanaps 產生 DAILY 時會再把「季別」轉回「季節」。
            if "季節" not in orders.columns:
                raise ValidationError("APS 訂單資料缺少「季節」欄位，無法轉換季別。")
            orders = orders.rename(columns={"季節": "季別"})

            if not is_capacity_style:
                lines["IS_ASCENDING"] = bool(ascending)

            engine_kwargs["ORDERS"] = orders
            engine_kwargs["LINES"] = lines
            engine_kwargs["ONLY_STYLE"] = similar
            engine_kwargs["HOURS_PER_DAY"] = schedule_hours
            engine_kwargs["PRE_LEADTIME"] = lead_days
            engine_kwargs["IS_ASCENDING"] = bool(ascending)
            engine_kwargs["MATERIAL_PRIORITY"] = material_priority
            engine_kwargs["LINES_PRIORITY"] = 1  # 一般款式固定按 LINE_PRIORITY（款序優先）選線
            engine_kwargs["OPTIMIZE"] = 0

            # 載入所選 LINE GROUP 目前仍有效的排程，作為每日產能占用及款式歷史。
            # 本次目標同款的未 LOCK 列會被重新計算，不能再當作既有占用；
            # 但其他款式（不論 LOCK 與否）及本次同款已 LOCK 列都必須保留。
            history_rows = list(
                FcsDaily.objects.filter(
                    fty_text=factory,
                    group_text__in=groups,
                    prod_date__isnull=False,
                ).exclude(
                    Similar_text=similar,
                    locked_bool=False,
                ).order_by(
                    "group_text", "prod_date", "sequence", "id"
                ).values(
                    "group_text", "prod_date", "sequence",
                    "style_text", "order_id", "qty_int",
                    "hours_used", "switch_time",
                )
            )
            history_df = pd.DataFrame.from_records(history_rows)
            if not history_df.empty:
                # BLANK 是 APS 用來表示每日剩餘空閒產能的填充列，不是真正占用工時；
                # REORDER 不可把舊 BLANK 的 hours_used 當成已使用產能。
                history_df = history_df.loc[
                    history_df["style_text"].fillna("").astype(str).str.strip().str.upper().ne("BLANK")
                ].copy()
            if history_df.empty:
                engine_kwargs["FCSAPS"] = pd.DataFrame()
            else:
                history_df["switch_time"] = pd.to_numeric(
                    history_df["switch_time"], errors="coerce"
                ).fillna(0)
                history_df["hours_used"] = pd.to_numeric(
                    history_df["hours_used"], errors="coerce"
                ).fillna(0)
                history_df["qty_int"] = pd.to_numeric(
                    history_df["qty_int"], errors="coerce"
                ).fillna(0)
                engine_kwargs["FCSAPS"] = pd.DataFrame({
                    # 空白 season_text 避免引擎把已存在的 season/style
                    # 當成整季已排完，進而錯誤剔除本次仍需重排的訂單。
                    "season_text": "",
                    "line_name": history_df["group_text"],
                    "prod_date": history_df["prod_date"],
                    "sequence": history_df["sequence"],
                    "style_text": history_df["style_text"],
                    "order_id": history_df["order_id"],
                    "qty_int": history_df["qty_int"],
                    # FCSAPS 同時用於每日工時占用與 NEW / CO 款式歷史。
                    # 必須保留生產及換款的實際工時，避免重排其他款時重複使用產能。
                    "hours_used": history_df["hours_used"],
                    "switch_time": history_df["switch_time"],
                    # poplanaps 的 FCSAPS 輸出合併還會讀取這兩個日期欄位。
                    "latest_crd_date": pd.NaT,
                    "standard_arrival_date": pd.NaT,
                })

            engine_kwargs["RETURN_DATAFRAME"] = True

            daily_df = poplanaps.APS(**engine_kwargs)
            if not isinstance(daily_df, pd.DataFrame):
                raise ValidationError("APS Engine 沒有回傳 DAILY DataFrame，重排已停止。")

            if not daily_df.empty:
                # poplanaps 會把 FCSAPS 歷史列合併到 DAILY，並標記負數
                # _allocation_seq。這些是既有 LOCK 歷史，不能再次寫成新排產。
                if "_allocation_seq" in daily_df.columns:
                    allocation_seq = pd.to_numeric(
                        daily_df["_allocation_seq"], errors="coerce"
                    )
                    daily_df = daily_df.loc[allocation_seq.gt(0)].copy()

                required = {
                    "date", "班組", "款號", "BUY", "客戶", "季節", "MPO",
                    "同款", "配套期", "已排數量", "quantity",
                    "is_switch_record", "switch_type",
                }
                missing = sorted(required - set(daily_df.columns))
                if missing:
                    raise ValidationError(
                        "DAILY 缺少重排寫入欄位：" + ", ".join(missing)
                    )

                # 正常排產及 NEW / CO 的「同款」為本次重排同款；
                # BLANK 的「同款」通常是 BLANK，因此另按「款號」保留。
                # 只保留已選 LINE GROUP 的 BLANK，並排除 UNPLAN / 待排。
                group_mask = (
                    daily_df["班組"].fillna("").astype(str).str.strip().isin(groups)
                    & ~daily_df["班組"].fillna("").astype(str).str.strip().str.lower().isin(
                        {"unplan", "待排"}
                    )
                )
                similar_mask = (
                    daily_df["同款"].fillna("").astype(str).str.strip().eq(similar)
                )
                blank_mask = (
                    daily_df["款號"].fillna("").astype(str).str.strip().str.upper().eq("BLANK")
                )
                check = daily_df.loc[
                    group_mask & (similar_mask | blank_mask)
                ].copy()

                runner = POAPSRunner(aps_file)
                for index, row in check.iterrows():
                    prod_date = runner._value(row["date"])
                    if hasattr(prod_date, "date") and not isinstance(prod_date, pd.Timestamp):
                        prod_date = prod_date.date()
                    elif isinstance(prod_date, pd.Timestamp):
                        prod_date = prod_date.date()
                    if prod_date is None:
                        raise ValidationError(f"DAILY 第 {index + 1} 筆缺少排程日期。")

                    group_text = str(runner._value(row["班組"], "") or "").strip()
                    style_text = str(runner._value(row["款號"], "") or "").strip()
                    buy_text = str(runner._value(row["BUY"], "") or "").strip()
                    season_text = str(runner._value(row["季節"], "") or "").strip() or "PKI"
                    mpo_text = str(runner._value(row["MPO"], "") or "").strip()
                    customer_text = str(runner._value(row.get("客戶"), "") or "").strip() or "PKI"
                    if (
                        not style_text or len(group_text) > 10 or len(style_text) > 30
                        or len(buy_text) > 20 or len(mpo_text) > 20 or len(customer_text) > 3
                    ):
                        raise ValidationError(
                            f"DAILY 第 {index + 1} 筆的款號、班組或訂單資料不符合 FCS_DAILY 欄位限制。"
                        )

                    pocrd_date = runner._value(row.get("最新交期"))
                    pmon_value = str(
                        runner._value(row.get("交期年月"), "") or ""
                    ).strip() or prod_date.strftime("%Y%m")

                    objects.append(FcsDaily(
                        fty_text=factory,
                        group_text=group_text,
                        style_text=style_text,
                        Similar_text=similar,
                        buy_text=buy_text,
                        customer_text=customer_text,
                        season_text=season_text,
                        prod_date=prod_date,
                        mpo_text=mpo_text,
                        sequence=runner._int_value(row.get("_allocation_seq", index + 1)),
                        order_id=str(runner._value(row.get("order_id"), "") or ""),
                        qty_int=runner._float_value(row["quantity"]),
                        dailyqty_int=runner._float_value(row.get("目標數", 0)),
                        aps_qty_int=runner._int_value(row.get("已排數量")),
                        capacity_per_hour=runner._float_value(row.get("capacity_per_hour")),
                        efficiency=runner._float_value(row.get("效率")),
                        pcs=runner._float_value(row.get("件數")),
                        pmon_str=pmon_value[:6],
                        package_text=str(
                            runner._value(row.get("配套期"), "") or ""
                        ).strip()[:50],
                        pocrd_date=pocrd_date,
                        standard_arrival_date=runner._value(row.get("標准到廠期")),
                        expected_arrival_date=str(
                            runner._value(row.get("預計到廠期"), "") or ""
                        )[:50],
                        unplanned_fob=runner._nullable_float_value(row.get("未排FOB")),
                        fob_float=runner._float_value(row.get("FOBUNIT")),
                        fobamt_float=runner._float_value(row.get("訂單FOB")),
                        crd_month=pocrd_date.strftime("%Y%m") if pocrd_date else "",
                        hours_used=runner._float_value(row.get("hours_used")),
                        switch_time=runner._float_value(row.get("switch_time")),
                        is_switch_record=bool(
                            runner._value(row.get("is_switch_record"), False)
                        ),
                        switch_type=(
                            str(runner._value(row.get("switch_type"), "") or "").strip().upper()
                            if bool(runner._value(row.get("is_switch_record"), False)) else ""
                        ),
                        locked_bool=False,
                    ))

        # APS 的實際排產結果直接寫入 FCS_DAILY，不因總數略高於重排目標而中止。
        written_qty = sum(float(obj.qty_int or 0) for obj in objects)

        delete_ids = [row["id"] for row in old_rows if not row["locked_bool"]]
        if delete_ids:
            FcsDaily.objects.filter(pk__in=delete_ids, locked_bool=False).delete()
        if objects:
            FcsDaily.objects.bulk_create(objects, batch_size=1000)

        unallocated_qty = max(0.0, replan_qty - written_qty)
        return {
            "pending_qty": pending_qty,
            "locked_qty": locked_qty,
            "replan_qty": replan_qty,
            "deleted_rows": len(delete_ids),
            "created_rows": len(objects),
            "written_qty": written_qty,
            "unallocated_qty": unallocated_qty,
            "message": (
                f"重排完成：需排 {pending_qty:,.2f}，LOCK {locked_qty:,.2f}，"
                f"本次排入 {written_qty:,.2f}，未排 {unallocated_qty:,.2f}"
            ),
        }


def get_cross_line_release_candidates(*, factory, target_group, date_from=None, date_to=None):
    """
    動態找出目標 GROUP 與其他 GROUP 都有實際生產的 Similar，
    按 STYLE_IMPORTANCE 由大到小排序（數值越大越後順位）。
    只回傳目標 GROUP 非 DAILY LOCK、非 LINE_STYLE LOCK 的可釋放列。
    此函數只讀資料庫，不會修改 FCS_DAILY / POUNPLAN。
    """
    FcsDaily = apps.get_model("pki", "Fcs_Dialy")
    StyleSetting = apps.get_model("ai_production", "StyleSchedulingSetting")

    factory = str(factory or "").strip()
    target_group = str(target_group or "").strip()
    if not factory or not target_group:
        raise ValidationError("缺少工廠或目標 LINE GROUP。")

    # 與 fcs_cross_line_unplan_preview_api 使用相同候選資料範圍：
    # 不可預先排除 prod_date=NULL，否則兩個 PREVIEW 的候選數會不一致。
    qs = FcsDaily.objects.filter(
        fty_text=factory,
    ).exclude(
        group_text__iexact="unplan",
    ).exclude(
        style_text__iexact="blank",
    )
    if date_from:
        qs = qs.filter(prod_date__gte=date_from)
    if date_to:
        qs = qs.filter(prod_date__lte=date_to)

    source = list(qs.values(
        "id", "group_text", "style_text", "Similar_text", "prod_date",
        "qty_int", "hours_used", "locked_bool", "is_switch_record",
    ))

    groups_by_similar = {}
    target_rows_by_similar = {}
    for row in source:
        similar = str(row.get("Similar_text") or "").strip()
        group = str(row.get("group_text") or "").strip()
        if (
            not similar or not group
            or bool(row.get("is_switch_record"))
            or float(row.get("qty_int") or 0) <= 0
        ):
            continue
        groups_by_similar.setdefault(similar, set()).add(group)
        if group == target_group:
            target_rows_by_similar.setdefault(similar, []).append(row)

    shared_similars = {
        similar for similar, groups in groups_by_similar.items()
        if target_group in groups and len(groups) > 1
    }
    if not shared_similars:
        return []

    setting_rows = StyleSetting.objects.filter(
        fty_text=factory,
        Similar_text__in=shared_similars,
    ).values("Similar_text", "STYLE_IMPORTANCE", "locked_bool")
    settings = {
        str(row["Similar_text"] or "").strip(): row
        for row in setting_rows
    }

    candidates = []
    for similar in shared_similars:
        rows = target_rows_by_similar.get(similar, [])
        setting = settings.get(similar, {})
        line_style_locked = bool(setting.get("locked_bool", False))
        releasable = [
            row for row in rows
            if not bool(row.get("locked_bool")) and not line_style_locked
        ]
        locked = [row for row in rows if bool(row.get("locked_bool"))]
        importance = int(setting.get("STYLE_IMPORTANCE") or 0)
        groups = groups_by_similar[similar]
        candidates.append({
            "similar": similar,
            "style_importance": importance,
            "producing_groups": sorted(groups),
            "other_groups": sorted(groups - {target_group}),
            "target_rows": len(rows),
            "target_qty": round(sum(float(x.get("qty_int") or 0) for x in rows), 2),
            "target_hours": round(sum(float(x.get("hours_used") or 0) for x in rows), 2),
            "locked_rows": len(locked),
            "locked_qty": round(sum(float(x.get("qty_int") or 0) for x in locked), 2),
            "releasable_rows": len(releasable),
            "releasable_qty": round(sum(float(x.get("qty_int") or 0) for x in releasable), 2),
            "releasable_hours": round(sum(float(x.get("hours_used") or 0) for x in releasable), 2),
            "line_style_locked": line_style_locked,
            "release_row_ids": [int(x["id"]) for x in releasable],
            "first_prod_date": min(
                (x["prod_date"] for x in rows if x.get("prod_date")),
                default=None,
            ),
            "last_prod_date": max(
                (x["prod_date"] for x in rows if x.get("prod_date")),
                default=None,
            ),
        })

    # STYLE_IMPORTANCE 數值越大，排程優先級越後，優先釋放。
    candidates.sort(
        key=lambda item: (-item["style_importance"], item["similar"])
    )
    return candidates


def preview_cross_line_replenishment(
    *,
    aps_file,
    target_group,
    date_from=None,
    date_to=None,
):
    """
    唯讀模擬：按 STYLE_IMPORTANCE 由低優先級款開始釋放目標 GROUP 的
    跨線 Similar，再用釋放出的產能補排其他 POUNPLAN 未排 PO。
    每一步重新執行 APS；不寫入 FCS_DAILY / POUNPLAN。
    """
    # APS_FILE 是本次 APS 執行的工廠權威來源；不可反查 FCS_DAILY 推斷工廠。
    factory = str(aps_file.fty_text or "").strip()
    aps_file_factory = factory  # 保留 API 回傳欄位，與實際 APS 工廠一致。
    target_group = str(target_group or "").strip()
    if not factory:
        raise ValidationError("APS_FILE 缺少工廠 fty_text，無法執行 PREVIEW。")
    if not target_group:
        raise ValidationError("缺少目標 LINE GROUP。")

    FcsDaily = apps.get_model("pki", "Fcs_Dialy")

    # 驗證目標 GROUP 確實存在於 APS_FILE 所屬工廠，避免跨工廠讀取。
    group_exists = FcsDaily.objects.filter(
        fty_text=factory,
        group_text__iexact=target_group,
    ).exists()
    if not group_exists:
        raise ValidationError(
            f"FCS_DAILY 找不到工廠 {factory} 的 LINE GROUP {target_group}。"
        )

    candidates = get_cross_line_release_candidates(
        factory=factory,
        target_group=target_group,
        date_from=date_from,
        date_to=date_to,
    )
    candidates = [item for item in candidates if item["releasable_rows"] > 0]
    if not candidates:
        return {
            "ok": True,
            "factory": factory,
            "aps_file_factory": aps_file_factory,
            "factory_source": "APS_FILE.fty_text",
            "target_group": target_group,
            "candidate_count": 0,
            "steps": [],
            "message": "沒有可釋放的跨線 Similar。",
        }

    adapter = POAPSAdapter(aps_file)
    # 強制使用已由 FCS_DAILY GROUP 歸屬確認的工廠，而非 APS FILE 的錯誤 fty_text。
    adapter.factory = factory
    engine_kwargs = adapter.build_engine_kwargs()

    # 只允許目標 GROUP 接收新 PO；不可把 PO 排到其他班線。
    all_lines = engine_kwargs["LINES"].copy()
    target_lines = all_lines.loc[
        all_lines["line_name"].fillna("").astype(str).str.strip().eq(target_group)
        & ~all_lines["LINE_STYLE_LOCK"].fillna(False).astype(bool)
    ].copy()
    if target_lines.empty:
        raise ValidationError(f"找不到 {target_group} 可用的 LINE_STYLE 產能設定。")

    # LINE_STYLE LOCK 由原始設定保護；同時排除 DAILY LOCK 和被釋放款的歷史列。
    engine_kwargs["LINES"] = target_lines
    engine_kwargs["HISTORY_STYLES"] = {
        target_group: engine_kwargs.get("HISTORY_STYLES", {}).get(target_group, set())
    }
    engine_kwargs["INITIAL_CURRENT_STYLES"] = {
        target_group: engine_kwargs.get("INITIAL_CURRENT_STYLES", {}).get(target_group, "")
    }

    # 候選款本身不可以再被補排回目標 GROUP；只補其他 Similar 的未排 PO。
    orders = engine_kwargs["ORDERS"].copy()
    released_similars = [item["similar"] for item in candidates]
    orders = orders.loc[
        ~orders["同款"].fillna("").astype(str).str.strip().isin(released_similars)
    ].copy()
    if orders.empty:
        raise ValidationError("排除待釋放 Similar 後，POUNPLAN 沒有其他未排 PO。")
    engine_kwargs["ORDERS"] = orders

    # 載入目標 GROUP 全部有效排程；逐步從歷史中移除本次釋放的款及其換款記錄。
    history = list(
        FcsDaily.objects.filter(
            fty_text=factory,
            group_text=target_group,
            prod_date__isnull=False,
        ).order_by("prod_date", "sequence", "id").values(
            "id", "prod_date", "sequence", "style_text", "Similar_text",
            "order_id", "qty_int", "hours_used", "switch_time",
            "locked_bool", "is_switch_record",
        )
    )
    history_df = pd.DataFrame.from_records(history)
    if not history_df.empty:
        history_df["Similar_text"] = history_df["Similar_text"].fillna("").astype(str).str.strip()
        history_df["style_text"] = history_df["style_text"].fillna("").astype(str).str.strip()
        history_df = history_df.loc[
            history_df["style_text"].str.upper().ne("BLANK")
        ].copy()

    base_history = history_df.copy()
    released_names = set()
    released_row_ids = set()
    steps = []

    def run_preview(current_history, excluded_names):
        current_orders = engine_kwargs["ORDERS"].copy()
        current_orders = current_orders.loc[
            ~current_orders["同款"].fillna("").astype(str).str.strip().isin(excluded_names)
        ].copy()
        # POAPSAdapter 的輸出欄名為「季節」；poplanaps 在 FCSAPS
        # 非空時以「季別」比對 season + style，故在 APS 入口轉成引擎欄名。
        if "季節" in current_orders.columns and "季別" not in current_orders.columns:
            current_orders = current_orders.rename(columns={"季節": "季別"})
        if "季別" not in current_orders.columns:
            raise ValidationError("APS 訂單資料缺少「季別／季節」欄位，PREVIEW 停止。")
        kwargs = dict(engine_kwargs)
        kwargs["ORDERS"] = current_orders
        if current_history.empty:
            kwargs["FCSAPS"] = pd.DataFrame()
        else:
            h = current_history.copy()
            for column in ("qty_int", "hours_used", "switch_time"):
                h[column] = pd.to_numeric(h[column], errors="coerce").fillna(0)
            kwargs["FCSAPS"] = pd.DataFrame({
                "season_text": "",
                "line_name": target_group,
                "prod_date": h["prod_date"],
                "sequence": h["sequence"],
                "style_text": h["style_text"],
                "order_id": h["order_id"],
                "qty_int": h["qty_int"],
                "hours_used": h["hours_used"],
                "switch_time": h["switch_time"],
                "latest_crd_date": pd.NaT,
                "standard_arrival_date": pd.NaT,
            })
        kwargs["RETURN_DATAFRAME"] = True
        result = poplanaps.APS(**kwargs)
        if not isinstance(result, pd.DataFrame):
            raise ValidationError("APS 沒有回傳 DAILY DataFrame，PREVIEW 已停止。")
        if result.empty:
            return result
        if "_allocation_seq" in result.columns:
            seq = pd.to_numeric(result["_allocation_seq"], errors="coerce")
            result = result.loc[seq.gt(0)].copy()
        return result

    # baseline：不釋放任何款，確認目標 GROUP 原本可補排多少。
    baseline_df = run_preview(base_history, set())
    baseline_qty = 0.0
    if not baseline_df.empty and {"班組", "quantity"}.issubset(baseline_df.columns):
        baseline_rows = baseline_df.loc[
            baseline_df["班組"].fillna("").astype(str).str.strip().eq(target_group)
            & ~baseline_df["款號"].fillna("").astype(str).str.strip().str.upper().isin({"BLANK", "UNPLAN"})
            & ~baseline_df["is_switch_record"].fillna(False).astype(bool)
        ]
        baseline_qty = float(pd.to_numeric(
            baseline_rows["quantity"], errors="coerce"
        ).fillna(0).sum())

    for candidate in candidates:
        similar = candidate["similar"]
        released_names.add(similar)

        # 連同該 Similar 在目標 GROUP 的換款記錄一起移除，避免殘留 switch 工時。
        release_rows = base_history.loc[
            base_history["Similar_text"].eq(similar)
        ].copy()
        release_ids = set(int(value) for value in candidate["release_row_ids"])
        # 若該 Similar 的生產列可釋放，相關 switch rows 亦隨款釋放；
        # 任何 DAILY LOCK 列都不可移除。
        switch_mask = (
            release_rows["is_switch_record"].fillna(False).astype(bool)
            & ~release_rows["locked_bool"].fillna(False).astype(bool)
        )
        if date_from:
            switch_mask &= pd.to_datetime(release_rows["prod_date"]).dt.date.ge(date_from)
        if date_to:
            switch_mask &= pd.to_datetime(release_rows["prod_date"]).dt.date.le(date_to)
        switch_rows = release_rows.loc[switch_mask]
        release_ids.update(int(value) for value in switch_rows["id"])
        locked_ids = set(
            int(value) for value in release_rows.loc[
                release_rows["locked_bool"].fillna(False).astype(bool), "id"
            ]
        )
        release_ids.difference_update(locked_ids)
        released_row_ids.update(release_ids)

        current_history = base_history.loc[
            ~base_history["id"].isin(released_row_ids)
        ].copy()
        preview_df = run_preview(current_history, released_names)

        if preview_df.empty:
            allocated = preview_df
        else:
            allocated = preview_df.loc[
                preview_df["班組"].fillna("").astype(str).str.strip().eq(target_group)
                & ~preview_df["款號"].fillna("").astype(str).str.strip().str.upper().isin({"BLANK", "UNPLAN"})
                & ~preview_df["is_switch_record"].fillna(False).astype(bool)
            ].copy()

        allocated_qty = float(pd.to_numeric(
            allocated["quantity"], errors="coerce"
        ).fillna(0).sum()) if not allocated.empty else 0.0
        allocated_by_similar = {}
        if not allocated.empty and "同款" in allocated.columns:
            allocated_by_similar = {
                str(name): round(float(qty), 2)
                for name, qty in allocated.groupby("同款")["quantity"].sum().items()
            }

        steps.append({
            "released_similar": similar,
            "style_importance": candidate["style_importance"],
            "released_rows": len(release_ids),
            "released_qty": candidate["releasable_qty"],
            "released_hours": candidate["releasable_hours"],
            "baseline_scheduled_qty": round(baseline_qty, 2),
            "scheduled_qty_after_release": round(allocated_qty, 2),
            "additional_qty_vs_baseline": round(max(0.0, allocated_qty - baseline_qty), 2),
            "allocated_by_similar": allocated_by_similar,
        })

    final_df = preview_df if steps else baseline_df
    output_rows = []
    if not final_df.empty:
        visible = final_df.loc[
            final_df["班組"].fillna("").astype(str).str.strip().eq(target_group)
            & ~final_df["款號"].fillna("").astype(str).str.strip().str.upper().eq("BLANK")
        ]
        for _, row in visible.iterrows():
            output_rows.append({
                "date": pd.Timestamp(row["date"]).date().isoformat()
                    if pd.notna(row.get("date")) else "",
                "group": str(row.get("班組") or ""),
                "style": str(row.get("款號") or ""),
                "similar": str(row.get("同款") or ""),
                "order_id": str(row.get("order_id") or ""),
                "quantity": float(row.get("quantity") or 0),
                "hours_used": float(row.get("hours_used") or 0),
                "is_switch_record": bool(row.get("is_switch_record", False)),
                "switch_type": str(row.get("switch_type") or ""),
                "crd": pd.Timestamp(row["最新交期"]).date().isoformat()
                    if pd.notna(row.get("最新交期")) else "",
                "material_date": pd.Timestamp(row["標准到廠期"]).date().isoformat()
                    if pd.notna(row.get("標准到廠期")) else "",
            })

    return {
        "ok": True,
        "factory": factory,
        "aps_file_factory": aps_file_factory,
        "factory_source": "APS_FILE.fty_text",
        "target_group": target_group,
        "candidate_count": len(candidates),
        "baseline_scheduled_qty": round(baseline_qty, 2),
        "steps": steps,
        "final_preview_rows": len(output_rows),
        "final_preview": output_rows,
        "read_only": True,
        "message": "PREVIEW 完成；沒有修改 FCS_DAILY 或 POUNPLAN。",
    }
