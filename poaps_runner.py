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
