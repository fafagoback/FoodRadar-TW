# FRT 徹底脫離 FR（完全獨立運行）架構移轉與風險控管計畫

- 建立日期：2026-12-24（台灣時間）
- 基準版本：`fafagoback/FoodRadar-TW` `main`（`291703d`）
- 目前釘選上游 FR 版本：
  - `fr_core_sha`: `b5c7072bdecef186dce59f1515082aaf85e6da68`
  - `fr_web_sha`: `07cc71eac6af49ec8b143b665ab1bb6c39e1ab79`
  - `fr_reader_sha`: `8a6c432c852d6a8496dec57d5813e321b8eb915d`
- 狀態：**規劃文件待審閱（尚未修改任何正式程式碼或 Workflow）**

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

## 2. 現況盤點：FRT 對 FR 的全部 5 處依賴

經完整掃描 `FoodRadar-TW` 全 repo，FRT 目前透過 **3 個不同的 FR commit SHA** 產生以下 **5 處直接依賴**：

| 編號 | FRT 檔案 / 觸發點 | 依賴的 FR 來源與 SHA | 實際拉取與使用方式 | 若 FR 被刪除的影響 |
|---|---|---|---|---|
| **D1** | `frt/bootstrap.py`<br>（被 `crawl.yml` 呼叫 **21 次**、`pool-worker.yml` **16 次**、`fr-retention.yml` **1 次**，合計 **38 處**） | `https://github.com/fafagoback/FoodRadar.git`<br>@ `fr_core_sha` (`b5c7072b`) | 1. 複製 `src/`、`scripts/`、`web/`、`tests/`、`docs/`、`*.md`、`requirements*.txt`、`.github/actions/`<br>2. 複製 4 個 FR workflow 到 `frt/.upstream-workflows/`<br>3. 覆蓋 7 個 FRT 檔案到 `src/` 與 `.github/actions/`<br>4. 對 24 個 FR 檔案做 in-place 字串替換補丁<br>5. 合併 FR `config.json` + 1,694 探索點寫回 `config.json` 並寫出 `fr-core-revision.txt` | **01 爬蟲／DB、03 清理全數立即失敗** |
| **D2** | `frt/prepare_web.py`<br>（被 `pages.yml` 的 `deploy_web` 呼叫） | `FoodRadar.git`<br>@ `fr_web_sha` (`07cc71ea`)<br>＋ `fr_reader_sha` (`8a6c432c`) | 1. 從 `fr_web_sha` 複製 `web/` 與 `tests/web_session_restore.cjs`<br>2. 從 `fr_reader_sha` 讀取 `web/app.js` 與 `scripts/apply_fresh_dashboard.py`<br>3. 刪除 6 個舊 SQLite/V10 JS，再執行 ~1,400 行字串替換套用 FRT UI、SEO、響應式、多欄排序、分組特價、地址搜尋、回饋與分析埋點 | **02 純前端部署立即失敗** |
| **D3** | `frt/sql-serving/release.py` → `project.mjs`<br>（被 `crawl.yml` 的 `db_merge` / DB16 呼叫） | `FoodRadar.git`<br>@ `fr_reader_sha` (`8a6c432c`) | 臨時 `git fetch` FR 至暫存目錄，安裝 `fzstd@0.1.1`、`@msgpack/msgpack@3.1.3`，供 `project.mjs` 載入 `web/sqlite-catalog.js`、`web/catalog-v10-engine.js`（以及傳遞相依的 `web/sqlite-storage.js`） | **01 DB16 靜態分片產出失敗，無法更新資料** |
| **D4** | `.github/workflows/04_keepalive.yml` | `uses: fafagoback/FoodRadar/.github/workflows/04_keepalive.yml@b5c7072b` | GitHub Actions Reusable Workflow 直接遠端呼叫 FR 的 keepalive workflow | **04 每週排程報錯失敗** |
| **D5** | 測試與契約檔案<br>（`frt/test_adapter.py`、`frt/test_workflow_parity.py`、`frt/tests/*`） | 依賴 `bootstrap.py`、`prepare_web.py`、`.upstream-workflows` | 多個測試標註需先執行 `bootstrap.py` 或 `prepare_web.py`；部分斷言直接讀取 `frt/bootstrap.py` | **CI 與本地回歸測試失效或誤報** |

---

## 3. 周邊系統與外部資源影響盤點

確認以下外部服務與資源**已完全獨立於 FR**，刪除 FR 不會造成中斷，但移轉時必須守住其相容契約：

| 系統 / 資源 | 目前設定 | 與 FR 的關係 | 移轉注意事項 |
|---|---|---|---|
| **HuggingFace Dataset** | `hub-google/Foodradar-TW` | **完全獨立**（非 `hub-google/FoodRadar` 或 `hub-google/UberEat`） | 必須維持 `State/current` 的 `direct_contract_digest` 不變（詳見第 5 節 #1），不可造成 60 天價格歷史失效或重算 |
| **Cloudflare Pages（資料站）** | `monsterport-discount-data`<br>（`discount-data.monsterport.com`） | **完全獨立** | 維持 `dist-data/` 與 `_headers` CORS／快取結構不變 |
| **Cloudflare Pages（前端站）** | `monsterport-discount-static`<br>（`discount.monsterport.com`） | **完全獨立** | 維持 `dist-cf/` 產物、SEO（`index, follow`）、`version.json` 驗收不變 |
| **GitHub Pages（備援前端）** | `fafagoback.github.io/FoodRadar-TW/` | **完全獨立** | 維持 `dist-gh/`（`noindex, follow`、無 `robots.txt`/`sitemap.xml`）不變 |
| **Supabase（意見回饋）** | `unapiwajmgqqtdkixaab`（`frt` schema） | **完全獨立** | 保留 `frt/feedback.js`、`feedback.css`、`frt/sql/frt_feedback_schema.sql` 不動 |
| **地址搜尋服務** | `lab-google.github.io/Address/`<br>`hub-google.github.io/Address/` | **完全獨立** | 保留 `frt/address-search-v1.mjs` 不動 |
| **GAS 排程器（06/12/18）** | 呼叫 `fafagoback/FoodRadar-TW` 的 `crawl.yml` | **完全獨立** | 不得更改 `crawl.yml` 檔名與 `workflow_dispatch` inputs（`mode` 等） |
| **GitHub Secrets / Vars** | `HF_TOKEN`、`CF_ACCOUNT_ID`、`CF_API_TOKEN`、`ANALYTICS_*` 等 | **全部在 FRT repo 內** | 無任何 Secret 依賴 FR；`.github/actions/fr-runtime/action.yml` 內嵌後快取鍵維持穩定 |

---

## 4. 詳細移轉架構與實作步驟

以下拆分為 **6 個明確模組（A–F）**，逐一消除 D1–D5 依賴：

### 模組 A：收編 FR 核心程式與 Composite Actions（消除 D1 主體）
1. **以現行已驗證的 post-bootstrap 狀態為唯一基準**：
   - 在隔離環境執行一次現行 `frt/bootstrap.py`，取得已精確套用全部 FRT 補丁的完整檔案集。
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
   - 收編後，以 `src/` 與 `.github/actions/` 內的檔案作為**唯一實作**；若 `frt/tests/` 有直接 import `frt/<module>` 者，改為指向 `src/`（或將原檔案改為薄 re-export / 直接移除重複副本），確保全 repo 零重複實作。
4. **清除內嵌檔案中的殘留 FR 預設值**：
   - 盤點 `src/`、`scripts/`、`.github/actions/` 內所有文字，確認無指向 `fafagoback/FoodRadar`、`hub-google/FoodRadar`、`hub-google/UberEat` 的預設值（**注意：不得改動 `DIRECT_CONTRACTS` 清單內任何檔案的位元組，見第 5 節 #1**）。

### 模組 B：解耦 `config.json` 與 1,694 探索點載入（消除執行期覆寫 `config.json`）
目前 `bootstrap.py` 會在每次執行時把 FR `config.json` + CSV 1,694 點位合併回寫覆蓋 `config.json`。脫離後改為乾淨的靜態設定 + 單一 CSV 真源：
1. **靜態化 `config.json`**：
   - 移除 `fr_core_sha`、`fr_web_sha`、`fr_reader_sha`。
   - 直接寫入原本由 `bootstrap.py` 合併補齊的固定欄位：
     ```json
     "discovery_scope": "custom",
     "discovery_expected_points": 1694,
     "max_pages": 0,
     "workers": 1,
     "discovery_grid_spacing": 0.04
     ```
   - **不將 1,694 個點位硬編碼塞進 `config.json`**，避免 `config.json` 膨脹至數千行並產生與 CSV 雙份漂移風險。
2. **統一從 `data/seeds/taiwan_scan_points_3km_land_only.csv` 讀取並驗證**：
   - **Python 端**：建立 `src/frt_seed.py`（承接原 `bootstrap.py` 的 `points_from_ue_csv()` 完整驗證：1,694 筆、ID 100001–101694、台灣經緯度邊界、`radius_km == 3`、`is_on_land == TRUE`、22 縣市全齊、SHA256 == `b2f6fadb420dc25982b8c95b2ce4d6cd43c4028173719b5797bbf728c588158c`）。更新 `src/discovery_coverage.py` 的 `get_points(config)`，當 `scope == "custom"` 且未內嵌 `discovery_points` 時，直接從 `config["scan_points_csv"]` 載入並驗證。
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
   - 直接使用 `frt/sql-serving/reader-core` 作為 `project.mjs` 的 `core` 來源（若 `node_modules` 不存在則執行 `npm install --no-save --ignore-scripts fzstd@0.1.1 @msgpack/msgpack@3.1.3`，並可選配 `actions/cache` 加速）。
   - `project.mjs` 內調整對應模組路徑（`path.join(core, 'sqlite-catalog.js')` 等），不改動任何投影演算法與輸出格式。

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
   - `pages.yml` 接著對該建置目錄執行 `node frt/build_static_ui.mjs <dir>` → `cp -a` → `finalize_site.py --dist dist-cf` → `mirror_address.py` 與 `public_asset_guard.py`（維持 `291703d` 新增的公開產物防洩漏檢查，確保不洩漏內部 repo 與儲存識別字）→ 產生 `dist-gh`（`noindex, follow`），流程與現有雙站部署 100% 一致。

### 模組 E：解耦全部 5 個 GitHub Workflows（消除 D1 呼叫點與 D4）
| Workflow | 修改內容 | 行為保證 |
|---|---|---|
| `.github/workflows/04_keepalive.yml` | 移除 `uses: fafagoback/FoodRadar/.github/workflows/04_keepalive.yml@b5c7072b`；將 FR 該 workflow 內 35 行檢查 30 天空 commit 的 job 邏輯直接內嵌，並加上 `concurrency: repository-keepalive-main` 與 `if: github.ref == 'refs/heads/main'` | 排程 `17 4 * * 1`、`workflow_dispatch` 參數、權限與空 commit 行為完全一致 |
| `.github/workflows/crawl.yml` | 移除全部 **21 處** `run: python3 frt/bootstrap.py` 步驟 | 其餘 20+ 個 jobs、Artifacts、15×8 動態池、DB16 靜態分片、01→02 交接邏輯完全不動 |
| `.github/workflows/fr-retention.yml` | 移除 **1 處** `run: python3 frt/bootstrap.py` 步驟 | 保留安全檢查、`requirements-retention.txt`、清理腳本與防誤刪機制完全不動 |
| `.github/workflows/pool-worker.yml` | 移除全部 **16 處** `run: python3 frt/bootstrap.py` 步驟；將原本從 FR 繼承的 `github.repository == 'fafagoback/FoodRadar-TW'` 條件判斷依真值表安全簡化（因為此 repo 僅供 FRT 使用） | 嚴格保持 `continue-on-error: true`、`FR_DISCOVERY_SCOPE: custom`、`動態工作機（失敗時自動替補）`、`wait-retry` 觸發條件與 15 次替補鏈結完全等價 |
| `.github/workflows/pages.yml` | `deploy_web` 改用純本地 staging 目錄跑 `prepare_web.py` → `build_static_ui.mjs` → `finalize_site.py` | 保留 `deploy_data`（資料站）與 `deploy_web`（前端雙站）分離、SEO 驗證、`version.json` 驗收與 `handoff_cleanup` 完全不動 |

完成後**刪除 `frt/bootstrap.py`**（以及任何不再存在的 `fr-core-revision.txt` 參考）。

### 模組 F：更新既有測試並建立「零 FR 依賴」防回歸測試（消除 D5）
1. **更新現有測試**：
   - `frt/test_adapter.py`：移除對 `frt/bootstrap.py` 檔案文字的斷言；確認 `get_points(cfg)` 直接由 CSV 載入並通過全部 1,694 點與 SHA256 驗證；確認 `direct_contract_digest(ROOT)` 維持不變。
   - `frt/tests/test_worker_status.py`、`test_entity_retention.py`、`test_national_discovery_io.py`：移除「需先執行 `frt/bootstrap.py`」的 skip 條件與註解，直接驗證內嵌後的 `src/`。
   - `frt/tests/test_feedback_widget.py`：改為在暫存目錄執行本地 `prepare_web.py` 或直接驗證 `web/`，不再依賴拉取 FR。
   - `frt/tests/scope_regression.mjs`：配合模組 B 驗證 `preflightFRTSeed()` 直接從 CSV 運作。
2. **新增 `frt/tests/test_fr_independence.py`（強制防線）**：
   - **零上游殘留掃描**：掃描 `.github/`、`src/`、`scripts/`、`web/`、`frt/`、`config.json`（排除 `*.md` 與測試檔自身），斷言不可出現：
     - `fafagoback/FoodRadar.git`
     - `fafagoback/FoodRadar/`（注意需精確比對，避免誤殺 `fafagoback/FoodRadar-TW`）
     - `fr_core_sha`、`fr_web_sha`、`fr_reader_sha`
     - `hub-google/FoodRadar`、`hub-google/UberEat`
     - `frt/bootstrap.py`
   - **歷史 State 契約鎖定**：斷言 `direct_contract_digest(ROOT) == "03188ab6f4d72fe17ff7aa556202aa4e9832aa77387d8f004c6df4010b13bdbb"`。
   - **前端建置隔離與冪等性測試**：連續執行兩次本地前端建置，確認不修改 git tracked 的 `web/`、產出一致、且 `dist-cf/` 與 `dist-gh/` 不含任何舊 SQLite/V10 JS（`sqlite-catalog.js`、`sqlite-storage.js`、`catalog-v10-*.js`）。
   - **Workflow 語法與契約測試**：確認 5 個 `.github/workflows/*.yml` 皆可正確解析 YAML，且零遠端 `uses: fafagoback/FoodRadar/...`。

---

## 5. 關鍵地雷與風險控管清單（為什麼不會弄完後一堆 BUG）

以下列出本次移轉最容易踩坑的 **9 個高風險點** 與強制防護措施：

| # | 潛在 BUG / 地雷 | 觸發原因 | 防護對策 |
|---|---|---|---|
| **1** | **HF 60 天價格歷史 `State/current` 失效或拒絕還原** | `src/state_checkpoint.py` 會計算 `DIRECT_CONTRACTS` 清單內檔案的 SHA256（目前 FRT 契約值為 `03188ab6...`）。若收編 `src/` 時換行符變成 CRLF 或隨手編輯清單內檔案，雜湊會改變。 | 1. 收編 `DIRECT_CONTRACTS` 內檔案時保持與 post-bootstrap **逐位元組完全一致**。<br>2. 新增 `.gitattributes` 鎖定 `* text=auto eol=lf`。<br>3. 在 `test_fr_independence.py` 鎖死該 64 字元 digest。 |
| **2** | **`crawl.yml` preflight 或 DB16 在 `seed_mesh.mjs` 報錯** | `seed_mesh.mjs` 第 63 行目前硬性檢查 `Array.isArray(config.discovery_points)`，移除 `bootstrap.py` 後 `config.json` 內將沒有此陣列。 | 同步修改 `seed_mesh.mjs` 與 `src/discovery_coverage.py` 改由 CSV 讀取，並執行 `node frt/sql-serving/seed_mesh.mjs` 與 `scope_regression.mjs` 實測。 |
| **3** | **DB16 `project.mjs` 執行時 `ERR_MODULE_NOT_FOUND`** | `project.mjs` 表面只 import `sqlite-catalog.js` 與 `catalog-v10-engine.js`，但 `sqlite-catalog.js` 內部還傳遞 import 了 `./sqlite-storage.js` 與 `./vendor/catalog-codecs.mjs`。 | 明確收編全部 3 檔 + `vendor/catalog-codecs.mjs` + `package.json` 至 `frt/sql-serving/reader-core/`，並以離線 fixture 實跑 `project.mjs` 驗證。 |
| **4** | **舊 SQLite/V10 JS 被意外部署到正式網站** | 若將 `reader-core` 放進 `web/`，會被 `pages.yml` 一併打包上線。 | `reader-core` 嚴格實體隔離在 `frt/sql-serving/reader-core/`，並在測試斷言 `dist-cf/`、`dist-gh/` 零殘留。 |
| **5** | **前端建置非冪等，重複執行造成 HTML/CSS 重複注入** | 現行 `prepare_web.py` 與 `analytics_overlay.py` 直接覆寫 `web/`，假設每次都是從乾淨的 FR checkout 開始。 | 重構建置流程一律複製 `web/` 到獨立 staging 目錄再注入 SEO / Analytics / Tailwind，確保 git tracked 的 `web/` 永遠乾淨且建置可無限次重複執行。 |
| **6** | **`pool-worker.yml` 簡化條件時破壞替補邏輯** | `pool-worker.yml` 有 15 層 `attempt_1`～`attempt_15`，多處混用 `github.repository == 'fafagoback/FoodRadar-TW'` 控制 `continue-on-error`、`if:` 與 `wait-retry`。 | 逐一比對布林真值表（僅在恆為 `true` 時化簡，不改動 `needs.attempt_N.outputs.retry != 'false'` 與 `!cancelled()` 等判斷），並以 `test_pool_shell_contract.py` 與 `test_workflow_parity.py` 驗證。 |
| **7** | **Python 套件缺失（重演 Run #420 `pyarrow` 故障）** | `.github/actions/fr-runtime/action.yml` 依賴 `requirements-crawl.txt` 與 `requirements.txt` 建置 venv 快取。 | 完整收編 3 份 `requirements*.txt` 與 `fr-runtime/action.yml` 原封不動，並在實機 Action 驗證 `FR_RUNTIME_PYTHON=BUILD/HIT`。 |
| **8** | **`.gitignore` 影響追蹤檔案** | `.gitignore` 包含 `data/`，但 `data/seeds/taiwan_scan_points_3km_land_only.csv` 是強制追蹤的唯一探索點真源。 | 絕對不刪除或 untrack `data/seeds/taiwan_scan_points_3km_land_only.csv`；確認新增的 `src/`、`scripts/`、`web/`、`.github/actions/` 均不被 `.gitignore` 遮蔽。 |
| **9** | **雙份程式碼分歧（`frt/*.py` vs `src/*.py`）** | 原本 7 個 FRT 檔案靠 `bootstrap.py` 複製到 `src/` 與 `.github/actions/`，若兩邊都留著，未來修改極易漏改其中一邊。 | 移轉時直接收斂為單一真源，消除重複副本。 |

---

## 6. 分波次執行與驗收計畫

為降低單次變更風險，採 **4 個波次（Wave 1–4）** 依序推進，每一波皆通過測試才進下一波：

### Wave 1：核心程式碼、探索點、DB16 投影器與 04 Keepalive 獨立
- 收編 post-bootstrap `src/`、`scripts/`、`.github/actions/`、`requirements*.txt`。
- 實作模組 B（靜態化 `config.json`、`src/frt_seed.py`、`src/discovery_coverage.py`、`frt/sql-serving/seed_mesh.mjs`）。
- 實作模組 C（`frt/sql-serving/reader-core/` 與 `release.py` / `project.mjs` 脫離 `fr_reader_sha`）。
- 實作 `04_keepalive.yml` 內嵌化。
- **本波驗收**：執行全部 Python 單元測試、`test_adapter.py`、`seed_mesh.mjs`、`scope_regression.mjs`，驗證 `direct_contract_digest` 完全相符。

### Wave 2：前端原始碼收編與純本地建置管線
- 收編最終乾淨 `web/` 與 `tests/web_session_restore.cjs`。
- 重構 `frt/prepare_web.py` 為純本地 staging 建置（無網路請求、冪等），調整 `pages.yml` 的 `deploy_web` 對應步驟。
- **本波驗收**：離線執行 `analytics.test.cjs`、`test_feedback_widget.py`、`test_multi_sort.mjs`、`test_static_client_perf_and_filters.mjs`、`web_session_restore.cjs`，以及完整 `prepare_web.py` → `build_static_ui.mjs` → `finalize_site.py` 流程並比對前後產物差異。

### Wave 3：Workflow 全面脫離 `bootstrap.py` 與防回歸測試
- 移除 `crawl.yml`（21 處）、`pool-worker.yml`（16 處）、`fr-retention.yml`（1 處）中所有 `python3 frt/bootstrap.py`，簡化 `pool-worker.yml` 殘留 repo 判斷。
- 刪除 `frt/bootstrap.py` 與 `config.json` 中 3 個 `fr_*_sha`。
- 新增 `frt/tests/test_fr_independence.py` 與更新 `test_workflow_parity.py`。
- **本波驗收**：全套離線測試（Python + Node）100% 綠燈，且 `test_fr_independence.py` 確認零 FR 參照。

### Wave 4：GitHub Actions 實機端對端驗收
依序在 `fafagoback/FoodRadar-TW` 實機驗證，不憑空假設：
1. 手動觸發 **FRT 04（`04_keepalive.yml`）** → 確認獨立執行成功。
2. 手動觸發 **FRT 02（`pages.yml`，`source_run_id` 留空）** → 確認純前端雙站（CF Pages + GH Pages）建置、部署與 `version.json` 驗收全過，並抽查頁面互動（定位、地址搜尋、多欄排序、價格歷史、意見回饋）。
3. 觸發 **FRT 01（`crawl.yml`）** → 確認探索、15×8 動態爬蟲、DB workers、DB16 靜態分片、自動交接 **02 資料站發布**（含 HF `State/current` 提交）與 **03 清理** 全鏈路綠燈，且全程無任何連線至 `fafagoback/FoodRadar` 的紀錄。

---

## 7. 未來刪除 FR Repo 前的最終安全檢查清單

當您日後決定刪除 `fafagoback/FoodRadar` 時，只要確認以下 6 點皆打勾即可安心刪除：

- [ ] Wave 1–4 均已合併至 `FoodRadar-TW` `main` 且 `test_fr_independence.py` 通過。
- [ ] `FoodRadar-TW` 已連續至少完成 **1 次完整 01→02→03 正式全鏈路**（且在沒有 `bootstrap.py` 的版本上運行）。
- [ ] `FoodRadar-TW` 的 `02 純前端部署` 與 `04 維持活躍` 皆已在獨立版本上各成功執行至少 1 次。
- [ ] 全 repo 搜尋 `fafagoback/FoodRadar`（不含 `-TW`）僅剩歷史說明文件（`.md`），零程式碼或 Workflow 引用。
- [ ] 確認沒有其他外部排程（如 GAS）或工具仍指向舊 FR repo。
- [ ] 建議先將 `fafagoback/FoodRadar` 設為 **Private / Archived** 觀察 1–2 天（或跑完 1 輪早中晚爬蟲），確認 FRT 零異常後再永久刪除。
