# FR / FRT 共用 GitHub 工作池（2026-12-07）

正式爬蟲及 DB 工作機共用 FR 的 runner_pool；各 Run 的工作池由 GitHub 工作機與 SQLite 名冊隔離。新 Run 建立新的工作池，接續 Run 使用既有持久化名冊。

FRT 的 config.json 及四處 pool-worker.yml 引用必須指向同一個不可變 FR commit。禁止 Edge Function、舊 SB 工作池、舊工作池 SQL RPC 作為替代通道。共用核心保留的 HTTP 介面僅供離線模擬，沒有可連線的服務端點。商品查詢、發布及資料庫輪替的 SQL RPC 不屬於工作池，保持原有機制。

舊 pool_direct.sql、pool_oidc.sql 和 pool_rpc.py 是歷史切換紀錄，不得重新安裝或接入正式流程。
