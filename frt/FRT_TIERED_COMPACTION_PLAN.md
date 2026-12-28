# FRT HF Bucket 分層直通合併壓縮與永久留存架構（L1 → L2 → L3 → L4）

- 建立日期：2026-12-28（台灣時間）
- 適用專案：`fafagoback/FoodRadar-TW`（FRT）
- 目標儲存：`hf://buckets/hub-google/foodradar-tw-archive`（全 Bucket 物件儲存，無 Git 版本歷史膨脹）
- 實作範圍：
  - `src/hf_bucket_archive.py`（固定 64 桶、K-Way 串流歸併、舊 16 片 LPT 相容轉換、整包 `manifests-bundle.zst`、區間驅動直通規劃、串流單批還原）
  - `frt/sql-serving/cleanup.py`（`hf_raw_archive_retention_days <= 0` 防誤刪護欄）
  - `.github/workflows/hf-archive-backup.yml`（每日台灣 02:30 輕量檢查、8-Worker 並行上限 4、移除每日 `stage` 與自動 180 天刪除）
  - `config.json`（`hf_raw_archive_retention_days: 0`、`hf_archive_tiered_shards: 64`、`hf_archive_tiered_workers: 8`）
  - `frt/tests/test_hf_bucket_archive.py`、`frt/tests/test_cleanup_pending_state.py`（13 項回歸測試全數通過）

---

## 1. 核心改動總覽

1. **停用 180 天自動刪除，改為永久留存**：
   - `config.json` 設定 `"hf_raw_archive_retention_days": 0`，取消排程自動過期刪除（保留手動 `mode=expire` 介面作為未來彈性退路）。
   - 全 Bucket 物件儲存無 Git commit 歷史膨脹，預估壓縮後全年僅約 **220–280 GiB**。
2. **移除多餘的每日 `L0 staging`**：
   - 運作層 `live/Raw/<batch>/` 已直接位於 HF Storage Bucket，不再需要每天多打包一次 `staging/<batch>.frtraw.zip`。
   - `L1/L2/L3/L4` 直接從 `live/Raw/<batch>/`、殘留 `staging/` 與較低層 `archives/` 讀取並合併。
3. **直通合併（One-Shot Cascading Merge），消滅所有短命過渡包**：
   - 永遠不產生只活 1 天的下半月包（H2）、6 月包、12 月包、下半年包（S2）。
   - 全年只在 **每月 1 日** 與 **每月 16 日** 執行（一年剛好 **24 次**）；其餘日子排程檢查無到期視窗即 10 秒秒退。

---

## 2. 四層直通合併規則與全年日期對照表（台灣時間 02:30，皆含頭含尾）

優先序：**`L4 全年 (1/1)` > `L3 上半年 (7/1)` > `L2 整月 (每月 1 日)` > `L1 上半月 (每月 16 日)`**

| 執行日期（台灣 02:30） | 動作類型 | 合併資料範圍 | 吃進的來源（驗完立刻全刪） | 產出封存包路徑 |
|---|---|---|---|---|
| **2027/01/01** | **L4 全年直通（2026 過渡）** | `2026/01/01 ～ 2026/12/31`（實際 `11/26～12/31`） | `history-20261126-20261227` ＋ 殘留 `staging/` ＋ `live/Raw (12/28–12/31)` | `archives/L4/2026/` |
| **2027/01/16** | L1 半月 | `2027/01/01 ～ 2027/01/15` | `live/Raw (01/01–01/15)` | `archives/L1/2027-01-H1/` |
| **2027/02/01** | **L2 月直通** | `2027/01/01 ～ 2027/01/31` | `L1/2027-01-H1` ＋ `live/Raw (01/16–01/31)` | `archives/L2/2027-01/` |
| **2027/02/16** | L1 半月 | `2027/02/01 ～ 2027/02/15` | `live/Raw (02/01–02/15)` | `archives/L1/2027-02-H1/` |
| **2027/03/01** | **L2 月直通** | `2027/02/01 ～ 2027/02/28`（閏年 29） | `L1/2027-02-H1` ＋ `live/Raw (02/16–02/28)` | `archives/L2/2027-02/` |
| **03/16 ～ 06/01** | 同上循環 | 依序產出 3、4、5 月包 | 同規律 | `archives/L2/2027-03` ～ `05/` |
| **2027/06/16** | L1 半月 | `2027/06/01 ～ 2027/06/15` | `live/Raw (06/01–06/15)` | `archives/L1/2027-06-H1/` |
| **2027/07/01** | **L3 半年直通** | **`2027/01/01 ～ 2027/06/30`** | `L2/01～05`（5 包）＋ `L1/06-H1` ＋ `live/Raw (06/16–06/30)` | **`archives/L3/2027-S1/`** |
| **07/16 ～ 12/01** | 同上循環 | 依序產出 7、8、9、10、11 月包 | 同規律 | `archives/L2/2027-07` ～ `11/` |
| **2027/12/16** | L1 半月 | `2027/12/01 ～ 2027/12/15` | `live/Raw (12/01–12/15)` | `archives/L1/2027-12-H1/` |
| **2028/01/01** | **L4 全年直通** | **`2027/01/01 ～ 2027/12/31`** | `L3/2027-S1` ＋ `L2/07～11`（5 包）＋ `L1/12-H1` ＋ `live/Raw (12/16–12/31)` | **`archives/L4/2027/`** |

---

## 3. 區間驅動相容與自癒機制（絕不因缺子包卡死）

規劃器 `compute_due_tiered_compaction` **不檢查固定檔名清單**，而是對目標區間 `[W_start, W_end]` 動態盤點所有實際存在的較低層來源：

1. **剛啟動／部分年度相容**：例如 `2027/01/01` 沒有 2026 年 1–10 月、沒有 11 月包、沒有 12-H1，仍會自動把 `history-20261126-20261227` + `staging/20261228...` + `live/Raw(12/28..31)` 一次性收成 `archives/L4/2026/`，並同時記錄 `window_start_tw/end_tw` 與 `actual_start_tw/end_tw`。
2. **舊版 16 片 LPT 自動升級**：偵測到 `shard_scheme != "deterministic-blake2b-v1"` 的舊包（如 `history-20261126-20261227`）時，Worker 自動逐片串流轉換（1 次只在硬碟留 1 個 ~2 GiB 舊片）並無損匯入固定 64 桶新包。
3. **漏跑自動自癒**：若 4/16 的 L1 沒跑，5/1 跑 `L2/2027-04` 時會自動將整個月 `live/Raw/` 一次收進月包，無需人工補跑。
4. **0 批資料自動跳過**：區間內無任何資料時安全跳過，不產空包、不報錯。

---

## 4. Runner 容量上限防爆設計（單台硬碟峰值 < 9 GiB）

GitHub Actions `ubuntu-24.04` 釋放預裝套件後可用磁碟約 **30–35 GB**、RAM **16 GB**。

* **固定 64 桶（`blake2b(store_uuid) % 64`）**：同一間店在所有層級永遠落入同一桶號；合併第 `k` 桶時只下載各來源包的 `pack-k.frtarc.zst`。
* **8 個 Worker 依序清暫存（`max-parallel: 4`）**：每個 Worker 負責 8 桶，**每完成 1 桶 → 本地驗 SHA → 上傳 → 遠端驗 SHA → 立刻清空本地暫存**再做下一桶；同時最多僅佔 4 台 Runner，不與 `01 爬蟲` 搶額度。
* **兩階段＋零落地 K-Way 串流歸併**：
  - 階段一先將最後半月的 `live/Raw/` 逐批抽完（每批下完即刪）壓成 ~0.25 GiB 本地暫存流（峰值 ~3.8 GiB）。
  - 階段二才下載既有封存包的 `pack-k`（全年直通最多 ~4.75 GiB），透過 8 條 Zstd 解壓串流做記憶體內 K-Way Merge 與跨年 SHA-256 去重，直接串流壓出新 `pack-k`（~4.0 GiB），**硬碟總峰值 ~8.8 GiB、RAM < 2.5 GiB**。
* **整合 `manifests-bundle.zst`**：同視窗所有批次的 `manifest.json` 串成單一 solid ZSTD-15 檔（附 `manifests-bundle.index.json.zst`），一年再省約 **10–15 GiB**；`restore` 同時相容舊版逐批 `manifests/` 與新版 `manifests-bundle.zst`，且採單片串流下載即刪，還原 250 GiB 年包也不會爆硬碟。

---

## 5. 防誤刪與零資料遺失九道護欄（Fail-Closed）

1. **`retention_days <= 0` 防誤刪修補（關鍵防雷）**：
   - `frt/sql-serving/cleanup.py` 與 `src/hf_bucket_archive.py` 明確規定 `retention_days <= 0` 時**完全停用依天數過期刪除**（避免 `now - 0 days` 誤判所有未封存 `live/Raw/` 過期）。`03 清理` 只會移除已登錄於 Bucket `ledger` 且有入庫證據的批次。
2. **正在跑爬蟲不干擾、不提前封包**：
   - 若視窗內存在任何 `> State/current.batch_id` 或檔案不完整的 `live/Raw/` 批次，或水位線尚未越過視窗迄日（3 天內），直接 **HOLD 延後至隔天 02:30**，絕不封殘缺包。
3. **本地全量串流回讀驗證**：每個分片與 `manifests-bundle.zst` 寫完後，逐筆解壓驗證每一筆 HTTP body 與 `manifest.json` 的長度與 SHA-256。
4. **遠端回讀驗證**：每個分片、meta、summary、bundle、extras 與頂層 `manifest.json.zst` 上傳後皆由 Bucket 回讀驗證 SHA-256。
5. **全分片與回應數 100% 核對**：`finalize-tiered` 檢查全部 64 片 summary 皆存在，且跨 64 片彙總的每個批次回應數 **100% 等於該批次原始 `manifest.json["responses"]` 總數**，少 1 筆就立刻中止。
6. **Extras 完整繼承驗證**：跨層合併自動搬運並驗證所有額外檔案（如 `manifest-before-policy.json`），絕不遺失。
7. **先提交並回讀驗證總帳（Commit-Last）**：必須先寫入並遠端回讀驗證新版 `ledger/archive-index.json`，確認新包已正式登錄且 `verified: true`，**之後才允許進入刪除步驟**。
8. **刪除前二次子集與水位線斷言**：
   - 刪除舊封存包前斷言 `set(src_arch["batches"]).issubset(new_batches)`。
   - 刪除 `live/Raw/<bid>/` 前重新讀取當下 `State/current.batch_id`，斷言 `bid in new_batches` 且 `bid <= current_watermark`，且只刪 `_plan.json` 記錄的確切檔名，絕不碰 `live/Raw/latest*.json`、`live/State/` 或 `live/Workload/`。
9. **中斷冪等續跑**：Worker 自動跳過已上傳並驗證的桶；若在最終刪除步驟中途斷線，新包已安全提交於總帳，舊 `live/Raw/` 也會由 `03 清理` 安全收尾。
