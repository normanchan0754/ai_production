# 新款生產能力預測專案：完整歷程與階段決策

更新日期：2026-11-09  
Repository：`normanchan0754/ai_production`  
Branch：`main`

## 1. 專案目標

建立一套在新款沒有 IE 時，仍可利用歷史生產資料預測款式生產能力的模型。預測輸出不只是一個平均效率，而是包括：

- 款式 IE（有 IE 款式先用於驗證；無 IE 款式後續估算）
- FACTORY / GROUP 生產能力
- 生產初期效率與 Learning Curve
- 穩定生產效率
- 每日預測產量及預計完成日期

核心拆分：STYLE 難度、GROUP 基礎能力、Learning Day 熟練程度必須分開建模。

## 2. 歷史資料及效率定義

主要資料來源為 Django model `pki.DialyFob`，使用欄位：

- `fty_text`、`group_text`、`style_text`、`prod_date`
- `qty_int`、`wkie_float`、`wkhour_float`
- `ftystyle_text`（用於連結工廠款號與 Style_fty）

歷史效率的加權計算採用：

`IE Efficiency (%) = SUM(QTY * IE) / SUM(actual sewing hours) * 100`

必須先按 FACTORY + GROUP + STYLE + 生產日期彙總，再計算加權效率；不能直接平均每日百分比。正式使用前，仍須確認 `wkhour_float` 的業務定義及單位一致性。

早期資料整理曾以 2026 年 4–10 月資料作初步檢查，得到約 30,047 筆原始記錄；後續分析擴展至 2025 年起或完整可用歷史，資料範圍依各 command 的篩選條件而不同，不應把不同批次統計混為同一個母體。

## 3. Learning Curve 研究

目的：量化款式從開始生產到熟練的效率變化，避免以穩定期效率高估新款首週產能。

歷史分析以 FACTORY + GROUP + STYLE 為曲線單位，將有正數 QTY 的生產日期依序編為 learning day。每日先彙總 `SUM(QTY * IE)` 與有效工時，再計算各階段加權效率。

已測試的歷史分段版本包括：
- 初期研究：D01–02、D03–05、D06–10、D11–20、D21+
- 後續專案規劃採用：D01–03、D04–10、D11–20、D21+

分段方案須在同一驗證資料集上比較後定版。每一階段要有足夠有效生產日及款式數量；樣本不足時不可強行輸出 GROUP 階段係數。

既有 command：`analyze_dailyfob_group_learning_curve`。其設計包括完整可用歷史、按 STYLE cluster bootstrap 估算信賴區間，以及同款跨 GROUP 的 paired comparison。此 command 的部分預設分段仍是較早版本，正式 FA27 預測需明確統一至本階段選定分段。

## 4. GROUP 生產能力模型 V1–V3 比較

目的：驗證 GROUP 歷史表現能否改善款式效率預測。

已完成的一輪比較採用 5-fold cross-validation，以 FACTORY + STYLE 作評估單位：
- 評估單位：255
- 記錄：2,190

結果：

| 模型 | MAE | RMSE |
|---|---:|---:|
| A Baseline | 7.4481 | 11.4632 |
| B GROUP | 7.4651 | 11.3573 |
| C V3 分層 | 7.5777 | 11.4277 |

分析：
- B 的 MAE 未改善，但 RMSE 略有改善。
- C 的 MAE 較差。
- 因此不能把 GROUP 平均效率直接當作新款效率，也不能直接以 V3 取代 Baseline。
- GROUP 能力仍有參考價值，但應作為有條件、具樣本量門檻的修正因子，並以同款跨 GROUP 的相對表現估計，避免把款式難度誤認為 GROUP 能力。

## 5. Style 特徵資料來源核對

目標是找出真正可用的歷史相似款，而不是單純按款號文字相近配對。

已檢查 ERP 與 Style_fty 的資料：
- ERP：7,300 rows、6,530 keys、723 duplicate keys
- Style_fty：7,861 rows、7,860 keys、1 duplicate key
- 以 SEASON + STYLE 匹配：2,412 matched、4,118 ERP only、5,448 Style only
- Style_fty 中 TBA：3,141

分析結論：
- 現階段不能直接用 SEASON + STYLE 對兩表作無條件一對一 JOIN。
- STYLE ONLY 雖可能增加匹配量，但必須先核實季節衝突與款式版本，不可只追求匹配數量。
- 必須檢查 ERP 重複 key 的來源及同款不同季節的實際差異。
- 尚未完成的 `check_style_key_diagnostics` / Key Diagnostics 是後續 Style Feature Audit 的起點；本文件不把未執行的診斷寫成已完成結果。

目前相關 repository commands / reports 包括：
- `management/commands/audit_dailyfob_style_feature_join.py`
- `management/commands/analyze_dailyfob_group_style_type.py`
- `reports/dailyfob_ftystyle_season_match_audit.csv`
- `reports/dailyfob_ftystyle_season_match_summary.csv`
- `reports/dailyfob_group_style_type_comparison.csv`
- `reports/dailyfob_group_category_ie_summary.csv`

## 6. 已確定的特徵取用原則

保留並評估：
- SERIES：有值時優先使用
- STYLE_TYPE：SERIES 無值時作分類補充
- BASESTYLE：只在有足夠歷史樣本時作條件參考
- Similar：保留款式間已知關聯
- CUSTOMER：作為輔助條件及分層比較

排除：
- Style_FOBIE 工序秒數 / SMV / 操作秒數
- 工序複雜度分析
- 松布天數
- 前置編號

特徵的預測價值必須用歷史款式的回測證明，不能預設分類相同就代表 IE 相同。

## 7. Restart 分析的處理決定

Restart（停產後重新生產）分析按專案決策暫時跳過，不再擴展、不建立停產天數重置規則，也不讓其阻礙主模型。早前曾觀察到不同停產區間的首日效率變化，但該結果不作為本階段預測規則。

## 8. 2026-11-09 起的執行順序調整

在進入下一步 Style Feature Audit 前，先用已有 IE 的新款 FA27 資料驗證生產能力預測。資料檔：

`reports/Style_FOBIE-FA27.xlsx`

此輪目的不是估算未知 IE，而是先驗證「已知 IE 款式」的生產能力推算是否合理，建立可信的基準。

建議分析順序：
1. 讀取 FA27 Excel，檢查工作表、欄位、筆數、款式數、GROUP / FACTORY 分布、IE 缺失及重複。
2. 明確確認 Excel 中 IE 欄位、STYLE / 工廠款號、FACTORY、GROUP、計劃數量及日期等欄位對應；不可猜欄位。
3. 對照 DialyFob 歷史資料，找出相同 STYLE / FTYSTYLE 在各 FACTORY + GROUP 的實際生產歷史。
4. 以已知 IE 作為輸入，按歷史 GROUP 能力與 Learning Curve 分段，推算各款各 GROUP 的初期、階段及穩定效率。
5. 將效率轉換為每日產量：需使用明確的人數 / 可用工時 / 工作日設定；如 Excel 沒有這些條件，只輸出效率或單位人時產能，不可虛構產量。
6. 將預測與歷史實際值比較，報告 MAE、RMSE、偏差、樣本覆蓋率，並分 FACTORY / GROUP / learning stage 展示。
7. 樣本不足的 GROUP 或款式標示 LOW CONFIDENCE，不強行補值。
8. 本輪完成後，再返回 Key Diagnostics 和 Style Feature Audit。

## 9. 目前狀態

| 工作 | 狀態 |
|---|---|
| 歷史資料整理與效率公式 | 初步完成；工時單位仍須確認 |
| Learning Curve 歷史分析 | 已有分析 command / reports；分段待統一 |
| GROUP V1–V3 比較 | 已完成一輪；V3 不採用為預設 |
| ERP / Style_fty 初步匹配 | 已完成 |
| Key Diagnostics | 待執行 |
| FA27 已知 IE 生產能力驗證 | 本次優先執行 |
| Style Feature Audit | 暫緩至 FA27 驗證後 |
| 無 IE 新款 IE 推算 | 待建立 |
| 每日產量 / 完成日期預測 | 待定義可用工時及日曆後建立 |

## 10. 資料與程式安全原則

- 所有診斷及回測先唯讀，不修改正式資料庫。
- 先讀取 GitHub main branch 最新程式及報表，不使用舊版或猜測欄位。
- 每一步記錄目的、測試方法、輸出結果、結果分析及下一步修改。
- 不把未執行的測試寫成已完成。
- 不將不同資料期間、不同分段或不同樣本母體的統計直接比較。
