# AI Production：BASESTYLE 前向時間切分驗證結果

- 日期：2026-11-09
- 命令：`validate_dailyfob_basestyle_temporal`
- 方法文件：`AI_PRODUCTION_BASESTYLE_TEMPORAL_VALIDATION_METHOD_2026-11-09.md`
- 指標文件：`docs/AI_PRODUCTION_METRICS_GUIDE.md`
- 原始資料：`pki.DialyFob`，只讀。
- 結果檔：`dailyfob_basestyle_temporal_predictions.csv`、`dailyfob_basestyle_temporal_summary.csv`、`dailyfob_basestyle_temporal_coverage.csv`

---

## 1. 結論摘要

**嚴格時間切分後，BASESTYLE 尚未取得整體穩定改善的證據。**

- ALL：逐筆 MAE 改善 +1.4325 pp（+11.64%），但 STYLE-balanced MAE 改善只有 +0.4389 pp，95% CI 為 -0.8158 至 +1.6227 pp，跨過 0。
- D01-03：STYLE-balanced MAE 改善 +0.6140 pp，95% CI -0.6635 至 +1.9137 pp，沒有明確改善證據。
- D04-10：STYLE-balanced MAE 改善 +2.1885 pp，95% CI +0.0081 至 +4.2920 pp，只有邊緣性正向證據，樣本為 20 個 Factory-STYLE 群集。
- D11-20：只有 3 個預測群集，不能作穩健結論。
- D21+：沒有可比較預測。

因此，BASESTYLE 應**保留為條件式候選特徵**，目前不升級為所有新款都必須使用的正式核心預測特徵，也不可直接用家族中位數取代 GROUP 基準。

---

## 2. 無未來生產資料檢查

從 predictions CSV 逐筆核對：

| 檢查 | 結果 |
|---|---:|
| 預測列數 | 122 |
| `NO_LOOKAHEAD_CHECK=PASS` | 122 |
| 非 PASS | 0 |
| 家族最新歷史日期不早於目標首產日 | 0 |
| GROUP 最新歷史日期不早於目標首產日 | 0 |

**結論：本次 122 筆預測的生產 IE 參考資料均嚴格早於目標款在該 GROUP 的首次生產日期。** 未發現生產日期上的 look-ahead leakage。

這不代表主檔特徵也完全沒有時間資訊限制，見第 7 節。

---

## 3. 整體與學習階段結果

下表中的改善為 `GROUP_BASELINE MAE - FAMILY MAE)，正數代表 FAMILY 誤差較低。95% CI 是以 `FACTORY + TARGET_STYLE` 作群集的 Bootstrap，對同款在不同 GROUP／學習階段的結果一起重抽樣。

| 學習階段 | 預測列 | Factory-STYLE 群集 | FAMILY MAE (pp) | GROUP MAE (pp) | 逐列改善 (pp) | STYLE-balanced 改善 (pp) | 95% CI (pp) | 判斷 |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| D01-03 | 97 | 93 | 10.9600 | 11.9811 | +1.0211 | +0.6140 | -0.6635 至 +1.9137 | 不確定 |
| D04-10 | 22 | 20 | 8.8348 | 11.6100 | +2.7752 | +2.1885 | +0.0081 至 +4.2920 | 邊緣正向 |
| D11-20 | 3 | 3 | 23.0145 | 27.9028 | +4.8883 | +4.8883 | +2.0832 至 +10.2119 | 樣本過少 |
| D21+ | 0 | 0 | — | — | — | — | — | 無預測 |
| ALL | 122 | 95 | 10.8732 | 12.3057 | +1.4325 | +0.4389 | -0.8158 至 +1.6227 | 不確定 |

### 3.1 為什麼要看 STYLE-balanced 結果？

同一款式可能在多個 GROUP 或學習階段有觀察。若直接把每筆預測當成獨立樣本，資料較多的款式會有較大權重。

因此同時報告：
- 逐列 MAE：每一筆預測列等權。
- STYLE-balanced MAE：先在每個 FACTORY + TARGET_STYLE 內平均，再讓每個群集等權。
- Bootstrap：以相同群集為單位重抽樣。

ALL 的逐列改善是 +1.4325 pp，但 STYLE-balanced 改善只有 +0.4389 pp；而信賴區間跨過 0。故不能只根據逐列 MAE 宣稱 BASESTYLE 已有整體改善。

### 3.2 主要學習階段

- **D01-03：** 新款初期最重要的階段，現有樣本未能確認 BASESTYLE 勝過完整 GROUP 基準。
- **D04-10：** 有 +2.1885 pp 的 STYLE-balanced 改善，但 95% CI 下限僅 +0.0081 pp，屬非常接近 0 的邊緣證據。
- **D11-20：** 只有 3 個群集，雖然結果正向，但不足以作可靠推論。
- **D21+：** 沒有結果。

---

## 4. 按首次生產季度的穩定性

| 目標首產季度 | 預測列 | 群集 | 逐列 MAE 改善 (pp) | STYLE-balanced 改善 (pp) | 95% CI (pp) | 判斷 |
|---|---:|---:|---:|---:|---:|---|
| 2025-Q1 | 20 | 16 | -1.5233 | -3.0845 | -6.3455 至 +0.0827 | 不確定，方向偏負 |
| 2025-Q2 | 23 | 19 | +0.9414 | +0.8618 | +0.0849 至 +1.5804 | 小幅正向 |
| 2025-Q3 | 11 | 7 | +4.3296 | +3.4300 | -0.2177 至 +7.4440 | 不確定 |
| 2025-Q4 | 17 | 11 | +5.1236 | +3.0612 | -1.0296 至 +7.2089 | 不確定 |
| 2026-Q1 | 19 | 14 | +1.5055 | +1.1622 | -2.5629 至 +5.8636 | 不確定 |
| 2026-Q2 | 9 | 9 | -2.4507 | -2.4507 | -7.9812 至 +1.3936 | 不確定，方向偏負 |
| 2026-Q3 | 11 | 10 | -1.9503 | -1.9742 | -4.7868 至 +1.3227 | 不確定，方向偏負 |
| 2026-Q4 | 12 | 11 | +5.3128 | +5.6018 | +3.8127 至 +7.4053 | 正向，但近期樣本少 |

季度方向並不一致：
- 2025-Q2、2026-Q4 的信賴區間高於 0。
- 2025-Q1、2026-Q2、2026-Q3 的點估計為負。
- 其餘季度區間跨過 0。

2026-Q4 只有 11 個群集，而且觀察窗口截至 2026-11-06，不能以單一近期季度代替完整時間外驗證。現有季度結果不足以說明 BASESTYLE 在不同時段都穩定有效。

---

## 5. 覆蓋率：BASESTYLE 最大的實務限制

Audit 統計：

| 覆蓋項目 | 數量 |
|---|---:|
| 全部歷史 DialyFob 原始列 | 132,239 |
| 全歷史 FACTORY-GROUP-FTYSTYLE-DATE 日彙總列 | 36,975 |
| 全歷史曲線數 | 2,079 |
| 2025 年起首次出現的 FACTORY-GROUP-FTYSTYLE 曲線 | 1,714 |
| 其中有唯一 BASESTYLE 家族的目標曲線 | 774 |
| 合資格 FACTORY-BASESTYLE-CUSTOMER 家族 | 109 |
| 無有效 BASESTYLE | 306 |
| 沒有主檔特徵 | 3 |
| 因沒有唯一家族而排除的目標曲線 | 940 |
| 因家族歷史款式不足而排除的目標階段 | 1,158 |
| 因 GROUP 歷史款式不足而排除的目標階段 | 337 |
| 最終可比較預測列 | 122 |
| 不同 FACTORY-TARGET_STYLE 群集 | 95 |

在 3,365 個目標曲線具有足夠實際 IE 資料的學習階段機會中：
- 有足夠歷史 BASESTYLE peers：129（約 3.8%）。
- 有足夠歷史 GROUP peers：950（約 28.2%）。
- 最終同時具備家族和 GROUP 預測：122（約 3.6%）。

這是依 target curve × learning stage 計算的機會覆蓋率，不是獨立款式比例。

**實務意義：** BASESTYLE 在少數已有同 GROUP 歷史家族款式的情況下可能有幫助，但大部分新款／新 GROUP 情況沒有足夠的先前家族生產資料可用。因此它不適合單獨作為普遍預測方法。

---

## 6. 資料時間範圍與計算規則

- 全歷史 DialyFob 查詢：132,239 列。
- 全歷史生產日期：2024-10-01 至 2026-11-06。
- 目標曲線首次生產日期：2025-01-02 至 2026-11-06。
- 正數 QTY 才建立生產日期序列。
- IE 僅採 WIE > 0、HOURS > 0。
- 每個目標階段及每個歷史 peer 階段至少 3 個有效 IE 生產日。
- 每個目標的歷史 BASESTYLE peer 至少 2 款。
- 每個目標的 GROUP baseline peer 至少 5 款。
- 目標本身排除在 FAMILY 及 GROUP 參考集合之外。

---

## 7. 時間資訊限制

生產 IE 歷史已按目標首次生產日期嚴格截斷，但 `Style_fty` 沒有可用的歷史版本／有效日期，因此 BASESTYLE 與 CUSTOMER 仍使用目前最新有效 Season 的主檔資料。

所以本次驗證已避免**生產 IE 歷史**的未來資料滲漏，但無法完全證明歷史當日主檔上的 BASESTYLE／CUSTOMER 關係與今天的主檔完全相同。

若未來能取得 Style_fty 歷史快照或修改記錄，應再做一次真正 as-of-date 的主檔版本驗證。

---

## 8. 模型決策

### BASESTYLE

**保留為條件式候選特徵，不直接定為所有新款的正式核心特徵。**

理由：
- V3.1 的隨機 STYLE 留出驗證有明顯改善。
- 但前向時間驗證中，ALL 的 STYLE-balanced 95% CI 跨過 0。
- 最重要的 D01-03 沒有明確改善。
- D04-10 只有邊緣正向證據。
- 家族歷史 peer 覆蓋率很低。

建議模型採用：
- 有足夠、且早於目標日期的同 GROUP BASESTYLE peers：提供 BASESTYLE 家族 IE 特徵。
- 沒有足夠 peers：該特徵標為 unavailable，由 GROUP／款式其他特徵作 fallback。
- 不將 family median 直接當作最終預測值；讓後續模型學習權重與收縮幅度。

### SIMILAR

仍然暫不採用作 IE 轉移特徵。

### GROUP

保留完整、嚴格按截止日期計算的 GROUP 基準；不套用舊 GROUP 調整係數。

---

## 9. 下一階段建議

不要繼續只調整 BASESTYLE 的最小 peer 數門檻，因為這可能只增加樣本量，卻降低參考品質。

下一步建議轉向建立**新款可取得的款式特徵模型**，先評估以下欄位：

1. CUSTOMER
2. ERP STYLE TYPE／Style_fty STYLE TYPE（兩者分開）
3. SERIES（有值時）
4. BASESTYLE（作為有條件、可缺失的家族特徵）

在同一套 forward-in-time 驗證下，逐步比較：
- GROUP baseline
- GROUP + CUSTOMER
- GROUP + CUSTOMER + CATEGORY
- 再加 BASESTYLE

如此才能知道 BASESTYLE 在已有客戶及款式類別資訊後，是否仍帶來額外預測價值，而不是把客戶或款式類別差異誤當成家族效果。

---

## 10. 輸出檔

- `reports/dailyfob_basestyle_temporal_predictions.csv`
- `reports/dailyfob_basestyle_temporal_summary.csv`
- `reports/dailyfob_basestyle_temporal_coverage.csv`

本報告僅根據已上傳的 V3.1 temporal CSV 結果整理。未修改任何來源生產記錄。
