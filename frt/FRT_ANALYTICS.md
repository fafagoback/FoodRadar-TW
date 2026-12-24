# FRT｜使用者行為分析與監控規格書（V3.0｜一步到位）

- 專案：FoodRadar-TW（省錢怪獸）
- 正式站：https://discount.monsterport.com/
- 狀態：**一次性交付正式開發規格，尚未實作或部署。**
- 日期：2026-12-24
- 本文件僅定義規格，不表示功能已開發、已啟用或已部署。

## 1. 目的與範圍

### 1.1 產品目標（最高優先級）

省錢怪獸建立使用者行為分析的目的，是**理解使用者實際如何使用網站、為什麼離開、為什麼回來，持續以數據優化網站，讓更多人願意使用、用得更深入、更頻繁，並長期回訪。**

- Acquisition（獲客）：增加新訪客及真正獲得價值的訪客，找出有效流量來源。
- Activation（啟用）：讓首次訪客更快完成定位並找到適合的優惠。
- Engagement（參與）：提升有意義的探索、搜尋、優惠互動與前景活躍時間，而非刻意拖長停留；使用時間變長可能代表卡住，完成任務更快也可能是改善。
- Retention/Frequency（留存與頻率）：增加有效回訪、每週使用天數及習慣性使用。
- Value（價值）：提升使用者找到優惠及有效外部導流的機會；外部點擊不等同購買或實際省下金額。

採成熟產品團隊的事件治理、供應商解耦、身分與資料契約、指標字典及實驗治理。**不分期、不做 MVP：全部功能、埋點、報表、診斷、實驗能力、隱私、成本控制及測試必須一次完成並驗收。** 啟用開關與取樣只屬營運設定，不代表尚未開發。所有功能需可直接使用，不得以預留介面、TODO 或後續補做代替。Replay、Heatmap、Autocapture、實驗能力均須同次實作和測試；正式蒐集受隱私、免費額度及實驗假設控制。

### 1.2 必須回答的營運問題

目標不是單純統計 PV，而是回答以下營運問題：

1. 哪些類型的訪客在使用網站？從 SEO、Threads、PTT、直接造訪或其他來源進站？使用手機、桌機、Safari、Chrome 或 LINE 內嵌瀏覽器？
2. 使用者在進站、取得位置、載入優惠、查詢商品、點擊導流的哪個環節流失？
3. 各功能的使用率、實際可見停留時間、搜尋條件、捲動深度與操作障礙為何？
4. 哪些商品、店家、折扣區間有較高互動或點擊？哪些搜尋找不到商品？
5. 哪些裝置、瀏覽器、地區的定位或資料讀取特別慢？錯誤或狂點是否集中？
6. 使用者是否回訪、形成使用習慣？之後介面改版是否改善轉換與留存？
7. 哪些入口、使用路徑、使用時段、功能與日後回訪相關？高頻使用者與一次性訪客有何差異？（相關不等於因果。）
8. 哪些操作未獲得價值、哪些功能被忽略、哪些搜尋需求沒有滿足？
9. 每次版本改動到底讓什麼變好或變差，是否需要保留或回滾？

本階段不新增登入、會員、收藏、付款、自建行為資料表、回饋功能或後端服務。不改爬蟲、排程、DB、HF、分片格式、查詢範圍、原有商品搜尋規則與意見回饋。未登入者只能做匿名或假名化分析，不能辨識真實身分，也不宣稱人口統計資料涵蓋所有使用者。完成導流不等同已下單或成交。

## 2. 現有 FRT 架構與整合位置

依目前 MAIN 的 config.json、frt/cf-static/finalize_site.py 與 .github/workflows/pages.yml：

- FRT 不是 Vite、React 或 Next.js；使用固定版本 FR 的原生 HTML/CSS/JS 前端，並透過 frt/prepare_web.py 套用 FRT 專屬 overlay。
- config.json 定義 fr_web_sha、fr_reader_sha 等固定上游版本。不得為埋點任意變更上游 pin，亦不得直接修改共用 FR repository。
- 前端建置依序執行 prepare_web.py、frt/build_static_ui.mjs、frt/cf-static/finalize_site.py，產出 dist-cf，透過 Wrangler 發布至 monsterport-discount-static。GitHub Pages 另有鏡像部署（pages.yml 以 `cp -al dist-cf dist-gh` 建立 hard link 共用同一批前端資產）。
- **快取版本化實況注意**：現行 `frt/cf-static/finalize_site.py` 僅對 `index.html` 做 `bust_html_assets()`（未處理 `about.html`），`bust_js_imports()` 僅掃描 `app.js` 與 `frt-location.js` 且不支援子目錄相對路徑，`_headers` 也僅對根目錄 `/*.js` 套用 immutable cache。因此分析產出檔在 `dist-cf` 中應**維持根目錄扁平結構**（如 `frt-analytics.js`、`frt-analytics-config.js`），並於實作時同步更新 `finalize_site.py` 以涵蓋 `about.html` 與新增 JS 檔。
- **雙站共用資產防線**：因 `dist-gh` 與 `dist-cf` 共用同一份 `frt-analytics-config.js`，防止 GitHub Pages 鏡像或預覽站誤送正式資料的核心防線為前端 runtime 嚴格比對 `ANALYTICS_ALLOWED_HOSTS`（只放行 `discount.monsterport.com`）；若未來需在 `pages.yml` 單獨修改 `dist-gh` 內檔案，必須先 `unlink` 再寫入，避免汙染 hard link 的 `dist-cf`。
- 位置控制現位於 frt/location.js；商品資料客戶端位於 frt/cf-static/static-catalog-client.js（已會讀取 `latest.json`，可直接取得 `generation` 作為事件的 `data_generation` 維度，無需額外網路請求）；主頁 app.js 等由上游及 overlay 產生。四張統計卡、分頁、搜尋、排序等實際綁定點需以建置後 DOM 與 JS 為準。
- 既有 feedback.js / feedback.css / 業務資料庫的功能及資料處理不在變更範圍；只允許為回饋入口開啟增加不含內容的埋點。
- analytics 只在純前端部署時建置，不得迫使任何資料分片重新產生，不加入 01 爬蟲或 03 清理流程。
- 正式資料預設只收 discount.monsterport.com；測試站、CF Pages 預覽、GH Pages 鏡像與 localhost 預設不得送到正式分析專案。

建議新增（原始碼可模組化，建置產出維持根目錄扁平檔以相容 `finalize_site.py`）：

| 路徑 | 責任 |
|---|---|
| frt/analytics.js（產出 `frt-analytics.js`） | 統一公開 API、事件過濾、分派、傳輸、PII 清理、Provider adapters（GA4/PostHog）與錯誤隔離 |
| frt/analytics-events.js（產出 `frt-analytics-events.js`） | FRT 專屬互動事件對應、查詢結果關聯、分頁停留追蹤 |
| frt/analytics-schema.js（或 JSON） | 單一事件規範、屬性型別、傳送路由、抽樣策略、版本 |
| frt/analytics_overlay.py | 在 prepare_web.py 最終 overlay 階段接入追蹤檔、`frt-analytics-config.js` 與 HTML 標記 |
| frt/analytics-metrics.md | 指標定義、分母、依賴事件、時間窗、樣本及版本；完整查詢與報表定義一併交付 |
| .env.example | 公開前端識別碼及啟用設定範例 |
| frt/tests/analytics* | 單元測試、契約檢查與建置回歸測試 |

必要修改：frt/prepare_web.py、frt/cf-static/finalize_site.py（補齊 `about.html` 與新增 JS 版本化）、frt/location.js（若選擇直接埋點）、pages.yml 純前端建置步驟。不得修改無關的爬蟲及 DB 工作流程。建置生成的 web/ 不作主要維護來源。

## 3. 目標架構

```mermaid
flowchart TD
    A["FRT 前端：定位 / 商品搜尋 / 分頁 / 導流"] --> B["Analytics Wrapper"]
    B --> C["事件 schema / 身分 / 隱私過濾 / 抽樣 / 配額"]
    C --> G["GA4：流量及行銷"]
    C --> P["PostHog：產品事件及操作分析"]
    A --> S["既有業務資料庫：回饋及未來會員（獨立）"]
```

- GA4：流量來源、裝置、頁面、匿名訪客與回訪概況、重要導流事件。
- PostHog：事件、漏斗、留存、熱點、效能、狂點、抽樣 Session Replay；未來可使用 feature flags / A/B 測試。
- Supabase（既有用途）：回饋與未來業務資料，不寫入本次高頻行為事件；保留既有 schema 與資料。
- 供應商之間不是 ETL 串接；由 wrapper 決定每個事件的目的地，避免重複計費與重複埋點。
- 任何 provider 停用、超額、網路錯誤、SDK 載入失敗、廣告阻擋、storage 不可用時，不得影響原功能。分析系統不是商品服務的相依項。

### 3.0 長期架構邊界

| 層次 | 固定責任 |
|---|---|
| Instrumentation | UI/業務流程只產生真實行為及結果 |
| Contract | Canonical event envelope、registry、型別、版本、隱私分類 |
| Collection/control | 身分、session、取樣、去重、有限隊列、投遞及診斷 |
| Provider adapters | canonical → 各供應商事件與屬性；不改商業語意 |
| Semantic metrics | 指標字典、漏斗、cohort、聚合與報表查詢 |
| Decision/experiment | 找問題、提出假設、對比版本、驗證改善、回滾 |

PostHog 是產品行為分析的主要來源；GA4 是行銷/流量大盤與極少量核心轉換/錯誤事件（約 6–8 個）的輕量來源，不在 GA4 重複維護複雜產品漏斗或高維護成本的自訂維度。本次不新增資料庫、collector、付費服務或專用伺服器。供應商可替換，但不同平台的原生識別、session、計量及歷史不會自動相容。

**資料可攜性**：將 registry、指標字典、provider mapping、報表查詢範本與部署設定納入 Git（禁止存真實訪客資料）。實作並測試 export/warehouse adapter 契約與可攜查詢範本，未來如需要獨立資料倉庫仍沿用原始事件契約，而非全面重埋點；本期不啟用，也不假設免費平台支援無限匯出或歷史保留。未收集、被阻擋、遭抽樣、逾期或無法匯出的資料不能事後補回。供應商遷移時須先確認資料匯出能力與成本，並短期雙寫或比較兩側資料（僅在免費和隱私限制容許時）。

### 3.1 統一公開介面

| 介面 | 行為 |
|---|---|
| analytics.init() | 冪等初始化；檢查 host 與啟用設定後非同步啟用 provider（依適用隱私設定與可配置同意/退出控制） |
| analytics.track(eventName, properties) | 僅接受規範內事件；驗證型別、隱私過濾與抽樣後投遞；不等待網路，不拋錯給 UI |
| analytics.page(path, properties) | 使用安全的虛擬頁名及實體 pathname，處理 FRT 分頁與 SPA URL 變化，避免重複 pageview |
| analytics.identify(userId, traits) | 已實作會員識別介面（以 fixture 驗收，不新增登入）；只接受應用程式產生的 opaque ID 及白名單 traits |
| analytics.reset() | 登出、換人使用時重設關聯；清除分析專用身分與待送資料，不刪既有位置偏好或其他業務資料 |

禁止 UI 直接呼叫 gtag / posthog.capture；供應商 SDK 只在 wrapper / provider adapter 層出現。事件名稱與 schema 由唯一來源維護。新增供應商原則上只改 adapter 與 routing，但新增功能或事件仍可能需要 UI 埋點。

### 3.2 匿名與會員識別

- 網站載入且通過 host / 啟用設定檢查後，直接由 wrapper 建立站內隨機 opaque analytics_visitor_id，保持同一瀏覽器跨次造訪的穩定性；另建立 analytics_session_id（30 分鐘無有效互動後新 session）、page_view_id 及每個真實事件唯一 event_id。跨 tab 協調，refresh 不開新 session；儲存不可靠時清楚標記降級。PostHog 自訂產品事件用 canonical session 定義，GA4 保留原生 session，不強行覆蓋 SDK 原生 ID，也不將這些高基數 ID 註冊成 GA4 自訂維度。
- 不做裝置指紋，不用 IP、電話、地址、完整 LINE ID 當識別。匿名 ID 不等同自然人；清除儲存、跨裝置及瀏覽器會使觀察中斷。首次觀測不同於首次真實訪客。
- PostHog 使用 SDK 的 anonymous → identify 合法合併語意；GA4 使用 User-ID 並遵循 GA4 合併限制。兩家匿名 ID 未必相同，不以兩套報表的唯一人數直接相加。
- 未來明確登入時才呼叫 identify，userId 為站內不可推測 ID，traits 只接受已確認非個資的列舉型屬性。識別介面須完整可用，但本次不開放會員。
- 跨裝置需同一會員登入；不保證回補其他裝置、無 cookie 或不同瀏覽器的歷史。登出後必須 reset，避免共用設備造成錯誤縫合。
- 分析採假名化而非保證匿名；提供可配置同意/退出控制並在必要時於 SDK 初始化前生效。遵照第 6 節進行最小化及遮蔽。

## 4. 環境與設定

採原生靜態前端建置時注入，不使用 VITE_ 或 NEXT_PUBLIC_ 前綴。repo 只提交 .env.example，.env 與敏感憑證不得入庫。GA4 Measurement ID 與 PostHog Project Token 屬前端公開識別碼（不可誤用 PostHog Personal API Key）。

| 變數 | 預設/範例 | 規則 |
|---|---|---|
| GA4_MEASUREMENT_ID | G-請填入你的ID | 空白或無效即停用 GA4 |
| POSTHOG_KEY | phc_請填入你的金鑰 | 空白或無效即停用 PostHog |
| POSTHOG_HOST | https://us.i.posthog.com | 依專案區域，僅接受指定 HTTPS ingestion host |
| ANALYTICS_ENABLED | false（未配置時） | 一鍵停用整套分析；正式發送需明確設 true |
| ANALYTICS_DEBUG | true（本地）/ false（正式） | debug 只印出去識別化事件，不呼叫 SDK、不送網路、不建正式身分 |
| ANALYTICS_ALLOWED_HOSTS | discount.monsterport.com | 正式允許清單，不包含鏡像及預覽 |
| POSTHOG_EVENT_SAMPLE_RATE | 1.0（按估算用量調低） | 0–1，核心事件採穩定 visitor cohort 取樣，保留跨次造訪可比性 |
| ANALYTICS_SAMPLE_VERSION | v1 | 取樣規則版本，記錄門檻與生效日期 |
| ANALYTICS_SESSION_TIMEOUT_MIN | 30 | canonical session 閒置期限 |
| ANALYTICS_ACTIVE_IDLE_SEC | 60 | 活躍停留最大閒置秒數；跨 tab 防重與低頻增量結算一次完成 |
| POSTHOG_REPLAY_SAMPLE_RATE | 0.05（初始建議） | 0–1，僅符合抽樣條件之 session |
| POSTHOG_AUTOCAPTURE_ENABLED | false（驗收後按需啟用） | 點擊白名單、禁止文字/敏感屬性；可關閉 |
| POSTHOG_HEATMAP_ENABLED | false（驗收後按需啟用） | 可關閉高頻熱點收集 |
| POSTHOG_REPLAY_ENABLED | false（隱私驗收前 fail-closed） | 同次完成錄影、遮蔽、抽樣、停止機制；驗收及免費用量確認後可正式啟用 |
| POSTHOG_IMPRESSION_SAMPLE_RATE | 1.0（按實測調整） | 曝光及 CTR 點擊共用穩定樣本資格，批次及限量 |
| POSTHOG_DIAGNOSTIC_SAMPLE_RATE | 依用量估計 | 獨立診斷取樣流及版本 |
| ANALYTICS_EXPERIMENTS_ENABLED | false（未有正式假設） | 分組、曝光、對照組、kill switch 皆一次交付，設定切換後即可使用 |

GitHub Actions 應由 repository Settings → Secrets and variables → Actions → Variables 注入上述公開設定，僅純前端 build step 使用。CF Pages 是 Wrangler direct upload 靜態檔案，不會在瀏覽器讀取 Pages runtime env；不要只在 Cloudflare 後台填變數而忘記建置。生成帶版本化的 `frt-analytics-config.js`（置於根目錄以套用 `finalize_site.py` 快取版本化），兩站部署不可因舊快取拿到錯誤 ID。無需 Workers 或任何新 DB。

正式啟用需使用者完成 GA4 property/web stream 與 PostHog project 建立、設定正確 ID 及確認免費上限。未設定時網站正常但不蒐集。

## 5. 事件命名、資料契約與送出規則

- 使用小寫 snake_case、物件_動作（過去式），不得由使用者輸入生成事件名稱。
- 每個事件具有固定 schema、明確事件意義、成功與否、資料型別、傳送路由及 event_schema_version；全域 envelope_version、事件版本、app_version、metric_version 與文件版本獨立。
- Canonical envelope：event_name、event_id（隨機 UUID，重試沿用）、event_schema_version、envelope_version、occurred_at（UTC ISO 8601）、analytics_visitor_id、analytics_session_id、page_view_id（有畫面時）、app_version、environment、site_variant、sample_version、sample_stream、sample_rate、properties。依 adapter 白名單投影，不代表所有欄位必送 GA4。無法可靠保存身分、事件時間或對應 SDK 時標記降級；事件時間依平台能力接收。
- Registry 每個事件記錄中文商業定義、owner、實際觸發點、required/optional 欄位、型別、列舉、單位、最大長度、隱私分類、cardinality、dedup key、抽樣層、provider mapping、active/deprecated 狀態及依賴的指標和測試。新增事件須先登記；未知事件/非法欄位拒送或安全剔除。事件重試沿用 ID，依供應商能力去重；不得宣稱 exactly-once。
- request_id/query_id/impression_id 關聯由業務流程在開始時產生並傳至結果，不能靠時間近似硬拼。
- 全站分析須具一致的來源/媒介、允許的 campaign 分類、入口、裝置/瀏覽器（含 LINE 內嵌）、粗地區、資料世代與網站版本維度；來源在 session 開始鎖定並供 cohort/漏斗使用，只採清潔的列舉或核准值，拒絕原始 referrer/query。
- 共通屬性：event_schema_version、panel（location / discounts / stores / products / promos / global_search / about 等固定列舉）、page_path（不含任意 query/hash）、site_variant、app_version（build/version）、必要時 request_id、query_id 或 impression_batch_id（僅短期隨機識別，不作 GA4 custom dimension）。事件時間保留 canonical 時間語意，並由 SDK 支援的欄位投影，duration_ms 用 monotonic clock 計算。
- 計數整數 ≥ 0、duration_ms 非負、discount_rate 為百分點（30 表示降 30%）、savings_amount 為新台幣、radius_km 0.1–5（沿用網站規則）。boolean 為 true/false；不可將 unknown 當 0 或 false，未知欄位省略或使用明確 unknown 狀態。
- GA4 自訂事件避免保留字；只送必要、低基數屬性，遵守 GA4 事件名/參數數量/值長度限制（一般參數值最多 100 字元，實作確認最新限制）。不將高基數 store/item ID、keyword、request_id、完整 URL、座標送 GA4 或設為 custom dimension。以白名單投影屬性，不直接傳整個 state、DOM、錯誤物件。
- PostHog 允許必要的結構化產品屬性；所有 provider 各自再做嚴格的 payload 過濾。
- SDK 原生 pageview、session 與 wrapper 的語意事件不可重複計數。session_started 代表一次邏輯造訪開始，原生 session_start 已提供時可映射，不另製 GA4 重複事件。
- 來源：G=GA4，P=PostHog。核心漏斗兩家都可送低基數欄位；細節由 P 收集。P 核心事件採穩定 visitor cohort 抽樣，整個匿名訪客跨所有 session 同樣保留或排除，避免破壞 D1/D7/D30；高頻診斷可另按 session 或曝光批次取樣，但相關事件須共用同一觀測資格。

### 5.1 完整事件規範（全部一次交付）

**交付原則**：下表所有事件必須完成 registry、實際埋點、adapter、測試與報表。高頻事件以批次和穩定抽樣控量，不延後實作。現有停用功能（如群組）須完成條件式埋點及 fixture 測試，未啟用不發假事件。GA4 仍只收低基數核心轉換、PostHog 為完整產品分析。

#### 全部核心、行為與診斷事件

| 事件 | 觸發/去重規則 | 專屬屬性（共通屬性另計） | 目的地 |
|---|---|---|---|
| visitor_first_observed | 新建匿名訪客 ID 時一次；不是首次真實訪問 | entry_panel, source_category, identity_status | P |
| session_started | 邏輯 session 首次開始（GA4 直接使用原生 session_start，不重複自建）；refresh 不開新 session | landing_panel, source_category, entry_path（清潔後）, data_generation | P（G 用原生） |
| location_started | 每次有效定位/地址解析意圖一次；包含自動恢復及有效半徑變更 | request_id, method, radius_km, remember_location | P |
| location_searched | 同 request 成功或明確失敗唯一終態；取消另計 | request_id, method, radius_km, location_region, remember_location, success, duration_ms, error_reason | G/P（模糊地區僅 P） |
| data_load_completed | 同 request 結束；成功、失敗或已取消分開（帶入 `data_generation` 區分資料版本） | load_type, request_id, duration_ms, success, status, store_count, result_count, data_generation, error_reason | G/P |
| section_viewed | 真正進入或切換有效功能分頁，初次定位畫面也計；同狀態去重 | panel, from_panel | P（G 走 manual page_view） |
| section_exited | 離開分頁/隱藏/關閉時結算單次可見停留區間與最大捲動深度；避免背景灌水 | panel, duration_ms, scroll_depth, exit_reason | P |
| search_completed | 有效 query 終態一次，區分 success/empty/error/cancelled/unknown；keyword_searched 為字詞分析子集，不重複作查詢成功計數 | query_id, search_type, status, result_count, result_count_status, duration_ms | P |
| keyword_searched | 連續輸入停止 1000ms 或 Enter；與最終有效查詢結果配對；經 PII 過濾器清潔後才送出原文 | query_id, keyword（經 PII 過濾，命中則 `[redacted_pii]`）, keyword_length, is_redacted, result_count, is_zero_result, result_count_status, duration_ms | P |
| filter_applied | 統計卡、降幅、現省、排序切換/清除，以及其他既有有效篩選；狀態變更後收集 | filter_type, filter_value, active_filters, sort_rules | P |
| value_reached | 同一 canonical session 首次成功呈現至少一筆可用優惠結果、且畫面前景可見時一次；不把預載或僅 API 成功算入 | value_type, query_id, time_to_value_ms, data_generation | G/P |
| deal_clicked | 真實點擊商品、店名、價格歷史或導流；同一 click action 去重 | public_store_id, public_item_id, store_name, item_name, discount_rate, discount_band, savings_amount, position_index, search_radius_km, action_name, query_id, impression_id（符合曝光資格時）, exposure_eligible, action_id | G/P（G 只收低基數欄位） |
| outbound_clicked | 點擊 Google Maps/外送平台/核准導流；capture phase、支援中鍵、不阻擋 | destination_type, outbound_url（僅核准 origin）, public_store_id, public_item_id, position_index, query_id, action_id, impression_id（如適用） | G/P |
| table_copied | 按下複製表格並回報剪貼簿操作結果；無資料、讀取中、權限失敗也可區分 | row_count, active_filters, success, error_reason | P |
| header_action_clicked | 右上更新資料／全部商品搜尋按鈕真實點擊一次 | action_name | P |
| app_error_occurred | 目前有效的使用者請求出現資料/API/執行錯誤；避免預期 abort、重複錯誤與 SDK 自身錯誤風暴 | error_source, error_message（固定安全代碼）, error_reason, request_id | G/P |
| session_engagement_measured | 切頁、隱藏、閒置或低頻間隔結算未送出的可見/活躍增量；interval_id 去重及跨 tab 防重 | panel, visible_duration_ms, active_duration_ms, interval_id, exit_reason | P |
| deal_impression | 前景有效商品在 viewport 可見 ≥50% 持續 ≥1秒；同 query-generation 去重並批次合併 | query_id, impression_batch_id, items（限長陣列，含逐項 impression_id、商品/店家 ID、順位及折扣 band）, row_count | P |
| location_cancelled | 主動取消、被新意圖取代或可確認中斷；同 request 唯一終態，未送達標 unknown | request_id, method, duration_ms, reason | P |
| data_load_started | 初次或刷新範圍後實際開始資料讀取 | load_type, request_id | P |
| search_started | 每個有效搜尋意圖一次 | query_id, search_type, keyword_length | P |
| external_browser_clicked | iPhone/LINE 內嵌等提示的外部瀏覽器操作 | browser_context, action_name | P |
| filter_panel_toggled | 手機篩選區展開/收合 | expanded | P |
| deal_group_expanded | 群組店家展開或收合 | expanded, group_count, public_item_id | P |
| price_history_viewed | 歷史價格浮層真正顯示（與點擊分開） | public_item_id, public_store_id, success, duration_ms | P |
| pagination_changed | 有效翻頁或跳頁 | from_page, to_page, action_name | P |
| experiment_exposed | 具資格實驗訪客真正接觸 variant 首次觸發；assignment 不等同 exposure | experiment_id, experiment_version, variant, assignment_unit | P |
| feedback_opened | 開啟既有意見回饋入口，不收內容 | panel, entry_point | P |
| web_vital_measured | 標準 LCP/INP/CLS 生命週期結算；同 navigation 指標 ID 最終值去重 | metric_name, metric_value, metric_id, navigation_type, rating | P |
| rage_click_detected | 白名單控制短時間重複點擊；同 episode 去重，不收文字與 DOM 內容 | control_id, click_count, duration_ms | P |
| experiment_assigned | 具資格訪客首次穩定分組，真正曝光另計 | experiment_id, experiment_version, variant, assignment_unit | P |
| heatmap_interaction | 已驗收的抽樣熱點收集，避免自訂及 SDK 原生重複記錄 | panel, safe_control_id, interaction_type | P（可使用經驗收 SDK 原生實作） |

固定列舉：

- location method：geolocation、manual_address、auto_saved、radius_change；如區分僅 tab 暫存與長期記住位置，加 restore_source。
- filter_type：summary_card、discount_range、savings_range、sort_toggle、sort_clear，其他現行 UI 控制以明確列舉延伸。
- summary card：discounts、stores、products、promos，對應 7 天低價、新進駐店家、老店新菜、折扣活動。
- header action：refresh_data、all_products_search。
- deal action：store_link、item_link、price_history、outbound_order、outbound_map。
- error_source：api、geolocation、runtime；安全錯誤碼例如 permission_denied、position_unavailable、timeout、invalid_radius、address_not_found、data_load_failed、stale_request（預期取消不列為錯誤）、runtime_error。
- active_filters：僅已核准的結構化鍵，含分頁、降幅、現省、排序規則及現有適用篩選；不得含地址、原始 keyword 或精確座標。

### 5.2 查詢、曝光與停留的正確性

- 搜尋 debounce 1000ms 只用於統計，不得把現有前端 250/300ms 等實際查詢 debounce 強制改慢。支援中文輸入法 composition、Enter 不重發、競態與失敗處理。
- 使用 query-generation/request correlation，記錄有效完成的結果；全庫搜尋若先顯示頁面、後續才有精確 count，等待有效 count 或標記 unknown，不得送出假的零結果或拿上一筆查詢數量。失敗單獨記錯誤/狀態，非 zero-result。
- **商品偏好與曝光**：所有商品列表整合 IntersectionObserver，前景 viewport 可見 ≥50% 持續 ≥1 秒才計曝光；同 query-generation/商品店家結果列建立唯一 impression_id、重繪去重，最多每批 20 項或每 10 秒結算（可依免費額度設定，離開時盡力 flush）。曝光與點擊共用同樣本資格，快速點擊未達曝光門檻仍算互動但不算嚴格 CTR。HogQL 展開 items，以有有效曝光且被點擊的 distinct impression_id / 可觀測 distinct impression_id 計算 CTR。不得用點擊數冒充曝光，不相加 deal_clicked/outbound_clicked。
- **停留時間**：同次完成 section_exited（前景可見時間及捲動深度）與 session_engagement_measured（前景可見/真實活躍增量）。pointer、keyboard、scroll 等真實互動續期，閒置 60 秒後不計活躍，以 BroadcastChannel/儲存協調跨 tab 所有權，失效標記降級。採低頻結算（例如 60 秒及切頁/隱藏/離開），不逐次送心跳；處理 BFCache、visibilitychange、pagehide、刷新、unload 去重；送達可能漏失，報表標示。
- scroll_depth 以有效分頁的最大可見比例（0–100）結算，短頁面定義 100 或另記不可捲動；避免每個 scroll event 都送資料。
- 原生 SPA history_change 未必能追蹤 FRT DOM tab，故改用手動 page()；如監測 history/hash/path/query 變化，僅用已允許的邏輯畫面名稱，去重且不可傳原始 query/hash。GA4 關閉自動重複 page_view，PostHog 設 manual pageview + capture_pageleave；手動 section_exited 用於可見停留時長。
- 所有埋點不得阻止既有行為或要求事件送達才能刷新/下單。GA4 採支援的 beacon/非阻塞傳輸，PostHog 採 SDK 支援的 pageleave 及 unload 傳送；開發時確認版本行為。離站、斷網、瀏覽器限制或阻擋器仍可能失單，不能承諾 100%。

## 6. 隱私、遮蔽與安全（不可放寬的驗收條件）

1. 預設不新增干擾使用體驗的彈窗；about.html 清楚說明目的、供應商、保存期、假名化識別、資料權利與停用方式。wrapper 須可配置適用的同意/退出控制並在必要時於 SDK 初始化前生效；不因無彈窗即聲稱合規。Replay 驗收前 fail-closed。
2. 地址表單（`frt-location-form`）、經緯度欄、動態地址候選清單、目前位置標籤、位置錯誤訊息、意見回饋輸入/聯絡方式/附圖、未來任何會員區，皆不進入 autocapture/replay。用實際 SDK 支援的 blocker/class/selector，不能只遮 input。
3. 使用者位置僅傳必要粗地域（縣市/區域或可安全本地映射的粗網格），禁止傳精確座標或二位經緯度；無安全映射則 unknown，不新增地理查詢服務。地區結合持久 ID 仍可能為可關聯資料，不宣稱完全匿名；GA4 僅用原生大致區域。
4. 不送手動輸入的完整地址、電話、email、姓名、帳密、token、回饋文字、精確 IP 屬性、任意 URL query/hash、原始 exception stack 或 API response/request body。實作需檢查 SDK 自動送出的 current URL、referrer、campaign、初始屬性、exception、network log、DOM attribute 與錄影 snapshot；拒絕不安全資料，不依賴後台刪除。
5. **商品搜尋字詞採「PII 過濾（Sanitize & Reject）」而非「已知商品白名單」**：
   - 獨立地址搜尋欄維持完全封鎖；商品搜尋欄若限制「僅放行已知公開商品/店家名稱」，會導致所有**零結果關鍵字**被丟棄，無法回答「哪些搜尋找不到商品」的核心營運問題。
   - 前端正規化並阻擋電話、email、URL、身分證字號、地址、過長或疑似姓名/自由敘述等高風險文字；僅在可合理辨識為商品、品牌、食物詞的情況送清潔詞（含真正零結果詞）至 PostHog；其餘 `[redacted_pii]`，保留長度、結果狀態和數量。疑慮 fail-closed，不宣稱規則可辨識全部個資，禁止送 GA4，錄影一律遮蔽。
6. PostHog replay：maskAllInputs=true、預設遮蔽文字，明確阻擋敏感區域；關閉 console、network body/header/URL 捕捉（必要時使用遮蔽函式，測試其當前 SDK 支援）、canvas、檔案上傳內容、其他無關自動抓取。Mask text 不能代替 block sensitive DOM；DOM attributes 也可能含個資。查詢 URL 含不明敏感參數時不啟動 replay。依第 9 節免費測試策略驗證 Network payload 和實際錄影，再開正式抽樣。不得以 ph-no-mask 直接暴露自由文字。
7. Autocapture 採互動元素白名單及文本/屬性遮蔽，忽略地址、回饋與未來會員區；排除自動重複計數、敏感 URL。GA4 enhanced measurement 應評估關閉表單/站內搜尋及重複 pageview/外連事件，禁止廣告個人化及 signals（除非日後明確核准）。
8. 僅保留分析所需資料，限制後台帳號權限，設置可用的最短合理保留期（建議事件 90 天起步、錄影 14–30 天；依方案支援度確認）。不保證平台免費方案一定支援自訂保留期；若無法符合隱私要求，在啟用前先回報。
9. 所有 debug console 日誌同樣必須使用已清潔 payload；測試使用虛構地址及聯絡資訊。避免無該必要資訊時收集實際位置。

## 7. 免費額度、採樣與效能策略

PostHog 公開免費月額度目前為產品分析 1,000,000 events、web replay 5,000 recordings；其他產品（feature flags、error tracking 等）有獨立額度，須在啟用時依官方最新 pricing 核對。GA4 標準版不代表無任何產品限制，若日後有外部 BigQuery/export 等新功能或成本，另立需求。

- 必須遵守零新增固定或用量費用；使用不綁付款方式的免費方案，若既有帳號有付費設定，確認各產品預算/上限皆為 $0 且無自動升級或超額收費。Free plan 用完額度可能丟棄資料，應明確接受不能保證完整留存。
- 不自行繞過計量或跨帳號規避免費限制；若高流量超出免費額度，先降低採樣或關閉高頻功能。
- PostHog 每月估算 = sessions × 每 session 完整事件數（含 autocapture、pageviews、web vitals、狂點、熱點及其他 SDK 計量事件）× P 採樣率（按穩定 visitor cohort，估算以緩衝吸收訪客活躍度差異）；replays = sessions × P replay 採樣率（兩種取樣不得混為一談）。
- 建議先留 20% 安全空間：每月 ≤ 800,000 事件、≤ 4,000 recordings，實測 3–7 日後以實際 session/事件量重估。估算不是硬限制，最終以供應商的計量/方案控制為準。
- 例：每日 3,000 次 session、每次 15 筆，30 天約 135 萬筆；若 PostHog 60% 取樣，約 81 萬筆仍略高於預算；應再調低取樣或關閉冗餘 autocapture。5% replay 約 4,500 段，需再調低。這是估算，非目前 FRT 流量。
- 降量順序：先減少重複與無意義 autocapture → 降 replay 抽樣/關閉 → 降曝光及熱點等非核心訊號 → 按跨 session 的穩定 visitor cohort 降低 PostHog 核心事件採樣。核心漏斗的前後兩端必須用相同樣本。GA4 保留全量核心流量與重要事件，不用 PostHog 樣本代表全部使用者。
- 錯誤事件依安全原因與請求/時間窗去重或限流；不捕捉分析 SDK 自己的失敗，不產生無限循環。
- 並行、延後且非阻塞載入 SDK；優先正常網站載入及定位。未啟用或 Debug 模式不載入第三方 SDK。隊列僅有限記憶體與時效，滿/過期可捨棄；不以長期本地儲存私密資訊補送。確認頁面離開可用的 SDK 可靠傳輸選項，不手寫無限重傳。
- 使用者不需要為分析增加 Cloudflare Workers / SB / R2 / HF 資料傳輸；不可把高頻行為送回商品分片或爬蟲資料庫。
- 監控分析用量與告警（80%、100%）；每月定期核對儀表板，將採樣與產品配額更新記錄在規格或部署設定。不需增加專用排程或伺服器。

### 7.1 取樣完整性、資料品質與成本防線

- 將固定 visitor ID hash 到穩定 bucket；核心事件桶門檻固定，所有核心事件（含首次觀測、造訪、取得價值、互動、導流及後續回訪）同一訪客一致保留。不能用每次 session 重新抽樣的資料計算跨天留存。
- 診斷 replay/heatmap 獨立 sample stream；曝光與 CTR 的 numerator/denominator 必須基於同一可測量子群。不得混合不同取樣層的原始數量。
- 修改抽樣率記錄 sample_version、門檻及生效日；跨版本的留存只選全觀測窗始終符合資格的 cohort，無法確認則分開比較。對抽樣變化導致的資料量波動標記，不當作流量真實變化。
- 免費預算必須涵蓋全部資料流與 SDK 原生事件，正式前以完整事件測試流量估算並配置每產品上限；瀏覽器端抽樣不是硬收費上限，需驗證供應商免費級別或 $0 限額，不使用無法封頂的付費附加功能。
- 用量超標或斷流須在分析報表標註日期及影響範圍。監控需檢查可取得的事件量、未知 schema、重複 ID、開始/終態配對、缺欄位、採樣與 provider 健康；未接收到的事件不可假稱已完整計量。不要為監測 analytics 而無限發送 analytics 事件。

## 8. 儀表板與指標

以下全部報表、資料品質及用量面板要同次建立並提供可重建查詢範本及後台連結，不需自建管理站；不可只留下文件：

| 報表 | 主要資訊 / 切分 |
|---|---|
| 流量大盤（GA4） | DAU/WAU/MAU、sessions、新/回訪、來源/媒介、SEO、裝置、瀏覽器、縣市/大致區域、日期/小時；人口統計不強制開啟 Google Signals |
| 使用者漏斗（PostHog） | session_started → location_started → location_searched(success=true) → data_load_completed(success=true) → value_reached → deal_clicked → outbound_clicked；另看 section_viewed/search_completed/filter_applied 的選擇性探索路徑。auto_saved 回訪與首次手動定位分支分開；轉換窗先採同 session，另看 7 日回訪；同一 session 先後順序與去重 |
| 功能使用（PostHog） | 分頁 unique sessions、使用率、可見及活躍時間 P50/P90、操作與探索深度、排序、統計卡、篩選折疊、翻頁、群組展開、價格歷史完成率、複製成功率、回饋入口、外部瀏覽器操作 |
| 商品偏好（PostHog） | 商品/店家曝光、點擊、嚴格曝光 CTR、折扣 band/順位/優惠分類、零結果率、經 PII 過濾之零結果詞排行、模糊區域；同一樣本分母並標示 unknown/遮蔽比例 |
| 體驗與異常（PostHog） | 定位、載入、搜尋開始/終態/取消/未知及 P50/P75/P95，按 browser/device/data_generation 區分；Web Vitals、狂點、熱點及經驗收抽樣 Replay |
| 留存與改版（PostHog） | 首次有效訪問 cohort、D1/D7/D30、每週使用頻率、回訪路徑、版本及資料世代比較、A/B 實驗分組/曝光/樣本/護欄/結果面板；無正式實驗則顯示空狀態 |
| 數據品質與用量 | schema 違規、缺欄位/重複事件、request 配對與未知終態、取樣版本、供應商斷流、各資料流免費額度及告警 |

轉換率分母要清楚（session vs user）；依抽樣範圍標示，直接流量可能含來源遺失；GA4 和 PostHog 計量因時區、SDK 與抽樣不同，無須強求完全相同。報表時區統一 Asia/Taipei。以台灣時間看早餐/午餐/晚餐時段，避免將區域座標當實際住家地址。

必須定義營運指標：定位成功率（成功終態 / 全部可觀測有效定位意圖，取消、失敗及未回應獨立分類）、資料載入成功率（成功 / 全部可觀測已開始有效請求，未完成另列）、關鍵字零結果率（已知精確 count=0 / 已知精確 count 的有效查詢）、導流率（至少有一次 outbound_clicked 的 session / 有 value_reached 的 session）。成功指標不能被尚未完成、失敗、取消或過期請求誤分類。

### 8.1 北極星指標與統一指標字典

**北極星指標（初始提案）：每週取得價值的獨立訪客數（Weekly Value Users，WVU）**，即每個台灣曆週內至少一次 value_reached 的可觀測匿名訪客。以 PostHog 核心穩定樣本計算並標示採樣率；其反映「有多少可觀測訪客成功看到可用優惠」，並以有效互動及回訪指標驗證有無真正改善，而非用 PV 或停留時間當唯一成功標準。不得稱為實際省錢人數或全站自然人數。GA4 的 active users 與此指標定義不同。

| 成長構面 | 指標 | 初始統一口徑 |
|---|---|---|
| 獲客 | 新觀測訪客、有效新訪客率 | visitor_first_observed 的獨立 visitor；新觀測 cohort 首個 session 達 value_reached 的 visitor / 該 cohort |
| 啟用 | 首次價值率、首次價值耗時 | 首 session value_reached 的 visitor / 可觀測首 session visitor；time_to_value_ms P50/P75/P95 |
| 參與 | 有價值 session 比例、每次互動數、分頁可見及活躍停留 | 有 value_reached session / 全部可觀測 session；有效互動去重；section_exited 與 session_engagement_measured 分別統計 P50/P75/P90，背景與閒置不算活躍 |
| 功能 | 功能採用率、完成率、探索深度 | 使用某功能的獨立 session / 具使用條件的 session；成功完成 / 已發起；不同分頁/商品、有效搜尋次數 |
| 留存 | D1/D7/D30 有效回訪 | 以首次達 value_reached 的台灣日期為 cohort day 0，day N 再次 value_reached 的獨立 visitor / 已滿 N 日觀察窗的合格 cohort visitor；另看所有造訪留存，不混用 |
| 頻率 | 每週使用天數、每週有效 session 次數、WAU/MAU | 每名可觀測活躍 visitor 的獨立台灣日期與 session；rolling 7d / rolling 30d 同一活躍定義 |
| 流失 | 7/30 天未有效回訪、漏斗流失 | 滿觀察窗的已啟用 cohort 中期間內無有效回訪；不等於永久流失 |
| 價值/導流 | 基礎價值、有效互動、高意圖導流、曝光 CTR | 分別報告看到優惠、真實商品互動、外部導流的週獨立訪客與 session 轉換（同有效 session 分母）；曝光 CTR 依可觀測 impression_id 計算，不等於購買 |
| 體驗護欄 | 定位成功率、搜尋完成率、錯誤率、載入耗時、Web Vitals | 依終態或已啟動的明確分母；取消、unknown、逾時獨立報告；分裝置、版本檢查 |

每個指標 registry 應固定 metric_id、metric_version、商業定義、分子/分母、時間窗、時區、事件版本、去重鍵、取樣範圍、排除條件、數據來源、可切分維度及查詢範本。禁止不同口徑共用同名指標；修改定義必須升版並標明報表時間斷點。當期 cohort 未滿 D30 不算入完整 D30 分母；需標示樣本數、資料缺口及小樣本不確定性。第一版先收集基準值，不先捏造 KPI 目標或改善幅度。

### 8.2 成長診斷：必須能由整體一路切到原因

新增/回訪、取得價值/未取得價值、有效使用天數、裝置/瀏覽器、來源類別、入口、地區（僅允許模糊地理資訊）、早餐/午餐/晚餐、搜尋類別、優惠分類、資料/介面版本，均須有一致維度。以 cohort、漏斗和路徑分析找出掉在哪一個環節：

- 有效獲客少：比較不同來源從進站到首次價值，再看 D7，不把高 PV 視為高品質。
- 首訪流失：定位拒絕/逾時、載入慢、搜尋零筆、結果不可見、導流前放棄分開。
- 使用不夠深入：比較分頁探索、篩選/排序、商品點擊順位與折扣區間、曝光→點擊、搜尋成功及重複搜尋；分辨高互動是真需求還是操作困難。
- 回訪低：比較有/無首次價值、不同使用情境、回訪頻率與首次耗時。
- 改版變差：按 `app_version` 與 `data_generation` 剖析同類訪客、相同時段的成功率、性能、留存，排查爬取資料或流量來源差異。

產品版本（`app_version`）、資料版本（直接取自既有 `latest.json` 的 `generation`）、搜尋結果品質分層要分開；不要因爬蟲或歷史價格規則變動誤判為 UI 改善。不得為取得版本資訊重新切片或動 DB。

### 8.3 產品優化循環（固定工作方式）

1. 每週看北極星、獲客、首次價值、留存、頻率及護欄，記錄各項基準與變動。
2. 往下切分族群、漏斗、路徑和錯誤/耗時，找出影響人數最多且最可能可修的問題；必要時用 抽樣 replay 驗證操作障礙。
3. 在改版前記錄假設、受影響人群、主要成功指標、護欄、版本、觀察期與停止條件；先定義如何驗證，而不是改完才挑好看的數據。
4. 部署後評估新/舊版及相同時段；若無真正隨機實驗，只能稱觀察性比較，不能宣稱因果。護欄惡化時回滾；修正後再驗證。
5. 在 repo 保存不含個資的決策摘要、指標版本、實驗結論及下一步；不可只建立報表後放著不看。

### 8.4 完整 A/B 實驗能力與治理（本次實作並驗收）

- 實作穩定 visitor 級 assignment、experiment_id/version、variant、真正 exposure、eligibility、開始/結束時間、對照組、kill switch、設定驗證、結果面板與 fixture；分組跨 session 持續。正式上線預設無實驗，將來只需新增實驗設定與業務 variant，無須重做分析架構；採既有免費供應商或本地設定＋既有事件查詢，不啟用付費功能。
- 預先定主要指標、最小可偵測效果、所需樣本及實驗時間；不要每天找顯著就提前停止。檢查樣本分配偏差、干擾實驗、回訪成熟度與護欄。免費額度/樣本不足時不強行 A/B。
- 任何事件語意重定義屬 breaking change；新增 optional 欄位通常向後相容。不可重用舊名稱代表新動作；新版本並行支援、報表切換、deprecated 記錄及 migration 範本，確保舊資料可解讀。
- 設定 CI 檢查 schema、型別、未登記事件、禁止 direct vendor call、PII 過濾器單元測試及事件契約測試；測試 fixture 不包含真實資料。追蹤計畫需和產品改版同 commit 更新，報表字典需可追溯。
- 數據品質為正式交付條件：建立測試矩陣與 debug/測試站驗證，檢查事件次數、時間順序、去重、漏斗完整性、跨次回訪、抽樣穩定性、隱私和埋點性能；每次 release 自動檢查核心事件，不靠人肉逛網站猜測資料是否正確。

## 9. 實作與驗收流程（待核准，不在這次文件提交執行）

### 開發作業（完整範圍，單一交付）
- 根據最新 MAIN 再核對所有實際 UI 及 request lifecycle，使用單一 schema/transport。
- 建置公開設定（根目錄扁平檔 `frt-analytics-config.js` / `frt-analytics.js`）、Provider adapters、host gate、PII 搜尋字詞過濾器、error isolation，並更新 `finalize_site.py` 涵蓋 `about.html` 與新增 JS 版本化；無 ID 或停用時全站照常運作。
- 一次實作 5.1 全部事件、診斷與實驗能力、可配置開關、完整報表查詢及數據品質監控；全部通過單元及契約測試，不得只交 stub、事件清單或延後開發。

### 測試作業（同一次交付）
- 使用 .env.example 複製為 .env，ANALYTICS_DEBUG=true；依現有純前端路徑建置，使用 localhost 靜態伺服器打開（不可當 file://）。開 DevTools Console/Network，逐一操作下列情境。
- 本地使用 mock adapter、debug、測試 payload 攔截，不傳正式 ID。允許獨立免費測試 Project 才使用；PostHog 免費方案可能僅一 Project，禁止為測試付費或跨帳號規避。若只有一個，正式域名以明確驗證開關送少量標記 internal_test=true 的合成事件，營運報表永久排除，驗證後關閉，禁止本機傳正式資料。
- 檢查所有自動事件、payload、PII 過濾、頁面實際操作是否符合規格；不要僅以 console success 判定正式已送達。

| 驗收情境 | 預期 |
|---|---|
| 首訪初始化 | 在允許域名、啟用與適用隱私控制允許時非同步初始化，不阻塞首頁與定位；退出後不送分析 |
| 取得目前位置（成功/拒絕/逾時） | 一筆開始與一個正確終態、耗時；精確座標及原始錯誤文字不出現 |
| 手動地址成功/不存在/多選候選/失敗 | 查詢及 UI 不變；僅輸出代碼與安全粗區域，不錄地址或座標；候選等待不誤計失敗 |
| 記住位置恢復／半徑變更至 5km | method 正確；不改既有儲存與半徑設定、不用 analytics 查詢位置 |
| 搜尋輸入、中文組字、快速改字、Enter | 1 秒停輸或 Enter 才形成統計事件，舊結果不覆蓋，原搜尋延遲不變 |
| 搜尋零筆、PII 過濾（電話/地址/Email/過長詞）、unknown count | 高信心短食物/品牌零結果詞可送至 PostHog（不送 GA4）；含 PII 或過長詞一律 `[redacted_pii]`；unknown 排除零結果分母；過期請求不當錯誤 |
| 四卡、篩選、排序、清除 | 事件無雙發；active_filters 為最終已套用狀態且不含自由文字 |
| 切分頁、背景/回前景、BFCache、關閉 | `section_viewed`/`section_exited` 過渡和可見時間/深度合理，不重算背景或連續 unload |
| 商品店家及外連（左鍵/中鍵/觸控）、價格歷史點擊 | 事件正確、帶入 `position_index`/`discount_band`、導向不等待，外連只保留核准域名；不可宣稱成交 |
| 複製表格有資料/無資料/失敗 | 列數、成功狀態符合實際剪貼簿結果；不收表格全文 |
| 頂部更新／全部商品搜尋 | 各一次正確 action、更新頁面後仍能正常操作 |
| 網路、定位、執行錯誤及 SDK 掛掉 | 原網站可操作、錯誤有安全代碼、沒有無限重發、GA4 與 PostHog 互不拖累 |
| Debug / 缺 ID / 無效 HOST / 預覽 / GH Pages 鏡像 | 不送任何正式事件；`dist-gh` 共用資產仍被 host gate 攔截 |
| 未來 identify/reset 測試 | 使用虛構 opaque ID，不傳身份資料，重置後新 session 不關聯舊會員 |
| 行動版、Safari、LINE 內嵌情境、Chrome | 原定位/搜尋/排序/複製/外連無回歸 |
| 跨天回訪、跨 tab、refresh、閒置逾時、清除 storage | 同一可識別 visitor 重訪及抽樣結果一致；新 session 正確建立；清除 storage 後不錯誤縫合 |
| 核心漏斗與價值判定 | 請求完成但白屏/背景/零結果不發 `value_reached`；同 session 不雙發 |
| 事件契約與版本相容 | 未登記事件、PII、重複 event_id、未知 enum、舊版事件 fixture、供應商 adapter 替換、sample version 變更可驗證 |
| 性能和用量 | analytics 停用/啟用下比較同裝置、相同網路和資料的載入與操作耗時、主執行緒負擔及事件量；不得造成有意義的 UI 回歸或超免費預算 |
| 建置與部署回歸 | `index.html` 與 `about.html` 及扁平 JS 資產快取版本正確；正式網站前端可單獨部署，不爬資料、不重新切片、不修改 DB |
| Replay / Heatmap / Autocapture / 曝光 / 活躍心跳 | 真實 SDK payload 與錄影無敏感資料；熱點白名單；批次曝光/點擊 CTR、跨 tab 活躍時間及抽樣正確 |
| 開始／終態／中斷 | 定位、資料載入、搜尋正確配對；取消、失敗、成功及無終態分開 |
| 進階 UI 與診斷 | 外部瀏覽器、手機篩選、群組 fixture、翻頁、歷史價格、回饋、狂點及 Web Vitals 都驗證無重複與敏感資料 |
| A/B | fixture 驗證穩定分組、真曝光、重訪一致、停止、結果面板，無實驗時不造假 |
| 報表及零費用 | 所有報表可開啟或重建，分母/取樣/版本/測試排除正確，各資料流獨立停止、免費限額與告警確認 |

### 正式設定、唯一正式交付與上線驗證
- 確認 GA4 property、web stream、PostHog project region、免費帳號和用量控制。
- 關閉 GA4 重複 enhanced measurement（尤其站內搜尋/外連/表單）及不必要廣告訊號；PostHog 先關閉未通過隱私驗收之自動捕捉與 Replay。
- 完成 GA4 核心事件、PostHog 全部報表及實驗/數據品質/用量面板，提交可重建查詢範本與後台連結；權限或免費限制無法設定者列為未完成，不得宣稱完整交付。
- 正式部署前實際通過受影響測試；經既定 pages.yml 純前端 workflow_dispatch，source_run_id 留空（前端部署），禁止觸發 crawler/DB/data deploy。
- 驗證正式 request 及日誌、GA4 Realtime/DebugView（獨立測試環境驗證 DebugView）、PostHog 活動事件；回報版本、Commit SHA、具體測試結果以及尚待觀察項目。
- Replay、Heatmap、Autocapture、曝光、活躍時間、細部埋點和實驗能力皆一次完成實作、測試與設定。符合隱私及免費額度者同次上線按配置啟用；未符合則拒送並說明限制，後續只切換設定、不重新開發。無實驗假設則不啟動正式 A/B 實驗。

### 回滾
- ANALYTICS_ENABLED=false 後重新執行純前端部署即可停用新收集；若某 provider 故障，可僅移除該公開 ID 或關閉該 adapter。
- 回滾不影響分片、爬蟲、資料庫或網站原功能；必要時 revert analytics 專用 commit。
- 停用不等於刪除既存供應商分析資料，刪除或保留依既有政策另行處理。

## 10. 一次性交付完成條件及啟用前置資料

- 建立 GA4 Measurement ID 與 PostHog Project Token、region；不需提供私人 API key。
- 全部事件、完整診斷、實驗能力、報表、數據品質、隱私與零費用控制同一次實作及驗收，不存在後續功能分期；未完成不得標示已完整交付。
- 搜尋詞採保守 PII 過濾與高信心商品/品牌/食物詞放行，含可安全辨識的零結果詞；只送 PostHog，疑慮 fail-closed。
- 初始北極星採每週取得價值的可觀測獨立訪客（WVU）；轉換分為呈現可用優惠、有效商品互動及外部導流，不稱為成交。基準值與 KPI 目標須實測後再定。
- 不開放新計費服務；正式免費額度及保留期設定確認。
- 交付清單需列出 32 個事件逐項實際埋點、資料來源、啟用狀態、驗收結果；所有報表連結、取樣及成本設定、錄影/熱點遮蔽證據、實驗測試結果、正式站 smoke test、MAIN commit 與部署狀態。任何缺漏列為阻塞，修完再宣稱完成；D30 等需累積的實際統計可待觀察窗成熟，但查詢與 fixture 必須已驗收。

## 11. 官方文件（實作時再核對最新 SDK 與額度）

- PostHog Pricing：https://posthog.com/pricing
- PostHog Billing limits：https://posthog.com/docs/billing/limits-alerts
- PostHog JavaScript SDK：https://posthog.com/docs/libraries/js
- PostHog SPA pageviews：https://posthog.com/tutorials/single-page-app-pageviews
- PostHog Replay privacy：https://posthog.com/docs/session-replay/privacy
- GA4 gtag.js reference：https://developers.google.com/tag-platform/gtagjs/reference
- GA4 collection limits：https://support.google.com/analytics/answer/9267744

## 12. 版本紀錄

- V1.0：彙整 Gemini、ChatGPT 與使用者討論的第一版規格。新增統一追蹤、核心事件、六組報表、匿名/會員預留、隱私隔離、免費配額/取樣、FRT 靜態部署接入位置及測試驗收。這一版僅提交 Markdown，尚未修改程式或部署。

- V2.0：明定獲客、啟用、深入使用、頻率及留存的產品成長目的；加入北極星、指標字典、產品優化循環、長期六層架構、canonical event/identity/session、訪客級穩定取樣、資料可攜性、版本與實驗治理及額外驗收。新增首次觀測、有效查詢開始及終態、增量活躍時間及取得價值事件；實驗曝光僅預留；診斷功能先關後驗收。僅改設計規格，不代表程式、儀表板或正式蒐集已上線。

- V2.1：依 FRT 實際 codebase 與台灣產品實務收斂規格：(1) 明確切分 Phase 1 MVP（16 個高性價比核心事件）與 Phase 2 進階擴充（將 `deal_impression`、`session_engagement_measured`、低頻 UI 事件與實驗曝光延後，避免初期過度設計）；(2) 移除 Cookie 同意彈窗與前端同意/退訂閘門，直接把隱私保護做在資料層（不收個資、地址與回饋遮蔽、關閉廣告個人化、Replay 預設關閉），僅於 `about.html` 簡短說明；(3) 修正零結果搜尋關鍵字的矛盾，將商品搜尋字詞改為前端 PII 過濾器（阻擋地址/電話/Email/過長詞，保留短商品與品牌零結果詞僅送 PostHog）；(4) 明確化 GA4 輕量化角色；(5) 對齊 `finalize_site.py`（根目錄扁平檔、`about.html` 版本化）、`pages.yml`（`cp -al` hard link 鏡像依賴 host gate）與 `static-catalog-client.js`（直接取用 `latest.json` 的 `generation`）。僅改設計規格，尚未修改程式或部署。

- V3.0：依使用者要求取消功能分期；完整事件、曝光/活躍時間、操作障礙、熱點/錄影、實驗能力、報表及治理一次實作與驗收。配置開關與實作完成明確區分；補強隱私、零費用、測試及交付證據。此次僅更新規格。
