# BASESTYLE 前向時間切分驗證方法

- 日期：2026-11-09
- 命令：`python manage.py validate_dailyfob_basestyle_temporal`
- 狀態：程式已提交；尚待在使用者 Django／MySQL 環境執行。
- 資料操作：只讀，不修改 PKI 原始資料。

## 1. 驗證目的

V3.1 使用 Leave-One-STYLE-Out；雖然每次預測排除了目標 STYLE 本身，但家族內的其他款式可能在目標款式之後才生產。這不是嚴格的真實時間預測情境。

本命令改為逐款式前向驗證：每個目標款式的預測基準，只能使用該款在相同 FACTORY + GROUP 首次生產日期之前，已經發生的生產紀錄。

## 2. 目標款式及歷史資料

- 目標款式：每個 FACTORY + GROUP + FTYSTYLE 曲線首次生產日期在 2025-01-01 或之後的款式。
- 歷史參考款式：查詢所有可用的正數 QTY 生產歷史，而不只讀取 2025 年之後資料。這樣較早款式的學習日序不會因分析範圍截斷而重新從 2025 年開始計算。
- 款式鍵：`DialyFob.ftystyle_text`。
- 生產日期日粒度：FACTORY + GROUP + FTYSTYLE + PROD_DATE。
- Learning day：每個 FACTORY + GROUP + FTYSTYLE 的正數 QTY 生產日期順序；不計日曆休息日。
- IE：只使用 WIE > 0 且 HOURS > 0 的來源列，按 `SUM(QTY × WIE) / SUM(HOURS) × 100` 計算。
- 目標款式各學習階段至少要有 3 個有效 IE 生產日。

## 3. 每個目標款式的時間截止規則

對目標曲線定義：

`CUTOFF_DATE = 該 FACTORY + GROUP + FTYSTYLE 的首次生產日期`

對家族及 GROUP 的每一個歷史參考款式：

- 只納入 `PROD_DATE < CUTOFF_DATE` 的生產日期。
- CUTOFF_DATE 當天及之後的資料全部排除。
- Learning day 只按截止日之前可觀察到的正數 QTY 生產日期累計。
- 參考款式在某個 learning stage 至少有 3 個有效 IE 生產日，才可用於該階段的預測。

程式會檢查每筆預測的家族參考資料及 GROUP 參考資料之最大日期均嚴格早於目標款首次生產日，並輸出 `NO_LOOKAHEAD_CHECK=PASS`。

## 4. BASESTYLE 家族

- 依 `DialyFob.ftystyle_text -> Style_fty.style_text` 取得款式特徵。
- 沿用最新有效 Season 規則：兩位數年份優先，其次 HO > FA > SU > SP；TBA／空白分類不納入。
- 使用 BASESTYLE 及 CUSTOMER 一起定義家族，避免相同 BASESTYLE 文字跨不同 CUSTOMER 傳遞 IE。
- 只在同 FACTORY、同 GROUP、同 BASESTYLE、同 CUSTOMER 內找參考款式。
- 家族至少需要 2 個符合歷史截止及有效 IE 條件的其他款式。

注意：Style_fty 沒有可用的歷史版本／審計時間，因此程式使用目前主檔的最新有效 Season 特徵。生產 IE 歷史已嚴格按目標日期截斷，但無法重建主檔當年實際可見版本。這是本次時間驗證仍需揭露的主檔時間資訊限制。

## 5. GROUP 基準

- 同 FACTORY + GROUP + LEARNING_STAGE。
- 參考款式不限 BASESTYLE 家族。
- 僅使用在目標款首次生產日期之前已有足夠有效 IE 生產日的款式。
- 至少 5 個其他歷史款式才產生 GROUP 基準預測。
- 目標款自身不會進入任何參考集合。

## 6. 指標

- FAMILY MAE：家族預測的平均絕對 IE 誤差。
- GROUP BASELINE MAE：完整歷史 GROUP 基準預測的平均絕對 IE 誤差。
- MAE 改善 pp：GROUP MAE - FAMILY MAE；正數表示家族方法較準。
- STYLE-balanced MAE：先對每個 FACTORY + TARGET_STYLE 平均，再對款式群集等權平均。
- 95% CI：對 FACTORY + TARGET_STYLE 群集進行 1,000 次 Bootstrap；同一款式跨 GROUP 及學習階段的觀察會一起抽樣。
- 信賴區間跨過 0 時，不判定家族方法有明確改善。

## 7. 輸出檔

1. `reports/dailyfob_basestyle_temporal_predictions.csv`
   - 每個預測樣本、目標首次生產日期、實際 IE、家族預測、GROUP 預測、兩種歷史參考日期及無未來資料檢查。
2. `reports/dailyfob_basestyle_temporal_summary.csv`
   - ALL、學習階段、目標款首次生產季度的 MAE、STYLE-balanced MAE 及 Bootstrap 95% CI。
3. `reports/dailyfob_basestyle_temporal_coverage.csv`
   - 各季度／學習階段覆蓋率、未達參考款式數門檻的排除數及資料來源稽核。

## 8. 執行方式

```bash
python manage.py validate_dailyfob_basestyle_temporal
```

預設門檻：
- 家族歷史參考款式：至少 2 個。
- GROUP 歷史參考款式：至少 5 個。
- 每個參考款式／學習階段：至少 3 個有效 IE 生產日。
- Bootstrap：1,000 次。

可用參數：
- `--min-family-peers`
- `--min-group-peers`
- `--bootstrap-iterations`
- `--random-seed`

## 9. 判斷原則

BASESTYLE 只有在以下條件大致成立時，才可從候選特徵升級為正式預測特徵：

1. 時間切分後仍有足夠的目標款式與家族覆蓋率。
2. 主要初期階段 D01-03、D04-10 的 STYLE-balanced MAE 有改善。
3. 95% CI 不跨過 0，或在多個時間季度呈現穩定方向。
4. 改善不是只由單一季度或少數家族造成。
5. 所有預測都通過無未來資料檢查。

即使通過，BASESTYLE 仍是模型輸入特徵，不應直接把家族中位數當作所有新款的最終 IE 預測值。
