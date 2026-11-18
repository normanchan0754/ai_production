from __future__ import annotations

import pandas as pd
from django.core.exceptions import ValidationError

from . import poplanaps
from .poaps_adapter import POAPSAdapter


class POAPSRunner:
    """
    NEW POAPS APS 執行入口。

    第一階段只負責 Preview：
    - 從 POAPSAdapter 取得 APS 輸入及目前 FCS Context。
    - 固定 FCSAPS OFF。
    - 呼叫原有 APS Engine。
    - 回傳 DAILY DataFrame 及 FCS 核對資料。
    - 不修改或寫入任何資料庫資料。
    """

    def __init__(self, aps_file):
        self.aps_file = aps_file
        self.adapter = POAPSAdapter(aps_file)


    @staticmethod
    def _largest_remainder(values):
        """
        將 DAILY quantity 轉成整數：
        - 每筆先取 floor
        - 按小數餘數由大至小分配剩餘整數
        - 全體整數總和等於 round(原始總數)
        - 同餘數按原始列順序，確保結果穩定
        """
        numeric = pd.to_numeric(values, errors="coerce").fillna(0).astype(float)
        if (numeric < -1e-9).any():
            raise ValidationError("DAILY quantity 出現負數，不能轉換成 FCS DAILY 整數數量。")

        numeric = numeric.clip(lower=0)
        floors = numeric.map(lambda value: int(value // 1)).astype("int64")
        target_total = int(round(float(numeric.sum())))
        remainder_count = target_total - int(floors.sum())

        if remainder_count > 0:
            fractions = numeric - floors
            order = fractions.sort_values(ascending=False, kind="stable").index
            floors.loc[order[:remainder_count]] += 1

        return floors.astype("int64")

    @classmethod
    def prepare_daily_for_write(cls, daily_df):
        """
        產生 FCS DAILY 整數數量欄位。
        正常款式、BLANK、SWITCH 一律按 APS quantity 轉換，不排除任何記錄。
        """
        required = {"quantity", "date", "班組", "款號"}
        missing = sorted(required - set(daily_df.columns))
        if missing:
            raise ValidationError(
                "DAILY 缺少必要欄位，不能準備寫入 FCS DAILY：" + ", ".join(missing)
            )

        prepared = daily_df.copy().reset_index(drop=True)
        prepared["quantity_int"] = cls._largest_remainder(prepared["quantity"])
        prepared["aps_qty_int"] = prepared["quantity_int"]

        # 寫入前的數量核對；BLANK / SWITCH 也包含在總數內。
        original_total = float(
            pd.to_numeric(prepared["quantity"], errors="coerce").fillna(0).sum()
        )
        integer_total = int(prepared["quantity_int"].sum())
        if integer_total != int(round(original_total)):
            raise ValidationError("DAILY 整數數量轉換後總數核對失敗。")

        return prepared

    def preview(self):
        """執行一次 APS Preview，回傳結果及目前 FCS 資料。"""
        engine_kwargs = self.adapter.build_engine_kwargs()
        fcs_context = self.adapter.build_fcs_context()

        # 第一階段固定不使用舊 FCSAPS 機制。
        engine_kwargs["FCSAPS"] = pd.DataFrame()
        engine_kwargs["RETURN_DATAFRAME"] = True

        daily_df = poplanaps.APS(**engine_kwargs)

        if not isinstance(daily_df, pd.DataFrame):
            raise ValidationError(
                "APS Engine 沒有回傳 DAILY DataFrame，Preview 已停止。"
            )

        daily_df = daily_df.copy().reset_index(drop=True)
        daily_df = self.prepare_daily_for_write(daily_df)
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
