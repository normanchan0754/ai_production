from __future__ import annotations

import pandas as pd
from django.apps import apps
from django.core.exceptions import ValidationError

from .models import POUNPLAN, ProductionLineStyle, StyleSchedulingSetting
from .poaps_common import (
    get_style_available_date,
    get_working_calendar,
    load_line_settings,
    load_line_history_state,
)


class POAPSAdapter:
    """
    將 Django POAPS 資料轉成 poplanaps.APS() 的 DataFrame 輸入。
    第一階段固定 FCSAPS=False，不讀取或寫入 Excel。
    """

    ORDER_COLUMNS = [
        "款號", "BUY", "客戶", "季節", "交期年月", "最新交期",
        "未排件数", "目標數", "天數", "效率", "件數", "已排數量",
        "工廠", "MPO", "同款", "標准到廠期", "預計到廠期",
        "未排FOB", "訂單FOB", "FOBUNIT", "下單日", "訂單號",
    ]

    LINE_COLUMNS = [
        "line_name", "workers", "style", "style_available_date",
        "capacity_per_hour", "capacity_per_day", "capacity_per_dayOT",
        "IE", "ie_rate", "LINE_PRIORITY", "switch_time",
        "STYLE_IMPORTANCE", "grace_period", "IS_CAPACITY_PRIORITY",
        "IS_ASCENDING", "LINE_STYLE_LOCK", "optimize",
    ]

    def __init__(self, aps_file):
        self.aps_file = aps_file
        self.factory = (aps_file.fty_text or "").strip()
        self.seasons = [
            value.strip()
            for value in (aps_file.season_text or "").split(",")
            if value.strip()
        ]

    def _validate_config(self):
        if not self.factory:
            raise ValidationError("APS FILE 尚未設定工廠。")
        if not self.seasons:
            raise ValidationError("APS FILE 尚未設定季別。")
        if not self.aps_file.planstart_date:
            raise ValidationError("APS FILE 缺少開始排程日期。")
        if not self.aps_file.planend_date:
            raise ValidationError("APS FILE 缺少結束排程日期。")
        if self.aps_file.planend_date < self.aps_file.planstart_date:
            raise ValidationError("APS FILE 結束日期不可早於開始日期。")

    def build_orders(self):
        """POUNPLAN -> APS PO PLAN DataFrame，按訂單 KEY 合併。"""
        qs = POUNPLAN.objects.filter(
            fty_text=self.factory,
            season_text__in=self.seasons,
            unplanqty_int__gt=0,
        ).order_by("pocrd_date", "style_text", "buy_text", "mpo_text")

        rows = list(qs.values(
            "style_text", "buy_text", "customer_text", "season_text",
            "crdmon_text", "pocrd_date", "unplanqty_int",
            "lt_text", "ierate_float", "poqty_int", "planqty_int",
            "fty_text", "mpo_text", "Similar_text", "Material_date",
            "MaterialPO_date", "upplanamt_float", "fobamt_float",
            "fob_float", "buy_date",
        ))

        if not rows:
            raise ValidationError(
                f"POUNPLAN 找不到工廠 {self.factory}、季別 {', '.join(self.seasons)} 的未排訂單。"
            )

        df = pd.DataFrame.from_records(rows)

        # 標準化 KEY 欄位
        df["工廠"] = df["fty_text"].fillna("").astype(str).str.strip()
        df["MPO"] = df["mpo_text"].fillna("").astype(str).str.strip()
        df["style_text"] = df["style_text"].fillna("").astype(str).str.strip()
        df["season_text"] = df["season_text"].fillna("").astype(str).str.strip()

        if df["工廠"].eq("").any() or df["MPO"].eq("").any():
            raise ValidationError("POUNPLAN 存在工廠或 MPO 空白的資料，已停止排程。")

        df["_貨期KEY"] = (
            pd.to_datetime(df["pocrd_date"], errors="coerce")
            .dt.strftime("%Y%m%d").fillna("")
        )

        # KEY：工廠 + MPO + 最新交期 + 款號 + 季節 + BUY
        key_columns = [
            "工廠", "MPO", "_貨期KEY", "style_text", "season_text", "buy_text"
        ]

        # 其他描述欄位必須一致；下單日及預計到廠期忽略
        check_columns = [
            "customer_text", "crdmon_text", "Similar_text", "Material_date",
        ]

        grouped = df.groupby(key_columns, dropna=False, sort=False)

        for column in check_columns:
            inconsistent = grouped[column].nunique(dropna=False)
            inconsistent = inconsistent[inconsistent > 1]
            if not inconsistent.empty:
                examples = [
                    " | ".join(str(value) for value in key)
                    for key in inconsistent.index[:10]
                ]
                raise ValidationError(
                    f"POUNPLAN 同一訂單 KEY 的欄位「{column}」內容不一致："
                    + ", ".join(examples)
                )

        # 數量及金額欄位加總
        sum_columns = [
            "unplanqty_int", "poqty_int", "planqty_int",
            "upplanamt_float", "fobamt_float",
        ]
        for column in sum_columns:
            df[column] = pd.to_numeric(
                df[column], errors="coerce"
            ).fillna(0)

        agg_rules = {column: "sum" for column in sum_columns}
        for column in df.columns:
            if column not in key_columns and column not in agg_rules:
                agg_rules[column] = "first"

        df = grouped.agg(agg_rules).reset_index()

        # FOBUNIT = 合併後訂單 FOB / 合併後訂單件數
        denominator = df["poqty_int"].where(df["poqty_int"] != 0)
        df["fob_float"] = (
            df["fobamt_float"].div(denominator).fillna(0)
        )

        # 建立唯一訂單號
        df["訂單號"] = (
            df["工廠"] + "|" + df["MPO"] + "|"
            + df["_貨期KEY"] + "|" + df["style_text"] + "|"
            + df["season_text"] + "|"
            + df["buy_text"].fillna("").astype(str).str.strip()
        )

        df = df.rename(columns={
            "style_text": "款號",
            "buy_text": "BUY",
            "customer_text": "客戶",
            "season_text": "季節",
            "crdmon_text": "交期年月",
            "pocrd_date": "最新交期",
            "unplanqty_int": "未排件数",
            "lt_text": "天數",
            "ierate_float": "效率",
            "poqty_int": "件數",
            "planqty_int": "已排數量",
            "Similar_text": "同款",
            "Material_date": "標准到廠期",
            "MaterialPO_date": "預計到廠期",
            "upplanamt_float": "未排FOB",
            "fobamt_float": "訂單FOB",
            "fob_float": "FOBUNIT",
            "buy_date": "下單日",
        })

        df["款號"] = df["款號"].fillna("").astype(str).str.strip()
        df["同款"] = df["同款"].fillna("").astype(str).str.strip()
        df["未排件数"] = pd.to_numeric(
            df["未排件数"], errors="coerce"
        ).fillna(0).astype(int)

        if df["同款"].eq("").any():
            raise ValidationError(
                "POUNPLAN 有空白 Similar_text，無法送入 APS。"
            )

        return df.reindex(columns=self.ORDER_COLUMNS).copy()

    def build_lines(self):
        """LINE_STYLE + StyleSchedulingSetting -> APS capacities DataFrame。"""
        line_rows = list(
            ProductionLineStyle.objects.filter(fty_text=self.factory)
            .order_by("LINE_PRIORITY", "line_name", "id")
            .values(
                "line_name", "workers", "Similar_text", "style_available_date",
                "capacity_per_hour", "capacity_per_day", "capacity_per_dayOT",
                "ie_rate", "LINE_PRIORITY", "switch_time", "optimize",
            )
        )

        if not line_rows:
            raise ValidationError(f"工廠 {self.factory} 沒有 LINE_STYLE 產能設定。")

        # 每條 GROUP/LINE 透過共用函數讀取並驗證正式 LINE_STYLE 設定。
        line_settings = {}
        for line_name in dict.fromkeys(
            str(row["line_name"] or "").strip() for row in line_rows
        ):
            line_settings[line_name] = load_line_settings(
                factory=self.factory,
                line_name=line_name,
            )

        similar_values = {
            str(row["Similar_text"] or "").strip()
            for row in line_rows
            if str(row["Similar_text"] or "").strip()
        }
        settings = {
            row.Similar_text: row
            for row in StyleSchedulingSetting.objects.filter(
                fty_text=self.factory,
                Similar_text__in=similar_values,
            )
        }

        output = []
        for row in line_rows:
            similar = str(row["Similar_text"] or "").strip()
            if not similar:
                raise ValidationError(
                    f"LINE_STYLE {row['line_name']} 存在空白 Similar_text，已停止排程。"
                )

            setting = settings.get(similar)
            line_setting = line_settings.get(
                str(row["line_name"] or "").strip(), {}
            ).get(similar)
            if not line_setting:
                raise ValidationError(
                    f"LINE_STYLE {row['line_name']} 找不到款式 {similar} 的共用設定。"
                )

            output.append({
                "line_name": str(row["line_name"] or "").strip(),
                "workers": int(row["workers"] or 0),
                "style": similar,
                "style_available_date": get_style_available_date(
                    similar=similar,
                    line_settings=line_settings[str(row["line_name"] or "").strip()],
                ),
                "capacity_per_hour": line_setting["capacity_per_hour"],
                "capacity_per_day": int(row["capacity_per_day"] or 0),
                "capacity_per_dayOT": int(row["capacity_per_dayOT"] or 0),
                "IE": float(setting.IE) if setting and setting.IE is not None else 0.0,
                "ie_rate": float(row["ie_rate"] or 0),
                "LINE_PRIORITY": int(row["LINE_PRIORITY"] or 0),
                "switch_time": line_setting["switch_time"],
                "STYLE_IMPORTANCE": int(setting.STYLE_IMPORTANCE) if setting else 0,
                "grace_period": int(setting.grace_period) if setting else 0,
                "IS_CAPACITY_PRIORITY": bool(setting.IS_CAPACITY_PRIORITY) if setting else False,
                "IS_ASCENDING": bool(setting.IS_ASCENDING) if setting else False,
                "LINE_STYLE_LOCK": bool(setting.locked_bool) if setting else False,
                "optimize": bool(row["optimize"]),
            })

        df = pd.DataFrame(output).reindex(columns=self.LINE_COLUMNS)
        if df["line_name"].eq("").any():
            raise ValidationError("LINE_STYLE 存在空白 GROUP/LINE_NAME。")
        if (pd.to_numeric(df["capacity_per_hour"], errors="coerce").fillna(0) <= 0).any():
            invalid = df.loc[
                pd.to_numeric(df["capacity_per_hour"], errors="coerce").fillna(0) <= 0,
                ["line_name", "style"],
            ].drop_duplicates().head(10)
            raise ValidationError(
                "以下 LINE_STYLE 的每小時產能必須大於 0：" +
                ", ".join(f"{r.line_name}/{r.style}" for r in invalid.itertuples())
            )
        return df

    def build_fcs_context(self):
        """
        讀取目前 Fcs_Dialy，供 POAPS Service 計算兩層 LOCK。
        此資料不會作為 FCSAPS 傳入 APS Engine。
        """
        Fcs_Dialy = apps.get_model("pki", "Fcs_Dialy")
        rows = list(
            Fcs_Dialy.objects.filter(
                fty_text=self.factory,
                season_text__in=self.seasons,
            ).order_by("group_text", "prod_date", "sequence", "id").values(
                "id", "fty_text", "group_text", "style_text", "Similar_text",
                "buy_text", "mpo_text", "season_text", "prod_date",
                "sequence", "qty_int", "order_id", "quantity_int",
                "aps_qty_int", "hours_used", "switch_time", "locked_bool",
            )
        )
        df = pd.DataFrame.from_records(rows)
        if df.empty:
            return df

        setting_locks = dict(
            StyleSchedulingSetting.objects.filter(fty_text=self.factory)
            .values_list("Similar_text", "locked_bool")
        )
        df["line_style_locked_bool"] = (
            df["Similar_text"].fillna("").astype(str).str.strip()
            .map(setting_locks).fillna(False).astype(bool)
        )
        return df

    def build_calendar(self):
        """使用共用函數取得 APS 排程期間的工作日曆及每日工時。"""
        return get_working_calendar(
            start_date=self.aps_file.planstart_date,
            end_date=self.aps_file.planend_date,
            aps_file=self.aps_file,
        )

    def build_holidays(self):
        """回傳 APS 排程期間內的全域假期，供 NumPy 工作日計算使用。"""
        calendar = self.build_calendar()
        return [
            value.isoformat()
            for value in sorted(calendar["holidays"])
        ]

    def build_engine_kwargs(self):
        """產生可直接傳給 poplanaps.APS(**kwargs) 的參數。"""
        self._validate_config()
        calendar = self.build_calendar()

        end_date = self.aps_file.planend_date
        pocrd_last_date = self.aps_file.pocrd_last_date or end_date
        buydate_last_date = self.aps_file.buydate_last_date or end_date

        print(
            "[APS DATE CONFIG]",
            f"planend_date={end_date}",
            f"pocrd_last_date={pocrd_last_date}",
            f"buydate_last_date={buydate_last_date}",
            sep="\\n",
        )

        lines = self.build_lines()
        history_styles = {}
        initial_current_styles = {}
        for line_name in lines["line_name"].dropna().astype(str).str.strip().unique():
            state = load_line_history_state(
                factory=self.factory,
                group=line_name,
                before_date=self.aps_file.planstart_date,
            )
            history_styles[line_name] = state["history_styles"]
            initial_current_styles[line_name] = state["current_style"]

        return {
            "ORDERS": self.build_orders(),
            "LINES": lines,
            "HISTORY_STYLES": history_styles,
            "INITIAL_CURRENT_STYLES": initial_current_styles,
            "ONLY_STYLE": (self.aps_file.only_style_text or "").strip(),
            "RETURN_DATAFRAME": True,
            "START_DATE": pd.Timestamp(self.aps_file.planstart_date),
            "END_DATE": pd.Timestamp(end_date),
            "MAX_BATCH_SIZE": max(1, int(self.aps_file.minqty_int or 1)),
            "POCRD_LAST_DATE": pd.Timestamp(pocrd_last_date),
            "BUYDATE_LAST_DATE": pd.Timestamp(buydate_last_date),
            "PRE_LEADTIME": int(self.aps_file.pre_leadtime_int or 0),
            "HOURS_PER_DAY": calendar["daily_hours"],
            "IS_ASCENDING": bool(self.aps_file.ascending_int),
            "MATERIAL_PRIORITY": int(self.aps_file.material_priority_int or 0),
            "LINES_PRIORITY": 1,  # 一般款式固定按 LINE_PRIORITY（款序優先）選線
            "PRI_CRD_DAY": int(self.aps_file.priority_crd_int or 0),
            "OPTIMIZE": int(bool(self.aps_file.optimize_bool)),
            "HOLIDAYS": [value.isoformat() for value in sorted(calendar["holidays"])],
            "FCSAPS": pd.DataFrame(),
        }
