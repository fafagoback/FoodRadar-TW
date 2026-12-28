# FRT 爬蟲、DB、靜態分片流程精簡改版規格

- 盤點日期：2026-12-23（台灣時間）
- 盤點版本：`main` / `bacac12bebd63605c565129052af53674e6316cf`
- 共用 FR 核心版本：`b5c7072bdecef186dce59f1515082aaf85e6da68`（依 FRT config.json 釘選）
- 狀態：**第一批改版已實作並通過離線驗證；正式全流程待驗證（見第 10 節）。**
- 覆核補充：2026-12-23（Gemini 修訂 `dbd10b03`；再覆核歷史決策、回退紀錄及現行實碼，見第 0、9 節。歷史規格保留，實作結果以第 10 節為準。）
- 原則：不為了縮短 YAML 而犧牲資料完整性、失敗接手能力、既有商品規則或網站功能。

## 0. 歷史決策與最高優先限制（實作前必讀）

本次不是第一次討論／嘗試這些最佳化。**以下限制優先於第 4、6、7、9 節任何一般性建議。** 不得將曾經回退的實作直接重新合併，不得以縮時為理由推翻使用者已確認的設計。

| 日期及證據 | 已確認的要求／實際歷史 | 本次處置 |
|---|---|---|
| 11/25、12/01：使用者既有 FR/FRT 架構要求 | FR 為唯一共同核心；FRT 參考 FR 並保持全台適配，不長期維護兩份分叉核心。15 台動態領單店，不能退回預先固定分配。 | **硬限制**：保留 config 中釘選 FR SHA、bootstrap 及共同核心，FRT 靜態分片適配可獨立；禁止再次將整套 FR 原始碼複製進 FRT 或取消 bootstrap。 |
| 12/01：使用者要求比較 2/4/8 執行緒、多進程，結果完全一致 | 不接受直接改 16 執行緒或未經實驗的效能推估。 | 只在隔離 benchmark 比較並行策略；正式爬蟲及 DB 15 台各 8 執行緒保持不變。 |
| 12/01、12/09：使用者拒絕 02/03 額外驗收 | 截圖只做監督；02 只管部署、03 只管清理；不加回瀏覽器、截圖、恢復/快取、重複驗收 Job。 | **硬限制**：新舊 parity、壓縮實驗、故障演練在開發時執行；正式只保留必要來源、部署指標、防舊批次覆蓋及防誤刪等安全機制，不擴張為新的驗收流程。現有 State 指標提交的必要依賴不可擅自切斷。 |
| 12/02：使用者明確要求未經同意不得自建自動排程；[12/21 3cb45c647](https://github.com/fafagoback/FoodRadar-TW/commit/3cb45c647e08a51d8354b6c26a24ddc2281fe931) | 03 的獨立 cron（台灣時間 03:00）以及最近 12 小時判斷確實被刪除。 | **取消先前建議的每日獨立排程**。維持 01→02→03 交接，優化清理 API 掃描；不自行改 GAS 06/12/18 時段或新增排程。 |
| 12/08、12/10、12/15：容量與壓縮研究 | 使用者拒絕提高舊免費 DB 上限、縮短歷史、減少店家商品；要求無損、容量實測。12/15 也已指出前 15 台預處理和 DB16 共用字典原本就存在。 | **不以較大成品換取速度**。gzip-6、igzip、字典切分等只可作隔離對照；未證明實際成品與功能皆不劣於基準，不可上正式。舊 SQL 500 MB 上限不等於現行 CF 切片上限。 |
| 12/08–12/17：工作機要求 | 不為統計修改爬蟲；15×8、動態領取、單包交付；429 不等冷卻直接換台、上傳失敗重傳不重爬；按最後有效台次實際成功上傳判定整個工作機，個別失敗仍紅叉。DB 15 台首輪均無法連線時換中央並重啟整組，接續保留已有成果。 | **硬限制**：保留動態池及中央故障偵測，不能用固定分片、只看 Job conclusion、吞退出碼、無條件清池或復原時重爬替代。保持現行 config 的速率策略及時段，不沿用過時的抓取間隔建議。 |
| 12/11：使用者拒絕 CF / SB Worker（商品資料管線） | 不使用付費後端或外部解壓服務取代免費架構。 | **硬限制**：不引入 Cloudflare Workers、Pages Functions、D1、R2、Supabase 作爬蟲／商品資料運算、儲存及中繼；既存獨立網站回饋資料功能不屬本次改動。 |
| 12/15：既有 DB16 預處理方案；[12/16 227334e4a](https://github.com/fafagoback/FoodRadar-TW/commit/227334e4a8a1f2c5bf30f0a89728bf640b232cf8) | 已有 worker serving.frames、DB16 row-cache、受限 cell/history 壓縮並行；不是從完全單執行緒或無預處理開始。 | 先量測既有契約及快取命中，僅移除實際重複運算；不得失去全域去重與分桶結果。 |
| [12/21 ab3022665](https://github.com/fafagoback/FoodRadar-TW/commit/ab3022665c907417f2a9ef884f5ab696f1e8a47f)、[12/22 cf387c792](https://github.com/fafagoback/FoodRadar-TW/commit/cf387c792) | DB 工作機曾在無法直連中央時仍浪費 3.9 GB Artifact 下載，特地新增 UDP/NAT precheck 與 Runtime API 修正。當前 FR 核心 production 是 local-only。更早文檔曾提議 HF Range，但未找到使用者逐字否決 Range 的證據。 | 只拆 db_seed 的 metadata；不把工作機改回每店遠端 Range、外部 relay 或固定分配。保留 precheck、完整本地下載及 repair，若未來有需求且獨立實驗有顯著收益，再另提案取得同意。 |
| [12/22 107363711](https://github.com/fafagoback/FoodRadar-TW/commit/1073637119812abaf4992258c11a3ce29b89571f) → [bd2464811](https://github.com/fafagoback/FoodRadar-TW/commit/bd2464811bebdcb8a5f7d3918adc798a9e608419) | **曾實作 Gemini 現在提議的直接分片**（shard_prep.py、geo_rank.mjs、build_from_state），同時取消 FR bootstrap、改核心及工作池，之後使用者因 #420 故障明確要求回到中午 12:00 版本。回退移除了該實作。先前故障調查指出 pyarrow、bootstrap 及 coordinator 介面等問題；不能僅據此斷定直出分片演算法本身不可行。 | **禁止 cherry-pick 或整包復活該重構**。只可在固定現行 FR 核心與工作池不動的條件下，以回退前差異作研究參考；先從 DB16 入口、離線已驗證輸入及新舊成品對照開始，逐一提交。 |
| 12/22–12/23：店家/商品留存要求；[a9a96eb8](https://github.com/fafagoback/FoodRadar-TW/commit/a9a96eb8cac78e105e24db3c10823dbf16a17c05) | HF State/價格歷史：60 天；確認店家或商品消失時 CF 應即移除；刻意跳過或爬取失敗時可暫時沿用但最多 24 小時。現行程式 scoped 門檻是 23h、批次時間用 workflow run created_at。12/23 另有前端歷史可能包含已下架商品的待查事項。 | **硬限制**：不把 23h 擅改為 60 天／無限或把 60 天 State 刪成 23h；只發布有效可搜尋內容。已確認消失與未觀測必須分開判定。若現行輸出本身違反規則，單獨修正並驗收，不能以盲目比對舊錯誤結果作正確性標準。 |
| 12/18–12/23：Raw 備份要求 | 只處理未來 Action 中真正純備份的資料，單包、無損、極限小；不得拿既有 HF State、Workload、日常索引或未入庫 Raw 當純備份。須真實實驗，不能因驗收重新向 Uber Eats 抓資料。 | 以現行 180 天 Raw archive / 60 天價格 State 設定為準（舊文件 Raw 60 天是過去版本，不能倒退）。備份搬遷及壓縮須獨立批准實作；不因壓縮而重跑爬蟲。 |
| 12/21–12/23：前端與 release | 目前 Wrangler 固定 main、資料站與前端分離。GitHub Pages 仍有明確部署步驟；不能由 release 分支退役推論 GitHub Pages 網站也已停用。 | 不復活 release branch，不把主流程改回 GitHub Pages 發布資料；保留現有前端入口，除非取得停用該入口的明確要求。 |

來源說明：Git commit/Action 為已核對的實際變更證據；歷史對話回顧中的使用者要求與先前 AI 建議分列。舊規格曾寫 SB 任務池、SQL 上限、HF Range 與 60 天 Raw 等，均不能凌駕後續已採用的 SQLite runner pool、CF 靜態發布及 180 天備份規則。未找到完整原話的事項不標成明確否決。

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
5. 15 台 DB 工作者不在本波修改輸入傳輸。若每台完整下載 4.02 GB，理論總傳輸約 60.28 GB／輪（非實測總量，非 wall-clock）。保留本地 Artifact、直連中央 precheck 與故障 repair；先量測下載占比，禁止未經同意改回 HF per-store Range、固定店家或外部 relay。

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
- **撤回每日獨立排程建議**：12/21 已明確移除 03 cron；維持 02 成功後串接 03 以及獨立手動入口。優先減少 cleanup_artifacts.py 重複 API 查詢、避免不必要全庫掃描，保留同一清理頻率與所有保護條件。
- 保留 03 現有 crawl_after_recovery 交接及其條件，不移回 02、不新增 cron；確保接續或下一批不漏跑。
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
03  02 成功交接後執行受保護的資料清理（不新增獨立排程）
維護  舊格式轉換 / 歷史重建 / 舊架構清理 / 04 keepalive
```

01 與 02 的大檔 Artifact 傳遞目前有獨立重跑 02、追蹤來源批次的價值，不要只為少一個上下載動作就直接把兩個 Workflow 合併。

## 7. 實施順序與驗收表

建議先固定基準及測試；低風險死參數清除可與 P0 研究並行，避免先動正在運行的資料。實際修改必須基於當時最新 main 檢查差異，而非直接覆蓋 12/23 的版本。

| 編號 | 驗收項目 | 完成證據 | 狀態 |
|---|---|---|---|
| A01 | 以同一份固定輸入重現現行版本，保存基準報告 | commit、批次、耗時、資料數、hash/語意比對 | 待辦 |
| A02 | DB16 新舊輸出語意一致 | 全量店家、商品、歷史、連結、排序、地理範圍對照；若舊版已違反明確留存規則，獨立修正並用規則測試，不以保留錯誤為驗收 | 待辦 |
| A03 | DB16 轉換實際縮時 | 至少多輪代表性資料對照，包含大店；記錄磁碟/RAM/CPU | 待辦 |
| A04 | db_seed 不再下載完整歷史 pack | Action 下載清單與 bytes、相同任務名冊及權重 | 待辦 |
| A05 | DB 工作機本地傳輸及 precheck 保持正常 | 同現行下載、修復、動態領取及故障接手；僅記錄下載耗時，另案才研究替換 | 待辦 |
| A06 | 早/中/晚分流及任務池正確 | UUID 全量核對、無漏爬及誤抓店家 | 待辦 |
| A07 | 自動替補、Artifact 失敗、重跑及 resume_db16 正常 | 模擬上傳失敗／中斷，實際接手及最終結果證據 | 待辦 |
| A08 | 多 Run、過期批次、清理不互相污染 | 併發、舊批次拒絕、保護名冊、未入庫 Raw 測試 | 待辦 |
| A09 | Raw/State/純備份可正確保留及復原 | 讀寫依賴清單、無損還原 SHA 比對及保留期測試 | 待辦 |
| A10 | 退役清理移出日常，定期清理照常運作 | dry_run 目標及實際清理報告；保留正式及 computed State | 待辦 |
| A11 | 前端與資料站仍獨立 | CF 兩站發布、CORS、最新 manifest、歷史詳情與手機版查詢 | 待辦 |
| A12 | YAML 精簡且未移除必要功能 | 靜態依賴分析、Workflow 調用契約測試、實際成功 Run | 待辦 |
| A13 | 正式上線及可回退 | 最新 main commit、實際 01→02→03 結果、線上版本及回復指引 | 待辦 |

回歸範圍應包括 `frt/test_workflow_parity.py`、`frt/test_adapter.py` 及 `frt/tests/` 中的 State、工作機狀態、故障接手、歷史保留、分片與前端搜尋測試；修改規格後需更新過時的測試契約，而非跳過測試。任何仍在使用的 FR 共用核心不得直接覆寫／破壞 FR 專案，一併處理 FRT 載入釘選版本及相容補丁。

## 8. 交付與完成判定

實作者應逐項留下變更檔案、前後實測值、完整性比對、故障接續結果、原始 Action 連結。確認所有項目通過後，把實作合併至 main 並按現有 Wrangler 流程發布，驗證正式網站及後續完整爬蟲。不得把僅寫規格、建立 PR、單純縮短 YAML、僅完成離線測試、或未發布的候選程式當成正式完成。

本節為原始交付規格，最新實作與驗證狀態見第 10 節。GitHub Pages 是否停用、純備份儲存位置為待確認或待實測的設計決策；03 現有串接清理頻率及排程保持不變。

## 9. Gemini 第二版方案的逐項審核（含實作歷史）

整體方向可行：P0-2 只拆 metadata 的工作較低風險，DB16 的重複轉換值得移除，但原第二版未充分考量 12/22 直接分片改版失敗及復原、12/21 獨立排程撤銷，以及既有壓縮／動態池要求。以下是修訂後的可執行方案，不是要求重做所有架構。

### 9.1 DB16：有價值，但絕非第一次實作

- `107363711` 已經實作輕量 Node geo/rank helper、worker shard_prep、`build_from_state`，並刪除 Native/project。隨後 `bd2464811` 依使用者要求整體復原。故不得再以取消 FR 核心、改 NAT 選舉、重寫工作池等方式一次做完。本波只動 FRT 的 DB16 靜態輸出適配及必要的、受版本約束的共同介面。
- 非活躍店的 31% 是「全 State 店數 94,595 與 CF 成品店數 65,185 的差額」；不能宣稱所有差額均不活躍或已確認消失。現行 Native `_write_item_links(..., active)` 已存在 active 範圍，`build_shards.py` 亦僅對有座標的 active 店建 cell，history 按 store_cell 迭代。須先用實際計數驗證哪段為無用加工；避免改壞 delivery_points、全域名稱排行、商品 ordinal、共用字典及歷史連結。特別防止 CF 收錄不可搜尋商品的歷史或孤兒連結，HF State 仍保留歷史。
- #423 的 DB16 log 明確記載 `uuid_chunks: 0`。該舊格式檔案可能無消費者，但本批次並未產出非空 uuid chunk；不得把移除空輸出宣稱為主要縮時。確認 header/manifest/test 契約及舊復原消費者，再移除。
- `ServingCache.histfile` / `history_chunks.bin` 的中間編解碼值得剖析；不要把固定四次視為所有店皆實測，cache fallback、未提供 serving frame、同批次來源等分支會不同。先記錄實際讀寫 bytes、編解碼次數；以既有 serving.frames、row-cache 為來源，保留 batch key、mask、商品 ordinal、促銷及金額精度。
- Gemini 所說 project.mjs 只產出三樣資料不完全正確：`--static-only` 仍驗證搜尋資料，並以 link/copy 將 `search.jsonl` 放到 projection 目錄供最終 build_shards 讀取。不能只傳店家清單、外送點和時間戳就刪除搜尋列。應逐個實作等價資料接口，先保留 Node 的筆畫排序、規範化及外送三角語意；不要以語言不同為由自行重寫或簡化。
- 依賴可用版本化 cache 減少 git fetch/npm install；必須保留 `fr_reader_sha`、精確依賴版本、cache key 與 SHA 驗證，無快取時仍可執行。現行 Node 投影主體 13.3 秒，屬次要工作；不是移除唯一 FR 核心的理由。

**實作切分**：先做計時及 fixture → 比較既有 writer 的中間 I/O → 單獨替換一段，逐步輸出直接 cell/link/hist → 全量新舊語意對照 → 才可淘汰舊介面；不得一次重構整條爬蟲。

### 9.2 記憶體與串流：採納，但不可將全量資料搬上 RAM

實測 Runner CPU/RAM/磁碟而非固定假設規格（repo/runner 類型可能不同），記錄峰值 RSS。使用兩階段串流、受控分桶與磁碟暫存；預留磁碟、可恢復或退回現有有界快取路徑。全域字典／名稱排序／價格 tokens 仍須完整，不能各台或各 cell 獨立去重造成跨店語意或容量變化。針對大型店、單格超限、超大 history bucket、worker replacement、RAM/OOM 做開發時測試。

### 9.3 gzip 並行及壓縮：不是「零風險 Quick Win」

- 現行 `build_shards.py` 確實已有 4 執行緒 writer，link gzip 在主路徑同步。thread 的 Python JSON 部分可能受 GIL，但 gzip 壓縮本身不等同全程受 GIL 限制。改 multiprocessing 會增加 IPC、複製及 RSS，未必更快；不可無基準將 552 秒全算可節省。
- **先保留現有 gzip level=9、mtime=0、切片上限和自動細分規則**。可在隔離樣本試驗同步/2/4/8 threads、受限 ProcessPool、可用的相容 codec（如 igzip），並針對 link 分塊測量同步壓縮的占比。保留固定輸出排序、hash/manifest 對應、失敗重試及壓縮後單檔尺寸。
- gzip level=6 即便無損，也可能增大成品、改變分塊數或流量；Gemini 提到的 2–4 倍速度、1–3% 體積差不是本 FRT 實測。不得設定為正式預設。若資料站各分類、全量 bytes、最大檔案、解碼與前端下載均不劣於基準，才有資格提出採用；否則維持原壓縮。純備份另遵循極限小、無損要求。
- 開發實驗使用已有 Raw/State/Artifact，不重新爬取、不將每次壓縮試驗加到正式 YAML。

### 9.4 DB seed：優先獨立實作，15 台工作機本地輸入不改

拆出 db_seed 所用 metadata/index，保留同一份不可變的 plan 和所有來源憑證。4.02 GB/132 秒是原步驟量測，不是保證節省 132 秒；新方案仍須傳 metadata，需量測總 01 關鍵路徑。原完整歷史 Artifact 暫保留給 DB workers、resume/replay/repair。確認 metadata 的命名與舊 consumer 相容、清理保護更新後，再考慮消除 metadata 重複副本。

此前曾專門修正 3.9 GB下載前的中央連線檢查；不移除 DB precheck、更不把所有店家改成遠端 Range。Range 是舊規格考慮過的方案而非已證實的使用者逐字否決，現行 local-only 行為仍需保留。15 台平行下載的總流量不能直接等於總耗時。

### 9.5 03：保留 02 成功後串接；不可再改每日獨立排程

12/21 commit 已移除獨立 schedule，而且使用者此前明確要求未經同意不要建立自動排程。因此取消原文「二擇一」的獨立排程選項。

- 先釐清 cleanup_artifacts.py 278 秒的實際 API 數量、重複查詢與耗時，不承諾直接壓成 30 秒。
- 保留 02→03 交接、併發鎖、active_crawl/active_deploy 檢查、防誤刪及 crawl_after_recovery。
- 歷史廢止 workflow 清理可以從日常移出，前提無依賴；不因此降低正常 Artifact/Raw/State 清理頻率或重新加入獨立 cron。

### 9.6 YAML 只是最後的維護性改版，不是縮時成果

保留 15 個工作機、替補台次、中央故障整組接手、工作機最後有效成果判定、來源 Run/attempt 及 resume_db16。477 個 skipped Job 不是實際耗時。抽出 reusable workflow 前按 GitHub 現行官方限制與實際展開 Job 數核對，勿沿用未核實的巢狀 4 層／50 次呼叫說法；必要時保留現行 job 拓撲，僅以共用 action/script 消除複製。外部 dispatch/GAS 的相容參數清查後才刪。

### 9.7 修訂的實作順序（分次提交、每波保留可回退）

| 波次 | 允許實作 | 不允許同波變更 |
|---|---|---|
| Wave 0 | 既有輸入建立基準、細分 DB16 計時、盤點消費者；低風險死輸出／參數確認後移除 | 不重爬、不改壓縮等級、不重構 FR、不修改排程 |
| Wave 1 | P0-2：db_seed metadata/index 依賴拆包，保持原工作機資料讀取契約 | 不改 15 台傳輸方式、NAT、pool、工作機數及執行緒 |
| Wave 2 | P0-1：在現行 bootstrap 之上，逐段去除 DB16 中間轉換；隔離測試 parallel writer、link 壓縮和 cache | 不復活 12/22 全套重構；不降低正式壓縮、不改全域去重、資料保留及網站功能 |
| Wave 3 | 03 清理 API 優化、已退役清理移出日常；相容入口及 YAML 維護性整理 | 不新增 03 cron、不搬動 crawl_after_recovery 或刪掉復原能力 |
| 獨立議題 | Raw 純備份單包壓縮／遷移、已知網站過期實體與價格歷史漏篩等規則修正 | 未取得完整樣本與規則確認前，不與效能重構混合、不動現行 HF State/Workload |

以上各波只使用必要的已存資料做開發測試，完成後按既有發布方式驗證，避免將測試堆入 02/03。每次提交前確認當時 main、active Run、回退路徑與舊版資料契約。若無法滿足第 0 節硬限制，停止該項而不是自行修改需求。以上為原始規格，最新實測見第 10 節。


## 10. 2026-12-23 實作與離線測試結果

基於 main `b80cd8a86d95d789a64bb3e0ad304fbf29f8397b`，保留 FR core / reader 的原釘選、15×8 工作機、時段分流以及 01→02→03。一次提交以下獨立變更，未修改 FR 倉庫。

| 項目 | 已實作 |
|---|---|
| DB seed | 同一 plan 額外發布獨立 metadata artifact，SHA256/size 驗證；舊 Run 缺少精簡 artifact 時退回原本完整輸入。15 台 DB 工作機、precheck、repair 不變。#423 歷史 artifact 4,018,788,183 bytes，所需 prior index 6,258,641 bytes（另加 prepared.json），預估歷史部分下載量減少 99.84%；非整個 Job 的實測。 |
| DB16 | FRT static-only 使用 C MessagePack codec，跳過不必要 CJK 編碼/解碼，逐 chunk 寫入與有界讀取，跳過無活躍商品店的靜態 cache 加工；保留 Node 幾何/排序/搜尋語意及必要中間檔。舊 codec 可透過 FRT_LEGACY_STATIC_CODEC=1 選用；不復活 12/22 全套重構。 |
| 靜態分片 | link gzip 與既有 4-thread writer 共用有界佇列，維持 gzip 9、mtime=0、25MiB 切片，輸出順序一致；不使用額外服務。 |
| 03 | read-only artifact owner 查詢並行，dry run 去除重複快照；舊 workflow 清理改為明確手動開關，舊 DB/ 檔案日常僅提示，保留獨立清理；正式保護、180 天 Raw、60 天 State 均不變。 |
| YAML | pool-worker.yml 1906→1164 行，抽出三組共用腳本，原 16 台次判斷、條件、輸出逐一核對完全一致。移除無消費者的輸出與 dead 參數、統計併入 ingest，不刪復原工作。 |

### 離線驗證（使用既有真實 Action 成果，不重爬）

| 批次樣本 | 可搜尋店／商品 | Native+Node+分片舊→新 | gzip 檔數／總 bytes 舊→新 |
|---|---:|---:|---:|
| #423 早間 worker 樣本 | 3,673／103,544 | 25.48→24.18s（約 5.1%） | 594／5,855,429→5,855,427 |
| #424 午間 197 店樣本（包含該 worker frame 最大 20 店） | 150／178,447 | 34.82→32.01s（約 8.1%） | 364／9,655,626→9,655,627 |

兩組以同一份已驗證 artifact 及來源、相同樣本地理名冊對照，同組所有 cell/link/history gzip byte-for-byte 一致；manifest 除資料 generation 與 SHA256 識別欄位外完全一致（總體微小 bytes 差為 manifest）。此為單輪樣本時間，並非全台 Runner 時間或多輪峰值 RAM 證明。61 項離線測試通過（45 項 workflow/seed/cleanup/recovery/shell，11 項 DB16/cache，5 項實際釘選 Node 靜態分片）。無額外正式驗收 Job。

### 尚待確認／不在此次改動範圍

- A01–A03：完成代表性樣本與相等輸出；未完成全台全量、多輪磁碟/RAM/CPU 測量。A04：完成拆包/驗證/舊版 fallback 測試，正式下載實際 bytes 尚待觀察。A05–A12：相關離線回歸已通過，實際完整排程、故障接手、線上發布仍需實際證據；A13 未完成正式整輪驗證。原第 7 節不得視為全部通過。
- 為避免破壞已知復原契約，保留條件式 raw_index/replay/rebuild、fr-published-batch、promote_release 相容入口、必要 Node 投影及有界暫存；不宣稱全面零中間格式。未證實無消費者的入口不刪除。
- 純備份 Raw 壓縮搬遷、既有資料留存規則與搜尋結果規則修正為獨立議題，不混在此效能改版。不新增排程、不重爬驗收。
- 回退方式：若發現新靜態 codec 問題可使用原 codec 選項；全套變更可回退本提交。正式排程成功後應記錄 01→02→03 Run、實際 seed 下載量及 CF 最新 manifest。
