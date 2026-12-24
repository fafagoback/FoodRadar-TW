# FRT Analytics V3.0 實作與驗收狀態（2026-12-24）

規格：[FRT_ANALYTICS.md](FRT_ANALYTICS.md)。本次 analytics 提交不更動既有資料及爬蟲流程；同步尊重另案 FRT 解耦已將 analytics 原始前端移至 web/frt-analytics*.js 的結構。尚未完成正式流量驗收；不可用測試事件或空圖冒充實際流量。

## 實際設定（已確認）
- GA4 既有 FRT stream G-VE6GV2970Z；使用既有 MonsterPort service account，透過 [GA4 API 設定 Action](https://github.com/lab-google/MonsterPort/actions/runs/51523440910) 成功核驗 8 個事件維度、2 個關鍵事件及關閉該 stream 的 enhanced measurement；Data API runReport 成功；[第二次 GA4 報表驗證](https://github.com/lab-google/MonsterPort/actions/runs/51524567802) 七組報表 API 請求均成功，未輸出任何使用者資料。該流程確認正確 host 及 Asia/Taipei 時區後才執行。未把任何授權金鑰存到 FRT。
- PostHog MP 專案 838931 安全設置經使用者確認後實際 PATCH 並讀回：Asia/Taipei、IP 匿名化、autocapture / 自動 exceptions / 自動 Web Vitals / Console / performance / heatmaps / session replay / dead clicks 關閉；這些不會關閉 wrapper 自訂事件。未新增付費產品。
- [MONSTERPORT｜FRT 使用者行為](https://us.posthog.com/project/838931/dashboard/2553119) 確認 33 個 tiles；20 個 native 報表與 13 個 canonical HogQL 報表，其中包括同 session 依序漏斗、WVU、成功率、零結果率、導流率、CTR、成熟觀察窗 D1/D7/D30、實驗分組及曝光、停留與體驗、資料品質。13 個 HogQL 查詢已實際執行確認語法/形狀可用，無正式事件故尚未驗證實際數值。Native SDK 口徑不冒充 canonical 口徑。
- 20 個 native 報表可重建定義：`analytics-posthog-reports.json`；13 個 canonical 報表：`analytics-posthog-canonical-reports.json`。GA4 Admin API 設定及 GA4 Data API 報表規格：`analytics_ga4_setup.py`、`analytics-ga4-reports.json`。
- 既有 PostHog 免費帳戶查得無付費方案，月 100 萬 events / 5 千錄影，查核當時使用量零；未變更付款設定。供應商帳務用量及告警尚須實測核驗。

## 程式與驗收
- 32 個事件 registry、集中 API、兩家 adapter、匿名身分/session、host/opt-out/debug 閘門、核心穩定 visitor 採樣、獨立曝光與診斷採樣、資料清潔、有限佇列。
- 定位開始/結果/取消、資料載入、列表搜尋與結果、卡片及篩選、頁面、曝光、點擊、導流、剪貼簿、回饋入口、錯誤限流、實驗分組/曝光介面；跨 tab engagement lease、曝光 query 去重、停留區間、官方 web-vitals bundle。
- 本機 Node tests、固定 FR web/core 文字 fixture 建置、finalize 和 public_asset_guard 已通過；官方 SDK/npm bundle 的 GitHub Actions [隔離 DOM/網路驗證](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51524108684) 通過。沒有開瀏覽器、沒有送測試資料到 production。
- 搜尋字詞以食物詞彙組合而非現有商品清單放行，對自由敘述及疑似姓名從嚴遮蔽，會增加部分合法關鍵字的遮蔽率；避免原始自由文字外送。GA4 referrer 僅傳固定核准來源首頁或自己站點；來源種類另傳 source_category，原始 URL/query/完整 referrer 不送。

## CLI／API 上線前複核

- FRT repository 已配置公開 GA4 與 PostHog 識別碼、US ingestion host，以及 v1 採樣（核心 100%、曝光 100%、診斷 10%）。由專案 838931 讀取公開 token。正式收集、隱私驗收、Debug、Replay、Heatmap、Autocapture 與實驗開關皆為 false。
- PostHog 專案 API 讀回 Asia/Taipei、IP 匿名化、原生 Autocapture 與 Replay 停用。組織帳務 API 確認為免費方案且無有效付費訂閱，本期上限為 100 萬 events 與 5,000 web recordings，查核時兩項使用量皆為 0。額度告警與保留期仍需驗收。
- 修正超長或疑似個資的搜尋詞直接遮蔽，避免進入詞彙比對。Node 回歸測試 18 項通過。
- 核心報表既有 PostHog 定義以 production 環境篩選。現行 wrapper 尚無正式站合成事件的隔離路徑，GA4 亦尚缺測試流量排除證據。正式收集、供應商送達、實際 UI 事件矩陣、Replay 遮蔽與實際用量仍待驗收。此輪未送出任何正式或合成事件。

- [首次純前端雙站部署](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51526630474) 成功，資料分片與清理 job 均跳過。兩站的首頁及 About 回應 200，版本均為 web-37a8dd699b0d6a87d39c，兩家識別碼存在且收集與 Replay 關閉。
- Chrome 隔離測試發現 GA4 SDK 忽略以普通陣列加入 dataLayer 的命令，已改用標準 gtag Arguments 格式並納入回歸測試。以正式 About 頁、隔離覆寫設定與修正版 adapter 重測，實際 Google tag 產生 page_view 及 outbound_clicked HTTP 請求，確認 destination_type 存在且商品 ID 與測試關鍵字未外送。攔截所有分析請求，同時確認鏡像站拒收、退出持續有效及頁面無執行錯誤。供應商入庫仍待驗。

- [GA4 修正版純前端雙站部署](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51527158080) 成功，兩站首頁及 About 實測皆為 web-54758090f93d45a0e1c5。以實際部署的 adapter 重跑隔離測試，再次攔截 page_view 與 outbound_clicked，未送達供應商。正式收集與 Replay 維持關閉。

## 續驗結果

- [純前端雙站部署](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51528754681) 與 [SDK CI](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51528754476) 成功。雙站首頁及 About 實測為 web-ae1312d695d82185f8fe。資料分片與清理均跳過。新版在實際 Google tag 的隔離測試中只出現一筆手動 page_view 與一筆測試 outbound_clicked，已排除先前重複的自動 page_view。鏡像站主機閘門、退出保存與正式站關閉狀態均複核通過。
- 在正式站公開 About 頁用隔離瀏覽器載入官方 PostHog SDK，僅允許發送一筆合成 outbound_clicked。PostHog US ingestion 回 HTTP 200，專案 838931 的 HogQL 讀回 product=frt、destination_type=outbound_order、environment=acceptance、internal_test=true 各一筆，以相同驗收 ID 加上 production 條件為零筆。fixture ID 為 frt_acceptance_0159c2455994422b9b2ff49a58521444。既有 20 個 native 與 13 個 canonical 重建定義均只採用 production。此筆屬合成驗收，無正式使用者事件。
- 以 Chrome 隔離模式操作公開首頁，成功定位與拒絕定位均各觸發一筆開始和一筆終態，拒絕原因為 permission_denied。成功情境觸發資料載入、四組查詢配對、一筆 value_reached、曝光、活躍時間、標頭操作及安全控制項互動。兩筆合成 Email 查詢在事件內均為 [redacted_pii]，封包沒有原位置或測試錯誤字串。此測試的事件全部在本地攔截。
- GA4 設定工作流程先前讀回事件保留期為 2 個月。PostHog 專案 API 讀回 Replay 保留設定為 30 天且關閉，免費方案產品資料保留依官方方案為 1 年。80% 和 100% 用量告警仍缺啟用及送達證據。

## 待正式收集驗收

- [FRT 觀察頁](https://us.posthog.com/project/838931/dashboard/2553119) 已加入操作導覽，並將每週有效訪客、同次造訪漏斗、搜尋零結果、定位與載入成功率、導流率、成熟回訪置於前方。上述六張報表已由 PostHog API 強制重跑，均成功並回傳空資料。現場公開設定確認正式收集與 Replay 均關閉。
- About 的分析告知已補上當前 GA4 與 PostHog 事件保留期間，退出控制仍可由 About 頁操作。
- 兩家公開識別碼已由 GitHub CLI 設定。完成正式驗收後才能開啟 ANALYTICS_ENABLED 與 ANALYTICS_PRIVACY_VERIFIED。正式發版僅使用 source_run_id 留空的純前端部署。
- Replay/原生 autocapture 尚未通過真實錄影隱私與免費用量驗收，保持 fail-closed。會員合併未有正式登入功能，尚無正式場景驗收；實驗未有正式假設，不發假曝光或結果。
- 真實 GA4 network payload、實際 UI 各埋點、資料正式送達及報表數值仍須實測；無瀏覽器的本次工作僅能以隔離 SDK、DOM fixture 與 API 驗證。這不等於已收集正式使用者行為。

- GA4 公開 Admin API 沒有一般 property 的 Developer Traffic Data Filter 設定或讀回介面。G-VE6GV2970Z 所屬 property 的 Developer Traffic Exclude filter 狀態未經確認，GA4 合成測試仍須攔截或使用獨立測試環境。[Google Developer Traffic 說明](https://support.google.com/analytics/answer/13296662)

## 核心正式收集上線

- 2026-12-24 已依上線指示開啟核心正式收集。[純前端雙站部署](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51544664740) 與 [SDK 驗收](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51544837472) 均通過。雙站版本為 `web-f3b88ebbc70d79a5ad1d`，只允許 `https://discount.monsterport.com` 收集。資料分片與清理略過。
- GA4 正式上線驗收改為透過 Data API 讀取已確認 FRT stream 的 Realtime 事件彙總，這次不送 GA4 合成事件，也不調整 property 層級的 Developer Traffic filter。該 filter 狀態仍待確認，合成測試仍須攔截或使用獨立測試環境。
- [GA4 Realtime 正式驗收](https://github.com/lab-google/MonsterPort/actions/runs/51544946764) 已讀取 1 筆 `page_view`。PostHog 另以 Node.js 載入正式站同版設定、wrapper 和 SDK，攔截並確認 `visitor_first_observed`、`session_started`、`section_viewed` 已進入送出批次，且沒有把診斷流量送到正式報表。
- PostHog 已從上線版本讀回正式事件，包含 `session_started`、`value_reached`、定位、載入與搜尋。重新查詢正式儀表板時，WVU 回傳 1，依序漏斗回傳 1 次造訪到達有效使用，定位與載入成功率報表各回傳 1 次成功。
- PostHog 免費方案已透過帳務 API 確認。依供應商文件，免費額度達 80%／100% 時通知組織擁有者，實際通知送達須待達門檻。Replay、原生捕捉、熱點與實驗維持關閉。
