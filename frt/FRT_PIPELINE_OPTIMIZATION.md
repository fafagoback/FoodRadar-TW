# FRT 爬蟲、DB、靜態分片流程精簡改版規格

- 盤點日期：2026-12-23（台灣時間）
- 盤點版本：`main` / `bacac12bebd63605c565129052af53674e6316cf`
- 共用 FR 核心版本：`b5c7072bdecef186dce59f1515082aaf85e6da68`（依 FRT config.json 釘選）
- 狀態：**規格與現況盤點已完成；以下改版尚未實作或驗收。**
- 覆核補充：2026-12-23（已對照現行程式碼完成技術覆核與補充建議，見第 9 節）
- 原則：不為了縮短 YAML 而犧牲資料完整性、失敗接手能力、既有商品規則或網站功能。

## 1. 前因後果

FRT 經過多次改版，曾採用資料庫／網站 SQLite 及關聯式資料庫的發布架構，現已改為由 DB16 產出靜態地理分片，再使用 Wrangler 將分片直接發布至 Cloudflare Pages 資料站。前端與資料站分離，網頁改版不需要重新建置及部署全部分片。

目前主流程不需要再產出完整的網站 SQLite，也沒有正式商品資料寫入 Supabase 的步驟。然而，共用 FR 核心、FRT 的適配器及原本 SQL serving 架構仍保留部分舊式中間資料形態、歷史版本相容、過渡期清理、跨 Job 傳輸與重複的驗證步驟。這些並非全部無用：一部分仍是現在的相容契約，必須先改下游才可移除。

本次目標是改掉真正無效的運算、重複資料搬運及無必要的歷史維護工作，而不是將仍必要的工作藏在 Python 或合併 YAML 後便宣稱完成效能最佳化。

## 2. 現行流程（以程式為準）

```text
01 crawl.yml
  全台掃描點計畫 → 15 台探索 → UUID 去重與時段分流
  → SQLite 動態任務池 → 15 台爬蟲（每台 8 執行緒，失敗替補）
  → 爬蟲 16 合併、驗證並保存 HF Raw / 產出本次 DB 輸入 Artifact
  → DB plan（讀取既有 State、尚未入庫 Raw）
  → 必要時轉換歷史舊格式 Raw（raw_index）
  → DB seed（建立店家任務池）
  → 15 台 DB 工作機及必要的接手輪次
  → DB16（成果核對、店家 State 合併、獨立提交歷史 State）
  → Native 中間資料 → Node 投影 → CF 靜態分片
  → frt-static-shards Artifact → 觸發 02

02 pages.yml
  資料站：取得分片 → 版本／血統核對 → Wrangler 部署 → 核對線上批次/CORS
          → 更新 HF State/current 正式指標 → 觸發 03
  前端：獨立建置及部署 CF Pages、目前同時部署 GitHub Pages
        （一般資料批次不重新部署前端）

03 fr-retention.yml
  清理安全檢查 → 舊 Workflow Run 清理 → Artifact 清理
  → 過期 Raw / 舊 State / 舊 DB 殘留清理

04 04_keepalive.yml
  獨立維持儲存庫活躍，不屬於爬蟲資料處理主鏈

pool-worker.yml
  01 呼叫的共用動態工作機與替補、最終結果判定
```

## 3. 實際證據與耗時基準

以下不是模擬或估算，而是讀取成功批次的 Action Job / Step Logs。#423 的四份主要 YAML blob 與盤點的 main 相同。

- [01 #423（早上一般店家）](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51181999898)
- [DB16 Job](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51181999898/job/158130405032)
- [DB seed Job](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51181999898/job/158121050621)
- [02 #238（發布資料）](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51207703168)
- [03 #58（清理）](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51207982431)

| 階段 | 實際耗時／大小 | 觀察 |
|---|---:|---|
| 探索合併及任務池建立 Job | 139 秒 | 其中精簡工作機名冊 40 秒、時段與任務池核對 38 秒 |
| 爬蟲 16 合併及 Raw 上傳 Job | 152 秒 | 合併及上傳 Raw 步驟 122 秒 |
| DB plan | 73 秒 | 歷史輸入 Artifact 上傳 22 秒 |
| DB seed | 157 秒 | 完整歷史輸入 Artifact 4,018,788,183 bytes（4.02 GB）下載耗時 132 秒 |
| DB16 全 Job | 3,577 秒（59:37） | 目前主要改版目標 |
| DB16 平行驗證、合併 State | 799 秒（13:19） | 包含必要工作，不可全部刪除 |
| DB16 Native 建置內部計時 | 1,931.95 秒（32:12） | 約占 DB16 全 Job 54% |
| DB16 Node 投影內部計時 | 13.30 秒 | 不是主要耗時源 |
| DB16 靜態分片建置內部計時 | 552.20 秒（9:12） | gzip、地理分組、歷史及連結等必要工作 |
| 靜態分片產出 Step | 2,597 秒（43:17） | 含上述三階段及其他開銷，不再重複加總 |
| 02 資料站發布 Job | 78 秒 | Wrangler 部署 41 秒，線上驗證 1 秒 |
| 03 清理 Job | 309 秒 | Artifact 清理 278 秒；舊 Workflow 清理 7 秒；HF 清理 6 秒 |

DB16 原始紀錄：`FRT_STATIC_SECONDS={"native":1931.951354242,"projection":13.298925387000054,"shards":552.200088048}`。

#423 分片成品：65,185 家店、12,364,742 筆商品、567 個地理格，611,579,456 bytes（583.25 MiB）；其中 Cell 296.37 MiB、Links 216.50 MiB、Hist 68.01 MiB；最大單檔 3.76 MiB。Native 全 State 店家數 94,595，不等於正式網站顯示店家數；不得為了減少分片容量而把仍須保留的歷史 State 刪除。

#423 的全部 552 個 Job 中 72 成功、3 失敗、477 跳過（約 86.4%）。跳過的 Job 不是實際運行的主機，也不能將其數量換算成節省的 runner 時間；主要代表替補／復原分支的定義較多。

03 #58 舊 Workflow 清理回報 obsolete=[]、deleted_runs=0、deleted_orphan_runs=0、disabled_workflows=[]；HF 清理回報 targets=2、obsolete_hf_db_files=0。這是建議將退役架構清理移出日常流程的實證，不代表未來所有歷史清理都沒有用途。

## 4. 修改清單及具體做法

### P0-1｜DB16 不再反覆建立及解碼舊式中間格式

**涉及檔案／步驟**

- `.github/workflows/crawl.yml` → `db_merge` → 「DB16 直接產出靜態地理分片」
- `frt/sql-serving/release.py` 的 `release()`、`run_projection()`
- `frt/sql-serving/native.py` 的 `build_native()`、`write_native()`、`_write_item_links()`
- `frt/sql-serving/project.mjs`
- `frt/cf-static/build_shards.py` 的 `build_from_native()`
- `frt/sql-serving/direct_state.py`、`frt/serving_preprocess.py`、`frt/bootstrap.py`（涉及共用核心的資料投影與編碼契約）

**現況與原因**：State 合併後先產出 Native 目錄的 relational_stores.jsonl、relational_prices.jsonl、relational_frontend_index.bin、shop_chunks.bin、history_chunks.bin、dictionary.bin、search.jsonl、item-links.jsonl 等，再執行 Node 投影，最後 Python 讀取及解碼這些資料，重新編為網站分片。這不是實際將資料寫入 PostgreSQL 或網站 SQLite，而是沿用此前架構衍生的中間格式。32 分鐘 Native 耗時也包含必要的商品投影、全域字典、排行、搜尋及價格運算，不能直接等同全部浪費。

**修改方式**：

1. 對既有 Native 建置細分效能計時：State 載入、token pools、商品/歷史投影、搜尋列、商品 UUID link、序列化、磁碟 IO。
2. 設計同一份規範化店家/商品資料與寫入介面，能直接輸出最終地理 cell、商品連結和價格歷史，不再把資料先轉成只供下一個程序重新讀取的 SQL 衍生中間列。
3. 優先重用 15 台 DB 工作機既有的 `serving.frames.zst`，僅在依既有契約需全域計算時集中處理，避免同一商品被重複解析／投影／編碼。
4. 保留原有地理網格、三角覆蓋、名稱排序、折扣／實質單價、全域 ID 與歷史資料對應等語意。Node 投影所做的語意檢查不可只因耗時短或舊名稱就移除，須有等價替代。
5. 先以新舊雙路離線測試比較結果，確認可替代後才移除不再被引用的 Native 中間檔生成與轉換程式及相關舊分支；必要期間保持舊版重跑能力。
6. DB16 驗證完成的 State 仍須獨立提交 HF，正式 State/current 只有在線上分片版本確認後才更新。

**驗收**：同一批次、同一份完整 State 與固定的 retention_at 下，新舊可搜尋店家、商品、所有排序、商品詳情、價格歷史、連結、地理查詢與分片解碼語意一致。檢查所有檔案未超過目前切片規格與平台限制、索引可完整解碼、CORS/快取正常。記錄端到端耗時、CPU、峰值 RAM、暫存磁碟、成品容量與可重跑性。不得以省略資料換取縮時。未實測前不承諾具體節省分鐘數。

### P0-2｜DB seed 不再下載 4 GB 完整歷史內容

**現況**：`crawl.yml` 的 `db_plan` 產出 `fr-db-historical-inputs`；`db_seed` 再下載整包後執行 FR 核心 `src/fr_db/hf_plan.py seed`。該 Job 主要需要計畫、來源名冊、Raw 索引／manifest 以核對並建立任務池；現有 `seed()` 並不逐店家讀取完整歷史內容。#423 這包歷史輸入實際 4.02 GB，單次下載 132 秒。

**涉及**：`crawl.yml` 的 db_plan、db_seed、db_workers 與復原分支；FR 的 `src/fr_db/hf_plan.py`、`dynamic_input.py`、`scripts/reuse_run_artifact.py`、`.github/actions/fr-pool-worker/action.yml`；FRT `bootstrap.py` 的補丁、`db_input_repair.py`。

**修改**：

1. 將歷史 metadata/index 與大體積 frames/State pack 分開保存；db_seed 只取得它實際讀取的資料。
2. 維持原本來源 Run、batch ID、SHA256、索引範圍及名冊核對，不得因拆分封包而失去對應關係。
3. 更新所有下載、補抓、接續及 Artifact 保護／清理名單；相容舊 Run，避免正在運行的舊批次被新程式清掉或讀不到。
4. 優先驗證第一項：修改後 db_seed 不再下載完整 pack、建立相同 UUID 任務集合，任務權重一致。
5. 另外研究 15 台 DB 工作機的共用歷史資料傳輸。現行若每台完整下載 4.02 GB，理論總傳輸約 60.28 GB／輪（非實測總量）。可比較按需讀取、基於索引的區段下載／分片預取、既有完整 Artifact 下載。考量網路延遲、重試、自動替補、任務動態分配；不能為了少下載而讓所有工作機固定領取店家或改成更慢的遠端請求。

### P1-1｜日常運算 Raw 與純備份分離

目前 Raw 並非全部純備份。現行 crawler 16 產出 `capture.frames.zst`、`capture.index.json.zst`、`manifest.json`，GitHub Artifact 的本次 Raw 與 metadata 給 DB 使用。歷史或未入庫 Raw 還可能供 replay／重建及接續使用；HF State 與 Workload 也屬於日常運算依賴。

- 盤點 `stream_ingest.py`、`hf_plan.py`、`hf_index.py`、`reuse_run_artifact.py`、`state_recovery.py`、`cleanup.py`、Workload 讀寫者及所有接續路徑。
- 只有確定不被自動流程／網站／復原流程直接消費的備份資料，才可改成單包極限無損壓縮；對真實樣本比較壓縮率、解壓時間及 SHA256 完整恢復，不能猜測壓縮格式。
- 未入庫 Raw、State、索引及 Workload 必須能被正常使用；決定改用 HF Bucket 或其他位置前，另做實際讀寫、費用、容量、權限、流程相容測試。
- 不刪除既有歷史內容，不更改 Raw 180 天與價格歷史 60 天保留原則；純備份搬遷須另有完整功能等價及回復方案。

### P1-2｜移除已退役架構的日常清理，保留必要的資料保護

**涉及**：`fr-retention.yml`、FR `scripts/prune_legacy_fr_workflows.py`、`scripts/cleanup_artifacts.py`、FRT `frt/sql-serving/cleanup.py`、`frt/pipeline_handoff.py`、`bootstrap.py` 內清理相關適配。

- 「刪除已廢止 build-db 和臨時 Workflow 的舊執行紀錄」實際已無目標，移至手動維護，不必每次發布成功後掃全部歷史 Run。
- 舊 HF DB/ 專用 `db_only` 模式、歷史遷移用清理移至手動維護選項；定期清理仍應警示任何非預期殘留，不能靜默忽略異常。
- 目前 `allow_history_squash` 和 FRT_ALLOW_HISTORY_SQUASH 沒有被現行 FRT cleanup.py 消費，清掉不生效的輸入及環境變數；不得新增不可逆的歷史壓縮。
- 建議將重量較大的歷史 Artifact 清理改為每日一次獨立排程，而非每個發布批次都全面掃描。評估儲存峰值、保留期限、並行 Run 安全以及未完成接續資料。
- 若 03 仍負責接續結案後觸發下一次爬蟲，保留此交接或搬至等價流程；不能因改排程而讓接續或下一批漏跑。
- 清理前後檢查最新正式與已計算 State 指標及對應 pack/index 均存在、保護所有運行中／可接續 Run、未入庫 Raw、來源憑證與新舊分片 Artifact。dry_run 保留。

### P1-3｜減少重複的資料驗證、環境初始化和傳輸

- `crawl.yml` 中掃描點及三角網格的爬取前檢查、DB16 合併前檢查，可考慮共用不可變的掃描點雜湊及驗證成果；DB16 仍需核對真實覆蓋名冊、幾何資料與批次身分。不可直接刪除其中一個便宣稱等價。
- 爬蟲 16 與 DB plan 對來源憑證的各自檢查跨 Job 信任邊界，目前均有意義；可研究合併成共用驗證程式和輕量憑證，不得取消跨 Job 的批次、SHA、來源 Run 核對。
- discovery_plan 和 db_plan 都各執行一次 crawl 與 db profile 的 fr-runtime，其中提前準備 crawl/Artifact 套件包可能是為下游工作機預熱快取。先記錄 cache hit、cold start 和跨工作機的總 runner 時間；必要時改為只預熱未命中的快取，不直接移除已證明有用的快取。
- 目前獨立 report Job 僅做中文成果報告（#423 約 7 秒），可把報告併入已具備必要資料和 Job Summary 的階段，保留失敗報告 CSV 與統計可讀性。這不是主要效能瓶頸。
- 同一 Job/同一環境中避免重複安裝；不同 GitHub Runner 相互獨立，checkout/bootstrap/依賴準備不能全刪除。

### P2-1｜將歷史格式相容與重建遷出日常分支

**涉及**：`crawl.yml` 的 raw_index、replay、rebuild_db、resume、resume_db16；FR `hf_plan.py`、`hf_index.py`、`reuse_run_artifact.py` 及接續相關流程。

- 舊 Raw 轉換 Job `raw_index` 只在選中 legacy_batches 時執行，新版 framed Raw 自帶索引；#423 中該 Job 為 skipped。
- 把舊格式轉換、歷史 replay、首次 bootstrap 與 State 重建封裝成獨立維護入口，日常正常增量路徑不必攜帶所有歷史操作的展開定義。
- 若正常流程遇到未入庫的舊格式 Raw，必須明確轉入相容/復原路徑或者安全停止並回報，不得略過批次。
- resume 和 resume_db16 是現行實際復原能力，必須保留自動接手／手動重跑能力；移動入口必須更新所有 handoff、派工參數、來源驗證和清理保護。

### P2-2｜清除真正不使用的 YAML 輸入與輸出

| 檔案 | 原有項目 | 調整 |
|---|---|---|
| pages.yml | promote_release | 實際部署固定 main；此輸入在現行 YAML 中未被消費。確認外部呼叫者不再傳入後移除 |
| pages.yml | deploy_data.outputs.generation / sha256 + verified_data Step | 同 YAML 中未有下游 Job 消費；若沒有外部報告／API 依賴，一併移除，保留正式版本輸出日誌及 State 更新 |
| crawl.yml | discover_once.outputs.batch_count | 同 YAML 中無 needs 引用；移除無用輸出，保留固定 15 台矩陣生成與名冊 SHA epoch |
| crawl.yml | 「保存正式批次供 02 網站部署」及 fr-published-batch Artifact | 現行 02 直接下載 frt-static-shards，並非以此 txt 檔部署；但清理程式仍識別該 Artifact，外部報告／復原腳本亦待清查。無消費者後移除並更新清理保護 |
| fr-retention.yml | allow_history_squash | 移除未生效參數及環境變數；不執行歷史壓縮 |
| pages.yml | dist-gh 建置、GitHub Pages 設定／Artifact／發布／線上驗證 | **條件式**：使用者確認 GitHub Pages 正式停用才移除。先盤點舊入口與轉址，保留 CF Pages 前端及資料站 |
| 04_keepalive.yml | 獨立 keepalive | 不因與爬蟲無關而直接刪除；現行每週一 12:17 檢查，距最近提交滿 30 天才空提交 |

### P2-3｜簡化共用工作機、替補及接手 YAML

盤點當時 crawl.yml 約 1,711 行，pool-worker.yml 約 1,907 行，另有 pages.yml、fr-retention.yml、04_keepalive.yml，合計約 4,066 行。大量替補 Job 模板重複。

- 共用工作機步驟與重複的接手輪次提取成統一模板或合適的 reusable workflow；保留 Google/GAS 與手動 dispatch 的輸入相容性。
- 暫不以減少最大替補台次或重試輪數作為精簡方式；任何變更須另有失敗率和接續實驗。
- 保留 15 個工作機位置、每台 8 執行緒、以任務池一次領一店、工作機失敗自動替補、未完成的店家才接手、Artifact 上傳失敗時不重爬的既有要求。
- 工作機整組最終成功必須以最後有效台次成功提交／上傳成果為準；個別台次的失敗仍顯示失敗，不得吞掉退出碼。
- 保留使用者可辨識的 FRT 01/02/03/04、來源及承接 Run 編號；UI 顯示精簡並非改變成功判定。

## 5. 不得誤刪或改變的功能／資料

| 必須保留 | 原因 |
|---|---|
| HF State 與 computed/current 的獨立語意 | 下一輪增量、歷史價格、店家狀態與正式網站版本確認 |
| HF Workload、大型店名單與時段名冊 | 早晚一般店家、中午大型店家分流；以實際名單和 UUID 核對 |
| 尚未入庫 Raw、當次 Raw 及索引 | 本次 DB、故障接續與未完成批次重算 |
| SQLite 動態任務池、快照、成果名冊 | 不等於已退役的網站 SQLite；爬蟲與 DB 依賴它 |
| 既有店家／商品消失、下架、新店／新菜、價格規則及保留期 | 流程精簡不能重寫商品業務規則，先將當前規則固定成測試 |
| 真實地理覆蓋和三角網格 | 搜尋應維持既有預設距離 3km、最大 5km 及外送覆蓋判斷 |
| CF 資料站與前端分離 | 前端小改版不重部署分片；一般資料發布不重建前端 |
| 正式批次、來源 SHA、資料一致性與併發保護 | 防止錯誤或較舊 Run 覆蓋新資料；保留目前發布與清理安全邊界 |
| 價格歷史、商品連結、折扣排序、查詢所有商品等既有網站功能 | 最終輸出與搜尋結果必須保持語意一致 |

不加回使用者已不需要的驗收關卡；但現有來源完整性、部署版本與防資料遺失檢查不可在無等價替代下移除。「移除無效步驟」不同於不檢查資料可用性。

## 6. 目標流程

```text
01  探索去重 → 時段任務池 → 15 台爬蟲與必要替補
    → Raw 合併（運算輸入 / 已確認純備份分離）
    → 增量 DB 計畫及精簡名冊 → 15 台 DB 工作機
    → DB16 合併 State、直接產出靜態分片
02  取得分片 → Wrangler 發布 → 安全更新正式 State 指標
    前端獨立部署，不隨日常爬蟲重建
03  受保護的定期資料清理（建議每日集中一次）
維護  舊格式轉換 / 歷史重建 / 舊架構清理 / 04 keepalive
```

01 與 02 的大檔 Artifact 傳遞目前有獨立重跑 02、追蹤來源批次的價值，不要只為少一個上下載動作就直接把兩個 Workflow 合併。

## 7. 實施順序與驗收表

建議先固定基準及測試；低風險死參數清除可與 P0 研究並行，避免先動正在運行的資料。實際修改必須基於當時最新 main 檢查差異，而非直接覆蓋 12/23 的版本。

| 編號 | 驗收項目 | 完成證據 | 狀態 |
|---|---|---|---|
| A01 | 以同一份固定輸入重現現行版本，保存基準報告 | commit、批次、耗時、資料數、hash/語意比對 | 待辦 |
| A02 | DB16 新舊輸出語意一致 | 全量店家、商品、歷史、連結、排序、地理範圍比對與網站解碼測試 | 待辦 |
| A03 | DB16 轉換實際縮時 | 至少多輪代表性資料對照，包含大店；記錄磁碟/RAM/CPU | 待辦 |
| A04 | db_seed 不再下載完整歷史 pack | Action 下載清單與 bytes、相同任務名冊及權重 | 待辦 |
| A05 | DB 工作機傳輸方案不拖慢且可自動替補 | 完整下載 vs 新方案實測時間、流量、故障注入 | 待辦 |
| A06 | 早/中/晚分流及任務池正確 | UUID 全量核對、無漏爬及誤抓店家 | 待辦 |
| A07 | 自動替補、Artifact 失敗、重跑及 resume_db16 正常 | 模擬上傳失敗／中斷，實際接手及最終結果證據 | 待辦 |
| A08 | 多 Run、過期批次、清理不互相污染 | 併發、舊批次拒絕、保護名冊、未入庫 Raw 測試 | 待辦 |
| A09 | Raw/State/純備份可正確保留及復原 | 讀寫依賴清單、無損還原 SHA 比對及保留期測試 | 待辦 |
| A10 | 退役清理移出日常，定期清理照常運作 | dry_run 目標及實際清理報告；保留正式及 computed State | 待辦 |
| A11 | 前端與資料站仍獨立 | CF 兩站發布、CORS、最新 manifest、歷史詳情與手機版查詢 | 待辦 |
| A12 | YAML 精簡且未移除必要功能 | 靜態依賴分析、Workflow 調用契約測試、實際成功 Run | 待辦 |
| A13 | 正式上線及可回退 | 最新 main commit、實際 01→02→03 結果（或 03 獨立排程結果）、線上版本及回復指引 | 待辦 |

回歸範圍應包括 `frt/test_workflow_parity.py`、`frt/test_adapter.py` 及 `frt/tests/` 中的 State、工作機狀態、故障接手、歷史保留、分片與前端搜尋測試；修改規格後需更新過時的測試契約，而非跳過測試。任何仍在使用的 FR 共用核心不得直接覆寫／破壞 FR 專案，一併處理 FRT 載入釘選版本及相容補丁。

## 8. 交付與完成判定

實作者應逐項留下變更檔案、前後實測值、完整性比對、故障接續結果、原始 Action 連結。確認所有項目通過後，把實作合併至 main 並按現有 Wrangler 流程發布，驗證正式網站及後續完整爬蟲。不得把僅寫規格、建立 PR、單純縮短 YAML、僅完成離線測試、或未發布的候選程式當成正式完成。

本文件只記錄現況、修改方案與驗收條件，不代表已改動爬蟲、DB、HF 儲存或部署，也不代表已驗證任何預估效能改善。GitHub Pages 是否停用、純備份儲存位置及定期清理頻率為待確認或待實測的設計決策。

## 9. 實碼覆核與補充建議

對照現行 `main` 程式碼（`frt/sql-serving/release.py`、`native.py`、`project.mjs`、`direct_state.py`、`direct_db16.py`、`frt/serving_preprocess.py`、`frt/cf-static/build_shards.py` 及 `.github/workflows/{pages,fr-retention}.yml`）覆核後，**這份規格的整體方向、數據盤點與安全護欄品質很高**，尤其正確抓到 DB16（59:37）與 `db_seed` 下載 4.02 GB 兩個真正的大瓶頸，也沒有落入「亂刪檢查、硬併 01/02、誤刪任務池 SQLite」的陷阱。

但對照實際程式碼後，有以下 **6 個原規格未點破的具體實作瓶頸與風險**，以及 **可先做的低風險 Quick Wins**，建議納入改版設計：

### 9.1 P0-1 的具體浪費點比原規格更明確，且關鍵解耦點在 `project.mjs`

1. **非活躍店（~31%）被做了大量無效的編解碼**：
   - `native.py` 對全量 94,595 家店全部做 `_pack_v3_records`、`shop_chunk`、`history_chunk`、`item-links.jsonl`、`search.jsonl` 編碼與寫檔；但 `build_shards.py` 讀回後才在組裝 cell 時把 `not active or lat is None or lon is None` 的約 29,410 家店直接丟棄。
   - **建議**：在維持全域 ID / 統計 / State 語意不變的前提下，靜態分片路徑不應對非活躍店做商品詳情、價格歷史與連結的重複編解碼。
2. **`uuid_chunks` 在靜態分片路徑完全未被消費**：
   - `native.py` 在 `static=True` 時仍建置並寫出 `uuid_chunks.bin` / `uuid_chunks.jsonl` 並算 SHA256，但 `build_shards.py` 並未讀取它。
3. **價格歷史在 DB16 單一 Job 內被序列化／反序列化達 4 次**：
   - 流程為：`serving.frames.zst` → `ServingCache.histfile`（msgpack 重寫磁碟）→ `_pack_v3_records` → `history_chunks.bin`（`sql_native_codec` 寫磁碟）→ `build_shards.py` 解碼成 Python dict 再寫 `hist/*.json.gz`。直接由 `ServingCache` / worker 產出對接 `hist` 分桶即可消掉中間兩層磁碟編解碼。
4. **`project.mjs` 本身不慢（13.3 秒），但它是逼迫 `native.py` 保留整套舊格式的主因**：
   - `project.mjs --static-only` 實際只替 `build_shards.py` 產出三樣東西：`geo.json`（`seed_mesh.mjs` 外送三角網格）、`store-search.jsonl`（JS `Intl.Collator("zh-TW-u-co-stroke")` 筆畫排序 `name_rank` + `P.norm`）、`timestamps.json`。
   - **建議**：不要保留整個 `native_dir` 中間層只為了餵 `project.mjs`；把「外送三角網格 + 筆畫排序」抽成極輕量的 JSON 輸入給 Node（只傳店家清單、外送點與時間戳），就能徹底切斷 `build_shards.py` 對 `relational_frontend_index` / `dictionary` / `search.jsonl` 的相依。
   - 另外，`release.py` 的 `run_projection()` 每次執行都臨時 `git init` + `git fetch` FoodRadar repo + `npm install fzstd @msgpack/msgpack`，容易受外部網路抖動影響，應移入快取或預先準備。

### 9.2 P0-1 必須防範 16 GB RAM OOM：不可全量常駐記憶體

- GitHub-hosted `ubuntu-24.04` runner 僅有 **4 vCPU / 16 GB RAM**。
- 新架構若把 65,185 家店、1,236 萬筆商品全部一次留在 Python 記憶體再分組輸出 cell，極易 OOM。
- **建議**：採用 **兩階段串流（Two-pass streaming）或按地理格分桶暫存**：
  - Pass 1：只掃輕量全域索引（店家座標 → cell 對應、全域 price/category/tokens 表、計數），記憶體極小。
  - Pass 2：按 cell（或 `hist_bucket`）批次組裝、立即壓縮寫檔並釋放記憶體，同時方便搭配多程序平行。

### 9.3 `build_shards.py`（552 秒）有明顯純 CPU／GIL 瓶頸，並非全是不可縮短的必要時間

原規格將 552 秒歸類為「gzip、地理分組、歷史及連結等必要工作」，但實碼顯示有顯著加速空間且**零格式變動風險**：
1. **GIL 卡住 JSON 序列化 + `compresslevel=9` 過重**：`build_shards.py` 用 `ThreadPoolExecutor(max_workers=4)` 跑 `json.dumps` + `gzip.compress(..., compresslevel=9)`。Python `json.dumps` 受 GIL 限制無法真正四核並行，而 `compresslevel=9` 耗時通常是 `level=6` 的 2–4 倍、體積卻往往只差 1–3%。
2. **`_write_link_blocks` 完全卡在主執行緒**：216.5 MiB 的 Links 分塊直接在主迴圈同步做 `gzip.compress(..., compresslevel=9)`，完全沒丟進背景池。
- **建議**：改用 `ProcessPoolExecutor`（或 `python-isal` 的 `igzip`）搭配實測 `level=6`（確認所有單檔仍遠低於 25 MiB 上限），並將 `_write_link_blocks` 納入並行池。這可作為 P0-1 完整重構前的立即可行止血方案。

### 9.4 P0-2（15 台 DB 工作機傳輸）建議務實分兩階段，避免過度設計

- **階段一（必做、低風險）**：只拆分 `db_seed` 用的輕量 metadata/index Artifact，立刻省下 `db_seed` 132 秒下載時間，100% 不動 15 台工作機的動態任務池邏輯。
- **階段二（先量測再決定）**：對 15 台工作機，切勿在未實測前就急著改成 per-store 遠端 HTTP Range 按需讀取（小請求延遲、429 限流與替補複雜度高）。應先實測「工作機下載 4.02 GB Artifact 實際占 wall-clock 幾秒」；若同區下載只需 1–2 分鐘且 15 台並行，其投資報酬率遠低於把 DB16 從 60 分鐘砍半。

### 9.5 P1-2（03 清理改每日獨立排程）有 Concurrency 撞車與配額風險

- 檢視 `fr-retention.yml`：03 同時鎖定 `foodradar-pages-deployment` 與 `foodradar-database-publisher`，且 `safety` 偵測到 `active_crawl()` 或 `active_deploy()` 時會直接 `allowed=false` 跳過（不重試）。
- 若改成每日固定排程且撞上 01/02，連續跳過會讓每輪 4 GB 歷史包 + 583 MiB 分片 + 15 台 worker Artifact 快速堆積，觸碰 GitHub Artifact 儲存配額。
- **建議二擇一**：
  1. **優先優化 03 本身速度**：#58 清理共 309 秒，其中 **278 秒全耗在 `cleanup_artifacts.py`**。若先找出該腳本為何耗時近 5 分鐘（多半是逐頁/逐筆同步呼叫 API），把 03 壓到 30 秒內，繼續由 02 串接執行反而最安全、不會撞車。
  2. **若堅持改每日獨立排程**：必須排在早／中／晚爬蟲離峰時段、加入 Artifact 總量告警與跳過重試，並且把 `crawl_after_recovery` 的接續觸發責任移回 `02 pages.yml`，避免復原接續被獨立排程卡死。

### 9.6 P2-3（YAML 精簡）的排序與 GitHub Actions 限制

- `crawl.yml`（1,711 行）與 `pool-worker.yml`（1,907 行）精簡屬於**維護性重構，對實際耗時幾乎零幫助**，建議嚴格排在 P0-1、P0-2 穩定上線後再做，不要與資料管線重構混在同一波變更。
- 抽成 reusable workflow 時需留意 GitHub Actions 硬限制（巢狀深度上限 4 層、單次 Run 呼叫上限 50 個 reusable workflow），避免重構時踩雷。

### 9.7 建議調整後的實作節奏

1. **Wave 0（1–2 天內可落地的 Quick Wins，零格式風險）**：
   - `build_shards.py` 壓縮改 `ProcessPoolExecutor` / `igzip` + `level=6` 實測 + `_write_link_blocks` 並行化。
   - `native.py` 在 `static=True` 跳過無消費者之 `uuid_chunks`；`release.py` 的 Node 依賴改快取不每次現場 `git fetch` + `npm install`。
   - 順手清除 P2-2 確認無消費者的死參數（如 `allow_history_squash`、`discover_once.outputs.batch_count`）。
2. **Wave 1（核心縮時）**：
   - P0-2 階段一：拆出 `db_seed` 輕量 metadata Artifact。
   - P0-1：先補齊 `native.py` 細分計時，再將 `project.mjs` 抽成輕量 JSON 呼叫，接著以「兩階段串流 / 分桶」直出靜態分片並做新舊雙路全量語意比對（A01–A03）。
3. **Wave 2（清理與維運）**：
   - 查明並加速 `cleanup_artifacts.py`（278 秒），再評估是否需要把 03 拆每日排程（P1-2）。
   - 依序推進 P1-1（純備份分離）、P2-1（歷史相容入口分離）與 P2-3（YAML 精簡）。

