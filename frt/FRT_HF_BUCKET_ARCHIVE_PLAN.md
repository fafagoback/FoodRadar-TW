# FRT Hugging Face 全 Bucket 儲存架構與退役 Git Dataset 改版計畫

- 建立日期：2026-12-27（台灣時間）
- 最後修訂：2026-12-28（台灣時間，Phase 1 冷備份 Bucket 搬移與主庫瘦身已完成；新增 **Phase 2：全面去 Dataset 化，將運作層全數遷移至 Bucket 並徹底刪除 `hub-google/Foodradar-TW` Dataset**）
- 適用專案：`fafagoback/FoodRadar-TW`（FRT）
- 目標資源：
  - **Phase 1（已完成 ✅）**：新建 Public **HF Storage Bucket** `hub-google/foodradar-tw-archive` 承接冷備份，63 批歷史 `Raw/`（159.25 GiB → 31.98 GiB，省 79.92%）與當日新批已完成搬移驗證，並已從 `hub-google/Foodradar-TW` `main` 清除 193 檔（160.29 GiB）。
  - **Phase 2（待實作 🚀）**：將所有運作層（`State/`、`Workload/`、活躍 `Raw/`、`Stage/`）全數遷入無 Git 歷史的 **HF Storage Bucket**，切斷所有 Workflow 與程式碼對 `hub-google/Foodradar-TW` Dataset 的相依，驗證完畢後**直接刪除 `hub-google/Foodradar-TW` Dataset**，徹底根除 Git 歷史與 LFS/Xet 物件持續堆疊膨脹的問題。
- 狀態：**Phase 1 已上線完成（`hf_archive_bucket_enabled: true`）；Phase 2 全 Bucket 遷移計畫已定案，待進入實作**

### 審閱後的上線條件與修訂重點

**評審結論：同意分層、單批封存與雙週跨日重壓；正式搬移與刪除須等入庫證據、遠端驗證和復原演練都通過。**

針對初版計畫檢視出以下關鍵問題並已在本版修訂：
1. **修正 `staging/` 外層壓縮導致無法 HTTP Range 的衝突**：初版將 `staging/` 設計為外層 Zstd 的 tar 串流（`.frtraw.zst`），但外層 Zstd 不可隨機 seek，會導致 8 桶跨日重壓時重複下載 8 次（~450 GiB）或撐爆 Runner 磁碟。本版改為 **無壓縮外殼單檔容器（`ZIP_STORED`，副檔名 `.frtraw.zip`）**，內部僅將 `manifest.json` 壓縮為 `manifest.json.zst`，保留原本已壓縮的 `capture.frames.zst` 與 `capture.index.json.zst`，既維持單檔一包，又支援精準 HTTP Range 分桶讀取（總下載量 1×，Runner 磁碟峰值 < 5 GiB）。
2. **解耦 `03 清理` 與搬移上傳，避免卡住 02/01 主線**：`fr-retention.yml`（03 清理）持有 `foodradar-pages-deployment` / `foodradar-database-publisher` 鎖且常串接下一輪爬蟲。本版改由**獨立定時備份排程**負責將已入庫的 `Raw/<batch>/` 打包上傳至 Bucket `staging/` 並驗完遠端 SHA-256；`03 清理` 只負責快速移除「已登錄於 `ledger/archive-index.json` 且驗證完成」的 Dataset 舊 `Raw/`，絕不拖慢 02/01 主線。
3. **釐清「歷史資料一包」與「以後資料固定一包」的物理可行邊界**：
   - **歷史資料（62 批，162.59 GiB）**：先一次性打包成**一組歷史基線封存包** `archives/history-20261126-20261227/`（邏輯上是一整包；因 GitHub Actions 標準 Runner 可用磁碟僅 ~20–30 GiB 且 `batch_bucket_files` 不支援串流上傳，實體上拆為 16 個固定分片 `pack-00.frtarc.zst`～`pack-15.frtarc.zst` + 1 份總索引 `manifest.json.zst`，總體積壓縮後約 **25–35 GiB**）。
   - **以後的新資料（不可永久覆寫同一個無限長大檔）**：若將未來 180 天永遠追加重壓進同一個單一大檔，每次備份皆須重載並重壓上百 GiB，會超出 Runner 磁碟與 6 小時上限且無法單獨過期刪除。本版改採**雙層固定一包**：
     - **日常單批固定一包**：每批爬蟲入庫後由定時備份任務封裝為單一檔案 `staging/<batch_id>.frtraw.zip`。
     - **每 14 天週期固定一包**：每 14 天台灣時間 00:00 自動將該視窗所有 `staging/` 單包跨日同店排序重壓為固定 1 組封存包 `archives/<start>-<end>/`（內含固定結構 `manifest.json.zst` + `pack-00..07.frtarc.zst`）。
4. **明確逐批入庫證據與 Bootstrap 路徑**：
   - 逐批入庫證據直接核對 `State/current/receipt.json` 內建的 `batches` 清單（外加確認 `batch_id <= State/current.batch_id` 且無執行中 `01`/`02` 作業）。無法證明入庫的批次一律保留在 Dataset 原檔。
   - 刪除 `staging/` 或 Dataset 舊 `Raw/` 前，須實測從 Bucket 還原單批 `manifest + bodies` 並重建 DB16 可讀 `Raw`（含 `capture.frames.zst` + `capture.index.json.zst`），以及 State 遺失時透過 `restore-range` 還原供 `hf_plan.py` bootstrap。
5. **刪除前的提交邊界與套件版本**：
   - Bucket `batch_bucket_files` 非交易式（non-transactional），所有檔案一律上傳至不可覆寫的內容定址／版本化路徑，遠端回讀驗證 SHA-256 後才更新並回讀驗證 `ledger/archive-index.json`，最後才獨立執行刪除。
   - 單一寫入者鎖（workflow `concurrency`）涵蓋 `stage`、`compact`、`expire` 與 `backfill-history`。
   - Dataset 刪除以盤點時的 commit 為 `parent_commit` 基準，確認無並行變更才提交。
   - 鎖定 `huggingface_hub>=1.5,<2` 與 `hf-xet>=1.4.3`（避開早期 `hf-xet` 下載截斷缺陷）。
   - 正式公開 Public Bucket 前查核實際 HTTP body、manifest 與遺留檔案，查核完成前先使用隔離私有測試空間。

---

## 1. 改版目標與核心原則

1. **明確切分「運作層」與「純備份封存層」**
   - 會被自動流程（01 爬蟲、DB16、02 發布、03 清理）引用到的資料，留在 Git-based **HF Dataset**（`hub-google/Foodradar-TW`）。
   - 已經入庫、僅供歷史備份與災難復原查核的純備份資料，一律移至無 Git 版本歷史的 **Public HF Storage Bucket**（`hub-google/foodradar-tw-archive`），刪除過期或已合併檔案時可即時釋放儲存空間，避免 Git 歷史無限膨脹。
2. **歷史資料一次性打包成「歷史基線一包」**
   - 現存已入庫的 62 批歷史資料（`2026-11-26`～`2026-12-27`，共 162.59 GiB）先用跨日同店排序 `ZSTD-15 (long=27 LDM)` 一次性封存為單一邏輯封存包 `archives/history-20261126-20261227/`，全數驗證無損後才清理 Dataset 舊 `Raw/`。
3. **以後的新資料全部採「固定一包」＋「雙節奏定時備份機制」**
   - **每日定時備份（Stage）**：定時將已入庫的新批次從散落多檔封裝成**固定單一檔案** `staging/<batch_id>.frtraw.zip` 上傳 Bucket，驗完後再由清理流程從 Dataset 移除。
   - **每 14 天定時跨日重壓（Compact + Expire）**：每 14 天台灣時間 00:00 自動將該 14 天視窗的所有 `staging/` 單包重壓成**固定 1 組封存包** `archives/<start>-<end>/`，維持 **100% 無損（bit-for-bit SHA-256 可驗證還原）**，並自動清理滿 180 天的過期封存包。
   - 嚴格排除「正在執行中的爬蟲」與「尚未入庫至 `State/current`」的任何批次。
4. **不破壞既有營運契約**
   - 維持 60 天價格歷史 `State`、180 天 Raw 備份留存（`hf_raw_archive_retention_days: 180`）、零付費中繼、CF Pages / GH Pages 雙站分離等所有既有規則。

---

## 2. 現況盤點（2026-12-27 線上實測）

對 `hub-google/Foodradar-TW` 執行唯讀樹狀盤點，目前共 **235 個檔案、總計 166.72 GiB**（時間跨度 `2026-11-26`～`2026-12-27`，僅約 1 個月；若維持現行方式跑滿 180 天將逼近 **~1 TB**）：

| 分類 | 路徑前綴 | 檔案數 | 實際體積 | 佔比 | 角色定位 |
|---|---|---:|---:|---:|---|
| 運作層 | `State/` | 4 | 4,085.66 MiB (~3.99 GiB) | 2.4% | 60 天價格歷史與增量狀態真源（`stores.pack.zst` 4,079.6 MiB + `stores.index.json.zst` 6.0 MiB + 兩份 `receipt.json`） |
| 運作層 | `Workload/` | 41 | 41.92 MiB | <0.1% | 店家權重總帳、每日大型店清單、批次排程紀錄 |
| 運作層（待瘦身） | `Raw/latest.json`、`Raw/latest-partial.json` | 2 | 565.38 MiB | 0.3% | 被 `src/distributed_crawl.py` 與 `src/frt_workload.py` 讀取店家權重／促銷基線 |
| 純備份（歷史） | `Raw/<14位批次>/capture.frames.zst` | 62 | 137,906.40 MiB (~134.67 GiB) | 80.8% | 已入庫原始 HTTP body（分時段後早晚 ~1.0 GiB、中午大型店 ~2.18 GiB） |
| 純備份（歷史） | `Raw/<14位批次>/manifest.json` | 62 | 22,202.44 MiB (~21.68 GiB) | 13.0% | **未壓縮純文字 JSON**（平均每批 358 MiB） |
| 純備份（歷史） | `Raw/<14位批次>/capture.index.json.zst` | 62 | 1,590.99 MiB (~1.55 GiB) | 0.9% | DB16 範圍讀取索引（入庫後日常不再使用） |
| 歷史遺留 | `Raw/<批次>/manifest-before-policy.json` | 1 | 329.35 MiB | 0.2% | 歷史單一遺留未壓縮檔（納入歷史基線包或單批封存保留） |
| 系統檔 | `.gitattributes` | 1 | 0.01 MiB | <0.1% | Git LFS / Xet 設定 |

### 盤點關鍵發現
1. **約 97.5% 的 Dataset 現行檔案體積是候選冷備份**：盤點時 `State/current/receipt.json` 已推進至 `20261227060534`。正常增量流程（`src/fr_db/hf_plan.py`）只挑選 `batch > State/current.batch_id` 的新批次，62 批候選須逐批核對 `State/current/receipt.json` 的 `batches` 清單與入庫證據。
2. **未壓縮 JSON 浪費高達 ~22.6 GiB**：光是 `manifest.json` 與 `latest*.json` 的純文字 JSON 就佔掉超過 22 GiB；單純經過 Zstd 壓縮即可縮小 90% 以上。
3. **網頁前端不讀 HF**：線上網站已全面由 CF Pages 靜態分片（`discount-data.monsterport.com`）提供服務，HF 的存取者僅限 GitHub Actions 工作流程與人工維運工具。
4. **`Raw/latest.json` / `Raw/latest-partial.json` 有實際相依不可直接刪除**：
   - `src/distributed_crawl.py` 的 `latest_raw_workload_weights()` 與 `latest_raw_promotion_baseline()` 會讀取這兩個指標檔。
   - `src/frt_workload.py` 僅在 `Workload/stores-v1.json.zst` 不存在時作為 fallback 讀取。
   - 為求穩定，Wave 1–3 先維持不動，列為獨立瘦身項（Wave 4）遷移至輕量 `Workload/latest-baseline.json.zst`。

---

## 3. 目標架構：雙層儲存邊界與固定包目錄契約

### 3.1 運作層：HF Dataset（`hub-google/Foodradar-TW`）
保留 Git 版本控制與原子提交特性，**只存放流程必讀資料**：
- `State/current/receipt.json`、`State/computed/receipt.json`、`State/versions/<batch>/<run_id>/*`
- `Workload/stores-v1.json.zst`、`Workload/large_stores/*`、`Workload/runs/*`
- **尚未入庫或尚未通過 Bucket 驗證之 `Raw/<batch>/`**（`batch_id > State/current.batch_id`，或尚未寫入 `ledger/archive-index.json` 的批次）
- `Raw/latest.json`、`Raw/latest-partial.json`（先保留，待 Wave 4 獨立瘦身切換後移除）

### 3.2 純備份封存層：Public HF Storage Bucket（`hub-google/foodradar-tw-archive`）
建立為 **Public** Storage Bucket（`create_bucket("hub-google/foodradar-tw-archive", private=False, exist_ok=True)`），無 Git commit 歷史負擔，刪檔即時釋放空間：

```text
hf://buckets/hub-google/foodradar-tw-archive/
├── staging/                                     # 日常每批固定單檔（待滿 14 天合併）
│   ├── 20261227120340.frtraw.zip                # ZIP_STORED 無壓縮外殼單檔（支援 HTTP Range）
│   ├── 20261227180412.frtraw.zip
│   └── ...
├── archives/
│   ├── history-20261126-20261227/               # 【一次性歷史基線一包】62 批全部打包於此
│   │   ├── manifest.json.zst                    # 62 批完整 metadata、SHA-256 驗證表與去重索引
│   │   ├── pack-00.frtarc.zst                   # 16 個固定分片（每片 ~1.5–2.5 GiB，總計 ~25–35 GiB）
│   │   ├── ...
│   │   └── pack-15.frtarc.zst
│   ├── 20261228-20270110/                       # 【未來每 14 天固定一包】跨日去重重壓封存包
│   │   ├── manifest.json.zst
│   │   ├── pack-00.frtarc.zst                   # 8 個固定分片（每片 ~1.5–2.5 GiB，總計 ~12–18 GiB）
│   │   ├── ...
│   │   └── pack-07.frtarc.zst
│   └── 20270111-20270124/
└── ledger/
    └── archive-index.json                       # 全域封存總帳（所有 staging 與 archives 路徑、SHA-256、狀態、過期日）
```

> **Public Bucket 上線條件**：正式啟用公開 Bucket 前，先在隔離私有測試空間完成 Wave 0 查核（確認 HTTP body、manifest、遺留檔皆符合公開範圍）。

---

## 4. 核心技術設計（單包容器、跨日重壓與 Runner 限制解法）

### 4.1 日常單批固定包格式（`staging/<batch>.frtraw.zip`）
當一個批次確認已安全入庫至 `State/current/receipt.json` 後，將該批次目錄內所有檔案打包為**單一無損 `ZIP_STORED` 檔案**（外層不重複壓縮，內部僅壓縮未壓縮的 JSON）：
- 容器成員：
  - `package-meta.json`（記錄批次 ID、每個原始檔案的原始檔名、原始位元組數與 SHA-256）
  - `manifest.json.zst`（原本 106–457 MiB 純文字 JSON 經 ZSTD-15 壓縮後僅 ~11–34 MiB）
  - `capture.index.json.zst`（直接沿用原檔位元組，無損）
  - `capture.frames.zst`（直接沿用原 ZSTD-15 位元組，避免日常備份耗費高 CPU）
  - `extras/<filename>.zst`（若原目錄有額外檔案如 `manifest-before-policy.json`，一併壓縮無損封存）
- **為什麼必須用 `ZIP_STORED` 而非 `.tar.zst`？**
  - 內部大檔皆已壓縮，外層用 `ZIP_STORED` **幾乎零額外空間成本**，但完整保留 ZIP Central Directory 偏移表。
  - 後續做 14 天跨日重壓時，可直接用 **HTTP Range** 讀取 ZIP 目錄 → 讀取 `capture.index.json.zst` → **只下載屬於目前分桶（`shard k`）的 `capture.frames.zst` 位元組區間**，徹底解決 8 桶重複下載 8 倍流量的問題！

### 4.2 歷史基線一包與每 14 天固定包（格式版本 `frt-archive-v1`）

#### 為什麼不能直接把多個 `.zst` 壓在一起？
已壓縮過的檔案屬於高熵位元組，直接把多個 `.frtraw.zip` 打包再壓一次，體積幾乎不會下降（連 Bucket 底層 Xet 區塊去重也無法命中）。必須**還原回原始 HTTP body 層級**重組後再壓縮。

#### 雙層無損去重壓縮管線
1. **第一層：Body 級 SHA-256 精確去重（Content-Addressed Deduplication）**
   - 以每個 HTTP body 的 `sha256` 為鍵：跨日位元組完全一致的回應只保留 1 份實體資料；所有批次記錄邏輯映射 `(batch_id, response_name) -> sha256`。
2. **第二層：依 `store_uuid` 聚類排序 + Zstd 長距離 Solid 壓縮**
   - 將第一層去重後剩餘的唯一 body，**依 `(store_uuid, response_kind, batch_id)` 排序**，讓同一間店連續多天的回應彼此緊鄰，再以 **`zstd level=15`、`window_log=27`（128 MiB 視窗）、`enable_ldm=True`** 做串流 solid 壓縮（禁用 Level 19 與整塊緩衝區載入，避免大型店 OOM）。
3. **100% 無損還原與 DB16 重建契約（Fail-Closed）**
   - 每一個分片 `pack-XX.frtarc.zst` 寫完後，執行**本地串流回讀驗證**，確認所有 `(batch_id, response_name)` 的還原位元組與原始 SHA-256 完全一致。
   - 上傳至 Bucket 後再執行**遠端回讀驗證 SHA-256**，全部通過才更新並回讀驗證 `ledger/archive-index.json`。
   - 提供獨立 CLI：
     - `python3 src/hf_bucket_archive.py restore --batch <batch_id> --out <dir>`：還原任一歷史批次的完整原始 `manifest.json`、`.body`，並可選 `--rebuild-raw` 直接重建 DB16 可讀的 `capture.frames.zst` + `capture.index.json.zst`。
     - `python3 src/hf_bucket_archive.py restore-range --from <start> --to <end> --out <dir>`：供 `State/` 遺失時大量還原並執行 `hf_plan.py` bootstrap。

### 4.3 GitHub Actions Runner 資源預算與防爆設計（實測天花板：4 vCPU / 16 GB RAM / 25–30 GB 可用硬碟 / 6 小時）

| 任務 | 打包與並行方式 | 單台下載量 | 單台硬碟峰值 | 單台 RAM 峰值 | 單台耗時 |
|---|---|---:|---:|---:|---:|
| **歷史 62 批基線一包**（162.59 GiB → ~25–35 GiB） | 1 組目錄 `archives/history-20261126-20261227/`，拆 **16 片** Matrix 並行 | ~10 GiB（HTTP Range） | **~4 GB** | **~2 GB** | **30–45 分鐘** |
| **每 14 天固定一包**（~55 GiB → ~12–18 GiB） | 1 組目錄 `archives/<start>-<end>/`，拆 **8 片** Matrix 並行 | ~7 GiB（HTTP Range） | **~4 GB** | **~2 GB** | **20–30 分鐘** |
| **日常定時單批備份**（每日 2 次） | 1 批封裝為 1 顆 `staging/<batch>.frtraw.zip` | 1.1–2.6 GiB | **~5 GB** | **< 1 GB** | **3–5 分鐘** |

為確保標準 GitHub Actions 工作機**絕不爆硬碟、絕不 OOM、絕不超時**，強制套用以下四項防爆規則：
1. **按店家總體積均分分片（LPT 負載平衡，禁止純隨機 Hash）**：
   - 先從 `capture.index.json.zst` 統計每間 `store_uuid` 在該視窗內的總位元組數，由大到小貪婪分配進 16 片（歷史基線）或 8 片（雙週包），避免大型店集中在同一片造成資料偏斜撐爆單台磁碟。
   - 每片輸出約 **1.5–2.5 GiB**，完成「本地驗證 → 上傳 Bucket → 遠端驗證」後立即刪除本地暫存，單台硬碟峰值壓在 **~4–5 GB**。
2. **禁止將多批 `manifest.json` 同時載入記憶體（防 16 GB RAM OOM）**：
   - 62 批的 `manifest.json` 合計 21.68 GiB。規劃階段與分片階段皆須**逐批串流讀取，讀完即釋放**，只將輕量索引（`store_uuid`、`response_name`、`sha256`、`offset`、`length`）寫入本機 SQLite 暫存檔（< 1 GB），再透過 `capture.index.json.zst` 走 HTTP Range 只抓所屬分片的 frames。
3. **單片獨立續跑（Matrix Fault Isolation）**：
   - 任何一片因網路抖動失敗，只需重跑失敗的分片，不影響已完成並驗證通過的其他分片。
4. **不可覆寫同一顆無限長單檔（每 14 天固定切一包）**：
   - 每次只壓縮尚未歸檔的 14 天視窗，已歸檔歷史包永不重下載、永不重壓；滿 180 天直接刪除過期視窗整組目錄（零運算、零下載）。

---

## 5. 定時備份機制與併發安全設計（絕不干擾執行中爬蟲）

### 5.1 雙節奏定時備份排程（新增獨立 Workflow：`.github/workflows/hf-archive-backup.yml`）
將原本僅有雙週壓縮的排程，升級為**完整定時備份機制**，包含三個模式並共用同一組單一寫入者鎖（`concurrency: group: frt-hf-archive-writer`）：

| 排程／模式 | 觸發時間（台灣時間） | Cron（UTC） | 執行內容 | 預計耗時 |
|---|---|---|---|---|
| **1. 日常定時備份（`stage`）** | 每日 **02:30** 與 **15:30**（避開 06/12/18 爬蟲尖峰） | `30 18 * * *`、`30 7 * * *` | 掃描 Dataset 中已存在於 `State/current/receipt.json["batches"]` 且尚未登錄於 `ledger` 的 `Raw/<batch>/`，逐批封裝為固定單包 `staging/<batch>.frtraw.zip` 上傳 Bucket、遠端驗證 SHA-256 並登錄 `ledger`（若無新批次 < 15 秒秒退） | 單批約 2–5 分鐘 |
| **2. 雙週跨日重壓與過期清理（`compact` + `expire`）** | 每日 **00:00** 檢查固定 14 天台灣日期錨點 | `0 16 * * *` | 未滿 14 天且無待追補視窗時直接秒退（< 15 秒）；達 14 天視窗時自動將該視窗所有 `staging/` 單包跨日重壓成固定 1 組 `archives/<start>-<end>/`，驗證並更新 `ledger` 後刪除對應 `staging/`，並清理結束日滿 180 天的過期封存包 | 8 片並行約 15–30 分鐘 |
| **3. 手動維護模式（`workflow_dispatch`）** | 人工觸發 | — | 支援 `mode`: `dry_run`（安全盤點）、`stage`（手動補搬單包）、`compact`（強制壓縮）、`backfill-history`（一次性歷史 62 批打包為 `archives/history-20261126-20261227/`）、`cleanup-dataset`（將已驗完的舊 `Raw/` 從 Dataset 清除） | 依模式而定 |

> **與 `03 清理`（`fr-retention.yml`）的分工**：
> - `03 清理` **不再**承擔耗時的下載／打包／上傳 Bucket，不影響 02 發布與 01 爬蟲銜接。
> - `03 清理` 只額外檢查 `ledger/archive-index.json`：凡是「已入庫且已在 Bucket 通過遠端 SHA-256 驗證」的 Dataset `Raw/<batch>/`，於無執行中 01/02 時直接透過 Dataset `CommitOperationDelete` 移除（秒級完成）。

### 5.2 四道 Fail-Closed 安全護欄
1. **水位線與逐批入庫證據（Watermark + `batches` Proof）**：
   - 第一時間讀取 Dataset `State/current/receipt.json`，同時檢查 `batch_id <= receipt["batch_id"]` **且** `batch_id in receipt["batches"]`（歷史早期已滾出 60 天 State 的批次則需搭配已驗證歷史紀錄或人工核准清單）。
   - 正在執行的爬蟲（`crawl.yml`）或尚未發布的批次天生不在清單內，絕對不會被讀取、打包或刪除。
2. **雙向併發檢查**：
   - Bucket 內部 `stage` / `compact` 只讀不可變的已入庫批次或 `staging/`，與執行中爬蟲零衝突。
   - **任何 Dataset 刪除操作**（不論來自 `03 清理` 或手動 `cleanup-dataset`）嚴格要求 `active_crawl() == False`、`active_deploy() == False` 且以盤點當下的 `parent_commit` 送出，並行變動即中止。
3. **先驗證上傳、最後才刪源檔（Atomic Commit-Last）**：
   - 嚴格順序：`打包/壓縮` → `本地串流回讀驗證全部 body SHA-256` → `上傳 Bucket 不可覆寫路徑` → `遠端回讀驗證 SHA-256` → `更新並回讀驗證 ledger/archive-index.json` → `獨立步驟才刪除來源（staging 或 Dataset Raw）`。
   - 任一步失敗即中止並保留來源，下次重跑依 `ledger` 冪等續跑。
4. **180 天留存與歷史基線到期規則**：
   - 整組封存包（包含 `history-20261126-20261227` 與每 14 天 `archives/<start>-<end>/`）皆以**該包最後一個批次的台灣日期滿 180 天**且 `end <= W` 才自動刪除，並同步涵蓋未及時 compact 的過期 `staging/` 單包。

---

## 6. 程式碼與設定異動範圍

| 檔案 | 異動類型 | 說明 |
|---|---|---|
| `config.json` | 修改 | 新增 `hf_archive_bucket_enabled: false`（開關）、`hf_archive_bucket_id: "hub-google/foodradar-tw-archive"`、`hf_archive_compact_interval_days: 14`、`hf_archive_bucket_shards: 8`、`hf_archive_history_shards: 16`、`hf_archive_anchor_date_tw: "2026-12-28"` |
| `requirements-retention.txt` | 修改 | 升級為 `huggingface_hub>=1.5,<2` 與 `hf-xet>=1.4.3` 以支援 Storage Buckets API 並避開早期截斷問題 |
| `src/hf_bucket_archive.py` | 新增 | Bucket 純備份核心模組：單批 `ZIP_STORED` 封裝（`stage`）、HTTP Range 分片跨日重壓（`compact` / `backfill-history`）、100% 無損還原與 DB16 Raw 重建（`restore` / `restore-range` / `verify`）、180 天過期清理（`expire`）、`ledger` 原子讀寫 |
| `frt/sql-serving/cleanup.py` | 修改 | 當 `hf_archive_bucket_enabled=true` 時，讀取 Bucket `ledger/archive-index.json`，將「已通過遠端驗證且有入庫證據」的 Dataset 舊 `Raw/<batch>/` 納入受保護清理清單（維持原有 180 天 fallback、`--dry-run`、`--db-only` 與 `parent_commit` 併發保護） |
| `.github/workflows/hf-archive-backup.yml` | 新增 | 獨立定時備份與歸檔 Workflow：每日 02:30/15:30 執行 `stage` 單包備份、每日 00:00 檢查 14 天錨點執行 `compact` + `expire`（支援 Matrix 分片並行）、以及手動 `backfill-history` 與 `dry_run` |
| `frt/tests/test_hf_bucket_archive.py` | 新增 | 單元與整合回歸測試：`ZIP_STORED` 單包 HTTP Range 讀取、SHA-256 去重、同店跨日壓縮無損還原與 DB16 Raw 重建、水位線與 `batches` 證據隔離、中斷冪等重跑、180 天到期計算 |

---

## 7. 分階段施工與驗收路線圖

### Wave 0｜真實樣本實測（✅ 壓縮效益已完成）與 Bucket 權限／復原演練（上線前必過閘門）

#### 已完成：2026-12-27 真實資料壓縮實測（來源：`hub-google/Foodradar-TW` 2026-12-21～12-27 連續 7 天共 20 批）

1. **全量索引 SHA-256 精確去重（零抽樣）**：
   - 一般店早+晚 7 天（13 批）：總回應 `2,351,361` 筆、唯一 `1,522,900` 筆（筆數命中 35.23%），原始 `223,276.6 MiB` → `216,590.3 MiB`（**位元組僅省 2.99%**）。
   - 大型店午班 7 天（7 批）：總回應 `4,127,270` 筆、唯一 `3,510,800` 筆（筆數命中 14.94%），原始 `466,615.9 MiB` → `431,351.6 MiB`（**位元組僅省 7.56%**）。
   - **結論**：單純整檔 SHA-256 去重效益有限，必須搭配「同店排序 + Zstd 長距離 solid 壓縮」。

2. **真實 HTTP body 跨日重壓（HTTP Range 抽樣，100% Bit-for-Bit 全量 SHA-256 驗證通過 ✅）**：

   | 實測組別 | 基準：原每批獨立 ZSTD-15 (`capture.frames.zst`) | 跨日同店排序 **ZSTD-15 (`long=27 LDM`)** | 跨日同店排序 **ZSTD-19 (`long=27 LDM`)** | ZSTD-15 耗時（壓縮／解壓驗 SHA） |
   |---|---:|---:|---:|---:|
   | **一般店 3 天**（100 店 × 早晚 6 批） | 11.39 MiB (100%) | **2.04 MiB（剩 17.9%，省 82.1%）** | 1.65 MiB（省 85.5%） | 1.5s / 1.0s |
   | **一般店 7 天**（100 店 × 早晚 13 批） | 24.61 MiB (100%) | **3.07 MiB（剩 12.5%，省 87.5%）** | 2.47 MiB（省 90.0%） | 2.4s / 2.2s |
   | **大型店 3 天**（25 店 × 午班 3 批） | 50.59 MiB (100%) | **18.98 MiB（剩 37.5%，省 62.5%）** | 13.65 MiB（省 73.0%） | 7.4s / 9.0s |
   | **大型店 7 天**（25 店 × 午班 7 批） | 115.69 MiB (100%) | **33.29 MiB（剩 28.8%，省 71.2%）** | *OOM（不採用）* | 15.1s / 58.8s |

3. **`manifest.json` 單檔壓縮實測**：
   - 早班一般店（`20261226060535`）：未壓縮 `106.31 MiB` → ZSTD-15 **`11.03 MiB`（省 89.6%，2.2s）**
   - 午班大型店（`20261226120340`）：未壓縮 `456.93 MiB` → ZSTD-15 **`33.66 MiB`（省 92.6%，5.5s）**

4. **180 天總容量推算與定案參數**：
   - 現行不處理（含未壓縮 `manifest.json`）：約 **~890 GiB**（不含 Git 歷史膨脹）
   - 不合併（僅單批進 Bucket 壓縮 `manifest.json`）：約 **~780 GiB**（僅省 ~12%）
   - **歷史基線一包（62 批）+ 未來每 14 天固定一包（ZSTD-15 `long=27 LDM`）**：180 天總量約 **~150–180 GiB**（**總體省下 ~80%，約 600–700 GiB**）

#### 待完成（實作後、正式搬移前必過閘門）
- [ ] 在 GitHub Actions 以 `secrets.HF_TOKEN` 測試建立／讀寫隔離私有測試 Bucket 與最終 Public Bucket `hub-google/foodradar-tw-archive` 的權限與刪檔空間回收。
- [ ] 實測 `ZIP_STORED` 單包打包、上傳、HTTP Range 分片讀取與遠端回讀驗證的實際傳輸量與耗時。
- [ ] 實測「從 Bucket 跨日包 `restore --rebuild-raw` → 供 DB16 讀取驗證與原批次等價」及 State 遺失 bootstrap 演練。

### Wave 1｜核心模組、Workflow 與回歸測試
- 實作 `src/hf_bucket_archive.py`、`frt/tests/test_hf_bucket_archive.py`、`.github/workflows/hf-archive-backup.yml`，並更新 `config.json`（初期 `hf_archive_bucket_enabled: false`）與 `requirements-retention.txt`。
- 本地與 CI 跑通所有回歸測試，透過 Workflow 在隔離測試空間通過 Wave 0 剩餘閘門。

### Wave 2｜一次性把現有 62 批歷史資料打包成「歷史基線一包」
- 透過 `hf-archive-backup.yml` 手動觸發 `mode=backfill-history`（16 片 Matrix 並行）：
  - 直接從 Dataset 透過 HTTP Range 讀取已驗證入庫的 62 批歷史 `Raw/`（`2026-11-26`～`2026-12-27`），免去先中轉 `staging/` 的雙倍上傳成本。
  - 產出單一邏輯歷史基線包 `archives/history-20261126-20261227/`（`pack-00..15.frtarc.zst` + `manifest.json.zst`，總計約 25–35 GiB）。
  - 全部 16 片通過本地與遠端 SHA-256 驗證並寫入 `ledger/archive-index.json`（此階段**先不刪 Dataset**，確認完整備份落地）。
- 確認歷史基線包可成功抽樣 `restore --batch` 還原無誤後，再於無 `01`/`02` 執行時清除 Dataset 對應的舊 62 批 `Raw/`，並評估執行一次受保護的 `super_squash_history` 回收 Dataset Git 歷史空間，讓 `hub-google/Foodradar-TW` 瘦身回 **~4.1 GiB**。

### Wave 3｜啟用日常定時單包備份、03 清理連動與每 14 天固定包重壓
- 將 `config.json` 的 `hf_archive_bucket_enabled` 切換為 `true`，更新 `frt/sql-serving/cleanup.py` 僅清理「已登錄於 `ledger` 且驗證完成」的 Dataset `Raw/`。
- 啟用 `hf-archive-backup.yml` 定時排程：
  - 每日 `02:30` / `15:30`（台灣時間）自動將新入庫批次封裝為固定單包 `staging/<batch>.frtraw.zip`。
  - 每日 `00:00`（台灣時間）檢查 14 天錨點，滿 14 天自動跨日重壓成固定 1 組 `archives/<start>-<end>/` 並清理滿 180 天過期包。
- 驗證 01 爬蟲 → DB16 → 02 發布 → 03 清理 → 定時備份完整跑完一輪零異常。

### Wave 4（後續獨立可選優化）｜`Raw/latest*.json` 瘦身
- 將 `src/distributed_crawl.py` 與 `src/frt_workload.py` 讀取的店家權重與促銷基線抽離為壓縮檔 `Workload/latest-baseline.json.zst`（預計 < 5 MiB），取代目前 565 MiB 的未壓縮 `Raw/latest.json` 與 `Raw/latest-partial.json`，消除每次爬蟲覆蓋大檔的 Git 歷史負擔。

---

## 8. 風險與回滾對策

| 風險項目 | 影響 | 防護與回滾對策 |
|---|---|---|
| HF Bucket API 暫時異常或權限不足 | 定時備份失敗 | Fail-Closed：上傳或校驗失敗時**絕不登錄 `ledger`、絕不刪除** Dataset 原 `Raw/`，下輪自動重試；因與 02/03 鎖解耦，完全不影響 01 爬蟲與 02 網站發布 |
| 歷史基線打包或 14 天重壓中途 Runner 失敗 | 歸檔中斷 | 採分片 Matrix + Commit-Last：每片獨立驗證上傳並記錄進度，失敗僅重跑失敗分片；全部完成並驗證 `ledger` 前絕不刪除來源 |
| 正在執行的爬蟲被誤壓或誤刪 | 資料遺失或 DB16 失敗 | 核對 `State/current/receipt.json` 的 `batch_id` 與 `batches` 清單，並於 Dataset 刪除前檢查 `active_crawl()` / `active_deploy()` 與 `parent_commit` |
| 未來需要從 Bucket 歷史包重建某日資料或 Bootstrap | 復原成本 | `restore --batch <id> --rebuild-raw` 與 `restore-range` 可無損還原原始 `manifest + bodies` 並重建 DB16 可讀 `Raw` |
| 若需緊急退回舊架構 | 維運回復 | `config.json` 保留開關 `hf_archive_bucket_enabled`，設為 `false` 後 03 立即退回原本 Dataset 180 天留存行為，不影響 01/02 主線 |

---

## 9. Phase 2：全面去 Dataset 化（運作層全遷 Bucket 並徹底退役 `hub-google/Foodradar-TW`）

### 9.1 Phase 1 實績回顧（2026-12-28 完成 ✅）
- `backfill-history`（Run `#52139257124`）：63 批歷史 `Raw/`（`2026-11-26`～`2026-12-27`）由 **159.25 GiB** 無損壓縮至 **31.98 GiB**（省 **79.92%**），全數通過本地＋遠端 SHA-256 驗證。
- `stage`（Run `#52197468527`）：當日新批 `20261228060534` 成功封存至 `staging/20261228060534.frtraw.zip`（0.95 GiB）。
- `03 清理`（Run `#52198291573`）：成功從 `hub-google/Foodradar-TW` `main` 移除 193 檔（**160.29 GiB**），`main` HEAD 瘦身至 **55 檔 / 7.50 GiB**。
- **遺留痛點**：因 HF Dataset 底層為 Git 倉庫，刪除檔案不會立即回收歷史 LFS/Xet 物件，導致 `hub-google/Foodradar-TW` 倉庫總容量仍顯示 **400+ GiB**；即使執行 `super_squash_history` 壓平，後續每次爬蟲覆寫 `State/`、`Workload/`、`Raw/latest*.json` 仍會持續累積 Git 歷史。

### 9.2 Phase 2 目標：全 Bucket 單一儲存架構
- **先止血（立即執行）**：對 `hub-google/Foodradar-TW` 執行一次受保護的 `super_squash_history`，立刻將 400+ GiB 歷史空間壓回 **~7.5 GiB**。
- **再根治（全線遷入 Bucket）**：將原本留在 Dataset 的所有運作層（`State/`、`Workload/`、活躍 `Raw/`、`Stage/`）全數搬入無 Git 歷史的 **HF Storage Bucket**（`hub-google/foodradar-tw-archive` 的 `live/` 前綴），刪檔與覆寫即時釋放空間、永不再堆疊 Git 歷史。
- **最終退役**：全流程（`01 爬蟲 → DB16 → 02 發布 → 03 清理 → 05 備份`）於 Bucket 完整跑通驗證後，徹底刪除 `hub-google/Foodradar-TW` Dataset。

### 9.3 統一 Bucket 目錄契約（`hub-google/foodradar-tw-archive`）

```text
hf://buckets/hub-google/foodradar-tw-archive/
├── live/                                        # 【運作層】取代原 hub-google/Foodradar-TW Dataset
│   ├── State/
│   │   ├── current/receipt.json                 # 現行真源指標（Commit-Last 最後寫入）
│   │   ├── computed/receipt.json                # 候選計算指標
│   │   ├── pending-release.json                 # 待發布鎖定檔
│   │   └── versions/<batch>/<run_id>/           # 不可覆寫版本化資料（stores.pack.zst, stores.index.json.zst）
│   ├── Workload/
│   │   ├── stores-v1.json.zst
│   │   ├── large_stores/...
│   │   └── runs/...
│   ├── Raw/
│   │   ├── latest.json                          # 現行權重／促銷基線指標（可於後續壓縮為 Workload/latest-baseline.json.zst）
│   │   ├── latest-partial.json
│   │   └── <batch_id>/                          # 僅暫存尚未入庫或尚未封存的活躍批次（入庫且驗完封存後由 03 立即刪除）
│   └── Stage/
│       └── db/<worker>/<batch_id>/              # DB16 並行中繼（發布完成後由 03 立即刪除）
├── staging/                                     # 【每日暫存層】單批 ZIP_STORED（滿 14 天合併後立即刪除）
├── archives/                                    # 【冷備份封存層】歷史基線包 + 每 14 天跨日封存包（滿 180 天自動刪除）
└── ledger/
    └── archive-index.json                       # 全域封存總帳
```

### 9.4 無 Git 環境下的原子性與併發安全設計
HF Storage Bucket 沒有 Git `parent_commit` CAS，改採以下四層機制確保同等甚至更高的資料安全：
1. **不可變版本路徑 + 指標檔 Commit-Last**：
   - 所有大檔（`live/State/versions/<batch>/<run_id>/*`、`live/Raw/<batch>/*`、`live/Stage/db/*`）皆寫入不可覆寫的批次／版本路徑，遠端驗證大小與存在後，**最後一步才原子覆寫極小的指標檔**（`live/State/current/receipt.json`、`live/State/computed/receipt.json`）。
2. **樂觀鎖比對（Optimistic Concurrency Check）**：
   - 發布（`02`）與清理（`03`）在寫入或刪除前，均先讀取當下 `live/State/current/receipt.json` 與 `live/State/computed/receipt.json` 的內容雜湊（SHA-256），操作前再次確認無並行變更且 `active_crawl() == False`、`active_deploy() == False`。
3. **統一儲存抽象層（`src/hf_storage.py`）**：
   - 封裝 `list_files`、`list_tree`、`file_exists`、`download_file`、`upload_file`、`upload_files`、`delete_files`、`resolve_url`、`verify_target`。
   - 透過 `config.json` 的 `hf_storage_backend`（`"dataset"` / `"bucket"`）與 `hf_live_prefix`（`"live"`）統一切換；所有既有呼叫端無須各自處理 Bucket URL 與 API 差異。
4. **統一升級套件依賴**：
   - `requirements.txt`、`requirements-retention.txt` 與 `.github/workflows/pages.yml` 全面升級至 `huggingface_hub>=1.5,<2` 與 `hf-xet>=1.4.3`，確保全線支援 Bucket API 與 Xet 穩定下載。

### 9.5 需遷移的程式碼與 Workflow 清單

| 模組分類 | 檔案清單 | 遷移重點 |
|---|---|---|
| **設定與依賴** | `config.json`、`requirements.txt`、`requirements-retention.txt` | 新增 `hf_storage_backend: "bucket"`、`hf_live_prefix: "live"`；統一 `huggingface_hub>=1.5,<2`、`hf-xet>=1.4.3` |
| **統一儲存層** | `src/hf_storage.py`（新增） | 統一封裝 Bucket 與 Dataset 讀寫、列舉、刪除、HTTP Range URL 解析 |
| **Workflow** | `.github/workflows/crawl.yml`、`.github/workflows/pages.yml`、`.github/workflows/fr-retention.yml`、`.github/workflows/hf-archive-backup.yml` | `crawl.yml` 啟動驗證改驗 Bucket、`pages.yml` 升級 `huggingface_hub>=1.5,<2`、`fr-retention.yml` 支援受保護 `squash_history`（過渡期用） |
| **01 爬蟲與 Workload** | `src/distributed_crawl.py`、`src/frt_workload.py`、`src/package_and_upload_menu_snapshot.py`、`src/pipeline.py`、`src/raw_capture.py`、`src/raw_io.py`、`src/stream_ingest.py` | 全面改由 `src/hf_storage.py` 讀寫 `live/Raw/` 與 `live/Workload/` |
| **DB16 與狀態檢查點** | `scripts/db_stage_hf.py`、`scripts/db_stage_merge.py`、`src/fr_db/hf_plan.py`、`src/fr_db/hf_index.py`、`src/fr_db/dynamic_input.py`、`src/fr_db/build_v10_candidate.py`、`src/fr_db/serving_delivery.py`、`src/fr_db/serving_release.py`、`src/fr_db/publish_release.py`、`src/state_checkpoint.py`、`frt/sql-serving/history_checkpoint.py`、`frt/sql-serving/state_recovery.py` | 全面改讀寫 Bucket `live/Raw/`、`live/Stage/`、`live/State/`，HTTP Range 指向 Bucket resolve URL |
| **02 發布、03 清理與 05 備份** | `frt/cf-static/commit_live_state.py`、`frt/sql-serving/release.py`、`frt/sql-serving/cleanup.py`、`scripts/pages_release.py`、`src/hf_bucket_archive.py`、`frt/hf_inventory.py` | `02` 提交指標檔至 `live/State/`；`03` 直接刪除 Bucket `live/` 過期與已封存檔案（即時釋放空間）；`05` 的 `stage` 改讀 `live/Raw/` |

### 9.6 分階段施工與退役路線圖（Wave 5 ～ Wave 8）
- **Wave 5｜立即壓平 Dataset 歷史（止血）**：透過受保護 Workflow 對 `hub-google/Foodradar-TW` 執行 `super_squash_history`，立即回收 400+ GiB 至 ~7.5 GiB。
- **Wave 6｜實作 `src/hf_storage.py` 並遷移 `01 / DB16 / 02 / 03 / 05` 全線程式碼**：完成所有模組與 Workflow 改造與單元測試。
- **Wave 7｜同步現行運作資料至 Bucket `live/` 並切換驗證**：將 `State/`、`Workload/`、`Raw/latest*.json` 等運作層資料拷貝至 `hub-google/foodradar-tw-archive/live/` 並逐檔比對 SHA-256；切換 `hf_storage_backend: "bucket"`，驗證 `01` 啟動檢查、`03` 清理盤點、`05` 盤點與完整一輪爬蟲／發布零異常。
- **Wave 8｜徹底退役並刪除 `hub-google/Foodradar-TW` Dataset**：確認正式爬蟲與發布已在 Bucket 穩定運作無誤後，移除 `hub-google/Foodradar-TW` Dataset，從此不再存在 Git-based Dataset。


