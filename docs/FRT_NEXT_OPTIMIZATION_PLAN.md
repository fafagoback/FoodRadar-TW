# FRT 本次要改的項目清單（429 實驗結論落實 ＋ Bug 修復 ＋ 去重加速）

- 建立日期：2026-12-29（台灣時間）
- 基準 Run：`FRT 01 #453`（`52395463055`，commit `c6b6dab`，總耗時 **172.0 分鐘**，**0 次 429**）
- 硬限制依據：[`docs/FRT_HISTORICAL_ADJUSTMENTS.md`](FRT_HISTORICAL_ADJUSTMENTS.md)（歷史彙整，不動）

---

## 本次全部要改的 5 個項目（4 項 429／限速相關 ＋ 1 項去重重複運算）

### 1. 【429／限速】修正 NAT 替補機被誤降速到 `4.17 req/s` 的 Bug
- **修改檔案**：`src/live_crawl_worker.py`、`src/crawl_rate_policy.py`、`src/runner_pool/replacement.py`
- **原因**：Run #453 中爬蟲 01、06、10 第 1 台因 Symmetric NAT 在連上協調器前就退出（0 次 API 請求、0 次 429），但替補機因 `replacement=True` 且協調器沒有紀錄（`inherited={}`），被 `crawl_rate_policy.py:49` 一刀鎖進最低檔 `stage=2`（`4.17 req/s`，實跑只有 `3.67 req/s`），合計少爬 ~2,100 家店。
- **怎麼改**：只有協調器確實記錄過 429 降檔（`stage > 0`）時，替補機才繼承降檔；前一台在 NAT／連線階段失敗且從未觸發 429 時，替補機維持 `stage=0` 全速啟動。

### 2. 【429／限速】徹底解耦 `catalog` 與 `store` 兩條限速車道（落實 12/28 跨 API 實驗）
- **修改檔案**：`src/crawl_rate_policy.py`、`src/menu_core.py`
- **原因**：12/28 跨 API 實驗證實 `getCatalogPresentationV2` 與 `getStoreV1` 額度完全獨立互不影響，但目前 `crawl_rate_policy.py:108-127` 仍讓 `catalog` 共用並覆寫 `store` 的全域 `last_request_time`，兩條車道互相卡速；且 `catalog` 沒走 FIFO 排隊，單次最長排隊飆到 24 秒。
- **怎麼改**：`catalog` 車道改為獨立計時（只看 `catalog_last_request_time + catalog_min_interval` 與 `catalog_pause_until`，不再讀寫 `store` 的 `last_request_time`），並加上 FIFO 排隊；僅在收到鎖全 IP 的邊緣 HTTP 429 時才共用全域暫停。

### 3. 【429／限速】`getStoreV1` 程式層 429 改為「單執行緒換 session」，不鎖全機也不降檔（落實 12/28 `store_sess_30` 實驗）
- **修改檔案**：`src/raw_capture.py`、`src/crawl_rate_policy.py`
- **原因**：12/28 實驗證實 `getStoreV1` 的程式層 429（HTTP 200 但內文 `code=429`）只鎖那一條執行緒的 session，換一個新 session **1.69 秒就恢復 200 OK**。但現行 `raw_capture.py:125-134` 只要 1 條執行緒撞到，就會停住整台機器 8 條執行緒 5 秒、還把整台永久降檔（`8 → 6 → 4.17`）。
- **怎麼改**：`getStoreV1` 遇到程式層 429 時，只關閉並輪換該執行緒的 session + 該執行緒自己等 1.5–2 秒重試，不影響其他 7 條執行緒、不降整機檔位；只有在換完 session 仍連續撞 429（例如連續 ≥ 3 次）或收到真的鎖 IP 的邊緣 HTTP 429 時，才全機冷卻 30 秒並降檔。

### 4. 【429／限速】調升 `getStoreV1` 初始速率 `8 → 10 req/s`（落實 12/28 持續壓測實驗）
- **修改檔案**：`config.json`
- **原因**：12/28 持續壓測證實 `getStoreV1` 連打 `12 req/s` 滿 180 秒仍是 **0 次 429**。搭配項目 2 解耦後，`store` 車道可安全拉升到 `10 req/s`（留足餘裕）；其餘已對齊實驗紅線的參數不動（`catalog_max_req_s: 3.5`、`catalog_cooldown_seconds: 180`、`http_429_cooldown_seconds: 30`、`fallback_req_s: 6`、`floor_req_s: 4.17`）。

### 5. 【去重加速】消除去重 Job 連續跑兩遍全部 6,696 掃描點重建（實省 ~3.5 分鐘）
- **修改檔案**：`src/discovery_evidence.py`、`frt/verify_crawl_scope.py`
- **原因**：`crawl.yml:212`（`discovery_evidence.py`，耗時 **223 秒**）剛驗證並重建完全部 6,696 掃描點就把 `stores` 從 `discovery.json` 刪掉；1 秒後 `crawl.yml:217`（`verify_crawl_scope.py`，耗時 **215 秒**）為了核對名單，被迫對同一批檔案再跑第二遍完全一模一樣的重算。
- **怎麼改**：第一步算完時順手把「全台店家 ID 清單 ＋ `discovery.json` 的 SHA-256 指紋碼」存成一個小檔；第二步先核對指紋碼一致就直接用（215 秒變 1 秒），若檔案不見或指紋碼對不上就自動退回原本的完整重算，不漏檢。

---

## 測試與驗收方式
- 補齊 `tests/test_tiered_crawl_rate.py`：驗證 NAT 替補機維持 `stage=0`、429 替補機正常繼承降檔、`catalog`/`store` 獨立計時不互卡、`getStoreV1` 單次 App 429 不鎖全機不降檔（連續失敗或 HTTP 429 才降檔）。
- 補齊去重核對測試：驗證共用清單產出的 `crawl-scope-audit.json` 與原版完全一致，且篡改指紋碼時會自動退回重算。
- 不為測試重爬 Uber Eats；不碰任何歷史硬限制（維持 15 台、不改分頁規則、不拆 DB16 全域去重、不降 gzip 9）。
