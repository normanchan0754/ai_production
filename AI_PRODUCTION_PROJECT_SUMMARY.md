# AI PRODUCTION — 專案摘要

**更新日期：2026-11-07**

## 一、專案目標

建立服裝生產能力預測系統，利用歷史生產資料，預測新款式在不同 GROUP 的生產效率及產能。

主要解決問題：

1. 新款式沒有 IE 資料時，如何預測生產效率。
2. 不同 GROUP 生產不同款式時，如何評估 GROUP 的實際能力。
3. 分析款式結構及難度對生產效率的影響。
4. 分析新款在生產初期至穩定生產期間的學習曲線。
5. 分別分析車縫 IE 與非車縫工序 IE。
6. 最終預測每日產量、完成日期及生產風險。

系統採用分階段開發，先確認資料品質及關聯，再建立預測模型。

---

## 二、主要資料來源

### 2.1 歷史生產資料：DialyFob

Django Model：`PKIMODELS.models_pki01.DialyFob`

主要欄位：

| 欄位 | 用途 |
|---|---|
| `prod_date` | 生產日期 |
| `fty_text` | 實際生產工廠 |
| `group_text` | 生產 GROUP |
| `style_text` | 款式編號 |
| `mpo_text` | MPO |
| `qty_int` | 每日生產數量 |
| `wkie_float` | 歷史車縫 IE |
| `wkhour_float` | 實際車縫總工時 |
| `sewingworker_int` | 車縫工人數 |
| `dayhour_float` | 每日工作時數 |
| `ftystyle_text` | 工廠款式編號 |
| `pmon_str` | 生產月份 |

**歷史車縫 IE 的權威來源是 `DialyFob.wkie_float`。**

不使用 `Style_FOBIE.ie_float` 代替歷史車縫 IE。

### 2.2 歷史車縫效率計算

計算公式：

`效率 (%) = qty_int × wkie_float ÷ wkhour_float × 100`

規則：

- `wkhour_float > 0` 才計算效率。
- 有工時但產量為 0 的記錄必須保留。
- `wkhour_float` 已是實際記錄的總工時，不應再重複扣除停工、換款或休息時間。
- 不可直接刪除低效率或高效率記錄，必須先檢查原因。

### 2.3 款式主檔：Style_fty

Django Model：`Style_fty`

用途：提供款式的主要分類及結構資料。

主要欄位：

- `season_text`
- `style_text`
- `basestyle_text`
- `Similar_text`
- `series_text`
- `proctype_text`
- `fabric_int`
- `schcode_text`
- `style_type_text`

`style_type_text` 連接 Styletype，代表較詳細的款式分類。

注意：

- 一個款式可以分配到不同工廠。
- 不使用 Style_fty 的工廠欄位判斷歷史實際生產工廠。
- 實際工廠以 DialyFob 的 `fty_text` 為準。

### 2.4 ERP 款式分類：Style_fty_ERP

只使用：

`Style_fty_ERP.style_type_text`

這個欄位代表 ERP 的主要款式分類。

不使用 ERP 的其他欄位。

分類必須分開保存：

- ERP 主分類：`Style_fty_ERP.style_type_text`
- 款式詳細分類：`Style_fty.style_type_text`

兩者不能互相覆蓋。

Style_fty 與 Style_fty_ERP 原則上以 `season_text + style_text` 配對，但目前配對覆蓋率較低，不能假設所有款式都能一對一匹配。

### 2.5 PO_ERP：Polist

目前 GitHub 程式碼中的 Model 名稱為 `Polist`。

使用規則：

- **只取 `bulk_text = 'FCS'` 的記錄。**
- `Polist.mpo_text` 為空的記錄全部屬於 FCS。
- 其他 Bulk 類別全部忽略。
- MPO + STYLE 不會對應多個季節。
- 同一 MPO + STYLE 可以對應多個工廠。
- 不可把工廠當作 MPO + STYLE 的唯一關聯條件。

主要使用欄位：

| 欄位 | 用途 |
|---|---|
| `bulk_text` | 篩選 FCS |
| `mpo_text` | MPO |
| `style_text` | 款式 |
| `sea_text` | 季節 |
| `planfty_text` | 訂單計劃工廠 |
| `ftystyle_text` | 工廠款式編號 |
| `poqty_int` | PO 數量 |

DialyFob 與 Polist 的關聯：

`DialyFob.mpo_text + DialyF