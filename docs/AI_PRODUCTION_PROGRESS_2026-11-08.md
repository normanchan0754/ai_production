# AI Production 專案階段性總結（2026-11-08）

## 1. 專案目標

建立新款服裝產能預測系統。即使新款沒有 IE、沒有生產歷史，也能估計：
- 新款預計 Sewing IE；
- 不同 FACTORY/GROUP 的生產效率；
- 初期至穩定期的 Learning Curve；
- 每日預計產量及完成日期。

核心方向：先找到相似歷史款式，再結合款式難度、IE、學習曲線及 GROUP 差異。不能只靠 GROUP 平均效率推算新款產能。

## 2. 歷史資料與計算口徑

主要來源：`pki.DialyFob`。
- `qty_int`：每日產量
- `wkie_float`：歷史 Sewing IE
- `wkhour_float`：實際 Sewing 總工時
- `prod_date`、`fty_text`、`group_text`、`style_text`、`mpo_text`、`ftystyle_text`

效率公式：

`SUM(QTY * WIE) / SUM(valid sewing hours) * 100`

只納入 QTY > 0、WIE > 0、工時 > 0 的有效記錄。原始資料不修改；零工時及無效 IE 記錄只在分析時計算排除。

2025-01-01 起的資料概況：
- 有效記錄 23,033 筆
- STYLE 799 個、GROUP 67 個、FACTORY 5 個
- 生產日期 2025-02-06 至 2026-10-30
- 總產量 2,060,660
- 總 Sewing 工時 3,686,574.66
- 加權效率 61.99%
- 正數產量但零工時 32 筆；IE <= 0 有 4 筆（異常資料不參與效率計算）

## 3. Learning Curve 研究

已建立 STYLE 合併曲線（FACTORY+GROUP+STYLE）及 MPO 曲線（FACTORY+GROUP+STYLE+MPO）。

各學習日加權 IE：
| Learning Day | STYLE 合併 | MPO |
|---|---:|---:|
| 1 | 32.82% | 45.10% |
| 2 | 39.63% | 53.21% |
| 3 | 44.44% | 55.94% |
| 5 | 50.89% | 60.79% |
| 10 | 58.55% | 65.63% |
| 15 | 61.49% | 69.77% |
| 20 | 65.08% | 72.55% |

這些是不同學習日樣本的加權統計，不可解讀為同一批款式的因果變化。

同款式內、以頭兩個生產日為基準（至少 5 個生產日的曲線），STYLE 合併曲線中位相對改善：D3-5 +43.3%、D6-10 +78.1%、D11-20 +116.4%、D21+ +141.4%；MPO 曲線分別 +13.1%、+21.4%、+33.3%、+46.8%。

停產後重新開線：停產 31 天以上的首日效率較容易下降；但不是每個事件都下降，也不應硬性設定 30 天重置學習曲線。結果屬相關性觀察，並非因果證明。

## 4. 客戶、類別及 Season 配對

已確認採用：
- 客戶：`Style_fty.customer_text`
- 類別：`Style_fty.style_type_text`
- 以 `DialyFob.ftystyle_text` 對應 `Style_fty.style_text`
- 不用 PO_ERP 或 MPO 取得這兩項屬性
- Season 優先規則：較新的兩位數年份優先，同年 HO > FA > SU > SP；TBA/空白類別回退至較早有效類別；最新 Season 同類別衝突時不任意猜測。

最新配對結果（1,849 keys）：UNIQUE 1,436（77.7%）、NO_MATCH 232（12.5%）、MISSING_TYPE 181（9.8%）。

## 5. GROUP 能力研究 V1/V2/V3

比較條件：相同 FACTORY、STYLE、CUSTOMER、CATEGORY、LEARNING_STAGE 下，各 GROUP 相對同款匹配基準的 IE 百分點差異（DELTA_IE_PP）。

- V1：GROUP 整體及分階段中位數、STYLE cluster bootstrap 信賴區間。
- V2：Leave-One-STYLE-Out 穩定性及 customer/category/stage 切片。
- V3：GROUP → GROUP×STAGE → GROUP×CUSTOMER×CATEGORY×STAGE 的階層 Shrinkage，先驗 10 STYLE-equivalents。
- V3 調整值是加法 IE percentage-point（pp），不是產能倍率。

V3 最新整體有 67 個 FACTORY+GROUP：35 正向、30 負向、2 接近零；調整範圍 -2.877 至 +3.466 pp。部分 GROUP 樣本少或不同階段方向不一致，不能當作固定能力排名。

## 6. 5-Fold 回測結論

同一 STYLE 固定放在同一折，避免款式跨訓練/測試集。255 個 FACTORY+STYLE 評估單位、2,190 筆測試資料。

| 模型 | MAE（IE pp） | RMSE（IE pp） |
|---|---:|---:|
| A：零 GROUP 調整 | **7.4481** | 11.4632 |
| B：GROUP 整體調整 | 7.4651 | **11.3573** |
| C：GROUP+Stage+Customer+Category | 7.5777 | 11.4277 |

B 的 MAE 比 A 差 0.23%；C 的 MAE 比 A 差 1.74%。因此目前沒有證據證明 GROUP 調整能提高未見款式預測準確度。V3 保留作分析，不應直接作為新款 IE 或產能乘數。

此回測是隨機 STYLE 分折，不等同於未來 Season 的時間外驗證。

## 7. 已建立的主要研究程式

- `management/commands/audit_dailyfob_ftystyle_season_match.py`
- `management/commands/build_dailyfob_group_capability_model.py`
- `management/commands/audit_dailyfob_group_capability_stability.py`
- `management/commands/build_dailyfob_group_capability_factors.py`
- `management/commands/validate_dailyfob_group_capability_cv.py`

主要報表：
- `dailyfob_group_customer_category_stage_detail.csv`
- `dailyfob_group_capability_factor_overall.csv`
- `dailyfob_group_capability_factor_by_stage.csv`
- `dailyfob_group_capability_factor_by_slice.csv`
- `dailyfob_group_capability_cv_summary.csv`
- `dailyfob_group_capability_cv_by_fold.csv`
- `dailyfob_group_capability_cv_predictions.csv`

上述研究以讀取及 CSV 分析為主，不修改 DialyFob 原始生產資料。

## 8. 下一階段：款式特徵資料集（Feature Join Audit）

先審核 `Style_fty` 款式特徵，不急於建立新款預測模型。候選欄位：
- `basestyle_text`
- `Similar_text`
- `series_text`
- `proctype_text`
- `fabric_int`
- `schcode_text`
- `style_type_text`
- `customer_text`

審核目標：
1. 確認欄位實際型別、關聯及資料意義；
2. 依既定 FTYSTYLE→STYLE_FTY 配對規則取得款式特徵；
3. 統計完整率、缺失率、唯一值及分類分布；
4. 檢查同一款式跨 Season 的特徵變化及衝突；
5. 對接現有 255 個 FACTORY+STYLE 回測單位，確認可用覆蓋率；
6. 判斷哪些欄位適合相似款式搜尋，哪些只能作輔助特徵。

審核完成前，不把 GROUP 調整值當成新款產能乘數，也不修改原始生產資料。
