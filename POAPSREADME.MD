# NEW POAPS — 系統設計及重構需求

**版本：2026-11-18**  
**專案：`ai_production`**  
**文件：`POAPSREADME.MD`**

---

## 01. 系統目標與重構原則

以 `ai_production` 內現有 POAPS 程式為基礎，改造成新的 Django POAPS 排產系統。

**建議重新架構，但保留原有 APS 排產引擎。**

原有 POAPS 主要透過傳入參數及 `FILENAME` 操作，適合一次性 Excel 排產；新需求則需要持續讀取及更新 Django 資料、選擇 GROUP + STYLE、撤回、鎖定及重新優化，因此應增加資料轉換層及業務流程層。

重構原則：

- 繼續使用 `ai_production` 現有 POAPS，不另建重複 APP。
- 優先理解及測試原有 APS，避免未確認前改寫核心演算法。
- APS Engine 與 Django Model、前端及 Fcs_Dialy 管理分離。
- 新系統以 Django Model 作為主要資料來源及結果保存位置。
- 第一階段可由 Adapter 產生 APS 現有格式或暫存檔，保留 `FILENAME` 相容性；確認運作後，再評估是否移除檔案依賴。
- 保留讀取 CONFIG SHEET；目前 `ONLY_STYLE` 為空字串，因此不篩選款式、全部 PO 均可進入排程。若日後填入一個或多個 Similar_text，必須繼續執行原有篩選功能。

## 02. 資料來源

| 資料 | 來源 | 用途 |
|---|---|---|
| 排產參數 | APS FILE | 日期範圍、批量、工作時間及優先策略 |
| 產能及選款順序 | LINE_STYLE | GROUP + STYLE、SEQ、人數、IE、IE Rate、PCS/HOUR，以及工廠 + Similar_text 層級 LOCK |
| PO 需求 | PO_UNPLAN | 每次由 `pygen_unplan()` 完整更新的最新 UNPLAN |
| 排產結果及排程鎖定 | Fcs_Dialy | 目前有效排程；逐筆記錄可 LOCK / UNLOCK |

### LINE_STYLE 資料粒度

LINE_STYLE GRID 每一行代表一個 **GROUP + STYLE** 組合，不是單純一個 STYLE。

- 同一 STYLE 可以出現在不同 GROUP，必須視為不同排產項目。
- 選款、撤回及數量統計均以 GROUP + STYLE 為識別單位。
- 選款後按 LINE_STYLE 原有 SEQ 升序排列。
- LINE_STYLE 現有產能欄位及計算方式沿用；確認原始欄位後再接入 APS CAPACITY。

## 03. APS FILE — 排產參數

沿用現有 APS FILE，提供原 APS 所需參數：

- START_DATE
- END_DATE
- MAX_BATCH_SIZE
- POCRD_LAST_DATE
- BUYDATE_LAST_DATE
- PRE_LEADTIME
- HOURS_PER_DAY
- ASCENDING
- HOLIDAYS
- MATERIAL_PRIORITY
- LINES_PRIORITY
- PRI_CRD_DAY
- OPTIMIZE
- FCSAPS

CONFIG SHEET 必須保留讀取；`ONLY_STYLE` 空白時排程全部款式，非空時按原有邏輯篩選指定款式。

## 04. NEW POAPS — LINE_STYLE GRID 操作

不建立 Batch Management，不建立批次編號。

直接在 LINE_STYLE GRID 選擇要排產的 GROUP + STYLE。

### 選款方式

1. 按 LINE_STYLE 的 SEQ 序號範圍選擇。
2. 在 GRID 手動勾選一個或多個 GROUP + STYLE。

兩種方式都要支援。選中後依 SEQ 排序。

### GRID 顯示及操作

- SELECT：勾選 GROUP + STYLE。
- SEQ：原有優先順序。
- GROUP、STYLE：排產識別。
- 原有產能欄位：IE、人數、IE RATE、PCS/HOUR 等。
- FCS QTY：該 GROUP + STYLE 在 Fcs_Dialy 的已排數量。
- LINE_STYLE LOCK：顯示及維護工廠 + Similar_text 層級的款式 LOCK。
- DAILY FCS LOCK：顯示每筆 Fcs_Dialy 排程記錄的鎖定狀態。

**FCS QTY 統計條件必須是 GROUP + STYLE。** 不可只按 STYLE 或只按 GROUP 統計。

### 操作按鈕

- OPTIMIZE：排產所選項目，並按規則重新優化未鎖定排程。
- RETURN：撤回 GRID 中選中的 GROUP + STYLE。
- LINE_STYLE LOCK / UNLOCK：鎖定或解除指定工廠 + Similar_text。
- DAILY FCS LOCK / UNLOCK：鎖定或解除指定的 Fcs_Dialy 排程記錄。

### OPTIMIZE 規則

- 每次 `pygen_unplan()` 都完整重新產生 PO_UNPLAN；LINE_STYLE LOCK 不得阻止 UNPLAN 更新。
- LINE_STYLE LOCK 範圍是 `fty_text + Similar_text`，同一工廠及同一 Similar_text 跨 GROUP 生效。
- LINE_STYLE LOCK 的作用是禁止最新 UNPLAN 新增需求進入 APS 重排；LOCK 款式只能以 DAILY FCS 目前已排數量作為重排需求基礎。
- DAILY FCS LOCK 是逐筆排程記錄的數量／位置鎖定；被 LOCK 的記錄必須原樣保留，不可移動、修改、刪除或重排。
- LINE_STYLE LOCK 款式的可重排數量 = 該工廠 + Similar_text 在 DAILY FCS 的現有排程數量 - 其中 DAILY FCS LOCK 的數量。
- LINE_STYLE LOCK 款式不得使用最新 PO_UNPLAN 的總需求量替代 DAILY FCS 現有數量；最新 UNPLAN 只供檢視及比較變化，不可使該款式排程需求增加。
- LINE_STYLE 未 LOCK 的款式，按最新 PO_UNPLAN 需求正常排程；但仍須保留其 DAILY FCS LOCK 記錄。
- LINE_STYLE LOCK + DAILY FCS LOCK 同時存在時，保留 DAILY FCS LOCK 的原排程，只重排 DAILY FCS 現有數量扣除 LOCK 數量後的部分。
- APS 只計算可重排資料；成功且驗證通過後，將原有 DAILY FCS LOCK 記錄與新計算結果合併，再更新正式 Fcs_Dialy。
- 不可清空整個工廠的 Fcs_Dialy；必須保護所有 DAILY FCS LOCK 記錄及 LINE_STYLE LOCK 款式的需求上限。
- 每次成功更新後，刷新 LINE_STYLE GRID 的 GROUP + STYLE FCS QTY 及相關 LOCK 狀態。

不得因一般 OPTIMIZE 或 `pygen_unplan()` 清空整個工廠的 Fcs_Dialy。若未來需要開始新排產輪次，必須另訂明確操作及保護 LOCK 記錄的規則，實作前先確認。

### RETURN 規則

- 只能從 LINE_STYLE GRID 選擇要退回的 GROUP + STYLE。
- 撤回選中項目的未鎖定排產。
- 撤回後自動重新優化其他未鎖定款式。
- DAILY FCS LOCK 記錄完全保留；LINE_STYLE LOCK 款式按兩層 LOCK 規則限制可重排數量。
- 更新 Fcs_Dialy 及 GRID 數量。

## 05. 兩層 LOCK 規則

POAPS 有兩種不同層級、不可混為一談的 LOCK：LINE_STYLE LOCK 控制款式需求可否進入重排；DAILY FCS LOCK 控制實際排程記錄可否被移動或修改。

### 5.1 LINE_STYLE LOCK — 工廠 + Similar_text

- LOCK 欄位設於 LINE_STYLE Model / GRID。
- LOCK 識別範圍為 `fty_text + Similar_text`，不包含 GROUP；同一工廠、同一 Similar_text 即使分屬不同 GROUP，也視為同一 LOCK 款式。
- `pygen_unplan()` 每次仍然完整更新 PO_UNPLAN，LOCK 不得阻止最新訂單數量、交期及其他 UNPLAN 欄位更新。
- LINE_STYLE LOCK 的款式不可以把最新 UNPLAN 新增需求帶進 APS 重排；只能以 DAILY FCS 現有排程數量作為該款式的重排數量上限。
- LINE_STYLE LOCK 款式的總可重排數量 = DAILY FCS 現有數量 - DAILY FCS LOCK 數量。
- 最新 PO_UNPLAN 仍須保留並可查閱，以便比較 LOCK 款式最新 UNPLAN 與現有 DAILY FCS 排程的差異。

### 5.2 DAILY FCS LOCK — Fcs_Dialy 逐筆排程

- LOCK 設於 Fcs_Dialy 排程記錄，鎖定實際的排程數量及其日期、GROUP、STYLE 等排程位置。
- 被 LOCK 的排程記錄不可被 APS 移動、修改、刪除或重新分配。
- APS 計算時先排除 DAILY FCS LOCK 記錄；成功保存時原樣保留並與新排程結果合併。
- 同一款式可同時存在 LOCK 與未 LOCK 的 Fcs_Dialy 記錄；只保護 LOCK 部分，未 LOCK 部分按相應 LINE_STYLE LOCK 規則處理。

### 5.3 LOCK 組合及計算

| LINE_STYLE LOCK | DAILY FCS LOCK | APS 處理 |
|---|---|---|
| 否 | 否 | 按最新 PO_UNPLAN 需求正常重排 |
| 否 | 是 | 保留 DAILY FCS LOCK；其餘需求按最新 PO_UNPLAN 正常重排 |
| 是 | 否 | 只重排 DAILY FCS 現有數量，不引入最新 UNPLAN 新增需求 |
| 是 | 是 | 保留 DAILY FCS LOCK；只重排 DAILY FCS 現有數量扣除 LOCK 數量的部分 |

**重要公式（僅適用 LINE_STYLE LOCK 款式）：**

`可重排數量 = DAILY FCS 現有排程數量 - DAILY FCS LOCK 數量`

不可使用 `最新 PO_UNPLAN 數量 - DAILY FCS LOCK 數量` 作為重排數量。計算及保存時須按工廠 + Similar_text 匯總需求，同時保留 Fcs_Dialy 原有 GROUP / STYLE 明細及鎖定記錄。

## 06. NEW FCS DAILY MANAGEMENT — 獨立管理界面

另外建立一個全新的 FCS DAILY MANAGEMENT 界面，直接管理 Fcs_Dialy。這是獨立功能，不只是 LINE_STYLE GRID 的附屬操作。

### 查詢及篩選

- 工廠
- GROUP
- STYLE
- 生產日期

### 管理功能

1. 查看 Fcs_Dialy 排產記錄。
2. 修改排產資料。
3. 鎖定排產資料。
4. 退回排產資料。
5. 優化 Fcs_Dialy。
6. 保存修改後的結果。

人工修改後可以對指定 Fcs_Dialy 記錄執行 DAILY FCS LOCK，避免下一次 APS 優化時被移動。

此界面亦要支援按 GROUP 管理 Fcs_Dialy：查看、修改及鎖定該 GROUP 的排產。後續可再完善專門的 GROUP FCS DAILY 管理操作。

FCS DAILY MANAGEMENT 與 NEW POAPS 必須共用相同的鎖定及排產規則，不能各自建立互不相通的邏輯。

## 07. FCS_APS — 第一階段必須優先測試

原有 APS 呼叫包含：

`FCSAPS=fcs_aps`

此參數對應原來的「使用 FCS_APS」功能，目前尚未完成啟用及測試。

必須先測試：

1. `FCSAPS=False`：原有 APS 模式。
2. `FCSAPS=True`：FCS APS 模式。
3. 比較兩種模式的排產結果。
4. 確認 FCS APS 如何讀取現有 Fcs_Dialy。
5. 確認是否能保留已排產的 PO、日期及數量。
6. 確認是否能接續安排未排 PO。
7. 確認重新執行時是否會覆蓋或重排已有資料。
8. 確認是否支援鎖定資料；若原引擎不支援 GROUP LOCK，需由外層管理層保護鎖定資料。

**測試完成前，不修改原有 APS 核心演算法。**

## 08. 建議的程式架構

採用簡單的 Class-based Service Architecture；不需要把所有 Function 強制改成 Class，也避免複雜繼承。

建議邏輯分層如下，實際檔案位置及名稱需先檢查現有 `ai_production` 結構後決定：

| 模組／層 | 建議形式 | 責任 |
|---|---|---|
| APS Engine | 保留原有形式 | 專注排產計算，暫時維持原呼叫介面 |
| POAPS Adapter | Class | 讀取 APS FILE、LINE_STYLE、PO_UNPLAN，轉換 APS 輸入 |
| POAPS Service | Class | 協調 OPTIMIZE、RETURN、鎖定及重新優化流程 |
| FCS Manager | Class | Fcs_Dialy 查詢、保存、修改、退回及鎖定 |
| Selectors / 查詢 | Function | 單純查詢及統計 |
| Django Views / API | Function 或現有 View 形式 | 接收前端請求、驗證參數、呼叫 Service |

建議責任分離：

- **Engine**：只負責排產計算。
- **Adapter**：把 Django 資料轉換成 APS 所需輸入。
- **FCS Manager**：管理 Fcs_Dialy 及鎖定資料。
- **Service**：協調完整業務流程。
- **Views**：處理 HTTP 請求，不直接實作排產演算法。

不預先假設一定要新增資料表；先檢查現有 Model 是否已有足夠的鎖定欄位及資料關聯，再決定是否需要 Migration。

## 09. 資料安全及一致性

- Fcs_Dialy 保存目前有效排產結果。
- 清空操作只允許作用於指定工廠，且只在明確開始新排產輪次時執行。
- 同一輪次後續操作不得清空先前有效結果。
- DAILY FCS LOCK 記錄不得被自動優化、撤回或覆蓋。
- LINE_STYLE LOCK 款式每次仍更新最新 PO_UNPLAN，但 APS 重排數量不得超過 DAILY FCS 現有數量扣除 DAILY FCS LOCK 數量。
- 保存新結果時，必須保留 DAILY FCS LOCK 記錄，並保護 LINE_STYLE LOCK 款式的需求上限。
- 排產先在安全的計算／暫存階段完成及驗證，成功後才更新正式 Fcs_Dialy。
- 寫入時使用資料庫 transaction，避免 APS 失敗造成舊排程已刪除、新排程卻未寫入。
- 檢查工廠、GROUP、STYLE 的資料範圍，避免跨工廠誤刪或誤改。
- 對 OPTIMIZE、RETURN、LOCK、UNLOCK 等操作進行必要的資料一致性檢查。

## 10. 開發及測試順序

### 第一階段：檢查原有 POAPS 及測試 FCS_APS

- 檢查 `ai_production` 現有 POAPS 檔案及呼叫關係。
- 找出 APS() 定義、呼叫入口、CAPACITY 及 PO PLAN 的產生方式。
- 追蹤 `FCSAPS` True / False 的實際程式分支。
- 使用可還原的測試資料比較兩種模式。
- 確認 Fcs_Dialy 讀取、保留及更新行為。

**目前程式檢查結果（2026-11-18）：**

- `poplanaps.py` 的 `allocate_orders()` 讀取 `cfg.FCSAPS`，按 `line_name + prod_date + sequence` 排序。
- 現有 FCSAPS 會把每筆 `hours_used` 累加至產線每日已用工時，並以有實際產量的款式恢復產線目前款式及歷史款式。
- 排程輸出階段會把舊 FCSAPS 記錄合併回 DAILY。
- **現有引擎沒有按 `order_id` 將 FCSAPS 已排數量從 PO PLAN 需求扣除，也沒有處理 `Fcs_Dialy.locked_bool`。** 因此 FCSAPS 現階段只提供產能占用及款式歷史承接，不能視為已完成的 PO 數量續排或 LOCK 保護。
- `Fcs_Dialy` 已有 POAPS 所需欄位：`order_id`、`quantity_int`、`aps_qty_int`、`sequence`、`hours_used`、`switch_time` 及 `locked_bool` 等；新 Adapter 應以此 Model 為目前排程來源，不使用舊 `Fcs_Dialy_APS` 取代。
- `Fcs_Dialy.qty_int` 保存 APS 每日實際排產數量（`DAILY.quantity`），使用 FloatField 並保留小數；`dailyqty_int` 保存 APS 的「目標數」，同樣使用 FloatField。寫入時不得轉整數或截斷小數。欄位名稱維持不變。`quantity_int` / `aps_qty_int` 不作為本流程每日排產數量的來源。
- 下一步先建立 PO 訂單數量核對及 FCSAPS 輸入轉換規則，再加入兩層 LOCK；未完成前不可直接把目前 FCSAPS 模式用於正式更新。

### 第二階段：建立新架構

- 建立 Adapter、Service、FCS Manager。
- 接入 APS FILE、LINE_STYLE、POUNPLANCE。
- 暫時保持原 APS Engine 介面。

### 第三階段：LINE_STYLE POAPS 操作

- SEQ 範圍選款。
- GRID 手動選款。
- GROUP + STYLE FCS QTY。
- OPTIMIZE、RETURN。

### 第四階段：兩層 LOCK 及重新優化

- LINE_STYLE LOCK / UNLOCK（工廠 + Similar_text）。
- DAILY FCS 逐筆 LOCK / UNLOCK。
- 保護 DAILY FCS LOCK 的數量及排程位置。
- LINE_STYLE LOCK 款式只允許按 DAILY FCS 現有數量扣除 FCS LOCK 數量後重排。
- 撤回及重新優化時遵守兩層 LOCK 規則。

### 第五階段：FCS DAILY MANAGEMENT

- 獨立界面。
- 修改、鎖定、退回、優化及保存。
- 按工廠、GROUP、STYLE、日期篩選。

### 第六階段：整體測試

- 多工廠。
- 多 GROUP。
- 同一 STYLE 分配不同 GROUP。
- 多次選款及重新優化。
- LINE_STYLE LOCK / UNLOCK。
- DAILY FCS LOCK / UNLOCK。
- 撤回、重新優化及數量差異驗證。
- 人工修改 Fcs_Dialy 後再執行 APS。
- 驗證已鎖定資料不被覆蓋。

---

## 11. 下一步工作

**目前只進行第一階段：檢查原有程式及測試 FCS_APS。**

請以 `ai_production` 現有程式為準，先檢查：

1. 原有 `APS()` 函數。
2. POAPS 呼叫 APS 的主程式。
3. `FCSAPS` 相關程式分支。
4. CAPACITY、PO PLAN 的資料產生程式。
5. Fcs_Dialy 的讀取及寫入程式。

完成程式檢查及 FCS_APS 測試後，再決定 Adapter、Service、FCS Manager 的實際檔案結構及修改範圍。

**本文件是新 POAPS 的需求及架構依據；實作時如有與現有程式不一致之處，先確認再修改，不猜測 Model 欄位或資料格式。**
