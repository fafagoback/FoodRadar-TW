# FoodRadar-TW（FRT／省錢怪獸）

## 正式流程

FR 為共用爬蟲、價格、ABA 與資料編碼核心；FRT 以 config.json 的不可變 SHA 釘選共用核心，並使用全台 1,694 個新版 UE 探索點、FRT 獨立任務池及網站位置篩選。

- **01 資料爬取與更新**：15 台爬蟲、16 彙整 Raw；DB 00 建池，DB 01–15 處理店家價格、歷史及上下架，DB 16 合併後直接編碼 SQL 資料，發布 Supabase，保存增量 State。工作機內部 SQLite 僅供計算，不建立網站用 SQLite。
- **02 網站部署**：驗證 SB 已啟用的批次，建立靜態網站及資源版本。GitHub Pages 測試站與 Cloudflare Pages 正式站共用 SQL API。無 HF 網站 DB、無瀏覽器 SQLite WASM。
- **03 清理**：保留目前 State、180 天 Raw（DB 歷史仍為 60 天）；確認兩站均切換 SB 且批次一致，才刪除 HF 舊網站 DB 與過期檔案。不自動重寫 HF Git 歷史。

## 探索座標（2026-12-07 新版）

- 使用核准的 1,694 個陸地座標（本島 1,647、澎湖 16、金門 14、馬祖 5、綠島 2、蘭嶼 5、其他近岸島嶼 5），3 km 幾何模型覆蓋率為 100%；不代表 UE API 實際服務範圍。
- 座標來源為核准的覆蓋圖與 CSV，經緯度維持八位小數。縣市對應使用 g0v/twgeojson 行政邊界（blob 2b1faaae2738113d08fe585c933b2b028a4b8f44），更新升格縣市名稱；簡化邊界之外的沿海 33 點以鄰近行政區補標，離島依實際所屬縣市標記。此標記僅供探索請求與來源追蹤，不改變座標。
- 新點 ID 100001–101694 與舊點 ID 1–1558 分隔；舊 Raw、歷史價格及店家 UUID 繼續使用，不重建資料庫。15 台分工自動依座標清單切分。新爬蟲必須完成新清單全部點位，既有 Run 繼續使用其原本 commit。
- 合法空店家回應仍可算完成一個探索點；實際 HTTP 失敗仍依原有驗證機制阻擋，避免錯誤發布。
- DB16 依當期探索座標建立各地理區域的 Delaunay 三角網格，排除邊長超過 6 km 的三角形（此為網格品質限制，並非配送半徑）。三角形索引以 `delivery_triangles` 存入既有 Meta 表；網站取所在三角形三個頂點的當期 API 店家交集，與使用者設定距離內店家聯集去重。無有效三角形時只依店家距離搜尋。共用邊界以排序後頂點 ID 決定唯一三角形。

## 資料來源

- HF hub-google/Foodradar-TW：Raw 與增量 State。
- Supabase：frt_catalog schema 內的 FRT_ 資料表及批次指標；所有商品查詢、篩選、排序於伺服器完成，瀏覽器只取得結果。
- 以 GitHub OIDC 驗證發布者，資料表不向 anon/authenticated 開放。新批次先分區匯入、驗證，再切換指標；失敗不得替換舊批次。
- GitHub Pages：https://fafagoback.github.io/FoodRadar-TW/
- Cloudflare Pages：https://discount.monsterport.com/ （release 分支）

## 驗收

完整資料筆數、區塊 SHA、六地理範圍、商品 API 結果及更新冪等性須驗證；feature 分支的 validation workflow 只供切換前測試，不屬於正式排程。不可在驗證失敗或 SB 空間不足時切換正式資料來源。

## DB16 SQL 暫存編碼（2026-12-08）

- FRT 正式 DB16 共用 FR 已驗證的商品去重、價格、排序與索引計算，但不再將暫存網站 payload 以 ZSTD-22 壓縮後再解壓。暫存 MessagePack 直接寫入二進位 sidecar，JSONL 只保存資料列與 offset/length；最終 SQL `native-indexed-v2` 仍維持原有編碼、容量測量、SHA 驗證與發布流程。
- Node 搜尋投影和 Python SQL 轉換均能讀取未壓縮暫存格式，也保留舊壓縮格式供離線回歸測試。最終 `frontend_index_bytes` 統計實際發布的索引，而非舊版暫存 V10 壓縮區塊。HF Raw/State、FR、單次 Artifact 及 SQL 待發布 Artifact 不變。
- 以 `frt/tests/test_direct_db16.py` 比對舊壓縮與新暫存格式輸出的 SQL 資料；設 `FRT_TEST_READER_DIR` 指向釘選 FR Reader（含 Node 依賴）時同時比對搜尋投影。正式全量耗時待獨立測試，不宣稱已驗證加速幅度。

- 商品明細、歷史價格及共用 UUID 區塊直接生成最終 SQL 二進位格式，不再經過暫存 MessagePack。商品名稱、分類及共用描述直接保留 Unicode 文字，避免先壓成舊版 CJK 字典再解碼。搜尋欄位仍使用 FR 已驗證的共用 V10 計算邏輯和 Node 中文排序規則；後續已改為直接 SQL 商品列，保留 Node 原生中文排序。

- FRT 專用搜尋輸出直接消費共用核心的商品列（每店依 ordinal 輸出 SQL 搜尋欄），不再生成 V10 商品分組壓縮欄再展開；優惠卡同次計算直接編碼。Node 保留原生中文排序／正規化及地理範圍驗證，不再轉換整份商品索引。DB 工作機完成每店時直接壓縮 State frame，結果摘要留在記憶體，最後仍只上傳一份 Artifact。SQL 最終 JSONL 的不變資料列直接拼接 generation，容量測試直接把已驗證 JSON 陣列傳入 PostgreSQL；正式 RPC 保留 rows_json 原文 SHA 驗證，未更改線上權限或資料庫合約。FR 上游倉庫保持不變，FRT bootstrap 僅對固定版本套用明確的相容性介面。

- DB16 建立 SQL 期間，首次讀取 State 即建立私有、可回收的緊湊列／歷史索引快取；後續商品明細、字典及搜尋索引共用，不重複解壓 ZSTD、解析原始店家 JSON 或重組歷史。快取使用本機二進位暫存（非新 DB，不發布），保留 2 GiB 磁碟安全空間，若空間不足則未快取店家沿用原本讀取路徑；Log 報告店家快取覆蓋率、暫存 bytes、原始 frame 解碼次數及 fallback 次數。獨立 State 驗證仍保留，不取消資料完整性檢查。

## 2026-12-08 SQL V3 無損正規化
- DB1/DB2 正式合併店家與地理資料；不同座標、評價、狀態以精確 override 保留，所有原有商品、Raw、State、60 天保存規則不變。SQL RPC 直接讀合併後資料，不保留舊資料表相容層。
- 搜尋陣列／文字使用 PGLZ 與 512-byte TOAST target；既有分區只在全列比對相同且實際容量下降時重整。
- 商品詳細、字典、前端索引使用已驗證的自適應索引容器；每個完整二進位樹逐節點比對，SQL 可隨機讀取，不需外部解壓。全量 Run 48014508754：497.287 MB → 471.220 MB，RPC hash 一致；歷史全域共用額外增加約 11.33 MB，故不採用。歷史資料保留現有完整編碼，不刪減。
- 新版完整容量以正式建置與發布報告為準；未達 200 MB 不宣稱達標。

V3 最終正式建置：所有發布路徑使用單一新版 Schema。搜尋文字省略已知全空／全零欄位，SQL 還原固定值；全域歷史共用因實測增大而不採用，歷史區塊改用相同自適應無損容器，不移除任何觀察。精確浮點數仍為 FLOAT8，避免例外表及精度變化。發布 SHA 同時包含全部搜尋／地理投影內容。儲存格式標記 frt-normalized-indexed-v3；public RPC 合約不變，無 V2/V3 資料表過渡層。歷史區塊及搜尋文字的新改善尚需下一份正式發布容量報告確認，不預估為已達標。

同批次 DB16 重建：重用已驗證的店家 State，不偽造爬取時間、不改 60 天策略。只允許不同發布 SHA、完全相同 State pack/index SHA 的同批次重建，切換仍採原有原子路由，舊資料分區依確切 generation 退役。正式 DB16 容量測量載入完整 SQL reader，於本機核對來源清單、地理與商品計數、價格排序和實際 RPC 延遲；不增加正式 SB 的驗證 API 呼叫。200 MB 尚待全量實測，不宣稱完成。

### DB 工作機單店預處理

DB01–15 在原有單店運算後，將歷史價格分組、字典候選與頻率、搜尋欄位投影放在原有唯一 GitHub Artifact 的 `serving.frames.zst`。已提交的店家紀錄綁定 State 與預處理 SHA256；DB16 核對後統一映射時間/價格/商品 ID，保持全域 V3 壓縮及正式 SQL 結構不變。舊 Artifact 可接續，未有預處理的店家使用原運算路徑。單店預處理暫存不發布 HF 或 SB。新增等價性與損毀測試：`python frt/tests/test_direct_db16.py`（先執行 bootstrap）。正式 State ZSTD-9 暫不改，須實測整體傳輸後再選擇等級。

#### 2026-12-08 真實資料驗收

- [回歸及傳輸實測 Run 48028725204](https://github.com/fafagoback/FoodRadar-TW/actions/runs/48028725204)：512 店、315,914,072 B 原始資料；不壓縮、ZSTD-1、3、9 的完整壓縮/上下載/解壓耗時約 12.94、4.94、4.93、5.38 秒。解壓 SHA256 全相同。新增暫存採 ZSTD-3；原始 State 保留 ZSTD-9（後續長期封存 HF，不單純是傳輸檔）。
- [真實資料等價性 Run 48029296820](https://github.com/fafagoback/FoodRadar-TW/actions/runs/48029296820)：抽自 Run 47930089760 已完成工作機的 512 店、120,939 商品關聯、624,558 歷史觀測。Native 與 V3 SQL 全部輸出檔案 SHA256 相同。DB16 驗證合併＋native＋SQL 轉換 18.796 → 16.689 秒（樣本 -11.2%）；單台額外預處理 3.056 秒，新增暫存 4,447,102 B（相對 State 16,831,456 B 增加 26.4%）。不是全台 15 台併行的端到端實測，不外推為保證節省時間。
- [空字串字典映射回歸 Run 48029516729](https://github.com/fafagoback/FoodRadar-TW/actions/runs/48029516729)：補上跨店缺值對全域空字串 token 的等價性測試。獨立實驗 Workflow 只存在測試分支；正式爬蟲 Workflow、排程、工作池和發布路徑不新增測試工作或 Artifact。

### 2026-12-08 SQL V3 全量結果與上傳接續
Run 48019569740：本機 PostgreSQL 全量 FRT 268,697,600 bytes、86,897 家、8,634,963 筆商品；31 項來源一致性驗證通過。RPC 商品搜尋（含關鍵字）P50 1425.03 ms/P95 2278.10 ms。正式上傳在 FRT_search_store 遇 HTTP 520 未完成；新版尚未啟用。已加入 520 等暫時性 HTTP 錯誤的指數退避重試及上傳區塊診斷。正式 01 新增手動 `mode=resume_sql`、`source_run_id=失敗的 MAIN 01 Run`，下載完整 `frt-sql-staging`，核對 SHA，重用已收到的 SQL chunk；不重新爬取、合併或編碼，仍檢查批次、容量和 State，不會回滾新批次。無新增排程。200 MB 目標仍未達成。

## 2026-12-08 搜尋地理範圍修正
- 顯示有效店家須符合任一條件：店家實際距離不超過使用者所選半徑（最高 5 km）；或該半徑內至少 3 個不同的最新批次探索點均觀測到同一家店。單點重複紀錄只算一次；半徑外的探索點不算。
- 遠距觀測是配送可能性的推估，並非即時可配送保證。所有搜尋與首頁統計共用 SQL search_scope；DB16 來源驗證及 FRT V10 讀取器同步使用同一門檻。探索點原始資料及爬蟲配置不變。
- 回歸測試：node frt/tests/scope_regression.mjs；python frt/tests/sql_reader_regression.py。


### 工作池與發布穩定性修正
- 401/403：受拒絕的工作機停止 API 請求，正常退出前保存已完成成果；未完成任務退回工作池。429 冷卻與發布成功率門檻不變。
- 爬蟲與 DB 即時心跳回報本機完成數、爬取結果；中央增量計數與有界 RPC，保留每台工作機單包 Artifact。突發 Runner 消失時，未上傳成果仍需重算。
- DB16 完成 SQL 切換後直接呼叫既有具版本防護的退役 RPC；網站驗收獨立。前端有界版本重查與最多兩筆商品 RPC 並行，最新意圖優先。SQL 關鍵字各欄位獨立比對並提前篩選旗標。實際速度需以真實測試量化。

- 429 冷卻期結束即恢復領取，完整保留上游冷卻限制，並獨立記錄冷卻閒置時間。

### 60 天店家及商品實體清理（FRT）
- HF Raw 原始批次獨立保留 180 天（`hf_raw_archive_retention_days`）；共用 FR 核心的 `hf_raw_retention_days: 60` 仍作為 60 天價格歷史與 State 清理合約的啟用條件。兩者不共用期限。
- DB 工作機按最後成功觀測時間滾動清除超過 60 天的店家、商品與價格觀測，不再因 active 狀態而無限保留；仍保護 60 天內的有效價格證據，無效或缺漏時間不盲目刪除。
- 超過期限後重新觀測到的店家或商品，先清除過期身分再套用新資料，因此重新建立上架時間，不會繼承過期價格。以各批次觀測時間處理歷史接續，最後再以共同 retention_at 清理。
- 沿用 DB16 既有 removed_inactive_stores、removed_inactive_products 與 retired_observations 計數（欄名相容，現在也含過期 active 身分）。沒有新增排程或工作池統計。FR 不受此 FRT 專用 adapter 影響。
- 回歸測試：`python frt/bootstrap.py` 後執行 `python frt/tests/test_entity_retention.py`。

- 爬蟲請求間隔恢復 0.18～0.30 秒（保留 FIFO 與 429 冷卻）。每輪中央伺服器預留最後 20 分鐘收尾，停止派發新任務、工作機各自提交一包成果；已關閉或交接中的輪次禁止補機。FRT 最多四輪（約 22 小時爬取上限，不含復原/啟動），接手前核對已提交成果；若仍有未完成任務，停止發布，保留現行網站及已上傳成果。十分鐘統計與取消週期完整備份維持原設定。
