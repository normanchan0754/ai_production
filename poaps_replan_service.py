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
            ).values("id", "qty_int", "locked_bool", "order_id", "season_text")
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

            # 新 ORDER_ID 已加入季節。舊 FCS DAILY 的 LOCK 仍可能保存
            # 「工廠|MPO|交期|STYLE|BUY」格式，需用 LOCK 存的季節轉成新 ID。
            legacy_order_map = {}
            for _, order in orders.iterrows():
                new_order_id = str(order["訂單號"] or "").strip()
                season = str(order.get("季節", "") or "").strip()
                if "|" not in new_order_id:
                    continue
                legacy_order_id = new_order_id.rsplit("|", 1)[0]
                legacy_key = (legacy_order_id, season)
                if legacy_key in legacy_order_map and legacy_order_map[legacy_key] != new_order_id:
                    legacy_order_map[legacy_key] = None
                else:
                    legacy_order_map[legacy_key] = new_order_id

            lock_by_order = {}
            unmatched_lock_qty = 0.0
            for row in locked_rows:
                qty = float(row["qty_int"] or 0)
                order_id = str(row["order_id"] or "").strip()
                season = str(row.get("season_text") or "").strip()

                # 先按新 ID 精確匹配；找不到才按舊 ID + 季節相容匹配。
                matched_order_id = order_id if order_id in order_ids else None
                if matched_order_id is None:
                    matched_order_id = legacy_order_map.get((order_id, season))

                if matched_order_id:
                    lock_by_order[matched_order_id] = (
                        lock_by_order.get(matched_order_id, 0.0) + qty
                    )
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

            try:
                schedule_hours = float(settings.get("hours", aps_file.hours_per_day_int or 9))
                lead_days = int(settings.get("lead", aps_file.pre_leadtime_int or 0))
                ascending = int(settings.get("ascending", aps_file.ascending_int or 0))
                material_priority = int(settings.get("material", aps_file.material_priority_int or 0))
                line_select = int(settings.get("lineSelect", aps_file.lineselect_int or 0))
            except (TypeError, ValueError):
                raise ValidationError("工作時數、前置天數及排序設定必須是有效數值。")
            if schedule_hours <= 0 or lead_days < 0 or ascending not in (0, 1) or material_priority not in (0, 1) or line_select not in (0, 1):
                raise ValidationError("重排設定超出有效範圍。")

            # APS Engine 的 FCSAPS 篩選使用「季別」欄位；
            # Adapter 輸出欄位為「季節」，送入引擎前統一轉成引擎原有欄名。
            # poplanaps 產生 DAILY 時會再把「季別」轉回「季節」。
            if "季節" not in orders.columns:
                raise ValidationError("APS 訂單資料缺少「季節」欄位，無法轉換季別。")
            orders = orders.rename(columns={"季節": "季別"})

            engine_kwargs["ORDERS"] = orders
            engine_kwargs["LINES"] = lines
            engine_kwargs["ONLY_STYLE"] = similar
            engine_kwargs["HOURS_PER_DAY"] = schedule_hours
            engine_kwargs["PRE_LEADTIME"] = lead_days
            engine_kwargs["IS_ASCENDING"] = bool(ascending)
            engine_kwargs["MATERIAL_PRIORITY"] = material_priority
            engine_kwargs["LINES_PRIORITY"] = line_select
            engine_kwargs["OPTIMIZE"] = 0

            # 只把已 LOCK 的實際生產列作為 NEW / CO 歷史。
            # FCSAPS 同時會累加 hours_used 作為已佔產能，因此歷史列的
            # hours_used 必須設為 0，避免把 LOCK 工時再次佔用。
            history_rows = list(
                FcsDaily.objects.filter(
                    fty_text=factory,
                    group_text__in=groups,
                    locked_bool=True,
                    qty_int__gt=0,
                ).order_by(
                    "group_text", "prod_date", "sequence", "id"
                ).values(
                    "group_text", "prod_date", "sequence",
                    "style_text", "order_id", "qty_int", "switch_time",
                )
            )
            history_df = pd.DataFrame.from_records(history_rows)
            if history_df.empty:
                engine_kwargs["FCSAPS"] = pd.DataFrame()
            else:
                history_df["switch_time"] = pd.to_numeric(
                    history_df["switch_time"], errors="coerce"
                ).fillna(0)
                # 換款紀錄本身不代表已生產，不可加入歷史款式。
                history_df = history_df.loc[
                    history_df["switch_time"].le(1e-9)
                    & history_df["style_text"].fillna("").astype(str).str.strip().ne("")
                    & ~history_df["style_text"].fillna("").astype(str).str.strip().str.upper().isin(
                        {"BLANK", "UNPLAN"}
                    )
                ].copy()
                engine_kwargs["FCSAPS"] = pd.DataFrame({
                    # REPLAN 的 FCSAPS 只供 NEW / CO 歷史初始化。
                    # 空白 season_text 避免引擎把已有 LOCK 的 season/style
                    # 當成整季已排完，進而錯誤剔除本次仍需重排的訂單。
                    "season_text": "",
                    "line_name": history_df["group_text"],
                    "prod_date": history_df["prod_date"],
                    "sequence": history_df["sequence"],
                    "style_text": history_df["style_text"],
                    "order_id": history_df["order_id"],
                    "qty_int": history_df["qty_int"],
                    # poplanaps 的 FCSAPS 輸出合併還會讀取這兩個日期欄位。
                    # 歷史列只用於 NEW / CO 判斷，並不作為本次新排產資料。
                    "latest_crd_date": pd.NaT,
                    "standard_arrival_date": pd.NaT,
                    # FCSAPS 用此欄累加產線已佔工時；歷史只供 NEW / CO 判斷。
                    "hours_used": 0.0,
                    "switch_time": 0.0,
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
