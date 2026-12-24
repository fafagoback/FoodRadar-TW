# FRT Analytics V3.0 實作與驗收狀態（2026-12-24）

規格：[FRT_ANALYTICS.md](FRT_ANALYTICS.md)。此提交擴充前端實作與實際 PostHog 報表，不是 V3 正式啟用驗收報告。未通過的項目不得視為完成。既有資料及爬蟲流程不變。

## 已實作與回歸驗證
- 32 個事件 registry、集中 API、兩家 adapter、匿名識別/session、host/opt-out/debug 閘門、核心穩定 visitor 採樣、獨立曝光與診斷採樣、清潔資料、限時有限記憶體佇列。
- 定位開始/結果/取消、資料載入、列表搜尋與結果、卡片及篩選、頁面、可見性與曝光、點擊、導流、剪貼簿、回饋入口、錯誤限流、實驗分組/曝光介面。新增跨 tab engagement lease、曝光 query 去重、停留區間、結果終態區分、官方 web-vitals bundle 建置及 API 接入。
- FRT-only overlay、about 隱私與退出、靜態 assets cache bust、Actions 公開配置；保留 MAIN 其他變更與公開資產來源遮蔽。
- Node 測試 15 項通過，含 mock SDK 的實際 adapter projection、opt out、sample、跨 tab lease、實驗、安全閘門。Python compile、JS syntax 檢查通過；以固定 FR web/core 的 GitHub 文字 fixture 實際建置 FRT overlay、finalize 及 public_asset_guard 通過。
- 未完整安裝官方 npm 供應商套件或執行 Actions；未用瀏覽器，無 live SDK network 或 replay 驗收。回歸測試不能視同完整真實站點驗收。

## 已實際建立的後台報表
- [MONSTERPORT｜FRT 使用者行為](https://us.posthog.com/project/838931/dashboard/2553119)，既有 MP 專案 838931，API 建立並讀回確認 20 個 tiles，限定 product=frt / environment=production；目前無正式事件，空圖屬正常，未偽造流量。
- Native visitor/7日漏斗/留存採 SDK 口徑，不冒充 canonical session/WVU。實際已儲存定義：`analytics-posthog-reports.json`。精確自訂口徑與 HogQL 待驗範本：`ANALYTICS_METRICS.md`；必須在有正式 schema/data 後驗證並儲存剩餘 custom SQL 報表。
- 既有 PostHog 免費帳戶查得無付費方案，月 100 萬 events / 5 千錄影，使用量為零（查核當時），未變更付款設定；未實作自動額度告警。
- GA4 Admin API 重複執行設定：`analytics_ga4_setup.py`（預設 dry-run）、GA4 Data API 報表規格：`analytics-ga4-reports.json`。GA4 管理權限、實際 property/stream、Measurement ID 尚未取得；沒有設定 GA4 雲端帳號或報表。GA4 enhanced measurement、保存期、Google Signals 等需依同一 property 權限核驗；不擅自更動共用 property。
- GitHub Actions variables 尚無此連接器寫入/dispatch 能力；不能宣稱已配置 ID 或完成前端部署。正式上線需完成供應商 privacy/network/retention/quota 驗收，填入 GA4_MEASUREMENT_ID、POSTHOG_KEY、POSTHOG_HOST，才可設 ANALYTICS_ENABLED=true 與 ANALYTICS_PRIVACY_VERIFIED=true。預設兩者為 false。PostHog Replay 仍強制關閉，需實際錄影及網路驗收；SDK autocapture 關閉，熱點僅安全控制 ID 自訂事件。未開啟任何付費產品。
- 尚未完全驗收：32 個事件逐一業務 UI fixture、嚴格同 session 漏斗/CTR、實驗護欄、會員合併、精確地域、完整報表、Replay、GA4 設定及實際送達。未經驗收不開啟正式收集。
