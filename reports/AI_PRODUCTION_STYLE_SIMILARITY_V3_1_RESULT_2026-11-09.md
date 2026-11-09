# AI Production：BASESTYLE / SIMILAR V3.1 驗證結果

- 日期：2026-11-09
- Repository：`normanchan0754/ai_production`
- 命令：`validate_dailyfob_style_similarity_v3_1`
- 本報告基於 GitHub 上的 V3.1 三份輸出 CSV。
- 資料庫操作：只讀；沒有修改 PKI 原始資料。

---

## 1. 驗證目的與方法

本次 V3.1 修正兩個重點：

1. GROUP 基準改用同 FACTORY、同 GROUP、同 LEARNING_STAGE 的全部合資格 STYLE，不再局限於曾出現在 BASESTYLE／SIMILAR 配對中的款式。
2. 以 STYLE 為群集單位進行 1,000 次 Bootstrap，估計配對 MAE 改善的 95% 信賴區間。

### 1.1 資料及樣本規則

- 來源：`pki.DialyFob`
- 日期：`prod_date >= 2025-01-01`
- 數量：`qty_int > 0`
- 款式鍵：`DialyFob.ftystyle_text`，與 V1 家族配對資料一致。
- 每條曲線：FACTORY + GROUP + FTYSTYLE + PROD_DATE。
- 學習日序：每個 FACTORY + GROUP + FTYSTYLE，依正數 QTY 的生產日期排序。
- IE：`SUM(QTY × WIE) / SUM(HOURS) × 100`；只有 WIE > 0 且 HOURS > 0 的原始列納入 IE 分子及人工時。
- 每個 STYLE-STAGE 至少 3 個有效 IE 生產日。
- FAMILY 預測至少要有 2 個其他家族款式。
- GROUP 基準至少要有 5 個其他合資格款式。
- 排除 Customer 不一致的家族連結。
- 預測時排除目標 STYLE 本身（leave-one-style-out）。

### 1.2 兩種預測

**FAMILY：** 使用同 FACTORY、同 GROUP、同 LEARNING_STAGE、同家族中其他 STYLE 的 IE 中位數。

**GROUP_BASELINE：** 使用同 FACTORY、同 GROUP、同 LEARNING_STAGE 的完整合資格 STYLE 集合（排除目標 STYLE）之 IE 中位數。

因此，V3.1 的 GROUP 基準已不再只取家族配對樣本。

### 1.3 Bootstrap 解讀

- 對每個 TARGET_STYLE，先彙總該款式在不同 GROUP／學習階段的配對絕對誤差改善。
- 再以 TARGET_STYLE 為群集進行 1,000 次重抽樣。
- 95% CI 對應 **STYLE-balanced MAE improvement**，不是逐筆預測列加權的 MAE 改善。
- 正數代表 FAMILY 的誤差比 GROUP 基準低；若信賴區間跨過 0，不能確認改善方向。

---

## 2. BASESTYLE 結果

### 2.1 各學習階段

| 學習階段 | 預測列數 | 目標 STYLE 數 | Factory-GROUP-Family 數 | FAMILY MAE (pp) | GROUP MAE (pp) | 逐列 MAE 改善 (pp) | 改善率 | STYLE-balanced 改善 (pp) | 95% CI (pp) | 判斷 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| D01-03 | 185 | 163 | 31 | 10.5690 | 14.6184 | +4.0494 | +27.70% | +4.0146 | +2.2313 至 +6.0539 | 有改善支持 |
| D04-10 | 55 | 49 | 12 | 8.5376 | 10.7779 | +2.2403 | +20.79% | +2.4709 | +0.3032 至 +4.5291 | 有改善支持 |
| D11-20 | 8 | 8 | 2 | 7.1939 | 17.4821 | +10.2882 | +58.85% | +10.2882 | -0.7814 至 +20.4282 | 樣本不足／不確定 |
| D21+ | 4 | 4 | 1 | 4.9646 | 10.2991 | +5.3344 | +51.80% | +5.3344 | +2.5365 至 +8.1323 | 樣本極少，不作穩健結論 |
| ALL | 252 | 163 | 31 | 9.9295 | 13.8026 | +3.8730 | +28.06% | +3.6170 | +2.0676 至 +5.2617 | 有整體改善支持 |

### 2.2 解讀

1. **D01-03 是最重要結果。** 新款初期 IE 預測中，BASESTYLE 的 MAE 比完整 GROUP 基準低約 27.70%；STYLE-cluster 95% CI 全部高於 0。
2. **D04-10 也有改善支持。** MAE 改善約 20.79%，95% CI 下限為 +0.3032 pp，雖然較接近 0，仍未跨過 0。
3. D11-20 只有 8 個目標款式，CI 跨過 0，不能確認改善。
4. D21+ 只有 4 個目標款式、1 個 Factory-GROUP-Family 組合。即使 CI 為正，樣本太少，不應把它當成成熟期已獲充分驗證。
5. ALL 的 STYLE-balanced MAE 改善為 +3.6170 pp，95% CI 為 +2.0676 至 +5.2617 pp，支持 BASESTYLE 在本次回測樣本中的整體預測價值。

---

## 3. SIMILAR 結果

| 學習階段 | 預測列數 | 目標 STYLE 數 | Factory-GROUP-Family 數 | FAMILY MAE (pp) | GROUP MAE (pp) | 逐列 MAE 改善 (pp) | 改善率 | STYLE-balanced 改善 (pp) | 95% CI (pp) | 判斷 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| D01-03 | 45 | 33 | 14 | 24.5442 | 24.3289 | -0.2154 | -0.89% | +0.4417 | -5.5072 至 +5.9360 | 不確定 |
| D04-10 | 33 | 25 | 11 | 17.4474 | 19.5975 | +2.1501 | +10.97% | +4.4733 | -1.2475 至 +9.5903 | 不確定 |
| D11-20 | 18 | 12 | 6 | 12.1388 | 14.3917 | +2.2529 | +15.65% | +4.9697 | -2.9922 至 +12.2889 | 不確定 |
| D21+ | 6 | 3 | 2 | 9.6680 | 9.5741 | -0.0939 | -0.98% | -0.0939 | -6.2199 至 +4.4304 | 不確定 |
| ALL | 102 | 33 | 14 | 19.1839 | 20.1766 | +0.9927 | +4.92% | +1.8986 | -3.0742 至 +6.3824 | 不確定 |

### 3.1 解讀

- SIMILAR 的整體逐列 MAE 只有約 4.92% 改善。
- 但 STYLE-balanced 95% CI 由 -3.0742 至 +6.3824 pp，跨過 0。
- 各學習階段的信賴區間也全部跨過 0。
- SIMILAR 只有 33 個目標 STYLE，少於 BASESTYLE 的 163 個。
- 因此目前沒有足夠證據證明 SIMILAR 能穩定改善新款 IE 預測。

SIMILAR 暫不作為 IE 轉移特徵。

---

## 4. 資料覆蓋與品質摘要

V3.1 coverage 檔的 Audit 列：

| 指標 | 數量 |
|---|---:|
| DialyFob 原始查詢列數 | 37,910 |
| FACTORY-GROUP-FTYSTYLE-PROD_DATE 日彙總列 | 32,838 |
| 合資格 STYLE-STAGE 列 | 3,651 |
| 完整 GROUP-STAGE 基準鍵 | 296 |
| BASESTYLE family 數 | 97 |
| SIMILAR connected component 數 | 86 |
| Customer mismatch 排除配對 | 16 |
| 無有效家族參考值配對 | 52 |
| 無效 IE 原始列 | 101 |
| 總預測列數 | 354 |

預測列數拆分：
- BASESTYLE：252
- SIMILAR：102

完整 GROUP 基準的中位數參考款式數：
- BASESTYLE D01-03：43
- BASESTYLE D04-10：23
- BASESTYLE ALL：33
- SIMILAR ALL：17

這表示本次 GROUP 基準已明顯比舊 V3 的家族配對樣本基準完整。

### 4.1 Profile 二次核對：資料快照已確認

使用者於 2026-11-09 在相同 Django／MySQL 環境重新執行：

```bash
python manage.py profile_dailyfob_training_data
```

結果與 V3.1 Audit 的原始查詢列數完全一致，確認 V3.1 使用的是目前最新資料快照，而非程式重複讀取或基準資料筆數錯誤。

| Profile 項目 | 最新結果 |
|---|---:|
| 篩選條件 | prod_date >= 2025-01-01、qty_int > 0 |
| 排除零 QTY 記錄 | 7,261 |
| 日期範圍 | 2025-01-02 至 2026-11-06 |
| 正數 QTY 原始列數 | 37,910 |
| Factory 數 | 5 |
| GROUP 數 | 67 |
| STYLE 數（DialyFob.style_text） | 1,010 |
| 生產日期數 | 545 |
| 總 QTY | 3,119,839 |
| 總縫製工時 | 5,896,268.64 |
| 正數 QTY、零工時 | 100 |
| 正數 QTY、WIE <= 0 | 2 |
| 候選重複鍵 | 0 |
| 同一 Factory/GROUP/日期/STYLE 跨多個 MPO | 3,877 組 |
| Profile 顯示的 Aggregate efficiency | 60.74% |

V3.1 Audit 同時報告：
- DialyFob 原始查詢列數：37,910。
- 原始 IE 無效列：101。
- V3.1 的日彙總列：32,838。

100 列零工時與 2 列 WIE<=0 有 1 列重疊，因此無效 IE 列的聯集為 101，與 V3.1 Audit 相符。

**重要欄位口徑：**
- Profile 的 `STYLEs=1,010` 是以 `DialyFob.style_text` 統計的款式數。
- V3.1 家族比較使用 `DialyFob.ftystyle_text`，以對應 `Style_fty.style_text` 和 V1 家族關係。
- 兩個欄位的款式識別用途不同，數量不能直接互相比對。

**Aggregate efficiency 口徑提醒：** Profile 指令的 Aggregate efficiency 只要求 HOURS > 0，沒有再排除 WIE <= 0；V1／V3.1 IE 計算要求 WIE > 0 且 HOURS > 0。因此 Profile 的 60.74% 是資料概況指標，不應直接視為 V3.1 的有效 IE 樣本加權效率。

先前記錄的 23,033 列與本次 37,910 列，反映較早與目前不同的資料快照。現在已由同一環境重跑 Profile，確認 V3.1 的來源列數正確。
---

## 5. 決策

### 5.1 BASESTYLE

**決策：納入新款 IE 預測模型的核心候選特徵。**

原因：
- 初期 D01-03 有明確改善。
- D04-10 亦有改善支持。
- ALL 的 STYLE-balanced MAE 改善 95% CI 全部高於 0。
- 本次 GROUP 基準已使用完整合資格 GROUP-STAGE 款式集合，排除了舊 V3 基準偏窄的主要問題。

但不代表每一個 BASESTYLE 家族都能直接轉移 IE，也不代表可把 FAMILY 中位數當作最終預測值。正式模型仍應保留 GROUP 基準，將 BASESTYLE 家族估計作為一個輸入特徵／候選預測訊號，再由後續模型學習其權重或收縮程度。

### 5.2 SIMILAR

**決策：暫不納入 IE 轉移特徵。**

沒有任何階段取得不跨 0 的 95% CI，整體樣本也較少。可保留原始關聯資料作日後研究，但目前不讓它參與 IE 預測。

### 5.3 GROUP

**決策：保留完整 GROUP-STAGE 中位數作為基準能力。**

不直接套用之前 V3 GROUP 調整係數；此前 GROUP 能力模型的交叉驗證並未證明這些調整能改善 MAE。

---

## 6. 尚未完成的必要驗證

V3.1 是 STYLE 留出（leave-one-style-out）驗證，並非嚴格按時間先後的預測測試。歷史款式家族成員可能包含比目標款式更晚生產的款式。

下一步應進行 **時間切分驗證（time-based validation）**：

1. 按 Season／首次生產日期，把較早款式作為訓練參考款式，較晚款式作測試。
2. 對每個測試款式，只允許使用測試時點以前已存在的 BASESTYLE 家族歷史 IE。
3. 比較 BASESTYLE 與完整 GROUP 基準的 MAE。
4. 同樣按 STYLE 群集計算 95% CI。
5. 確認不同時間切分下改善方向是否一致。

只有時間切分仍能改善，BASESTYLE 才可由「核心候選特徵」升級為正式預測特徵。

---

## 7. V3.1 輸出檔

- `dailyfob_style_similarity_v3_1_predictions.csv`
- `dailyfob_style_similarity_v3_1_summary.csv`
- `dailyfob_style_similarity_v3_1_coverage.csv`

指標定義參見：
`docs/AI_PRODUCTION_METRICS_GUIDE.md`
