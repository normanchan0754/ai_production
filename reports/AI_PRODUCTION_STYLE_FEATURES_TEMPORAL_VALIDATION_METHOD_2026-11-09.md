# CUSTOMER／STYLE TYPE／BASESTYLE 前向時間驗證方法

- 日期：2026-11-09
- 命令：`python manage.py validate_dailyfob_style_features_temporal`
- 目標：在相同時間外測試樣本上，逐層比較客戶、款式類別及 BASESTYLE 能否改善新款 IE 預測。
- 資料操作：只讀，不修改 PKI 原始生產資料。

## 1. 四個巢狀模型

所有模型在完全相同的目標預測列上評分。高階模型若沒有足夠歷史同類款式，退回上一層，避免因樣本覆蓋率不同而只比較各自容易預測的樣本。

| 模型 | 使用的歷史參考集合 | 最低其他款式數 | 不足時 |
|---|---|---:|---|
| M0 GROUP | 同 FACTORY + GROUP + LEARNING_STAGE 的全部過去款式 | 5 | 不產生該筆預測 |
| M1 GROUP + CUSTOMER | 同 GROUP 且 CUSTOMER 相同 | 3 | 退回 M0 |
| M2 GROUP + CUSTOMER + STYLE TYPE | 同 GROUP、CUSTOMER、Style_fty STYLE TYPE 相同 | 3 | 退回 M1 |
| M3 GROUP + CUSTOMER + STYLE TYPE + BASESTYLE | 同 GROUP、CUSTOMER、STYLE TYPE、BASESTYLE 都相同 | 2 | 退回 M2 |

每一層的預測值是符合條件之歷史款式 IE 的中位數。這是可解釋的同類款式基準比較，不是最終機器學習模型。

## 2. 同一批樣本比較

- 先以 M0 GROUP 基準決定合資格目標列。
- M1、M2、M3 都在同一批列上產生預測。
- M1／M2／M3 若找不到足夠同類款式，採用上一層預測。
- 輸出每一層的直接特徵使用次數、使用率及參考款式數。
- 因此可分別判斷「準確度是否改善」及「特徵是否有足夠覆蓋率」。

## 3. 時間切分規則

目標款式單位：FACTORY + GROUP + FTYSTYLE。

- 目標曲線首次生產日期在 2025-01-01 或之後。
- 讀取全歷史正數 QTY 生產資料，保留舊款完整 learning-day 序列。
- 每個目標的截止日期為該曲線首次生產日期。
- 所有 GROUP、CUSTOMER、STYLE TYPE、BASESTYLE 參考款式的 IE，只能使用 `PROD_DATE < TARGET_FIRST_PROD_DATE`。
- 截止日當天及之後的生產資料不得進入預測參考。
- 目標款各學習階段的實際 IE，只用作回測評分。
- 每個目標階段及歷史參考款式階段，至少要有 3 個有效 IE 生產日。

程式以 GROUP 參考集合的最新日期作防護檢查。因 CUSTOMER／STYLE TYPE／BASESTYLE 集合都是 GROUP 參考集合的子集，所以同樣受嚴格日期截止限制。

## 4. 特徵來源及口徑

特徵來自 `Style_fty`，按已核准規則：
- 以 `DialyFob.ftystyle_text` 對應 `Style_fty.style_text`。
- 不使用 `Style_fty.factoryname_text` 作關聯條件。
- CUSTOMER 取 `customer_text`。
- 款式類別取 `style_type_text`，本次不使用 `Style_fty_ERP` 的 ERP 主分類。
- CUSTOMER 與 STYLE TYPE 必須取自同一個所選 Style_fty 最新有效 Season 記錄。
- Season 優先順序：年份較新優先；同年份 HO > FA > SU > SP。
- TBA／空白類別不作有效分類；若最新 Season 未定，回退至前一個有資訊的 Season。
- 同一最新 Season 有互相衝突資料時，不任意選一列，該 STYLE 的主檔特徵不供模型使用。

BASESTYLE 使用正規化後的完整欄位值作精確相等比對，不自行拆分或猜測縮寫。

**主檔時間限制：** Style_fty 沒有可用的歷史版本／有效日期。因此本次時間切分能嚴格截斷生產 IE 歷史，但 CUSTOMER、STYLE TYPE、BASESTYLE 使用目前最新有效主檔資訊，並非真正 as-of-date 歷史版本。報告必須保留此限制。

## 5. IE 與 Learning Stage

- 來源：`pki.DialyFob`。
- 款式鍵：`ftystyle_text`。
- 日彙總粒度：FACTORY + GROUP + FTYSTYLE + PROD_DATE。
- learning day：該曲線正數 QTY 生產日期的序號，不是日曆日。
- IE：`SUM(QTY × WIE) / SUM(HOURS) × 100`。
- 只有 WIE > 0 且 HOURS > 0 的來源列參與 IE 分子及人工時。
- 階段：D01-03、D04-10、D11-20、D21+。

## 6. 指標

- MAE：模型預測 IE 的平均絕對誤差，單位 pp，越低越好。
- MAE improvement vs GROUP：GROUP baseline MAE - 該模型 MAE，正數表示改善。
- STYLE-balanced MAE：先在每個 TARGET_STYLE 內平均，再讓每個 STYLE 等權。
- Bootstrap 95% CI：以 TARGET_STYLE 為群集，1,000 次重抽樣；同款在不同 GROUP／學習階段的樣本一起抽樣。
- 信賴區間跨過 0，代表目前不能確認該特徵層帶來改善。
- Direct feature use：該模型真的有足夠的同特徵歷史 peers、而非退回上一層的目標列比例。

## 7. 輸出檔

1. `reports/dailyfob_style_features_temporal_predictions.csv`
   - 每個目標的四層預測、誤差、各層直接 peer 數及 fallback 來源。
2. `reports/dailyfob_style_features_temporal_summary.csv`
   - 各模型在 ALL、學習階段及目標首產季度的 MAE、STYLE-balanced MAE、改善幅度及 95% CI。
3. `reports/dailyfob_style_features_temporal_coverage.csv`
   - 各階段及季度的目標數、特徵直接覆蓋數、排除原因和來源稽核。

## 8. 執行

```bash
python manage.py validate_dailyfob_style_features_temporal
```

預設最低 peers：GROUP 5、CUSTOMER 3、CATEGORY 3、BASESTYLE 2；Bootstrap 1,000 次。

可調整參數：
- `--min-group-peers`
- `--min-customer-peers`
- `--min-category-peers`
- `--min-basestyle-peers`
- `--bootstrap-iterations`
- `--random-seed`

## 9. 決策方式

- 若 M1 的 STYLE-balanced MAE 優於 M0，且 95% CI 高於 0，支持 CUSTOMER 有額外預測價值。
- 若 M2 再優於 M1，支持 STYLE TYPE 提供額外資訊。
- 若 M3 再優於 M2，支持 BASESTYLE 在已有 CUSTOMER、STYLE TYPE 後仍有額外價值。
- 同時必須看 direct feature use；極低覆蓋率的特徵不應作全體新款預測的必要條件。
- 若高階模型常常 fallback，其實際部署效果應按包含 fallback 的整體誤差判斷，不能只看有直接匹配的子集。

本命令是前向時間的特徵增量基準比較。完成後再決定是否訓練更複雜的回歸／分層模型。
