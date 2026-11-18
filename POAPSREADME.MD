# NEW POAPS — 系統設計需求總結
**版本：2026-11-18**

## 01. 系統目標

建立全新的 POAPS 排產系統，整合：

- APS FILE：排產參數
- LINE_STYLE：GROUP + STYLE 產能及優先順序
- POUNPLANCE：PO 生產需求
- Fcs_Dialy：實際排產結果

保留原有 APS 核心演算法，優先測試 FCS_APS 功能。

不需要 Batch Management，不需要批次編號。

## 02. LINE_STYLE — 款式及產能管理

LINE_STYLE GRID 每一行代表一個 GROUP + STYLE。

保留原有 SEQ 排序。

新增或顯示：
- SELECT：選擇排產款式
- FCS QTY：該 GROUP + STYLE 已排數量
- GROUP LOCK：所屬 GROUP 的鎖定狀態

FCS QTY 必須按照 GROUP + STYLE 統計 Fcs_Dialy。

同一 STYLE 可以分配到不同 GROUP，分別統計及排產。

## 03. NEW POAPS — 排產操作

直接在 LINE_STYLE GRID 操作。

選款方式：
1. 按 SEQ 序號範圍選擇。
2. 手動勾選 GROUP + STYLE。

選中後按照 LINE_STYLE 的 SEQ 排序。

操作按鈕：
- OPTIMIZE：執行排產。
- RETURN：撤回選中的 GROUP + STYLE。
- LOCK GROUP：鎖定整個 GROUP。
- UNLOCK GROUP：解除鎖定。

### OPTIMIZE 規則

- 新排產輪次開始時，先清空指定工廠的 Fcs_Dialy。
- 同一輪次後續排產保留已有結果。
- 允許重新優化所有未鎖定排產。
- 已鎖定 GROUP 不得被修改。
- 每次排產完成直接寫入 Fcs_Dialy。
- 更新 LINE_STYLE GRID 的 FCS QTY。

### RETURN 規則

- 從 LINE_STYLE GRID 選擇 GROUP + STYLE。
- 撤回所選款式的未鎖定排產。
- 撤回後自動重新優化其他未鎖定款式。
- 已鎖定 GROUP 保持不變。

### GROUP LOCK 規則

- 按 GROUP 鎖定。
- 鎖定該 GROUP 全部 Fcs_Dialy 排產記錄。
- 鎖定包括生產日期及數量。
- 重新優化時不得移動鎖定資料。

## 04. NEW FCS DAILY MANAGEMENT — 全新界面

另外建立獨立管理頁面，直接管理 Fcs_Dialy。

功能包括：

1. 查詢及查看 Fcs_Dialy。
2. 修改排產資料。
3. 鎖定排產資料。
4. 退回排產資料。
5. 優化 Fcs_Dialy。
6. 保存修改後的結果。

建議支援：
- 按工廠篩選。
- 按 GROUP 篩選。
- 按 STYLE 篩選。
- 按生產日期篩選。

修改後可以鎖定資料，避免下一次 APS 優化時被移動。

GROUP FCS DAILY MANAGEMENT 也可以從此界面進行管理。

## 05. APS FILE

使用現有 APS FILE 作為排產參數來源。

包括：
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

CONFIG SHEET 暫時忽略。

## 06. FCS_APS — 第一階段優先測試

原有 APS 呼叫參數：

FCSAPS=fcs_aps

必須先測試：

1. FCSAPS=False：原有 APS 模式。
2. FCSAPS=True：FCS APS 模式。
3. 比較兩種模式的排產結果。
4. 確認 FCS APS 是否能讀取已有 Fcs_Dialy。
5. 確認能否保留已排產資料。
6. 確認能否繼續安排未排 PO。
7. 確認鎖定資料是否能避免被重新安排。

測試完成前，不修改原有 APS 核心演算法。

## 07. 資料安全及操作原則

- Fcs_Dialy 是目前有效排產結果。
- 新一輪開始時才清空指定工廠資料。
- 同一輪次的後續操作不得清空之前的有效結果。
- 已鎖定資料不得被自動優化、撤回或覆蓋。
- 人工修改及鎖定必須能被後續 APS 正確識別。
- 所有排產操作以指定工廠為範圍，避免影響其他工廠。

## 08. 開發順序

第一階段：測試原有 FCS_APS。

第二階段：建立 NEW POAPS，整合 APS FILE、LINE_STYLE、POUNPLANCE。

第三階段：開發 LINE_STYLE GRID 選款、排產、撤回功能。

第四階段：實現 GROUP LOCK 及全局重新優化。

第五階段：開發獨立 FCS DAILY MANAGEMENT 界面，支援修改、鎖定、退回及優化。

第六階段：完整測試多 GROUP、多 STYLE、多工廠的排產流程。
