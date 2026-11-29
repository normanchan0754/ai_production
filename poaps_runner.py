from __future__ import annotations

import math

import pandas as pd
from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction

from . import poplanaps
from .poaps_adapter import POAPSAdapter


class POAPSRunner:
    """
    NEW POAPS APS 執行入口。

    - preview() 只計算，不寫入資料庫。
    - confirm() 驗證 Preview 後，才將 DAILY 寫入 pki.Fcs_Dialy。
    - FCSAPS 固定 OFF；本階段遇到既有 LOCK 記錄會停止寫入，
      避免尚未完成 LOCK 合併前覆蓋或重複計算。
    """

    def __init__(self, aps_file):
        self.aps_file = aps_file
        self.adapter = POAPSAdapter(aps_file)

    def preview(self):
        """執行一次 APS Preview，回傳結果及目前 FCS 資料。"""
        engine_kwargs = self.adapter.build_engine_kwargs()
        fcs_context = self.adapter.build_fcs_context()

        engine_kwargs["FCSAPS"] = pd.DataFrame()
        engine_kwargs["RETURN_DATAFRAME"] = True

        daily_df = poplanaps.APS(**engine_kwargs)

        if not isinstance(daily_df, pd.DataFrame):
            raise ValidationError(
                "APS Engine 沒有回傳 DAILY DataFrame，Preview 已停止。"
            )

        daily_df = daily_df.copy().reset_index(drop=True)
        fcs_context = fcs_context.copy().reset_index(drop=True)

        summary = {
            "daily_rows": int(len(daily_df)),
            "daily_qty": (
                float(pd.to_numeric(daily_df["quantity"], errors="coerce").fillna(0).sum())
                if "quantity" in daily_df.columns
                else 0
            ),
            "fcs_rows": int(len(fcs_context)),
            "fcs_locked_rows": (
                int(fcs_context["locked_bool"].fillna(False).astype(bool).sum())
                if "locked_bool" in fcs_context.columns
                else 0
            ),
            "line_style_locked_rows": (
                int(fcs_context["line_style_locked_bool"].fillna(False).astype(bool).sum())
                if "line_style_locked_bool" in fcs_context.columns
                else 0
            ),
        }

        return {
            "daily": daily_df,
            "fcs_context": fcs_context,
            "summary": summary,
        }

    @staticmethod
    def _value(value, default=None):
        """將 pandas NaN/NaT 轉成 Django 可接受的 Python 值。"""
        if value is None or pd.isna(value):
            return default
        if hasattr(value, "to_pydatetime"):
            return value.to_pydatetime()
        return value

    @classmethod
    def _int_value(cls, value):
        """寫入時才轉整數；採 int() 直接轉換，不在 Preview 改動原始數值。"""
        value = cls._value(value, 0)
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0
        if not math.isfinite(number):
            return 0
        return int(number)

    @classmethod
    def _float_value(cls, value, default=0):
        value = cls._value(value, default)
        try:
            number = float(value)
        except (TypeError, ValueError):
            return float(default)
        return number if math.isfinite(number) else float(default)

    @classmethod
    def _nullable_float_value(cls, value):
        """數值欄位的空值保留為 None，不把 NONE/空字串轉成 0。"""
        value = cls._value(value)
        if value is None:
            return None
        if isinstance(value, str) and value.strip().upper() in {
            "", "NONE", "NULL", "NAN"
        }:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValidationError(f"APS 數值欄位包含非數字內容：{value!r}")
        return number if math.isfinite(number) else None

    def confirm(self, preview_result):
        """
        將已驗證的 Preview 寫入 Fcs_Dialy。

        本階段只允許沒有 DAILY LOCK / LINE_STYLE LOCK 舊排程的工廠季別。
        有 LOCK 時先停止，待 LOCK 數量合併規則完成後再開放寫入。
        """
        if not isinstance(preview_result, dict):
            raise ValidationError("confirm() 必須傳入 runner.preview() 的結果。")

        daily_df = preview_result.get("daily")
        fcs_context = preview_result.get("fcs_context")
        if not isinstance(daily_df, pd.DataFrame) or daily_df.empty:
            raise ValidationError("DAILY Preview 是空資料，停止寫入。")
        if not isinstance(fcs_context, pd.DataFrame):
            raise ValidationError("Preview 缺少 FCS Context，停止寫入。")

        required_columns = {
            "date", "班組", "款號", "BUY", "客戶", "季節", "工廠",
            "MPO", "同款", "配套期", "已排數量", "quantity",
            "is_switch_record", "switch_type",
        }
        missing = sorted(required_columns - set(daily_df.columns))
        if missing:
            raise ValidationError(
                "DAILY 缺少寫入所需欄位：" + ", ".join(missing)
            )

        factory = self.adapter.factory
        seasons = self.adapter.seasons
        if not factory or not seasons:
            raise ValidationError("APS FILE 工廠或季別設定不完整，停止寫入。")

        # BLANK 是 APS 產生的空檔產能列：工廠歸屬本次 APS FILE，
        # 不屬於任何訂單季別，因此保留空白季別；其他列仍嚴格驗證。
        check = daily_df.copy()
        check_style = check["款號"].fillna("").astype(str).str.strip().str.upper()
        blank_mask = check_style.eq("BLANK")
        check_factory = check["工廠"].fillna("").astype(str).str.strip()

        check.loc[blank_mask & check_factory.eq(""), "工廠"] = factory
        check_season = check["季節"].fillna("").astype(str).str.strip()
        check.loc[check_season.eq(""), "季節"] = "PKI"

        check_factory = check["工廠"].fillna("").astype(str).str.strip()
        check_season = check["季節"].fillna("").astype(str).str.strip()
        if not check_factory.eq(factory).all():
            raise ValidationError("DAILY 輸出包含其他工廠資料，停止寫入。")
        invalid_seasons = ~check_season.isin([*seasons, "PKI"])
        if invalid_seasons.any():
            raise ValidationError("DAILY 輸出包含 APS FILE 未選取的季別，停止寫入。")

        # LOCK 合併尚未完成前，禁止寫入，以免重複排入已鎖定數量。
        if not fcs_context.empty:
            daily_locked = (
                fcs_context.get("locked_bool", pd.Series(False, index=fcs_context.index))
                .fillna(False).astype(bool).any()
            )
            line_locked = (
                fcs_context.get(
                    "line_style_locked_bool",
                    pd.Series(False, index=fcs_context.index),
                ).fillna(False).astype(bool).any()
            )
            if daily_locked or line_locked:
                raise ValidationError(
                    "目前工廠季別仍有 DAILY LOCK 或 LINE_STYLE LOCK。"
                    "LOCK 數量合併規則尚未完成，為避免重複排程，本次沒有寫入任何資料。"
                )

        # UNPLAN / 待排 只保留在 APS Preview，不寫入 FCS_DAILY。
        # BLANK 及其他正常排產／換款記錄仍按原流程寫入。
        write_check = check.loc[
            ~check["班組"].fillna("").astype(str).str.strip().str.lower().isin(
                {"unplan", "待排"}
            )
        ].copy()

        # APS_CONFIRM 最後一道 CRD 防線：任何實際 PO 生產列都不可晚於 CRD。
        # BLANK 是空檔、NEW/CO 是換款工時，兩者不是 PO 生產列，不參與 CRD 比較。
        late_rows = []
        for index, row in write_check.iterrows():
            style_text = str(self._value(row.get("款號"), "") or "").strip().upper()
            if style_text == "BLANK" or bool(self._value(row.get("is_switch_record"), False)):
                continue

            prod_value = self._value(row.get("date"))
            crd_value = self._value(row.get("最新交期"))
            mpo_text = str(self._value(row.get("MPO"), "") or "").strip()
            if prod_value is None or crd_value is None:
                raise ValidationError(
                    f"DAILY 第 {index + 1} 筆 PO（{mpo_text or style_text}）缺少生產日期或 CRD，停止寫入。"
                )

            prod_date_check = pd.Timestamp(prod_value).date()
            crd_date_check = pd.Timestamp(crd_value).date()
            if prod_date_check > crd_date_check:
                late_rows.append(
                    f"{mpo_text or style_text}: 生產日 {prod_date_check} > CRD {crd_date_check}"
                )

        if late_rows:
            examples = "；".join(late_rows[:10])
            suffix = f"；另有 {len(late_rows) - 10} 筆" if len(late_rows) > 10 else ""
            raise ValidationError(
                f"APS_CONFIRM 發現 {len(late_rows)} 筆 PO 排在 CRD 之後，已停止整批寫入 FCS_DAILY。"
                f"例：{examples}{suffix}"
            )

        Fcs_Dialy = apps.get_model("pki", "Fcs_Dialy")
        objects = []

        for index, row in write_check.iterrows():
            prod_date = self._value(row["date"])
            if hasattr(prod_date, "date") and not isinstance(prod_date, pd.Timestamp):
                prod_date = prod_date.date()
            elif isinstance(prod_date, pd.Timestamp):
                prod_date = prod_date.date()
            if prod_date is None:
                raise ValidationError(f"DAILY 第 {index + 1} 筆缺少排程日期。")

            group_text = str(self._value(row["班組"], "") or "").strip()
            style_text = str(self._value(row["款號"], "") or "").strip()
            buy_text = str(self._value(row["BUY"], "") or "").strip()
            season_text = str(self._value(row["季節"], "") or "").strip() or "PKI"
            mpo_text = str(self._value(row["MPO"], "") or "").strip()
            if not style_text:
                raise ValidationError(
                    f"DAILY 第 {index + 1} 筆的款號空白，停止寫入。"
                )
            customer_text = str(self._value(row.get("客戶"), "") or "").strip() or "PKI"
            if (
                len(group_text) > 10
                or len(style_text) > 30
                or len(buy_text) > 20
                or len(mpo_text) > 20
                or len(customer_text) > 3
            ):
                raise ValidationError(
                    f"DAILY 第 {index + 1} 筆的班組、款號、BUY、MPO 或客戶超出 Fcs_Dialy 欄位長度。"
                )

            # APS DAILY quantity 及目標數均保留原始小數。
            quantity = self._float_value(row["quantity"])
            fob_unit = self._float_value(row.get("FOBUNIT"))
            target_fob = quantity * fob_unit
            daily_target_qty = self._float_value(row.get("目標數", 0))
            sequence = self._int_value(
                row.get("_allocation_seq", index + 1)
            )
            pocrd_date = self._value(row.get("最新交期"))
            crd_month = pocrd_date.strftime("%Y%m") if pocrd_date else ""

            pmon_value = str(
                self._value(row.get("交期年月"), "") or ""
            ).strip()
            if not pmon_value:
                pmon_value = prod_date.strftime("%Y%m")

            objects.append(Fcs_Dialy(
                fty_text=factory,
                group_text=group_text,
                style_text=style_text,
                Similar_text=str(self._value(row.get("同款"), "") or "").strip(),
                buy_text=buy_text,
                customer_text=customer_text,
                season_text=season_text,
                prod_date=prod_date,
                mpo_text=mpo_text,
                sequence=sequence,
                order_id=str(self._value(row.get("order_id"), "") or ""),
                qty_int=quantity,
                dailyqty_int=daily_target_qty,
                aps_qty_int=self._int_value(row.get("已排數量")),
                capacity_per_hour=self._float_value(row.get("capacity_per_hour")),
                efficiency=self._float_value(row.get("效率")),
                pcs=self._float_value(row.get("件數")),
                pmon_str=pmon_value[:6],
                package_text=str(self._value(row.get("配套期"), "") or "").strip()[:50],
                pocrd_date=pocrd_date,
                standard_arrival_date=self._value(row.get("標准到廠期")),
                expected_arrival_date=str(
                    self._value(row.get("預計到廠期"), "") or ""
                )[:50],
                unplanned_fob=self._nullable_float_value(row.get("未排FOB")),
                target_fob=target_fob,
                fob_float=fob_unit,
                fobamt_float=self._float_value(row.get("訂單FOB")),
                crd_month=crd_month,
                hours_used=self._float_value(row.get("hours_used")),
                switch_time=self._float_value(row.get("switch_time")),
                is_switch_record=bool(self._value(row.get("is_switch_record"), False)),
                switch_type=(
                    str(self._value(row.get("switch_type"), "") or "").strip().upper()
                    if bool(self._value(row.get("is_switch_record"), False)) else ""
                ),
                locked_bool=False,
            ))

        # 先鎖定舊資料，再刪除本次工廠/季別的未鎖定排程並批次新增。
        with transaction.atomic():
            # 本次寫入會把空季節統一存成 PKI；清理舊資料時也必須包含
            # 歷史空季節與 PKI，否則舊的空白 FCS_DAILY 會殘留在資料庫。
            write_seasons = list(seasons) + ["PKI", ""]
            old_qs = Fcs_Dialy.objects.select_for_update().filter(
                fty_text=factory,
                season_text__in=write_seasons,
            )
            if old_qs.filter(locked_bool=True).exists():
                raise ValidationError(
                    "寫入前發現 DAILY LOCK 記錄；資料未修改，請先完成 LOCK 合併處理。"
                )
            deleted_count, _ = old_qs.filter(locked_bool=False).delete()
            Fcs_Dialy.objects.bulk_create(objects, batch_size=1000)

        return {
            "factory": factory,
            "seasons": seasons,
            "deleted_rows": deleted_count,
            "created_rows": len(objects),
            "written_qty": sum(obj.qty_int for obj in objects),
        }
