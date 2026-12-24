# FRT 徹底脫離 FR（完全獨立運行）架構移轉與風險控管計畫

- 建立日期：2026-12-24（台灣時間）
- 基準版本：`fafagoback/FoodRadar-TW` `main`（`2298b04`，原盤點起點 `291703d`）
- 目前釘選上游 FR 版本：
  - `fr_core_sha`: `b5c7072bdecef186dce59f1515082aaf85e6da68`
  - `fr_web_sha`: `07cc71eac6af49ec8b143b665ab1bb6c39e1ab79`
  - `fr_reader_sha`: `8a6c432c852d6a8496dec57d5813e321b8eb915d`
- 狀態：**2026-12-24：第 1–7 節解耦已進行本地施工與驗證，正式週期驗證待完成；第 8 節效能研究仍未實作。**
- 覆核依據：`FRT_PIPELINE_OPTIMIZATION.md` 第 0、9、10 節，FRT main 現行 bootstrap、config、prepare_web、DB16 release、seed_mesh、pool_slot_result、五個 workflow、State recovery 與 public_asset_guard，及釘選 FR 的 state_checkpoint、discovery_coverage、keepalive；另審核 Gemini 補充的 Run #422/#424/#428/#429 耗時及 12/22 回退 commit；第 8 節區分已確認實碼、原稿轉述的數據與待實測假設。施工前仍須以當時最新 main 完整掃描並實測，不能將本次靜態審查當成已通過。

---

## 1. 目標、最高原則與歷史決策覆蓋

### 1.1 目標
讓 `fafagoback/FoodRadar-TW`（FRT）**徹底脫離** `fafagoback/FoodRadar`（FR），所有程式碼、前端原始碼、資料分片編解碼模組、GitHub Actions Composite Actions 與 Workflows 皆完全自給自足。未來無論何時將 FR repository 設為封存或永久刪除，FRT 的 **01 爬蟲與靜態分片建置、02 資料與前端雙站發布、03 儲存空間清理、04 維持活躍、所有自動化測試** 都能零中斷正常運行。

### 1.2 覆蓋既有歷史限制
- 本計畫依據使用者 2026-12-24 明確指示，**正式覆蓋** `frt/FRT_PIPELINE_OPTIMIZATION.md` 第 0 節中「FR 為唯一共同核心、保留 bootstrap、禁止將 FR 原始碼收編進 FRT」之 11/25、12/01 歷史限制。
- 其餘既有硬限制（15×8 動態領單店、UDP/NAT precheck、60 天價格歷史 State、23 小時 scoped 留存、180 天 Raw 備份、零 Supabase/Workers 商品管線、CF Pages + GH Pages 雙站分離等）**全部維持不變**。

### 1.3 核心施工原則：純解耦、零演算法改寫（Lift-and-Shift First）
記取 2026-12-22 Run #420 回退教訓（commit `1073637` → `bd24648` 當時同時混做「取消 bootstrap」與「重寫直出靜態分片與工作池」，導致 `pyarrow` 依賴、bootstrap 與 coordinator 介面同時出錯）：
- **本次嚴格只做「脫離 FR」與「收編現行已驗證運作中的程式碼」**。
- **不順手改寫**爬蟲邏輯、動態工作池協議、DB16 靜態分片演算法、前端篩選／排序商業邏輯。
- **以現行執行結果的位元組契約為基準**：移轉前後，核心資料契約雜湊（`direct_contract_digest`）、靜態分片輸出結構、前端部署產物必須維持等價。

---

### 1.4 歷史否決與不可回退清單（優先於下文）

**支持徹底解耦，但只解除過去「FR 唯一共同核心」這一條限制；不是授權重新設計 FRT。** 以下參考使用者過往要求及 `FRT_PIPELINE_OPTIMIZATION.md` 第 0、9、10 節；未有原話的 AI 建議不冒充使用者否決。

| 既定要求／實際回退教訓 | 本次必須維持、不再提出的方案 |
|---|---|
| 12/22 #420 回退（`107363711` → `bd2464811`） | 不 cherry-pick 舊重構、不復活直接分片 build_from_state/shard_prep，不重寫 coordinator 或移除必要中間格式；使用最新實際 post-bootstrap 結果，保留 12/23 已做的 seed metadata 拆包、C MessagePack、有界佇列、舊成果 fallback 與 03 API 優化，不覆蓋回 FR 原版。 |
| 15 台爬蟲、15 台 DB，各 8 執行緒，動態領單店 | 保留 Git Ref 原子鎖／租約、任務識別、單包 Artifact、UDP/NAT precheck、中央無法連線時整組接續，保留已完成工作及 checkpoint。不改固定分片、16 執行緒、不改遠端逐店 Range 或外部 relay（未證明更好亦非本次需求）。 |
| 403/429 與工作機判定 | 保留現行 8→6→4.17 req/s、429 即替補不等冷卻，403 按現行停止規則，上傳失敗重傳而非重爬。每個邏輯工作機 1–16 台次（初始＋15 次替補），個別成功/失敗如實顯示；以最後有效台次完整成果成功交付為工作機結案依據，不能只看整組 Job conclusion 或用 continue-on-error 把失敗變綠。95% 發布門檻及終端名冊核對保持現行規則。 |
| 12/09 拒絕 02/03 額外驗收、12/21 移除 03 獨立 cron | 02 部署、03 清理，不再新增瀏覽器、截圖、重複驗收 Job 或多重輪詢；開發時做回歸。保留 State 提交必要來源、資料 generation、校驗、防舊批次覆蓋與防誤刪；不新增 GAS/03 排程、不讓 04 串接每個 Run。04 保留現行週一與手動入口、未滿 30 天不空提交。 |
| 三時段、價格及留存 | 保留 06/12/18 GAS 與 slot=auto 行為、早晚一般店/中午大型店與分類抓取策略；不擅改探測點、分頁/API、促銷/ABA/既定價格規則；搜尋限 5km、預設 3km。已確認消失的店/商品依既定規則移除；刻意沒抓或抓取失敗時最多現行 scoped 23h（使用者上限 24h），不讓 CF 收錄過期/不可搜尋店商品，不把 60 天價格 State 當成網站有效資料。 |
| 免費、無損、極小體積 | 不引入 Workers/Pages Functions、D1、R2、Supabase 商品管線、付費中繼或新 DB。保持 gzip 9、mtime=0、25MiB 切片與有界分桶；State 60 天、Raw archive 180 天，`hf_raw_retention_days=60` 是不同執行設定而非 archive。未入庫 Raw、State、Workload、索引、復原用資料不得當純備份；真正純備份單包無損最大壓縮及 Bucket 搬遷是獨立實測案，不在此次改動或重爬。 |
| 雙站及 12/24 隱私要求 | CF 資料站、CF 前端、GH 前端保持分離；不恢復 release 分支、不停 GH Pages、不改定位、UI、分析封裝、回饋。兩站與資料站的公開內容不含 FR/FRT Git repo、HF 網址、舊 pin、原始 commit、內部識別、source map；GH Pages 自身網址為已知例外。保留既有公開產物 guard，不部署內部 reader/測試/MD/設定。 |

**已知偏差不能用「新舊一致」當正確性標準：** 現行 `frt/pool_slot_result.py` 仍以最後 non-skipped Actions job conclusion 判定（要求 16 台次可見）；這不等於已證明該台次正確完整上傳 Artifact。此前使用者多次要求兩種工作機均以最後有效交付成果判定。遷移時核對最新工作機修正、Artifact 與接手來源的實際契約；若仍只取 conclusion，列為既存 bug、獨立提交直接替換舊判定，不疊第二套判定，也不要在本次純解耦順手重寫。回歸包含第一台失敗第二台成功交付、最終台失敗、未上傳/錯誤來源 Artifact、skipped、API 不完整、rerun；個別台次失敗不得被抹掉。其他既存偏差也分案處理。

---

## 2. 現況盤點：已識別的 5 類 FR 依賴與待確認的間接依賴

原稿盤點透過 **3 個不同 FR commit SHA** 產生以下 **5 類直接／測試依賴**；本次已核對相關主入口，但不是全依賴閉包證明。施工前須補查 D6 與其他間接引用：

| 編號 | FRT 檔案 / 觸發點 | 依賴的 FR 來源與 SHA | 實際拉取與使用方式 | 若 FR 被刪除的影響 |
|---|---|---|---|---|
| **D1** | `frt/bootstrap.py`<br>（被 `crawl.yml` 呼叫 **21 次**、`pool-worker.yml` **16 次**、`fr-retention.yml` **1 次**，合計 **38 處**） | `https://github.com/fafagoback/FoodRadar.git`<br>@ `fr_core_sha` (`b5c7072b`) | 1. 複製 `src/`、`scripts/`、`web/`、`tests/`、`docs/`、`*.md`、`requirements*.txt`、`.github/actions/`<br>2. 複製 4 個 FR workflow 到 `frt/.upstream-workflows/`<br>3. 覆蓋 7 個 FRT 檔案到 `src/` 與 `.github/actions/`<br>4. 對 24 個 FR 檔案做 in-place 字串替換補丁<br>5. 合併 FR `config.json` + 1,694 探索點寫回 `config.json` 並寫出 `fr-core-revision.txt` | **01 爬蟲／DB、03 清理全數立即失敗** |
| **D2** | `frt/prepare_web.py`<br>（被 `pages.yml` 的 `deploy_web` 呼叫） | `FoodRadar.git`<br>@ `fr_web_sha` (`07cc71ea`)<br>＋ `fr_reader_sha` (`8a6c432c`) | 1. 從 `fr_web_sha` 複製 `web/` 與 `tests/web_session_restore.cjs`<br>2. 從 `fr_reader_sha` 讀取 `web/app.js` 與 `scripts/apply_fresh_dashboard.py`<br>3. 刪除 6 個舊 SQLite/V10 JS，再執行 ~1,400 行字串替換套用 FRT UI、SEO、響應式、多欄排序、分組特價、地址搜尋、回饋與分析埋點 | **02 純前端部署立即失敗** |
| **D3** | `frt/sql-serving/release.py` → `project.mjs`<br>（被 `crawl.yml` 的 `db_merge` / DB16 呼叫） | `FoodRadar.git`<br>@ `fr_reader_sha` (`8a6c432c`) | 臨時 `git fetch` FR 至暫存目錄，安裝 `fzstd@0.1.1`、`@msgpack/msgpack@3.1.3`，供 `project.mjs` 載入 `web/sqlite-catalog.js`、`web/catalog-v10-engine.js`（以及傳遞相依的 `web/sqlite-storage.js`） | **01 DB16 靜態分片產出失敗，無法更新資料** |
| **D4** | `.github/workflows/04_keepalive.yml` | `uses: fafagoback/FoodRadar/.github/workflows/04_keepalive.yml@b5c7072b` | GitHub Actions Reusable Workflow 直接遠端呼叫 FR 的 keepalive workflow | **04 每週排程報錯失敗** |
| **D5** | 測試與契約檔案<br>（`frt/test_adapter.py`、`frt/test_workflow_parity.py`、`frt/tests/*`） | 依賴 `bootstrap.py`、`prepare_web.py`、`.upstream-workflows` | 多個測試標註需先執行 `bootstrap.py` 或 `prepare_web.py`；部分斷言直接讀取 `frt/bootstrap.py` | **CI 與本地回歸測試失效或誤報** |

---

### D6（覆核新增）：隱性 Git 歷史依賴

釘選 FR 的 `src/state_checkpoint.py` 中 `_historical_digest()`、`compatible_direct_contract()` 多個舊版分支會 `git show <FR_SHA>:<file>`。搬現行 src 不會帶入這些 Git object，淺層 FRT checkout 未必可查到，絕不可在 FR 刪除之後才發現舊 State/接續不能還原。先核對現行 FRT 的 checkpoint、歷史 digest、receipt 及 resume/replay/rebuild 實際路徑；若需要舊相容分支，遷移時將**已驗證且必要的歷史契約證據**（精確 ref/blob/digest 及必要小型 fixture）封存為 FRT 非公開 runtime 資源，改為本地嚴格查證。FR-only 分支僅證明無 FRT 消費者後才刪。禁止匯入整個 FR Git 歷史、執行時向 FR fetch、放寬未知 digest、假造相容值或重建覆蓋 60 天資料。

補查 git show/fetch/clone、GitHub API repo 參數、remote reusable action、submodule/LFS、歷史 SHA、config/env 預設、cache fallback、測試 fixture、腳本依賴的步驟名稱、外部排程及舊 artifact 結構；現行 FRT Actions artifacts 和 HF 資料不是 FR 依賴，不能誤刪。

## 3. 周邊系統與外部資源影響盤點

以下為程式設定可辨識的外部資源；尚未逐項核實外部帳號權限、GAS、HF 實際內容或部署設定，不能僅靠名稱宣告獨立。所有既有外部資源及相容契約不變：

| 系統 / 資源 | 目前設定 | 與 FR 的關係 | 移轉注意事項 |
|---|---|---|---|
| **HuggingFace Dataset** | `hub-google/Foodradar-TW` | **配置獨立（待實測）**（非 `hub-google/FoodRadar` 或 `hub-google/UberEat`） | 區分舊 compact checkpoint digest 與現行 `frt-incremental-state-v1` receipt；同時保留 State/current、State/computed、versions pack/index 與必要 pending、舊版復原；不可造成 60 天歷史失效、倒退或重算 |
| **Cloudflare Pages（資料站）** | `monsterport-discount-data`<br>（`discount-data.monsterport.com`） | **配置獨立（待實測）** | 維持 `dist-data/` 與 `_headers` CORS／快取結構不變 |
| **Cloudflare Pages（前端站）** | `monsterport-discount-static`<br>（`discount.monsterport.com`） | **配置獨立（待實測）** | 維持 `dist-cf/` 產物、SEO（`index, follow`）、公開 `version.json` 契約不變；不新增驗收 |
| **GitHub Pages（備援前端）** | `fafagoback.github.io/FoodRadar-TW/` | **配置獨立（待實測）** | 維持 `dist-gh/`（`noindex, follow`、無 `robots.txt`/`sitemap.xml`）不變 |
| **Supabase（意見回饋）** | `unapiwajmgqqtdkixaab`（`frt` schema） | **配置獨立（待實測）** | 保留 `frt/feedback.js`、`feedback.css`、`frt/sql/frt_feedback_schema.sql` 不動 |
| **地址搜尋服務** | `lab-google.github.io/Address/`<br>`hub-google.github.io/Address/` | **配置獨立（待實測）** | 保留地址功能及現行本地鏡像，不重新露出 Address Git repo 網址 |
| **GAS 排程器（06/12/18）** | 呼叫 `fafagoback/FoodRadar-TW` 的 `crawl.yml` | **配置獨立（待實測）** | 不得更改 `crawl.yml` 檔名與 `workflow_dispatch` inputs（`mode` 等） |
| **GitHub Secrets / Vars** | `HF_TOKEN`、`CF_ACCOUNT_ID`、`CF_API_TOKEN`、`ANALYTICS_*` 等 | **現行 Workflow 使用 FRT 設定** | 核對實際 FRT Secrets/Vars 與外部存取權限（不讀取秘密值）；`.github/actions/fr-runtime/action.yml` 內嵌後快取鍵維持穩定 |

---

## 4. 詳細移轉架構與實作步驟

以下 6 個模組（A–F）在同一隔離候選分支完成（含 D6），整套核對後一次合併 main。**不可分波把混合狀態部署到 main**：現行 bootstrap 發現既有 `src/`、`web/` 等會直接拒絕執行（`FRT contains a duplicate FR component`），收編 runtime 與移除 bootstrap 引用必須同一切換生效。

### 模組 A：收編 FR 核心程式與 Composite Actions（消除 D1 主體）
1. **以現行已驗證的 post-bootstrap 狀態為唯一基準**：
   - 在舊版隔離乾淨 checkout 執行一次現行 `frt/bootstrap.py`，確認 pin 和最新 main，完整套用所有 FRT 補丁，建立實際 runtime 路徑、SHA256、檔案模式與依賴清單；禁止在候選收編樹重跑 bootstrap。前端在另一乾淨 checkout 組裝，不能混用 core web。
   - 將以下必要執行期檔案直接收編提交進 `FoodRadar-TW`：
     - `src/`（含 `src/fr_db/`、`src/runner_pool/` 與 FRT 覆寫進去的 6 個模組）
     - `scripts/`（所有爬蟲、DB、清理、修復腳本）
     - `.github/actions/`（`fr-runtime`、`fr-pool-worker`、`fr-dynamic-crawl` 含 `wait_retry.cjs`）
     - `requirements.txt`、`requirements-crawl.txt`、`requirements-retention.txt`
     - `tests/`（僅收編對核心模組有效的測試；原本被 `bootstrap.py` skip 的 FR 專屬歷史 Git commit 測試與 FR workflow 接線測試不再攜帶或明確移至 FRT 測試契約）
2. **不收編 FR 過時／無關檔案**：
   - 不複製 FR 的 `PRD.md`、`PRICE_V2.md`、`PROJECT_SPEC.md`、`WORKFLOWS.md`、`docs/`（這些是 FR 單點架構文件，留在 FRT 只會誤導後續維護）。
   - 不複製 FR `fr_core_sha` 的 `web/`（FRT 前端來源是模組 D，不可混用兩套 `web/`）。
   - 不複製 `frt/.upstream-workflows/`（不再與 FR workflow 比對）。
3. **消除雙份真源（避免日後改一邊忘記改另一邊）**：
   - 目前有 7 個 FRT 檔案原本是透過 `bootstrap.py` 複製進 `src/` 與 `.github/actions/`：
     - `frt/national_discovery.py` → `src/national_discovery.py`
     - `frt/workload.py` → `src/frt_workload.py`
     - `frt/entity_retention.py` → `src/fr_db/frt_entity_retention.py`
     - `frt/serving_preprocess.py` → `src/fr_db/frt_serving_preprocess.py`
     - `frt/db_precheck.py` → `src/runner_pool/precheck_db.py`
     - `frt/db_input_repair.py` → `src/fr_db/frt_db_input_repair.py`
     - `frt/wait_retry.cjs` → `.github/actions/fr-dynamic-crawl/wait_retry.cjs`
   - 收編後，以 `src/` 與 `.github/actions/` 內的檔案作為**唯一實作**；若 `frt/tests/` 有直接 import `frt/<module>` 者，改為指向 `src/`（調整消費者與 import 後直接移除重複副本；有實證舊 artifact/外部入口相容需求才留最小薄轉接，列明消費者與理由），確保全 repo 零重複實作。
4. **清除內嵌檔案中的殘留 FR 預設值**：
   - 盤點 `src/`、`scripts/`、`.github/actions/` 內所有文字，確認無指向 `fafagoback/FoodRadar`、`hub-google/FoodRadar`、`hub-google/UberEat` 的預設值（**注意：不得改動 `DIRECT_LAYOUT_CONTRACTS` 清單內任何檔案的位元組（實碼所遍歷的集合，不限於 `DIRECT_CONTRACTS`，另含 template/repack/payload），見第 5 節 #1**）。

### 模組 B：解耦 `config.json` 與 1,694 探索點載入（消除執行期覆寫 `config.json`）
目前 `bootstrap.py` 會在每次執行時把 FR `config.json` + CSV 1,694 點位合併回寫覆蓋 `config.json`。脫離後改為乾淨的靜態設定 + 單一 CSV 真源：
1. **靜態化 `config.json`**：
   - 移除 `fr_core_sha`、`fr_web_sha`、`fr_reader_sha`。
   - 以原 bootstrap 完整輸出 config 逐欄核對全部消費者及 ENV 優先序，而非只補下列幾個欄位。FR 原 config 還有 latitude/longitude 等預設，未證明無消費者前不刪；不可當作全台範圍替代。保留 FRT 兩種 HF 留存值、時段、速率、閾值等所有現行值：
     ```json
     "discovery_scope": "custom",
     "discovery_expected_points": 1694,
     "max_pages": 0,
     "workers": 1,
     "discovery_grid_spacing": 0.04
     ```
   - **不將 1,694 個點位硬編碼塞進 `config.json`**，避免 `config.json` 膨脹至數千行並產生與 CSV 雙份漂移風險。
2. **統一從 `data/seeds/taiwan_scan_points_3km_land_only.csv` 讀取並驗證**：
   - **Python 端**：建立 `src/frt_seed.py`（承接原 `bootstrap.py` 的 `points_from_ue_csv()` 完整驗證：1,694 筆、ID 100001–101694、台灣經緯度邊界、`radius_km == 3`、`is_on_land == TRUE`、22 縣市全齊、座標序列 SHA256 == `b2f6fadb420dc25982b8c95b2ce4d6cd43c4028173719b5797bbf728c588158c`（現行為逐點 `lat:.8f,lon:.8f\n` ASCII 序列，不是 CSV raw SHA256；維持點位唯一性））。更新 `src/discovery_coverage.py` 的 `get_points(config)`，當 `scope == "custom"` 且未內嵌 `discovery_points` 時，直接從 `config["scan_points_csv"]` 載入並驗證。
   - 全 repo 查清直接讀取 config.discovery_points 的消費者，而非只改 get_points 和 Node；統一由同一 CSV 與點位介面提供，維持 ID 字串、排序、county、精度及三角網格，不改 3km 網格。
   - **Node 端**：更新 `frt/sql-serving/seed_mesh.mjs` 的 `preflightFRTSeed()`，當 `config.discovery_points` 未內嵌時，直接由 `loadFRTSeed()` 解析出的 `regions`（來自同一份 CSV）建構點位陣列並執行完整三角網格驗證，不再拋出 `FRT bootstrap did not populate the complete discovery point directory`。

### 模組 C：解耦 DB16 靜態分片投影（消除 D3）
經檢查 `frt/sql-serving/project.mjs` 與其傳遞匯入（transitive imports），DB16 實際只相依於 `fr_reader_sha` (`8a6c432c`) 內的 **3 個 JS 檔案**：
1. `web/sqlite-catalog.js`
2. `web/sqlite-storage.js`（被 `sqlite-catalog.js` 第 5 行匯入）
3. `web/catalog-v10-engine.js`（匯入 `sqlite-catalog.js`）

實作方式：
1. 將上述 3 個檔案收編至**非公開網頁目錄** `frt/sql-serving/reader-core/`（**絕對不可放進 `web/`**，避免被部署到正式網站）。
2. 在 `frt/sql-serving/reader-core/` 建立固定檔案：
   - `package.json`（`{"type": "module", "private": true}`，明確列出 `fzstd@0.1.1`、`@msgpack/msgpack@3.1.3`）
   - `vendor/catalog-codecs.mjs`（`export {decompress} from "fzstd"; export {decode} from "@msgpack/msgpack";`）
3. 修改 `frt/sql-serving/release.py`：
   - 移除 `CFG["fr_reader_sha"]` 檢查與 `git init/fetch/checkout FoodRadar.git`。
   - 直接使用 `frt/sql-serving/reader-core` 作為 `project.mjs` 的 `core` 來源（提交 lockfile 固定精確依賴樹，以 `npm ci --ignore-scripts` 安裝；若使用現有 cache，按 lockfile/Node 版本隔離，空 cache 仍可運行，不新增不必要 cache Job）。
   - `project.mjs` 內調整對應模組路徑（`path.join(core, 'sqlite-catalog.js')` 等），核對現行 root/web 路徑與傳遞 imports；保留 --static-only 的 search.jsonl/link、排序與 delivery 三角語意、必要 Native/project 介面，不改投影演算法或輸出格式。

### 模組 D：收編前端原始碼並將 `prepare_web.py` 轉型為純本地建置（消除 D2）
目前 `frt/prepare_web.py` 長達 1,425 行，幾乎全是為了在 CI 執行期對 FR `web/` 做脆弱的字串替換。脫離 FR 後，前端開發與部署都能大幅簡化且更穩定：
1. **提交最終已組裝的 `web/` 作為一級原始碼**：
   - 以現行 `prepare_web.py` 在「套用所有靜態 UI/響應式/多欄排序/分組特價/地址搜尋/回饋元件、`apply_fresh_dashboard.py`、以及移除 6 個廢棄 SQLite JS」後的乾淨產物（**不含**執行期動態生成的 `frt-analytics-config.js`、`robots.txt`、`sitemap.xml`、`monster-share-v1.png` 與 Tailwind 編譯產物），直接提交至 `FoodRadar-TW/web/`。
   - 同步收編 `tests/web_session_restore.cjs`（原從 `fr_web_sha` 複製）。
   - 將 `frt/location.js`、`frt/address-search-v1.mjs`、`frt/responsive-dashboard.js`、`frt/responsive-dashboard.css`、`frt/feedback.js`、`frt/feedback.css`、`frt/cf-static/static-catalog-client.js` 明確收斂單一真源（或保留於 `web/` 內，不再於建置時重複 append CSS / 替換 HTML）。
2. **重構 `frt/prepare_web.py` 為純本地、冪等（Idempotent）的建置腳本**：
   - 完全移除 `git fetch FoodRadar.git`、`fr_web_sha`、`fr_reader_sha`、`apply_fresh_dashboard.py` 與所有歷史字串補丁。
   - 支援 `--out <staging_dir>`（預設可支援本地測試與 `pages.yml` 使用），先將 tracked `web/` 複製至乾淨的建置目錄（例如 `dist-web-stage/`），**絕不直接修改 git tracked 的 `web/` 原始碼**：
     1. 產生 `monster-share-v1.png` 並依 `FRT_SEO_PRODUCTION` 注入 SEO 標籤、`robots.txt`、`sitemap.xml`（保留既有 `<!-- FOODRADAR SEO START/END -->` 佔位標記，確保乾淨替換）
     2. 呼叫 `analytics_overlay.py` 依環境變數（`ANALYTICS_ENABLED`、`GA4_MEASUREMENT_ID`、`POSTHOG_KEY`、`GITHUB_SHA` 等）產生 `frt-analytics-config.js` 並組裝分析腳本
   - 所有讀寫 web 的 Pages 步驟（SEO/share 圖檢查、Tailwind、PostHog/esbuild vendor、analytics overlay、測試）改用 staging。按現行順序 build_static_ui → 複製 dist-cf → mirror_address → finalize_site（內含 sanitize、hash、version、guard）→ 建 GH 副本（移除既有不需的資源、noindex、斷開被改寫 hardlink）→ GH guard。原稿先 finalize 再 mirror 會使最終 CF 資源未納入 hash/guard，故修正順序。
   - 部署僅允許現行必要公開資源；禁止放入 src、reader、設定、測試、MD、.git、source map、HF/Git repo 與任何舊 pin 或 FRT 原始 commit。保留分析 SDK 與封裝、公開版本 tag、CF/GH SEO、所有既有功能。新舊比較使用相同 env 與依賴版本，僅排除有證據的合法非決定性欄位。

### 模組 E：解耦全部 5 個 GitHub Workflows（消除 D1 呼叫點與 D4）
| Workflow | 修改內容 | 行為保證 |
|---|---|---|
| `.github/workflows/04_keepalive.yml` | 移除 `uses: fafagoback/FoodRadar/.github/workflows/04_keepalive.yml@b5c7072b`；將 FR 該 workflow 內 35 行檢查 30 天空 commit 的 job 邏輯直接內嵌，並加上 `concurrency: repository-keepalive-main` 與 `if: github.ref == 'refs/heads/main'` | 保留每週一 `17 4 * * 1`、手動入口、權限及滿 30 天才空提交、非 main 不執行、fast-forward 防覆蓋；不得增加 push、workflow_run、03→04 或其他觸發 |
| `.github/workflows/crawl.yml` | 移除全部 **21 處** `run: python3 frt/bootstrap.py` 步驟 | 其餘 20+ 個 jobs、Artifacts、15×8 動態池、DB16 靜態分片、01→02 交接邏輯完全不動 |
| `.github/workflows/fr-retention.yml` | 移除 **1 處** `run: python3 frt/bootstrap.py` 步驟 | 保留安全檢查、`requirements-retention.txt`、清理腳本與防誤刪機制完全不動 |
| `.github/workflows/pool-worker.yml` | 移除全部 **16 處** `run: python3 frt/bootstrap.py` 步驟；保持 repo 條件、worker/job/step 名稱、id、outputs、結論及替補判斷；本次無必要不簡化 | 嚴格保持 `continue-on-error: true`、`FR_DISCOVERY_SCOPE: custom`、`動態工作機（失敗時自動替補）`、`wait-retry` 觸發條件與 16 個台次（初始＋15 次替補）及既有接手/最後成果判定契約不被改壞 |
| `.github/workflows/pages.yml` | `deploy_web` 改用純本地 staging 目錄跑 `prepare_web.py` → `build_static_ui.mjs` → `finalize_site.py` | 保留資料站與前端雙站分離、SEO、公開 version、State 正確提交與 handoff_cleanup；現有部署檢查不擴張，與 12/09 取消額外驗收要求的偏差列為獨立議題 |

完成後**刪除 `frt/bootstrap.py`**（以及任何不再存在的 `fr-core-revision.txt` 參考）。

### 模組 F：更新既有測試並建立「零 FR 依賴」防回歸測試（消除 D5）
1. **更新現有測試**：
   - `frt/test_adapter.py`：移除對 `frt/bootstrap.py` 檔案文字的斷言；確認 `get_points(cfg)` 直接由 CSV 載入並通過全部 1,694 點與 SHA256 驗證；確認 遷移前後 `direct_contract_digest(ROOT)` 及有效舊 State 讀取維持等價。
   - `frt/tests/test_worker_status.py`、`test_entity_retention.py`、`test_national_discovery_io.py`：移除「需先執行 `frt/bootstrap.py`」的 skip 條件與註解，直接驗證內嵌後的 `src/`。
   - `frt/tests/test_feedback_widget.py`：改為在暫存目錄執行本地 `prepare_web.py` 或直接驗證 `web/`，不再依賴拉取 FR。
   - `frt/tests/scope_regression.mjs`：配合模組 B 驗證 `preflightFRTSeed()` 直接從 CSV 運作。
2. **新增 `frt/tests/test_fr_independence.py`（強制防線）**：
   - **零上游殘留掃描**：掃描全部 tracked runtime、workflow、設定、建置與測試入口（含 `.github/`、`src/`、`scripts/`、`web/`、`frt/`、`config.json`），歷史 MD 與明確非公開測試證據僅白名單排除；下列不得作為實際執行或可連線依賴：
     - `fafagoback/FoodRadar.git`
     - `fafagoback/FoodRadar/`（注意需精確比對，避免誤殺 `fafagoback/FoodRadar-TW`）
     - `fr_core_sha`、`fr_web_sha`、`fr_reader_sha`
     - FR-only `hub-google/FoodRadar`、`hub-google/UberEat`（完整匹配、大小寫規則精確；不得誤殺合法的 FRT `hub-google/Foodradar-TW`；已審核舊相容證據限於非公開白名單，不能被當成可連線預設）
     - `frt/bootstrap.py`
   - **歷史 State 契約鎖定**：先用實際 post-bootstrap 計算基準，核對原稿預期 `03188ab6f4d72fe17ff7aa556202aa4e9832aa77387d8f004c6df4010b13bdbb`；遷移前後 digest、全部 DIRECT_LAYOUT_CONTRACTS byte hashes 必須一致。這是本次遷移的基準，不是永遠禁止後續有意識的契約升級；嚴格測試舊版允許 digest、陌生 digest 拒絕、D6 Git 歷史不可用情況、現行 receipt/pack/index、computed/current 交接與真實歷史恢復。不要偽造固定 digest 或移除安全驗證。
   - **前端建置隔離與冪等性測試**：連續執行兩次本地前端建置，確認不修改 git tracked 的 `web/`、產出一致、且 `dist-cf/` 與 `dist-gh/` 不含任何舊 SQLite/V10 JS（`sqlite-catalog.js`、`sqlite-storage.js`、`catalog-v10-*.js`）。
   - **Workflow 語法與契約測試**：確認 5 個 `.github/workflows/*.yml` 皆可正確解析 YAML，且零遠端 `uses: fafagoback/FoodRadar/...`。

---

## 5. 關鍵地雷與風險控管清單（防止既有功能回退）

以下列出本次移轉的高風險點。此時只有靜態審查，尚不能保證沒有 BUG：

| # | 潛在 BUG / 地雷 | 觸發原因 | 防護對策 |
|---|---|---|---|
| **1** | **HF 60 天價格歷史 `State/current` 失效或拒絕還原** | `src/state_checkpoint.py` 實際以 `DIRECT_LAYOUT_CONTRACTS` 的路徑及位元組計算 SHA256（原稿預期 FRT 契約值 `03188ab6...`；須實測）。若收編 `src/` 時換行符變成 CRLF 或隨手編輯清單內檔案，雜湊會改變。 | 1. 保持完整 `DIRECT_LAYOUT_CONTRACTS` 與 post-bootstrap **逐位元組一致**（包含路徑）。<br>2. 僅對確認原始位元組為 LF 的源碼設合適屬性；不得全 repo 強制轉碼導致二進位或歷史證據變更。<br>3. 乾淨 checkout 重算 hash、實際舊 State 恢復及未知 digest 拒絕，不只比對常數。 |
| **2** | **`crawl.yml` preflight 或 DB16 在 `seed_mesh.mjs` 報錯** | `seed_mesh.mjs` 第 63 行目前硬性檢查 `Array.isArray(config.discovery_points)`，移除 `bootstrap.py` 後 `config.json` 內將沒有此陣列。 | 同步修改 `seed_mesh.mjs` 與 `src/discovery_coverage.py` 改由 CSV 讀取，並執行 `node frt/sql-serving/seed_mesh.mjs` 與 `scope_regression.mjs` 實測。 |
| **3** | **DB16 `project.mjs` 執行時 `ERR_MODULE_NOT_FOUND`** | `project.mjs` 表面只 import `sqlite-catalog.js` 與 `catalog-v10-engine.js`，但 `sqlite-catalog.js` 內部還傳遞 import 了 `./sqlite-storage.js` 與 `./vendor/catalog-codecs.mjs`。 | 明確收編全部 3 檔 + `vendor/catalog-codecs.mjs` + `package.json` 至 `frt/sql-serving/reader-core/`，並以離線 fixture 實跑 `project.mjs` 驗證。 |
| **4** | **舊 SQLite/V10 JS 被意外部署到正式網站** | 若將 `reader-core` 放進 `web/`，會被 `pages.yml` 一併打包上線。 | `reader-core` 嚴格實體隔離在 `frt/sql-serving/reader-core/`，並在測試斷言 `dist-cf/`、`dist-gh/` 零殘留。 |
| **5** | **前端建置非冪等，重複執行造成 HTML/CSS 重複注入** | 現行 `prepare_web.py` 與 `analytics_overlay.py` 直接覆寫 `web/`，假設每次都是從乾淨的 FR checkout 開始。 | 重構建置流程一律複製 `web/` 到獨立 staging 目錄再注入 SEO / Analytics / Tailwind，確保 git tracked 的 `web/` 永遠乾淨且建置可無限次重複執行。 |
| **6** | **`pool-worker.yml` 簡化條件時破壞替補邏輯** | `pool-worker.yml` 有 16 台次 `attempt_1`～`attempt_16`，多處混用 `github.repository == 'fafagoback/FoodRadar-TW'` 控制 `continue-on-error`、`if:` 與 `wait-retry`。 | 本次不做無必要的條件化簡，保留全 16 台次、job/step 名稱及 step outcome 相關依賴，並以現行 pool shell、workflow、實際成果交付判定及接手測試核對。 |
| **7** | **Python 套件缺失（重演 Run #420 `pyarrow` 故障）** | `.github/actions/fr-runtime/action.yml` 依賴 `requirements-crawl.txt` 與 `requirements.txt` 建置 venv 快取。 | 完整收編 3 份 `requirements*.txt` 與 `fr-runtime/action.yml` 原封不動，並在實機 Action 驗證 `FR_RUNTIME_PYTHON=BUILD/HIT`。 |
| **8** | **`.gitignore` 影響追蹤檔案** | `.gitignore` 包含 `data/`，但 `data/seeds/taiwan_scan_points_3km_land_only.csv` 是強制追蹤的唯一探索點真源。 | 絕對不刪除或 untrack `data/seeds/taiwan_scan_points_3km_land_only.csv`；確認新增的 `src/`、`scripts/`、`web/`、`.github/actions/` 均不被 `.gitignore` 遮蔽。 |
| **9** | **雙份程式碼分歧（`frt/*.py` vs `src/*.py`）** | 原本 7 個 FRT 檔案靠 `bootstrap.py` 複製到 `src/` 與 `.github/actions/`，若兩邊都留著，未來修改極易漏改其中一邊。 | 移轉時直接收斂為單一真源，消除重複副本。 |
| **10** | **Git 歷史隱性依賴** | 複製 FR 檔案不包含 `git show <FR_SHA>` 的物件；既有相容分支可能退化。 | D6：核對現行與實際留存舊契約；必要精確歷史證據本地化、無 FR checkout/cache 且網路禁止 FR 時實測；不放寬校驗。 |
| **11** | 混合版本與執行中 Run | 先新增 src 再移除 bootstrap 會直接報 duplicate component；舊 01 可能交接給新 main 的 02、03，或有午間與早晚重疊。 | 候選分支集中施工、一次合併；排程空窗確認 active Run、待交接／失敗待接手、HF current/computed 與可復原資料。若有舊 Run 必須保持原版續跑、證實跨版契約，不能擅自取消或清池。 |
| **12** | 公開產物洩漏 | 內嵌後不再靠原 FR 字串替換，舊識別可能漏出；finalize 順序錯誤或 GH 硬連結改寫可污染 CF。 | guard 不變、使用 staging allowlist，針對 CF/GH 前端及 CF data 最終內容、manifest 解壓 metadata、公開版本與 source map 檢查；不發布內部證據。 |
| **13** | 舊 artifact、Resume 與指標 | 僅正常 crawl 成功不能證明 resume、resume_db16、replay/rebuild_db、中央重啟、95% 終端名冊和跨版本 handoff 都可用。 | 使用已存在 artifact、fixture 與唯讀 State 驗證全部現行入口及舊版相容；禁止為測試重爬、寫正式 State 或清理尚在使用資料。 |
| **14** | 工作機狀態看錯／04 無故執行 | 舊判定曾被使用者反覆否決；04 只需原週期與手動入口。 | 保留既定最後台次交付原則、獨立測試並如實列現行偏差；查 workflow trigger/caller 不新增觸發，未滿 30 天應 no-op。 |

## 6. 一次性交付，候選分支內分步施工與開發驗證

使用一次性交付，不在 main 做四次半成品發布。以下波次是**同一候選分支的內部施工順序**，不是四次正式改版、不是新增 Production 驗收流程。保留每步可定位變更、最終集中合併；不可依賴 FR checkout/cache 作候選測試。

### Wave 0：固定最新基準與切換條件

- 確認當時最新 main（本文件的 291703d 只是原盤點起點），同步所有較新的工作機、分析埋點、公開資產防洩漏、效能及 Raw 改版，不覆蓋其他提交。
- 在舊版獨立乾淨環境一次性取得三個 FR pin 並實際組裝；產生 runtime 檔案 hash、完整配置、探索點序列、代表性既有早/午/晚批次輸入、State/Artifact/manifest 基準、測試消費者和外部入口清單。禁止為取得基準重爬。
- 查明正在跑的 01/02/03、接手待處理 Run、保留 artifact、HF current/computed/versions 與 CF generation；不擅自取消、清池、改排程或刪資料。確認舊版回退點可用，並將一次性來源及必要歷史相容證據留在 FRT 非公開範圍（不建立新的遠端服務）。

### Wave 1：候選內完整收編核心、設定與 Node reader

- 完成 A/B/C 及 D6，保持全部契約與現行行為；保留 requirements、現有 deps/cache key，測試 cache miss 及 pyarrow 等實際入口。
- 保留 16 台次、中央重啟、Artifact 上傳/重傳、restore、DB seed/DB16 靜態分片、95% 發布門檻、60 天 State、23h scoped、180 天 archive。使用既有 Raw/State/Artifact fixture，測試全台點位與三角、普通及大型店各分類、完整性、歷史/促銷、gzip 逐檔 bytes/語意與總體容量，排除有證據的合法非決定性欄位。不加入正式 parity Job。

### Wave 2：完成前端、五個 Workflow 與零 FR 依賴測試

- 完成 D/E/F；在同一候選樹刪除 bootstrap、舊字串補丁與三個 pin；更新全部消費者。僅刪確定無用途的 code/test，不跳過有用 regression。
- 以無 FR Git object、無 FR 特定快取的乾淨 checkout 測試；允許正常套件安裝、但封鎖 FR repo 的讀取出口，執行 Python/Node、完整 frontend build、DB16 fixture、resume/replay/rebuild/舊 artifact 恢復與清理 dry run。檢查沒被 gitignore 排除的 runtime、未修改 tracked source、兩次建置一致、CF/GH 目的地差異合理、公開資產沒有 FR/FRT/HF/commit/source map 等識別。不能用掃字串或 YAML 可 parse 取代真實入口測試。
- 核對現行 01→02→03 pipeline_handoff、GAS dispatch inputs、workflow 路徑、Run 編號與報告、其他內部／外部腳本是否有依賴（不新增 workflow）。04 僅原排程及手動觸發，測試 <30 天 no-op 與滿 30 天同 tree/fast-forward 行為，可用 fixture 模擬，不需為測試建立真實空 commit。
- 既有 pages.yml 尚有兩個後部署檢查（資料 latest/CORS 後才能 commit_live_state；前端 version/address 輪詢）。根據歷史要求，本次不增加任何驗收；不擅自截斷 HF state 指標所需安全條件。跨版本遷移不是重新引入被否決的長輪詢/驗收的理由；現行後部署輪詢如須清理，應另案分清安全必要性，不和本次混做。

### Wave 3：一次合併 main、按原流程發布與觀察

- 必須在正常排程空窗、舊版 Run/接手交接安全後再合併，確認最新 main 無他人衝突，不以 force push 覆蓋。若部署失敗，使用同批次來源重試／接續，不重爬、不重建 HF、不回退價格歷史或清除舊成果。
- 只觸發必要的既有前端部署入口（若現行 push 已觸發則不再重複 dispatch），正常 01→02→03 沿原早/中/晚排程觀察；不為驗收額外抓取 Uber Eats，也不增加正式 Action job。以至少完整一輪早、中、晚正常來源批次的真實 Run 證據（含資料站更新與 03）確認；有需要復原者觀察接續，不故障注入正式資料。
- 核對兩站公開內容、最近 generation、State current/computed 與來源批次，原有網站功能與回饋/分析不被破壞。用已存在記錄更新本 MD 結果，不建立新的正式驗收 Pipeline。正式完成必須是 main 已合併、部署成功、正常週期有實際證據；僅候選測試或 PR 不算完成。
- 回退：FR repo 仍保持原狀可用，保留遷移前 main 與最近資料 generation/State 指標記錄。若出錯先停止新版本交接或按既有安全機制隔離，再用有審查的 revert 及原版本復原相應入口，不 force reset main、不倒退或刪除 HF/CF 已更新資料；重新核對來源批次後接續。未確定資料安全不得刪 FR。

---

## 7. 未來刪除 FR Repo 前的最終安全檢查清單

本次只計畫 FRT 脫離 FR，**不含封存、轉私有或永久刪除 FR repo 的操作授權**。日後另行決定，先核對：

- [ ] 候選完整程式已一次合併 main；乾淨、無 FR Git 物件/快取且禁止訪問 FR 的測試均通過，包含 D6，不只是靜態字串比對。
- [ ] 正常排程至少一輪早、中、晚來源批次完成 01→02→03（不是為驗收新增爬蟲），正常 State 60 天、scoped 23h、舊版接續無資料倒退或不必要重算。
- [ ] 純前端雙站已正常部署；04 原有入口正常，未滿 30 天不提交、沒有新增觸發；資料站／兩前端站公開產物守住隱私。
- [ ] 最終 runtime/workflow/外部呼叫無 FR repo 依賴，純歷史說明或本地精確相容證據例外，不得用不精確 substring 掃描誤殺 FRT repo/dataset。
- [ ] 已核對其他專案、外部排程、工具、Secrets 和 FR 本身是否仍有獨立消費者。FRT 獨立不代表 FR 對其他地方無用途。
- [ ] 先以無 FR 存取權的候選環境證明可運作；Private/Archived 仍可能被 token 讀取或下載，不能單憑封存觀察宣告「永久刪除後可運行」。永久刪除前另行確認備份及回退證據，須由使用者決定。

**覆核結論：** 採納永久收編方向；否決半成品分波上 main、僅憑 source digest 宣告歷史安全、直接改替補條件、把後部署驗收擴回正式流程、借解耦改演算法/壓縮/排程/資料庫等做法。本修訂僅規格，所有正式執行與實測仍待完成。

---

## 8. 解耦後效能優化路線圖（2026-12-24 再覆核）

> **硬界線：本節不是此次解耦的實作範圍。** 第 1–7 節完整合併 main、正常早／中／晚一輪確認可獨立運作後，才可依量測另案實作，避免重演 #420。FR 轉 Private 的必要條件是獨立性已驗證，不須等待這些效能研究。**不因本節延長解耦、不把未實測提案視為已批准。**

### 8.1 上游沿革與 12/22 失敗教訓：方向合理，但要更精準

使用者補充的兩點大致正確，並核對以下實碼及歷史：

- 現行原始碼確實承接 FR 的 SQLite/v10 資料契約、`compact_web_v10`、`_pack_v3_records`、Node reader/排名及中間檔。**不是說現在 DB16 還真的重建完整 SQLite**：`direct_db16.py` 已直接產出 State，`native.py` 在 static-only 路徑已使用 C MessagePack、SqlStoreWriter，並以必要 projection 交給 CF 靜態分片。舊架構的資料形狀及部分相容編碼仍存在，這才是要逐段刪減的對象。
- [12/22 1073637](https://github.com/fafagoback/FoodRadar-TW/commit/1073637119812abaf4992258c11a3ce29b89571f) 實際同時改了 bootstrap、requirements、工作池、crawl/workflows、前端、DB16 的 Native/project 介面，並新建 shard_prep、geo_rank，使用直接平行靜態分片。[bd24648](https://github.com/fafagoback/FoodRadar-TW/commit/bd2464811bebdcb8a5f7d3918adc798a9e608419) 確實還原到 12/22 12:00 台灣時間快照（f0d483062）。因此回退驗證的是**整包變更風險過高**，不能據此認定純 DB16 直出一定不可行，也不能直接恢復 1073637。
- 原文「目前剛做到計時與 db_seed，Wave 2 尚未做」已落後：`FRT_PIPELINE_OPTIMIZATION.md` 第 10 節記錄 12/23 **已實作部分 Wave 2**：worker serving.frames / row-cache 原本已存在；新增 C MessagePack、避免部分 CJK 往返、逐 chunk 寫入／有界讀取、跳過無活躍商品店的不必要靜態 cache 工、link gzip 併入既有 4-thread bounded writer，保留舊 codec fallback。兩組早午樣本 Native+Node+分片 25.48→24.18s、34.82→32.01s，同組 cell/link/history gzip 位元組一致；此為該規格已記錄的離線樣本，尚非全台新一輪實測結論。因此先盤點新版本仍在執行的轉換，不重做這批優化。
- 具體依賴：`project.mjs --static-only` 仍讀 legacy v10 reader 的幾何/三角網格、全域名稱筆畫排序及搜尋規範化，驗證 search.jsonl，並 link/copy 到 projection 目錄；`build_shards.py` 則讀 geo、store-search、search、item-links、詞典及 history 等契約。檔案名含 sqlite/v10 不代表可以刪；以 producer→consumer→output 的資料流辨識可去除的轉換，不能直接移除 Node、search/link 或歷史連結。

**建議最終設計方向**：長期讓 CF 分片建置直接消費經驗證的 State／既有 worker serving records 與單一全域字典，消除已證明無必要的舊版中間轉換。但先只替換一個有明確輸入輸出的高耗時段，保留既有 Node 語意及其必要資料；逐段 parity pass、量測改善後才換下一段，最終再直接移除確定無消費者的舊介面。這符合使用者要求「不疊補丁」：不是長期保留兩套正式 pipeline；短期舊路徑只作比較和受控回退，成果確定後收斂為唯一實作。

### 8.2 DB 工作池為何有遠多於當班爬取的店家？

Gemini 原稿以 [Run #429 / 51488621337](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51488621337) 為例，記錄本次來源 3,139 店、DB 全名冊 94,788 店。**本次已用 GitHub 確認該 Run 有實際工作 Job，惟 job 查詢僅回首 30 項，尚未獨立讀得 DB16 全部日誌或取得該批次 verified roster；以下數值為原稿轉述，不能冒充本次重新實測。** 原稿所引 batch_id 為 20261224100753；若屬手動 noon slot，應依實際 slot/名冊核對，不從時間字串判斷爬取範圍。

已由釘選 FR 實碼和 FRT bootstrap 確認：

1. `src/fr_db/hf_plan.py plan()` 先收錄所有 selected batches 的 Raw 名冊，再合併 previous state 的全部 index 店（`rosters["prior"]=set(old)` 及 weights 加權）。seed 依 `(-weights[sid], sid)` 派發。因此全名冊是 **prior ∪ selected batches**，94,788 不必然等於上一版 State 店數，91,649 只是兩個原稿數字差，不代表全數已證明為不異動店。
2. `src/fr_db/live_db_worker.py` 呼叫 `db_worker.compute_task()`；每個 selected batch 都屬 scoped 且該店沒有新有效觀察等、符合 omitted 分支時，保留真實觀察時間與價格，不因沒掃而重算折扣。然而仍會讀舊 frame、執行 FRT 的 rolling retention（bootstrap 以 `frt/entity_retention.py retain_shop` 替代 FR 原實作）、重新編碼、zstd 壓縮並建立 worker artifact 與 serving 預處理 sidecar。
3. **沒有抓到 ≠ 不需要處理**：retain_shop 會逐批依新 cutoff 移除過期價格觀察，亦會在無存續價格證據時移除逾期店家/商品，不只針對已下架實體。成功觀察到商品消失、刻意未掃、爬取失敗、完全沒被觀測、歷史過期和重算/rebuild 必須分開；不可只依商店是否出現在本次 Raw 排除。
4. `direct_db16.py` 驗證 worker record hash、retention cutoff、frame range、compressed hash、解碼後 shop identity/schema、tokens、counts、row-cache、serving sidecar；最後已用 `os.pwrite` 平行原樣複製經驗證壓縮 frame 到新版 pack，**DB16 已零重壓，不是再壓一次**。索引本身記 offset、size、raw SHA，不等於有完整逐店 compressed SHA 和未過期證明；若要帶舊 frame 不能只比 pack hash 或跳過校驗。
5. 早期 ETA 按高權重店家及 NAT 替補狀況估算，非線性。原稿稱前 20 分較慢、後段加速、總 30:15；可作觀察線索，但在無 per-store stage log / profile 前不能把最後 10 分全部算可省，72.7 小時 ETA 亦非實際耗時。

### 8.3 原稿量測資料與真正優化優先序

保留 Gemini 提供的數字作為待核對的歷史基準（不是本次重新驗證或加速承諾）：

| 時段／Run | DB worker | DB16 合併 State | DB16 靜態分片 | DB 階段合計（原稿） | 分片佔合計約 |
|---|---:|---:|---:|---:|---:|
| 早 #428 | 13:58 | 15:44 | 40:06 | 74 分 | 54% |
| 午 #424/#429 | 30:15 | 11:38 | 45:01 | 92 分 | 49% |
| 晚 #422 | 14:09 | 10:14 | 36:39 | 67 分 | 55% |

午間合併列混用 #424/#429，釐清每個時間對應 Run、job、step、是否含等待/下載/HF 上傳/交接，再作精確比較；各階段相加也不等於實際牆鐘。分片依原稿總時間約佔 49–55%，不是原稿的 60–70%；仍是最大的單項值得優先查證。

| #428 深入計時（Gemini 原稿） | 耗時 | 實碼對應／注意事項 |
|---|---:|---|
| search_links | 822.6s（13.7 分） | Native 確實含 _write_item_links、build_frontend_blocks、SqlStoreWriter；不等同所有時間均為 JSON 序列化 |
| pack_records | 735.7s（12.3 分） | _pack_v3_records、排序／歷史／字典編碼；尚未證實哪部分可平行或可取消 |
| shards | 432.8s（7.2 分） | 地理 cell、link/history 分桶、gzip、讀取等；已有 4-thread writer |
| source_load | 277.2s（4.6 分） | 需分別量測實際快取命中、解析、I/O、記憶體 |
| projection | 11.5s | Node 幾何、排序、搜尋語意；非目前主要優化目標 |
| token_pools | 0.65s | 已收集候選時的全域池建置時間；不代表整條去重、字典候選收集和 active/ordinal 成本皆為 0.65s |

| 檢驗要求 | 具體作法 |
|---|---|
| 可重現基準 | 從既有早／午／晚完整 State 與 Artifact 取樣，不重爬。記錄 run/job/commit、CPU/RAM/磁碟、固定 retention_at、店/商品/報價數、每段 I/O bytes、序列化/編解碼次數、CPU wall、峰值 RSS、row-cache/serving sidecar 命中、實際壓縮檔總 bytes 與最大單檔。使用完整資料多輪比較，不假設固定 4 核，也不以 1,220 萬商品/2.96 億報價或 563 格作固定值。 |
| 正式限制 | 維持 15×8、動態領取、失敗替補、免費架構、全域共用字典及全域排序、商品 ordinal、地理三角網格、價格和促銷、60 天歷史/23h scoped、gzip 9、mtime=0、25MiB 單檔上限及 deterministic manifest。**不以成品較大換速度，不丟店或商品，不讓正式 02/03 增加驗收工作。** |
| 判定 | 對同一輸入逐檔對照壓縮 bytes、解碼後所有欄位/精度/順序、歷史 observations、店與商品名冊、link/ordinal/geo/manifest；只排除已證明的合法非決定性 generation/hash 差。整條關鍵路徑、CPU/RAM、磁碟、Artifact 流量、CF 成品大小均測量；目標以實測設定，不承諾原文 15–20 分、3–6 分或每班 5–10 分。 |

### 8.4 正式解耦完成後才執行的研究與施工次序

**P0：用現行程式找出哪一段真正浪費時間（不改架構）**

- 確認 12/23 已做的改動生效，使用現行 FRT 的 C MessagePack/row-cache/worker serving frames baseline，而非與早期 SQLite 方案比較。
- 優先 profile search_links 與 pack_records：把 _write_item_links、SqlStoreWriter、build_frontend_blocks 各自細分成編碼、排序、歷史處理、文件寫讀、磁碟邊界等。不能把所有 822.6s/735.7s 都當成 JSON 或單核心時間。
- 列出 native 產物、producer、consumer、是否跨階段、讀寫大小、必要性，查證 search.jsonl 的直接 link/copy 是同檔還是完整複製；不要移除有用中間檔或把同樣成本移到別台。

**P1-A：先刪一小段已證明重複的轉換（首選）**

1. 先選最容易隔離、最高實測收益的單一段（例如 item-links 或 search rows）。保留原 producer/consumer 為基準，對照同一資料，評估避免重複序列化或直接把既有結構交給現有 builder。若使用二進位/串流，須同時更新仍存在的所有 consumer、保留錯誤恢復/大店/空值/歷史/順序；不要一口氣將兩種 JSONL、Native、Node 全部換掉。
2. **orjson 不是必然更快或可直接替換**。僅對實測 hotspot 做隔離 A/B；核對 UTF-8/escape、整數/浮點金額、非有限數值、null、鍵排序、bytes/string、換行、hash 及錯誤行為。不可全 repo 取代 json 或因此改 checkpoint；若實測改善不足就不加依賴。
3. 只在同一全域字典與 deterministic ordinal 已固定後比較有界 1/2/4/8 threads、受限 ProcessPool 的實際收益，按可用 CPU/RAM 決定，不直接「全改四核」。不可多進程複製所有 2.96 億報價或每格獨立建立字典，不改現行 15×8。現有 gzip writer 已並行，不重做。
4. 保留 Node 的原始筆畫排序、search norm、外送三角、全域幾何及完整前端契約。不重寫 Node 11.5s 低占比工作來換取未知收益。驗證一段後，直接收斂為一套來源，再逐段移除確認沒有消費者的 v10/SQL 中間層；開發對照或確有需要的短期回退開關不等同永久雙軌。

**P1-B：完整直出 CF 分片是長期方向，不是現在批准的 Rust/Go 重寫**

- 原提案直接用 Rust（或 Go）改寫 3 個核心階段並預期 3–6 分，缺乏真實 benchmark，且重演 #420 大重構風險；**本次否決把它列為必做或承諾時程**，不宣稱使用者過往逐字拒絕 Rust。
- 若 P1-A 聚焦優化後仍證明一小段純計算確有重大瓶頸，才可另案比較 Python C 擴充/現有庫與窄範圍 Rust/Go CLI 原型。不得更改 State/工作池/前端或要求新服務，必須逐檔解碼等價且壓縮後全量、單檔、時間、RAM 不劣於基準。gzip level 9 不保證不同實作位元組或大小相同；沒有證據不得部署。不要只為語言更快而整套重寫。

**P2：未觀測店家旁路，必須保持每一批 60 天/23h 規則（原稿做法否決，保留安全研究）**

原提案「scoped 只對本次抓到店家 retain_shop，其他店家直接複製舊 frame，改全量批次或每日一次裁剪」**不採納**。理由：

- 60 天是 rolling cutoff，每次 DB16 發布的 State metadata、現行 receipt 與 worker retention proof 都對應本次 retention_at；每日一次或全量才清會造成宣告新 cutoff 但保留已過期觀察/身份，違反使用者 12/22–23 的留存要求，亦可能使回復和 CF 歷史不一致。23h scoped 是網站可搜尋範圍，不能延期或用上一班 serving sidecar 判斷。早中晚都不是保證全量。
- 先以現況的 omitted 分支研究較小、易回退的方案：仍讀已驗證 prior frame 並跑 **同一 retain_shop、counts、當班 cutoff**。只有證明裁剪後完全無變動（含任何身份/觀察移除），才可原樣沿用經驗證的舊 compressed frame，避免重新 zstd 壓縮；仍產生正確當班必要 serving 記錄並按最新 batch 算可搜尋狀態。保留現行工作池與 Artifact 契約，實測牆鐘、CPU、流量，收益不明時不做。
- 若未來要把確實無變更者完全移出工作池：先設計可追溯、綁定 immutable prior pack/index SHA、store identity/frame bytes、expiry 邊界及契約版本的逐店證據，**證明所有 selected batches 均無新觀察且本次 cutoff 無任何觀察／實體要裁剪**。未知、證據不足、任何 expiry 觸發、混合 scoped/full、失敗/隔離、replay/rebuild/跨版本接續一律走原本路徑。當班 latest/23h 狀態、全域 tokens、search/link/row-cache 仍須正確重建或證明可安全復用。若不得不為了判斷解壓所有 frame，應實測整體是否仍有收益，不假設省 5–10 分鐘。
- 若證明上述較深方案值得做，需獨立規格：完整 union roster = 已驗證成功/合法排除/可證明 carry-forward 等互斥集合，區分任務計數、State 仍保留店數與實際可搜尋店數；到期刪除、失敗 fallback 均不可漏算，也不能用 carry-forward 虛增成功率。維持各真實觀測批次及現行 95% failure budget，對復原/重試/晚到 artifact、舊 index、版本一致性、cutoff 邊界、23h 邊界、新消失商品、久未掃到的店家、逾期重現、未知 digest 都做 regression。**不可只改 hf_plan weights，再讓 DB16 信任直接拷貝；現行校驗與安全約束不可拆掉。**

### 8.5 結論與交付

- 接受 Gemini 提供的主要技術方向：DB16 靜態分片可能仍是最高收益工作；現行 Native/投影承接舊 v10 契約，對真正重複轉換逐段替換。其量測仍待原 log/全量樣本核實。
- 修正不正確的假設、比例及已做 Wave 2 的歷史；明確否決每日一次留存裁剪和未實測的大型 Rust/Go 重寫、硬推 4 核及固定加速承諾。增量地理格亦不列近期，避免破壞全域字典與排序。
- **一次性完成當前 FR 解耦**；未來效能工作採 repo 內單一可測變更、完整對照，再上 main。不是半成品分波上正式，不需要為測試額外爬取資料，不重新加回已拒絕內容。本次仍僅修改規格，未修改任何 runtime/YAML、未跑性能或遷移測試。


## 9. 本次解耦施工紀錄（2026-12-24）

- 本次只收編目前釘選的核心、工作流、DB reader、前端與點位來源；第 8 節效能研究不在施工範圍。
- 重新計算原版 bootstrap 的 DIRECT_LAYOUT_CONTRACTS：實際為 `c8ea480c1e848baf01c14f1ce17c86743fcf8663bbf47728ccc0d2bc7e55f65f`，與收編後完全相同；原計畫中的 03188 為歷史預估，未以別名或常數強制修改。逐檔證據見 `frt/tests/decoupling-contract.json`。
- 封存 31 個歷史 ref、148 組確切有序契約的摘要證據於 `src/checkpoint_history.json`，未知 ref／契約不允許復原，不需要 FR Git object。
- 乾淨候選 checkout 的 FRT Python 測試 90 通過、30 subtests 通過；Node 點位／mesh（1,694 點／3,105 三角）、分析、搜尋／排序測試通過。前端 staging 與原釘選組裝結果逐檔相同（發布生成的 version.json 除外）。舊測試中的廢棄 DB pointer、import 路徑已按現行介面修正。
- 真實完整 HF State／既有完整 Artifact 的恢復與正常早中晚正式發布尚未驗證；在這些證據完成前，不宣告可將 FR 改為 Private。
- 併入施工期間 main 新增的獨立 Analytics SDK 驗證 workflow，更新其來源路徑；官方 PostHog SDK mock transport 測試通過，沒有送出真實事件。CF staging 的公開資產 guard 通過。使用者於 2026-12-24 明確覆蓋本次 Wave 3 的等待條件：不等待既有 01 #429 與後續交接，直接一次切 main；不取消既有 Run、不新增正式驗收工作、不額外重爬。正式部署、正常週期與真實 HF State 恢復證據仍待取得；FR 保持原狀。
