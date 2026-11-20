# POAPS 整合規劃及下一階段功能

**日期：2026-11-20**  
**專案：`normanchan0754/ai_production`**  
**依據：`POAPSREADME.MD` 及 2026-11-18 至 2026-11-20 的整合討論**

---

## 01. 整合目標

以 `ai_production` 現有 POAPS 程式為基礎，整合原有 POAPS 排程能力，不另建重複 APP。保留原 APS Engine，透過 Adapter、Service 及 FCS 管理層連接 Django Model、前端操作及排程結果。

主要資料來源：

| 資料 | 來源 | 用途 |
|---|---|---|
| 排程參數 | APS FILE | 工廠、季別、排程日期、工時及優先策略 |
| 款式及產能 | LINE_STYLE | GROUP + STYLE、SEQ、產能、優先級及優化設定 |
| 未排訂單 | POUNPLAN | 最新 PO UNPLAN 需求 |
| 現有排程 | `pki.Fcs_Dialy` | 排程結果、數量、日期及逐筆 LOCK 狀態 |

## 02. LINE_STYLE 選款及排程原則

- LINE_STYLE 每一筆以 **GROUP + STYLE** 作為排程識別單位。
- 同一 STYLE 出現在不同 GROUP，必須視為不同排程項目。
- 支援按 SEQ 範圍選款，也支援在 GRID 手動勾選款式。
- 選取多款時依 LINE_STYLE 的 SEQ 順序處理。
- FCS QTY 按 GROUP + STYLE 統計，不可只按 STYLE 或 GROUP。

## 03. OPTIMIZE — 排程及重新優化

- 可選擇指定款式執行排程；本階段先實現單一 GROUP + STYLE 的選擇及優化。
- 單一款優化時，APS 必須考慮同一工廠及 APS FILE 季別內其他現有排程對產能、日期及班組的占用。
- 已 LOCK 的 FCS DAILY 記錄必須原樣保留：數量、日期、GROUP、STYLE、MPO、訂單等資料不可被修改、移動或刪除。
- 未 LOCK 的排程才可重新計算及分配。
- 若 LINE_STYLE 層級的款式 LOCK 生效，該款可重排數量不得超過 FCS DAILY 現有排程數量扣除逐筆 LOCK 數量；不得把最新 POUNPLAN 新增需求帶入該款重排。
- 排程先在計算階段完成及驗證，成功後才以資料庫 transaction 更新正式 FCS DAILY。
- 任何失敗不得先刪除原有有效排程。

## 04. RETURN — 收回指定款式排程

- 可在 LINE_STYLE GRID 選擇單一 GROUP + STYLE，執行 RETURN。
- RETURN 只收回該 GROUP + STYLE 尚未 LOCK 的 FCS DAILY 排程。
- 該款已 LOCK 的 FCS DAILY 記錄不得刪除或修改。
- 收回後須重新優化其他可調整的未 LOCK 排程，並保留所有 LOCK 記錄。
- RETURN 的排程範圍必須限定 APS FILE 的工廠及季別，避免影響其他工廠或其他 APS FILE。
- 若所選款式全部已 LOCK，應提示沒有可收回的排程，不得強制刪除。

## 05. LOCK 規則

POAPS 有兩個不同層級的 LOCK：

### 5.1 LINE_STYLE / Similar LOCK

- 範圍為工廠 + Similar_text，跨 GROUP 生效。
- 控制該同款是否可以使用最新 POUNPLAN 需求增加重排數量。
- LOCK 款式只可按 FCS DAILY 現有數量扣除逐筆 LOCK 數量後重排。

### 5.2 FCS DAILY 逐筆 LOCK

- 鎖定實際排程記錄及其數量、日期、班組、款號及訂單資料。
- 已 LOCK 記錄不可移動、修改、刪除、RETURN 或重新分配。
- OPTIMIZE / RETURN 必須先排除 LOCK 記錄，保存時原樣保留。

| LINE_STYLE LOCK | FCS DAILY 逐筆 LOCK | 可重排需求 |
|---|---|---|
| 否 | 否 | 最新 POUNPLAN 未排需求 |
| 否 | 是 | 最新 POUNPLAN 需求；已 LOCK 記錄另外原樣保留 |
| 是 | 否 | FCS DAILY 現有排程數量 |
| 是 | 是 | FCS DAILY 現有排程數量扣除逐筆 LOCK 數量 |

## 06. FCS DAILY MANAGEMENT

FCS DAILY 是 APS 排程結果及後續人工管理的核心資料，需支援按工廠、GROUP、STYLE、生產日期查詢，並逐步實現修改、LOCK、RETURN、OPTIMIZE 及保存。此管理介面與 LINE_STYLE 排程操作必須共用相同 LOCK 規則。

## 07. POAPS Excel 功能整合

沿用原 POAPS 的功能及公式格式，更新順序：

1. capacities
2. holiday
3. Sewing

暫時忽略 DAILY、CONFIG 工作表。Sewing 必須保留原有公式、格式及排程邏輯，包括 START、NEW、CO、UNPLAN 排序及連續工作日合併；BLANK、SWITCH 亦須寫入排產數量。

## 08. 資料安全

- 不得在一般 OPTIMIZE / RETURN 時清空整個工廠的 FCS DAILY。
- 只允許更新明確選取範圍內可調整的未 LOCK 記錄。
- LOCK 記錄不得被自動優化、撤回或覆蓋。
- 先計算及驗證，再 transaction 寫入。
- 工廠、季別、GROUP、STYLE 的操作範圍必須明確。
- 不新增資料庫欄位或資料表，除非檢查現有欄位後確認無法完成，並先提出原因及取得確認。
- 本專案完全不使用 Django timezone；不得引入或使用 `django.utils.timezone`。

## 09. 本階段實作：單一款 OPTIMIZE / RETURN

本階段先完成以下操作：

1. 在 LINE_STYLE GRID 選擇單一 GROUP + STYLE。
2. OPTIMIZE：以該款為指定優化目標，考慮其他現有排程的產能占用，重新安排可調整的未 LOCK 排程。
3. RETURN：收回該款未 LOCK 的既有排程，再重新優化其他可調整的未 LOCK 排程。
4. 任何操作都不得改動已 LOCK 的 FCS DAILY 記錄。
5. 其他款式及其他工廠／季別的資料不得被誤刪或改動。
6. 優化或收回完成後，更新 LINE_STYLE GRID 的 FCS QTY。
7. 若所選款式沒有可調整的未 LOCK 記錄，清楚回報，不做破壞性操作。

### 實作前必須先核對現有程式

- APS Engine 的實際呼叫入口及輸入／輸出格式。
- 現有 POAPS Adapter / Service 的檔案位置及實作。
- LINE_STYLE GRID 的選取欄位、API、按鈕及 SEQ。
- `pki.Fcs_Dialy` 的 LOCK 欄位及每日排程欄位。
- FCS DAILY 寫入／刪除流程及目前是否有 transaction。
- APS 是否能以單一 GROUP + STYLE 為目標，同時把其他現有排程作為產能占用條件。

先檢查現有程式再修改，不猜測 Model 欄位、不改寫 APS Engine 核心演算法、不進行資料庫清除或測試性破壞操作。

---

## 10. 後續開發順序

1. 單一 GROUP + STYLE OPTIMIZE / RETURN，完整保護逐筆 LOCK。
2. 多款選取及 SEQ 範圍優化。
3. 完整核對 LINE_STYLE LOCK 與 FCS DAILY LOCK 的交互規則。
4. FCS DAILY MANAGEMENT 的修改、LOCK、RETURN、OPTIMIZE。
5. 驗證 Sewing 與 FCS DAILY 更新的一致性。
6. 多工廠、多季別及多 GROUP 的整體測試。
