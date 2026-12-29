# FRT 歷史架構調整、優化紀錄與硬限制總彙整

- 彙整日期：2026-12-29（台灣時間）
- 適用專案：`fafagoback/FoodRadar-TW`（FRT）
- 本文件整併並取代以下 4 份歷史調整規格（已於彙整後移除）：
  1. `frt/FRT_PIPELINE_OPTIMIZATION.md`（2026-12-23 流程精簡與 DB16 基準）
  2. `frt/FRT_DECOUPLE_FROM_FR.md`（2026-12-24 徹底脫離 FR 解耦計畫與施工紀錄）
  3. `frt/FRT_HF_BUCKET_ARCHIVE_PLAN.md`（2026-12-27～12-28 HF 全 Bucket 遷移與退役 Dataset）
  4. `frt/FRT_TIERED_COMPACTION_PLAN.md`（2026-12-28 四層直通合併壓縮與永久留存）

---

## 0. 施工前必讀：現行有效硬限制（不可違反）

任何後續修改、重構或效能優化提案，**必須先核對本節**；違反任一條者不得實作，亦不得以「縮時」為由擅自推翻：

| 領域 | 現行有效硬限制 | 歷史依據 |
|---|---|---|
| **獨立性與公開隱私** | FRT 已徹底脫離 FR，完全自給自足（零 `bootstrap.py`、零遠端拉取 FR）。CF 資料站、CF 前端、GH Pages 前端分離；公開產物不得洩漏 FR/FRT repo、HF 網址、內部 reader/測試/MD/source map（GH Pages 自身網址為已知例外）。 | 2026-12-24 使用者指示覆蓋舊 FR 共同核心限制；`test_fr_independence.py`、`public_asset_guard.py` |
| **工作池與執行緒** | 爬蟲與 DB 維持 **15 台**動態領單店、每台 8 執行緒、單包 Artifact 交付、UDP/NAT precheck、中央失敗時整組接續。每個邏輯工作機 1–16 台次，個別台次失敗如實紅叉，以最後有效台次完整交付為結案依據。**禁止再提擴到 20 台工作機**（15 工作機 + 1 中央已佔 16 併發，逼近 GitHub Actions 20 併發上限）、不得改固定分片或未經實測改 16 執行緒。 | 12/01、12/08–12/17、12/21 `ab3022665`、`cf387c792`、12/29 重申 |
| **DB 16 與全域去重** | DB 16 的全域 token pools、全域字串/UUID/價格字典去重、地理三角網格與筆畫排序**不可拆給 15 台各自做**（會破壞全域去重或讓成品變大）。15 台 DB 工作機已具備 `serving.frames.zst` 預處理與 row-cache。**不以較大成品換速度**，維持 gzip level=9、mtime=0、25 MiB 單檔上限、無損與 deterministic manifest。 | 12/08–12/15、12/16 `227334e4a`、12/22 `#420` 回退教訓（`1073637`→`bd24648`） |
| **資料留存與業務規則** | 價格歷史 HF `State` 保留 **60 天**（rolling cutoff，每批 DB16 均須按當班 `retention_at` 裁剪，禁止改成每日一次或跳過未觀測店裁剪）；確認消失之店家/商品即時自 CF 移除；刻意未掃或失敗最多沿用 scoped **23 小時**（使用者上限 24 小時）；搜尋限 5km、預設 3km；保留早/午/晚三時段與既有價格/促銷/ABA 規則。 | 12/22–12/23 `a9a96eb8`、12/24 覆核 |
| **儲存與純備份** | 全線已遷入無 Git 歷史的 HF Storage Bucket（`hub-google/foodradar-tw-archive`），運作層位於 `live/`，冷備份為固定 64 桶四層直通合併（`L1→L2→L3→L4`），**永久留存（`hf_raw_archive_retention_days: 0`）**，停用自動 180 天刪除。禁止引入付費後端（CF Workers/D1/R2、Supabase 商品管線等；既存網站意見回饋除外）。 | 12/11、12/27–12/28 Bucket Phase 1/2 與 Tiered Compaction |
| **排程與 02/03 職責** | 02 只管部署、03 只管清理，不加回瀏覽器/截圖/重複驗收 Job；03 不得自建獨立 cron，維持 02 成功後交接（12/21 `3cb45c647` 已刪 03 cron）；不擅改 GAS 06/12/18 排程；04 維持週一與手動入口、未滿 30 天不空提交。 | 12/02、12/09、12/21 |
| **429 實測紅線** | `getCatalogPresentationV2` 單 IP 持續壓測安全線約 **4 req/s**（6 req/s 於 93s 撞 429、8 req/s 於 23s 撞 429），撞到即**鎖 IP 超過 180 秒**（換 session 無效），但不影響 `getStoreV1`/`getFeedV1`。`getStoreV1` 與 `getFeedV1` 持續 12 req/s 滿 180s 皆 0 次 429；`getStoreV1` App 429 鎖 session（換 fresh session 1.7s 恢復），`getFeedV1` HTTP 429 鎖全 IP 超過 60s。 | 12/28 9 輪 `Exp 429 Rate Limit Probe`（45 份實測）與 `268317c` |
| **開發驗證紀律** | 禁止為測試/驗收額外重爬 Uber Eats；禁止未實測承諾具體縮時分鐘數；禁止把單次大重構與其他改動混在同一波（記取 12/22 `#420` 教訓）；禁止未看實碼或未讀本文就直接提出方案。 | 12/22 `#420`、12/23–12/28 |

---

## 1. 歷史改版演進總覽（2026-12-23 ～ 2026-12-28）

### 1.1 流程精簡與 DB16 第一波優化（2026-12-23，原 `FRT_PIPELINE_OPTIMIZATION.md`）
- **背景**：FRT 已從網站 SQLite 轉型為 DB16 產出 CF 靜態地理分片，但仍保留部分中間格式與重複下載（`#423` DB16 耗時 59:37，其中 Native 32:12、驗證合併 13:19、分片 9:12；`db_seed` 下載 4.02 GB 完整歷史包耗時 132s）。
- **已實作項目**：
  - `db_seed` 拆包：額外發布精簡 metadata artifact，歷史下載量減少 99.84%（保留舊 Run fallback；15 台 DB 工作機維持 local-only + precheck）。
  - DB16 第一波：static-only 改用 C MessagePack codec、避免不必要 CJK 往返、逐 chunk 寫入與有界讀取、跳過無活躍商品店之靜態 cache 加工；link gzip 併入既有 4-thread bounded writer（維持 gzip 9、mtime=0）。
  - 03 清理：read-only artifact owner 查詢並行，舊 workflow 清理移至手動開關。
  - YAML 整理：`pool-worker.yml` 抽出共用腳本，保留 16 台次與替補契約。
- **回退教訓（2026-12-22 `#420`）**：`1073637` 一次混做取消 bootstrap、改工作池、重寫直出分片，導致 `pyarrow` 與 coordinator 故障而整體回退（`bd24648`）。確立「**禁止整包大改、必須單一可測變更逐段替換**」原則。

### 1.2 徹底脫離 FR 獨立運行（2026-12-24，原 `FRT_DECOUPLE_FROM_FR.md`）
- **背景**：原 FRT 透過 `frt/bootstrap.py`（38 處呼叫）、`prepare_web.py`、`release.py` 與 `04_keepalive.yml` 依賴 3 個上游 FR commit SHA。
- **已實作項目（純 Lift-and-Shift，零演算法改寫）**：
  - 直接收編 `src/`、`scripts/`、`.github/actions/`、`requirements*.txt`、`web/`、`frt/sql-serving/reader-core/`（隔離於 `web/` 之外），刪除 `frt/bootstrap.py`。
  - `config.json` 移除 `fr_core_sha`/`fr_web_sha`/`fr_reader_sha`；Python（`src/frt_seed.py`、`src/discovery_coverage.py`）與 Node（`frt/sql-serving/seed_mesh.mjs`）統一由 CSV 讀取掃描點並驗 SHA-256。
  - 封存 31 個歷史 ref / 148 組契約於 `src/checkpoint_history.json`，移除對 FR Git 物件的隱性依賴（D6）；新增 `frt/tests/test_fr_independence.py` 防回歸。
  - `04_keepalive.yml` 改為本地內嵌 30 天檢查邏輯；`prepare_web.py` 改為純本地冪等 staging 建置。
- **保留的後續研究共識（原第 8 節）**：
  - DB16 靜態分片仍是耗時大宗（`search_links` ~13.7–13.8 分、`pack_records` ~10.2–12.3 分），但否決「每日一次留存裁剪」、「未實測 Rust/Go 整套重寫」、「拆散全域字典」。若未來優化 DB16，必須先細分單機 profiling，單段對照輸出位元組等價後才替換。

### 1.3 HF 全 Bucket 遷移與退役 Git Dataset（2026-12-27～12-28，原 `FRT_HF_BUCKET_ARCHIVE_PLAN.md`）
- **背景**：Git-based HF Dataset（`hub-google/Foodradar-TW`）1 個月即累積 166.72 GiB（含 22+ GiB 未壓縮 `manifest.json`），且 Git 歷史/LFS 物件膨脹至 400+ GiB。
- **實測壓縮結論（2026-12-27）**：
  - 單純 SHA-256 整檔去重位元組僅省 3%–7.6%；必須改採「**同店排序 + ZSTD-15 (`long=27 LDM`)**」（禁用 ZSTD-19 避免大型店 OOM）：一般店 7 天省 87.5%、大型店 7 天省 71.2%、`manifest.json` 省 90%+。
- **已完成實作**：
  - Phase 1：63 批歷史 Raw（`2026-11-26`～`12-27`）由 **159.25 GiB → 31.98 GiB（省 79.92%）**，全數本地＋遠端 SHA-256 驗證通過。
  - Phase 2：建立統一儲存抽象層 `src/hf_storage.py`，將 `State/`、`Workload/`、活躍 `Raw/`、`Stage/` 全數遷入 Bucket `live/` 前綴（`hf_storage_backend: "bucket"`），採「不可變版本路徑 + 指標檔 Commit-Last + 樂觀鎖」，徹底根除 Git 歷史膨脹。

### 1.4 四層直通合併壓縮與永久留存（2026-12-28，原 `FRT_TIERED_COMPACTION_PLAN.md`）
- **背景**：運作層已在 Bucket `live/`，不再需要每日 `L0 staging` 過渡包，且改為永久留存。
- **已實作項目**：
  - `config.json` 設定 `hf_raw_archive_retention_days: 0`、`hf_archive_tiered_shards: 64`、`hf_archive_tiered_workers: 8`。
  - 四層直通合併（台灣時間 02:30，僅每月 1 日與 16 日執行，一年 24 次）：`L4 全年 (1/1)` > `L3 上半年 (7/1)` > `L2 整月 (每月 1 日)` > `L1 上半月 (每月 16 日)`，消滅所有短命過渡包。
  - 固定 64 桶（`blake2b(store_uuid) % 64`）+ 8 Worker（`max-parallel: 4`）+ 兩階段零落地 K-Way 串流歸併，單台硬碟峰值 < 9 GiB、RAM < 2.5 GiB；整包 `manifests-bundle.zst`；具備九道 Fail-Closed 防誤刪護欄（含 `retention_days <= 0` 停用按天過期刪除）。

### 1.5 429 限速實測校準與近期錯誤修復（2026-12-28，`268317c`、`c6b6dab`）
- 9 輪 `Exp 429 Rate Limit Probe` 實測出三支 API 獨立限速特性（見第 0 節紅線），套用於 `config.json`、`src/crawl_rate_policy.py`、`src/raw_capture.py`、`src/catalog_complete.py`、`src/feed_core.py`。
- `c6b6dab` 修復 10 項執行期問題後，**Run #453**（`52395463055`，早上一般店家 57,060 家 / 263,678 次 API 請求）完成 01→02→03 全流程一次成功且 **0 次 429**，總耗時 **172 分鐘（2 小時 52 分）**，作為下一階段優化之基準（詳見 `frt/FRT_NEXT_OPTIMIZATION_PLAN.md`）。
