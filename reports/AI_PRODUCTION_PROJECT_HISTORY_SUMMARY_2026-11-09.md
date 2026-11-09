# AI Production 生產能力預測專案：完整歷程與階段決策總結

- 更新日期：2026-11-09
- Repository：`normanchan0754/ai_production`
- 本文件用途：整合專案從起始研究至 2026-11-09 的目的、方法、測試、結果、分析及後續決策。
- 資料安全：本專案歷史分析以 PKI MySQL `pki.DialyFob` 唯讀查詢為主；不修改原始生產資料。
- 範圍聲明：依目前決策，Restart／停產後重新生產分析只保留歷史結果，不再延伸，亦不納入下一輪生產能力模型研究。

---

## 1. 專案起點與目標

起始問題：新款在尚未累積生產紀錄時，如何預測不同 FACTORY／GROUP 的生產能力？

最初確認，新款可能沒有 IE，因此不能只依靠新款自身歷史數據。研究方向分階段建立：

1. 利用歷史生產資料建立可信的 IE 效率口徑。
2. 分析款式生產初期至成熟階段的 Learning Curve。
3. 分離款式難度與 GROUP 生產能力，避免把不同款式的難度誤當成 GROUP 能力。
4. 利用 STYLE 特徵、BASESTYLE 及 Similar 找歷史參考款式。
5. 將歷史 IE、GROUP 基準及學習階段整合成新款預測。
6. 最終將預測效率轉換成每日產量及預計完成日期。

核心概念：款式難度、GROUP 能力、學習階段是不同因素，不能以一個整體平均效率代替。

## 2. 歷史資料來源、欄位及計算口徑

### 2.1 主要資料來源

- 生產事實表：`pki.DialyFob`
- 款式詳細主檔：`Style_fty`
- ERP 款式分類：`Style_fty_ERP`
- 訂單關聯：`PO_erp`

主要生產欄位：
- FACTORY
- GROUP
- STYLE／FTYSTYLE
- PROD_DATE
- QTY：`qty_int`
- IE：`wkie_float`
- 人工時：`wkhour_float`
- MPO
- FTY STYLE：`ftystyle_text`

縫製歷史 IE 的權威來源為 `DialyFob.wkie_float`。非車縫 IE 使用相應的 `Style_FOBIE` 資料；不可把非車縫工序秒數直接當成縫製 IE。

### 2.2 IE 效率公式

有效來源列需同時符合 `WIE > 0` 及 `HOURS > 0`：

`IE效率(%) = SUM(QTY × WIE) / SUM(HOURS) × 100`

其中：
- QTY = `DialyFob.qty_int`
- WIE = `DialyFob.wkie_float`
- HOURS = `DialyFob.wkhour_float`

`wkhour_float` 已是記錄的實際縫製人工時，不應再自行扣除休息、停工或換款時間。所有模型比較必須採用一致的有效列條件及加權口徑。

### 2.3 資料快照變化

早期整理曾使用較早資料快照：
- 23,033 列有效記錄
- 799 STYLE
- 67 GROUP
- 5 FACTORY

該數據只代表較早查詢時點，已被 2026-11-09 同一 Django／MySQL 環境重新執行的最新 Profile 取代，不應再作為目前模型資料量。

2026-11-09 最新 Profile（條件：`prod_date >= 2025-01-01`、`qty_int > 0`）：
| 指標 | 最新結果 |
|---|---:|
| 正數 QTY 原始列數 | 37,910 |
| 日期範圍 | 2025-01-02 至 2026-11-06 |
| FACTORY | 5 |
| GROUP | 67 |
| STYLE（DialyFob.style_text） | 1,010 |
| 生產日期數 | 545 |
| 總 QTY | 3,119,839 |
| 總縫製工時 | 5,896,268.64 |
| 正數 QTY、零工時 | 100 |
| 正數 QTY、WIE <= 0 | 2 |
| 候選重複鍵 | 0 |
| 同 Factory／GROUP／日期／STYLE 跨多 MPO | 3,877 組 |

100 列零工時與 2 列 WIE<=0 有 1 列重疊，因此無效 IE 原始列聯集為 101。Profile 顯示的 Aggregate efficiency 60.74% 使用的有效條件與模型 IE 不完全相同（未排除 WIE<=0），只作資料概況，不可直接當成模型基準效率。

款式識別欄位用途不同：
- `style_text` 用於 Profile 中的款式數統計。
- `ftystyle_text` 用於連接 `Style_fty.style_text` 及家族特徵驗證。
兩者數量不可直接比較。

### 2.4 異常及重複資料處理

早期資料檢查曾發現空白／無效 IE、零工時及少量異常。處理原則：
- HOURS <= 0 或 WIE <= 0 不參與 IE 效率計算。
- 保留原始資料，不刪除、不擅自修正。
- QTY>0、HOURS=0 需追查工時完整性。
- 同一 Factory／GROUP／日期／STYLE 有多個 MPO 不等於重複資料。
- 最新候選粒度檢查未發現重複鍵。

## 3. PO_erp 關聯及款式主檔核對

### 3.1 PO_erp

- DialyFob 的 MPO + STYLE 訂單關聯以 `PO_erp` 為來源。
- 不以 `Polist` 判斷 DialyFob MPO 是否匹配；Polist 是另一套資料，只有 `bulk_text='FCS'` 等特定範圍才相關，且 MPO 為空。
- PO_erp 本地資料不完整，找不到 MPO + STYLE 不代表 DialyFob 生產資料錯誤。
- PO_erp 同一 MPO + STYLE 可有多筆訂單明細；不可直接 JOIN 後再加總 DialyFob QTY／HOURS，否則會放大數字。
- DialyFob 必須保留為基礎事實表，不因 PO_erp 找不到匹配而排除生產記錄。

### 3.2 Style_fty 與 Style_fty_ERP

- `Style_fty` 是詳細款式主檔，含 Season、STYLE、BASESTYLE、Similar、系列、工藝、布料、排程碼及詳細 Style Type。
- `Style_fty_ERP` 的 `style_type_text` 是 ERP 主分類。
- ERP 主分類與 Style_fty 詳細分類分開保留，不混為同一欄位。
- `Style_fty.factoryname_text` 不作本階段特徵關聯條件。
- DialyFob `ftystyle_text` 對應 Style_fty `style_text`。

## 4. Learning Curve 學習曲線分析

### 4.1 目的及方法

目的：避免以成熟期效率預測新款首日產能。分析單位為 Factory + GROUP + STYLE；另建立 Factory + GROUP + STYLE + MPO 細粒度曲線。

`LEARNING_DAY` 是該曲線有正數 QTY 的第幾個生產日期，不是連續日曆日。

### 4.2 曲線樣本

| 指標 | STYLE 曲線 | MPO 曲線 |
|---|---:|---:|
| 曲線數 | 1,401 | 3,153 |
| 至少 5 個生產日 | 833 | 1,550 |
| 至少 10 個生產日 | 600 | 828 |
| 至少 20 個生產日 | 326 | 237 |
| 曲線長度中位數 | 7 日 | 4 日 |
| 最長曲線 | 186 日 | 60 日 |

### 4.3 整體加權效率觀察

| 生產日 | STYLE 曲線 | MPO 曲線 |
|---|---:|---:|
| 第 1 日 | 32.82% | 45.10% |
| 第 2 日 | 39.63% | 53.21% |
| 第 3 日 | 44.44% | 55.94% |
| 第 5 日 | 50.89% | 60.79% |
| 第 10 日 | 58.55% | 65.63% |
| 第 15 日 | 61.49% | 69.77% |
| 第 20 日 | 65.08% | 72.55% |

以上為各學習日可用樣本合併後的加權結果。後期可持續生產的曲線較少，款式組成亦不同，因此不能解讀成每一款式必然達到的固定曲線。

以每條曲線最初兩個生產日加權效率作基準，在至少 5 個生產日的曲線中：
- STYLE 曲線第 3–5 日改善中位數 +43.3%；第 6–10 日 +78.1%；第 11–20 日 +116.4%；第 21 日以後 +141.4%。
- MPO 曲線相應為 +13.1%、+21.4%、+33.3%、+46.8%。

這些是相對改善率，不是 IE 效率增加的百分點。STYLE 曲線改善幅度較大，可能反映跨 MPO 經驗累積，但尚未證明是純粹的經驗轉移效果。

### 4.4 結論

Learning Curve 必須是模型獨立因素。後續模型至少要分開輸出初期效率、學習速度、穩定效率及達到穩定階段所需的有效生產日數。不可只輸出單一平均效率。

## 5. GROUP 生產能力分析

### 5.1 為何不能直接比較 GROUP 平均效率

不同 GROUP 生產的 STYLE 組合不同，STYLE IE 難度亦不同。直接以 QTY／人工時或整體平均 IE 排名，會把款式難度誤當成 GROUP 能力。

因此先比較同一 Factory + STYLE 在不同 GROUP 的 IE，再進一步按相同 Learning Stage 比較。

### 5.2 早期 V1–V3 模型交叉驗證

曾比較三種方法，採用 5-fold Cross Validation，評估單位為 FACTORY + STYLE：
- 255 個評估單位
- 2,190 筆記錄

| 模型 | MAE | RMSE |
|---|---:|---:|
| A Baseline | 7.4481 | 11.4632 |
| B GROUP | 7.4651 | 11.3573 |
| C V3 分層 | 7.5777 | 11.4277 |

結論：
- 單純加入 GROUP 資料沒有改善 MAE。
- GROUP 模型 RMSE 略有改善。
- V3 分層模型 MAE 更差。
- 不可直接採用 V3 或將 GROUP 平均效率套用到新款。
- GROUP 資訊仍有參考價值，但必須控制 STYLE 難度及 Learning Stage。

以上 5-fold 實驗與後續前向時間切分／家族回測的樣本及方法不同，數字不可混為同一場測試。

### 5.3 同款跨 GROUP 的探索比較

先按 Factory + STYLE 比較：
- GROUP-STYLE 至少 5 個有效生產日：182 個 Factory-STYLE 組合、570 個 GROUP-STYLE 觀察。
- 至少 10 日：130 個 Factory-STYLE 組合、392 個 GROUP-STYLE 觀察。

之後按 Learning Stage 修正：
- D01-03：209 個可比較 Factory-STYLE 組合、647 個 GROUP-STYLE 階段觀察。
- D04-10：164 個組合、513 個觀察。
- D11-20：106 個組合、316 個觀察。
- D21+：60 個組合、177 個觀察。

GROUP 相對差異以同 Factory、同 STYLE、同學習階段的 GROUP 效率中位數為基準，單位是 IE 百分點。初步結果顯示同款在不同 GROUP 可能存在差異，但矩陣彙總及樣本門檻不足以直接形成正式能力排名。

決策：GROUP-STAGE 完整歷史中位數保留作基準；不直接使用早期 GROUP 調整係數。正式能力係數仍需更嚴格時間切分及樣本收縮驗證。

## 6. Restart／停產後重新生產分析（依目前決策停止延伸）

歷史探索曾分析同 Factory + GROUP + STYLE 停產後重新生產的效率恢復。停產 31–60、61–90、91+ 天時，重新生產第一日效率相對停產前基準的中位數分別為 -6.6%、-13.7%、-14.8%。

這是歷史關聯，不代表停產本身造成效率下降；GROUP 層級樣本亦不足以建立穩定恢復參數。

**目前決策：**
- 不再執行 Restart 後續研究。
- 不設定 30 天硬性重置 Learning Curve 規則。
- 不將 Restart 修正因子納入下一階段模型。
- 本文件只保留歷史紀錄，不阻礙主線研究。

## 7. STYLE 特徵資料來源及匹配診斷

### 7.1 第一輪 ERP 與 Style_fty Key 檢查

以 Season + STYLE 初步匹配時：
| 指標 | 結果 |
|---|---:|
| ERP rows | 7,300 |
| ERP keys | 6,530 |
| ERP 重複 keys | 723 |
| Style_fty rows | 7,861 |
| Style_fty keys | 7,860 |
| Style_fty 重複 keys | 1 |
| Matched | 2,412 |
| ERP Only | 4,118 |
| Style Only | 5,448 |
| Style_fty TBA | 3,141 |

結論：不能假設 Season + STYLE 一定一對一，也不能為增加匹配數量而直接採用 STYLE ONLY JOIN。必須查清季節差異、ERP 重複來源及主檔衝突，避免錯配與資料倍增。

### 7.2 特徵規則

保留候選特徵：
- SERIES
- STYLE_TYPE
- BASESTYLE
- Similar
- CUSTOMER

已確定的分類使用原則：SERIES 有值優先；SERIES 無值時才以 STYLE_TYPE 作替代分類。加工類型、松布天數、前置編號不納入本階段相似款核心特徵。

特徵欄位應來自同一個所選 Style_fty 最新有效 Season 記錄。TBA／空白分類不作有效值；最新 Season 未定時回退至前一個有資訊的 Season。同一最新 Season 出現衝突資料時，不任意挑一筆。

## 8. BASESTYLE 與 SIMILAR 模型驗證

### 8.1 V3.1 驗證方法

命令：`validate_dailyfob_style_similarity_v3_1`

資料來源：DialyFob，`prod_date >= 2025-01-01`、`qty_int > 0`。
- 曲線單位：FACTORY + GROUP + FTYSTYLE。
- 每個 STYLE-STAGE 至少 3 個有效 IE 生產日。
- FAMILY 至少 2 個其他家族款式。
- 完整 GROUP 基準至少 5 個其他合資格款式。
- Leave-one-style-out，排除目標 STYLE 本身。
- FAMILY 與 GROUP_BASELINE 使用同 Factory、同 GROUP、同 Learning Stage。
- 以 TARGET_STYLE 為群集進行 1,000 次 Bootstrap。
- MAE 改善 = GROUP MAE - FAMILY MAE；正數代表 FAMILY 較準。
- 95% CI 跨 0 時，不宣稱有明確改善。

V3.1 修正了 GROUP 基準：改用完整 GROUP-STAGE 合資格 STYLE 集合，不再只用 BASESTYLE／SIMILAR 配對樣本。

### 8.2 BASESTYLE 結果

| 學習階段 | 預測列 | 目標 STYLE | FAMILY MAE | GROUP MAE | STYLE-balanced 改善 | 95% CI |
|---|---:|---:|---:|---:|---:|---|
| D01-03 | 185 | 163 | 10.5690 | 14.6184 | +4.0146 pp | +2.2313 至 +6.0539 |
| D04-10 | 55 | 49 | 8.5376 | 10.7779 | +2.4709 pp | +0.3032 至 +4.5291 |
| D11-20 | 8 | 8 | 7.1939 | 17.4821 | +10.2882 pp | -0.7814 至 +20.4282 |
| D21+ | 4 | 4 | 4.9646 | 10.2991 | +5.3344 pp | +2.5365 至 +8.1323 |
| ALL | 252 | 163 | 9.9295 | 13.8026 | +3.6170 pp | +2.0676 至 +5.2617 |

解讀：
- D01-03 初期及 D04-10 有改善支持。
- ALL 的 STYLE-balanced MAE 改善 3.6170 pp，95% CI 全部高於 0。
- D11-20 樣本不足；D21+ 樣本極少，不作穩健成熟期結論。
- BASESTYLE 是重要候選訊號，但家族中位數不能直接當成最終預測值。

### 8.3 SIMILAR 結果

| 學習階段 | 預測列 | 目標 STYLE | STYLE-balanced 改善 | 95% CI |
|---|---:|---:|---:|---|
| D01-03 | 45 | 33 | +0.4417 pp | -5.5072 至 +5.9360 |
| D04-10 | 33 | 25 | +4.4733 pp | -1.2475 至 +9.5903 |
| D11-20 | 18 | 12 | +4.9697 pp | -2.9922 至 +12.2889 |
| D21+ | 6 | 3 | -0.0939 pp | -6.2199 至 +4.4304 |
| ALL | 102 | 33 | +1.8986 pp | -3.0742 至 +6.3824 |

所有階段的 95% CI 均跨 0，樣本亦少於 BASESTYLE。決策：SIMILAR 暫不作 IE 轉移特徵；保留關聯資料供日後研究。

### 8.4 V3.1 資料稽核

- DialyFob 原始查詢列：37,910。
- 日彙總列：32,838。
- 合資格 STYLE-STAGE：3,651。
- 完整 GROUP-STAGE 基準鍵：296。
- BASESTYLE family：97。
- SIMILAR connected component：86。
- Customer mismatch 排除配對：16。
- 無有效家族參考值配對：52。
- 無效 IE 原始列：101。
- 總預測列：354（BASESTYLE 252、SIMILAR 102）。

使用者重新執行 Profile，確認原始查詢列數與 V3.1 Audit 完全一致。

## 9. BASESTYLE 嚴格時間切分驗證

V3.1 雖支持 BASESTYLE，但屬 leave-one-style-out，仍可能使用比目標款更晚生產的家族款式。因此另建立前向時間驗證 `validate_dailyfob_basestyle_temporal`。

規則：
- 每個目標為 FACTORY + GROUP + FTYSTYLE。
- 截止日期為該目標在該 GROUP 的首次生產日期。
- 家族及 GROUP 參考款式只可使用嚴格早於截止日的生產 IE。
- 家族使用同 FACTORY、同 GROUP、同 BASESTYLE、同 CUSTOMER。
- 家族至少 2 個其他歷史款式；GROUP 基準至少 5 個其他歷史款式。
- 參考款式在該階段至少 3 個有效 IE 生產日。
- 所有 122 筆預測均通過 NO_LOOKAHEAD_CHECK。

結果：
| 學習階段 | 預測列 | 群集 | STYLE-balanced 改善 | 95% CI |
|---|---:|---:|---:|---|
| D01-03 | 97 | 93 | +0.6140 pp | -0.6635 至 +1.9137 |
| D04-10 | 22 | 20 | +2.1885 pp | +0.0081 至 +4.2920 |
| D11-20 | 3 | 3 | +4.8883 pp | +2.0832 至 +10.2119 |
| D21+ | 0 | 0 | 無預測 | 無 |
| ALL | 122 | 95 | +0.4389 pp | -0.8158 至 +1.6227 |

解讀：
- ALL 的 STYLE-balanced 改善信賴區間跨 0，沒有整體穩定改善證據。
- D01-03 最重要的初期階段亦未證明改善。
- D04-10 只有邊緣性正向證據。
- D11-20 僅 3 個群集，不能作穩健結論。
- 所有生產 IE 參考資料都嚴格早於目標首產日，無生產日期 look-ahead leakage。
- 但 Style_fty 沒有歷史版本／審計時間，CUSTOMER、STYLE TYPE、BASESTYLE 使用目前最新有效主檔特徵，不能重建當年主檔版本。

**重要決策：BASESTYLE 保留為條件式候選特徵，不可只因 V3.1 結果正向就升級為所有新款的固定核心預測特徵。** 嚴格時間測試的初期及整體結果尚未證明穩定改善。

## 10. CUSTOMER／STYLE TYPE／BASESTYLE 增量驗證方法

已建立 `validate_dailyfob_style_features_temporal` 的巢狀比較方法：
- M0：GROUP + Learning Stage。
- M1：GROUP + CUSTOMER。
- M2：GROUP + CUSTOMER + STYLE TYPE。
- M3：GROUP + CUSTOMER + STYLE TYPE + BASESTYLE。

所有模型在完全相同目標樣本上評分；高階模型歷史 peers 不足時退回上一層，分開報告準確度與特徵直接使用率。特徵來自同一個 Style_fty 最新有效 Season 記錄。

此方法文件已建立，但結果仍需實際執行及核對；不得把方法文件當成測試已完成。

## 11. 目前已確認的結論

1. 歷史生產資料量足夠進行進一步模型驗證，但需持續維持一致資料快照及 IE 口徑。
2. 新款效率必須分解為款式難度、GROUP 基準及 Learning Stage。
3. 不能直接用整體 GROUP 平均效率或早期 GROUP 係數作新款正式預測。
4. BASESTYLE 在 leave-one-style-out 測試有改善，但嚴格前向時間切分未證明整體／初期穩定改善；保留為候選。
5. SIMILAR 暫無可靠增量改善證據，不作 IE 轉移特徵。
6. CUSTOMER、STYLE TYPE、BASESTYLE 的增量價值應在相同樣本、嚴格時間截止及 fallback 規則下比較。
7. Restart 分析按決策停止延伸。
8. 目前先轉向已經有 IE 的新款／款式，利用新提供的 `Style_FOBIE-FA27.xlsx` 研究不同 GROUP 的實際生產能力及效率；完成這輪分析後，再回到沒有 IE 的新款預測。

## 12. 下一步：有 IE 款式的生產能力推算

新分析輸入檔：
- `reports/Style_FOBIE-FA27.xlsx`

執行前必須先讀取 Excel 的所有工作表、欄位、列數、資料型態及缺失值；核對 STYLE、IE、FACTORY、GROUP、工序／分類及其他可用欄位。不可假設工作表結構或欄位名稱。

建議分析流程：
1. Excel 資料結構與品質稽核。
2. 確認 FA27 款式及 IE 的口徑，分辨縫製 IE 與非縫製 FOB IE。
3. 將有 IE 的 FA27 款式與 DialyFob 歷史生產資料匹配；記錄未匹配、重複及一對多情況。
4. 以同款式在不同 FACTORY／GROUP 的歷史生產資料估算實際 IE 效率，控制 Learning Stage。
5. 分別輸出 D01-03、D04-10、D11-20、D21+ 的效率及有效樣本數；成熟期樣本不足時明確標示。
6. 比較 FA27 IE 與實際生產效率、GROUP 基準及款式差異；不可把 IE 本身當作效率。
7. 以預測與實際的差距、MAE、RMSE、覆蓋率及樣本量作評估。
8. 最後才計算不同 GROUP 的可達效率及每日產能。

在確認 Excel 內容前，不先建立或推測公式，也不修改資料庫。

## 13. 重要文件與輸出位置

Repository：`normanchan0754/ai_production`

主要歷史文件：
- `reports/AI_PRODUCTION_ANALYSIS_PROGRESS_2026-11-07.md`
- `reports/AI_PRODUCTION_BASESTYLE_TEMPORAL_RESULT_2026-11-09.md`
- `reports/AI_PRODUCTION_BASESTYLE_TEMPORAL_VALIDATION_METHOD_2026-11-09.md`
- `reports/AI_PRODUCTION_STYLE_FEATURES_TEMPORAL_VALIDATION_METHOD_2026-11-09.md`
- `reports/AI_PRODUCTION_STYLE_SIMILARITY_V3_1_RESULT_2026-11-09.md`
- `reports/Style_FOBIE-FA27.xlsx`

主要分析命令包括：
- `profile_dailyfob_training_data`
- `diagnose_dailyfob_anomalies`
- `check_dailyfob_po_erp_link`
- `check_style_sources`
- `validate_dailyfob_basestyle_temporal`
- `validate_dailyfob_style_features_temporal`
- `validate_dailyfob_style_similarity_v3_1`

---

**本文件記錄截至 2026-11-09 的研究狀態。下一個實際執行任務是讀取並分析 `Style_FOBIE-FA27.xlsx` 中已有 IE 的 FA27 款式，推算其不同 GROUP 的生產能力；Restart 研究不再延伸。**
