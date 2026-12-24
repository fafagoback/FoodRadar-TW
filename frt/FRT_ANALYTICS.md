# FRT｜使用者行為分析與監控規格書（V1.0）

- 專案：FoodRadar-TW（省錢怪獸）
- 正式站：https://discount.monsterport.com/
- 狀態：**設計草案，待使用者確認後才實作**
- 日期：2026-12-24
- 本文件僅定義規格，不表示功能已開發、已啟用或已部署。

## 1. 目的與範圍

目標不是單純統計 PV，而是回答以下營運問題：

1. 哪些類型的訪客在使用網站？從 SEO、Threads、PTT、直接造訪或其他來源進站？使用手機、桌機、Safari、Chrome 或 LINE 內嵌瀏覽器？
2. 使用者在進站、取得位置、載入優惠、查詢商品、點擊導流的哪個環節流失？
3. 各功能的使用率、實際可見停留時間、搜尋條件、捲動深度與操作障礙為何？
4. 哪些商品、店家、折扣區間有較高曝光及點擊率？哪些搜尋找不到商品？
5. 哪些裝置、瀏覽器、地區的定位或資料讀取特別慢？錯誤或狂點是否集中？
6. 使用者是否回訪、形成使用習慣？之後介面改版是否改善轉換與留存？

本階段不新增登入、會員、收藏、付款、自建行為資料表、回饋功能或後端服務。不改爬蟲、排程、DB、HF、分片格式、查詢範圍、原有商品搜尋規則與意見回饋。未登入者只能做匿名或假名化分析，不能辨識真實身分，也不宣稱人口統計資料涵蓋所有使用者。完成導流不等同已下單或成交。

## 2. 現有 FRT 架構與整合位置

依目前 MAIN 的 config.json 與 .github/workflows/pages.yml：

- FRT 不是 Vite、React 或 Next.js；使用固定版本 FR 的原生 HTML/CSS/JS 前端，並透過 frt/prepare_web.py 套用 FRT 專屬 overlay。
- config.json 定義 fr_web_sha、fr_reader_sha 等固定上游版本。不得為埋點任意變更上游 pin，亦不得直接修改共用 FR repository。
- 前端建置依序執行 prepare_web.py、frt/build_static_ui.mjs、frt/cf-static/finalize_site.py，產出 dist-cf，透過 Wrangler 發布至 monsterport-discount-static。GitHub Pages 另有鏡像部署。
- 位置控制現位於 frt/location.js；商品資料客戶端位於 frt/cf-static/static-catalog-client.js；主頁 app.js 等由上游及 overlay 產生。四張統計卡、分頁、搜尋、排序等實際綁定點需以建置後 DOM 與 JS 為準。
- 既有 feedback.js / feedback.css / 業務資料庫不在本次變更範圍。
- analytics 只在純前端部署時建置，不得迫使任何資料分片重新產生，不加入 01 爬蟲或 03 清理流程。
- 正式資料預設只收 discount.monsterport.com；測試站、CF Pages 預覽、GH Pages 鏡像與 localhost 預設不得送到正式分析專案。

建議新增（名稱可依實際程式風格調整）：

| 路徑 | 責任 |
|---|---|
| frt/analytics.js | 統一公開 API、事件過濾、分派、同意狀態、傳輸與錯誤隔離 |
| frt/analytics-events.js | FRT 專屬互動事件對應、查詢結果關聯、畫面/停留/曝光追蹤 |
| frt/analytics-schema.js 或 JSON | 單一事件規範、屬性型別、傳送路由、抽樣策略、版本 |
| frt/analytics_overlay.py | 在 prepare_web.py 最終 overlay 階段接入追蹤檔及 HTML 標記 |
| .env.example | 公開前端識別碼及啟用設定範例 |
| frt/tests/analytics* | 單元測試、瀏覽器與建置回歸測試 |

必要修改：frt/prepare_web.py、frt/location.js（若選擇直接埋點）、pages.yml 純前端建置步驟、必要的靜態資產版本化處（含 about.html）。不得修改無關的爬蟲及 DB 工作流程。建置生成的 web/ 不作主要維護來源。

## 3. 目標架構

```mermaid
flowchart TD
    A["FRT 前端：定位 / 商品搜尋 / 分頁 / 導流"] --> B["Analytics Wrapper"]
    B --> C["事件 schema / 身分 / 同意 / 隱私 / 抽樣 / 配額"]
    C --> G["GA4：流量及行銷"]
    C --> P["PostHog：產品事件及操作分析"]
    A --> S["既有業務資料庫：回饋及未來會員（獨立）"]
```

- GA4：流量來源、裝置、頁面、匿名訪客與回訪概況、重要導流事件。
- PostHog：事件、漏斗、留存、熱點、效能、狂點、抽樣 Session Replay；未來可使用 feature flags / A/B 測試。
- Supabase（既有用途）：回饋與未來業務資料，不寫入本次高頻行為事件；保留既有 schema 與資料。
- 供應商之間不是 ETL 串接；由 wrapper 決定每個事件的目的地，避免重複計費與重複埋點。
- 任何 provider 停用、超額、網路錯誤、SDK 載入失敗、廣告阻擋、storage 不可用時，不得影響原功能。分析系統不是商品服務的相依項。

### 3.1 統一公開介面

| 介面 | 行為 |
|---|---|
| analytics.init() | 冪等初始化；檢查 host、設定、同意後非同步啟用 provider |
| analytics.track(eventName, properties) | 僅接受規範內事件；驗證型別、隱私與抽樣後投遞；不等待網路，不拋錯給 UI |
| analytics.page(path, properties) | 使用安全的虛擬頁名及實體 pathname，處理 FRT 分頁與 SPA URL 變化，避免重複 pageview |
| analytics.identify(userId, traits) | 預留會員識別；只接受應用程式產生的 opaque ID 及白名單 traits |
| analytics.reset() | 登出、換人使用時重設關聯；清除分析專用身分與待送資料，不刪既有位置偏好或其他業務資料 |
| analytics.setConsent(enabled) | 同意、拒絕、撤回；撤回即中止送出及錄影，清理分析專用儲存，後續不自行恢復 |

禁止 UI 直接呼叫 gtag / posthog.capture；供應商 SDK 只在 wrapper / provider adapter 層出現。事件名稱與 schema 由唯一來源維護。新增供應商原則上只改 adapter 與 routing，但新增功能或事件仍可能需要 UI 埋點。

### 3.2 匿名與會員識別

- 同意後才建立隨機 opaque 匿名 ID 或使用 SDK 自身匿名 ID，允許按相同瀏覽器的匿名訪客及 session 分析；不做裝置指紋，不用 IP、電話、地址、完整 LINE ID 當識別。
- PostHog 使用 SDK 的 anonymous → identify 合法合併語意；GA4 使用 User-ID 並遵循 GA4 合併限制。兩家匿名 ID 未必相同，不以兩套報表的唯一人數直接相加。
- 未來明確登入時才呼叫 identify，userId 為站內不可推測 ID，traits 只接受已確認非個資的列舉型屬性。預留介面不代表本次開放會員。
- 跨裝置需同一會員登入；不保證回補其他裝置、無 cookie、不同瀏覽器或未同意時的歷史。登出後必須 reset，避免共用設備造成錯誤縫合。
- 使用者同意量測不等於同意錄影；建議分開標示及提供錄影退出選項。未取得必要同意或關閉時不啟動相應 SDK。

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
| POSTHOG_EVENT_SAMPLE_RATE | 1.0（初始建議） | 0–1，依每月事件額度調整，採 session 級一致抽樣 |
| POSTHOG_REPLAY_SAMPLE_RATE | 0.05（初始建議） | 0–1，僅符合同意與 replay 條件之 session |
| POSTHOG_AUTOCAPTURE_ENABLED | true | 點擊白名單、禁止文字/敏感屬性；可關閉 |
| POSTHOG_HEATMAP_ENABLED | true | 可關閉高頻熱點收集 |
| POSTHOG_REPLAY_ENABLED | false（尚未完成隱私驗收） | 驗收並確認後才開啟抽樣錄影 |

GitHub Actions 應由 repository Settings → Secrets and variables → Actions → Variables 注入上述公開設定，僅純前端 build step 使用。CF Pages 是 Wrangler direct upload 靜態檔案，不會在瀏覽器讀取 Pages runtime env；不要只在 Cloudflare 後台填變數而忘記建置。生成帶版本化的 analytics-config.js 或等價設定檔，兩站部署不可因舊快取拿到錯誤 ID。無需 Workers 或任何新 DB。

正式啟用需使用者完成 GA4 property/web stream 與 PostHog project 建立、設定正確 ID、核對同意畫面及免費上限。未設定時網站正常但不蒐集。

## 5. 事件命名、資料契約與送出規則

- 使用小寫 snake_case、物件_動作（過去式），不得由使用者輸入生成事件名稱。
- 每個事件具有固定 schema、明確事件意義、成功與否、資料型別、傳送路由及版本 schema_version（V1 = 1）。
- 共通屬性：schema_version、panel（location / discounts / stores / products / promos / global_search / about 等固定列舉）、page_path（不含任意 query/hash）、site_variant、app_version（build/version）、必要時 request_id 或 impression_batch_id（僅短期隨機識別，不作 GA4 custom dimension）。事件時間由 SDK 收集，duration_ms 用 monotonic clock 計算。
- 計數整數 ≥ 0、duration_ms 非負、discount_rate 為百分點（30 表示降 30%）、savings_amount 為新台幣、radius_km 0.1–5（沿用網站規則）。boolean 為 true/false；不可將 unknown 當 0 或 false，未知欄位省略或使用明確 unknown 狀態。
- GA4 自訂事件避免保留字；只送必要、低基數屬性，遵守 GA4 事件名/參數數量/值長度限制（一般參數值最多 100 字元，實作確認最新限制）。不將高基數 store/item ID、keyword、request_id、完整 URL、座標送 GA4 或設為 custom dimension。以白名單投影屬性，不直接傳整個 state、DOM、錯誤物件。
- PostHog 允許必要的結構化產品屬性；所有 provider 各自再做嚴格的 payload 過濾。
- SDK 原生 pageview、session 與 wrapper 的語意事件不可重複計數。session_started 代表一次邏輯造訪開始，原生 session_start 已提供時可映射，不另製 GA4 重複事件。
- 來源：G=GA4，P=PostHog。核心漏斗兩家都可送低基數欄位；細節由 P 收集。P 事件以一致 session 抽樣為主，而不是每個漏斗事件獨立隨機抽樣；相關事件須同一抽樣群組。

### 5.1 事件規範表（V1）

| 事件 | 觸發/去重規則 | 專屬屬性（共通屬性另計） | 目的地 |
|---|---|---|---|
| session_started | 邏輯 session 首次開始（或映射原生事件）；不是每次 refresh 都開新 session | landing_panel, source_category, device/browser 類別（SDK 原生維度優先） | G/P |
| location_started | 取得目前位置、手動地址送出、自動載入已記住位置、有效半徑變更；每次有效意圖一次 | method, radius_km, remember_location | G/P |
| location_searched | 每次定位/地址解析成功或明確失敗時一次；結果不等同商品查詢成功 | method, radius_km, lat_rounded, lng_rounded, remember_location, success, duration_ms, error_reason | G/P，座標僅 P |
| location_cancelled | 主動取消定位或尚未完成的查找；與 success/failure 結果區分 | method, duration_ms, reason | P |
| external_browser_clicked | iPhone/LINE 內嵌等提示的外部瀏覽器操作；只記嘗試不宣稱轉跳成功 | browser_context, action_name | G/P |
| data_load_started | 初次或刷新範圍後實際開始資料讀取、不是只顯示 loading 就發送 | load_type, request_id | P |
| data_load_completed | 同 request 結束；成功、失敗或已取消分開 | load_type, request_id, duration_ms, success, status, store_count, result_count, error_reason | G/P |
| section_viewed | 真正進入或切換有效功能分頁，初次定位畫面也計；同狀態去重 | panel, from_panel | G/P |
| section_exited | 離開分頁/隱藏/關閉時結算可見停留區間；恢復後接續或開新區間 | panel, duration_ms, scroll_depth, exit_reason | P |
| keyword_searched | 連續輸入停止 1000ms 或 Enter；與最終有效查詢結果配對；舊請求不得覆蓋新請求 | keyword, keyword_length, result_count, is_zero_result, result_count_status, duration_ms | P（G 可送無字詞的計數/零結果分類） |
| filter_applied | 統計卡、降幅、現省、排序切換/清除，以及其他既有有效篩選；狀態變更後收集 | filter_type, filter_value, active_filters, sort_rules | G/P（G 僅簡化 filter_type/value） |
| filter_panel_toggled | 手機篩選區展開/收合，使用者實際操作 | expanded | P |
| deal_impression | 有效商品在 viewport 可見達 50% 且持續至少 1 秒，同一 impression ID/session/panel/query-generation/row 去重；批次合併 | impression_batch_id, items（限長陣列：public_store_id/public_item_id, position_index, discount_band）, row_count | P |
| deal_clicked | 真實點擊店名、可互動商品列、價格歷史或導流；同一 click action 不重複計數 | public_store_id, public_item_id, store_name, item_name, discount_rate, savings_amount, position_index, search_radius_km, action_name, impression_id | G/P（G 只 action/band/position 等低基數欄位） |
| deal_group_expanded | 群組店家真正展開或收合，並可區分展開後的資料載入成敗 | expanded, group_count, public_item_id | P |
| price_history_viewed | 歷史價格浮層真正顯示，與點擊嘗試分開 | public_item_id, public_store_id, success, duration_ms | P |
| outbound_clicked | 使用者點擊 Google Maps/外送平台/其他核准導流；capture phase、支援中鍵，不阻擋原導向 | destination_type, outbound_url（僅允許域名/origin）, public_store_id, public_item_id, position_index | G/P |
| table_copied | 按下複製表格並回報剪貼簿操作結果；無資料、讀取中、權限失敗也可區分 | row_count, active_filters, success, error_reason | G/P |
| pagination_changed | 有效翻頁或跳頁，非程式內重繪 | from_page, to_page, action_name | P |
| header_action_clicked | 右上更新資料／全部商品搜尋按鈕真實點擊一次 | action_name | G/P |
| app_error_occurred | 目前有效的使用者請求出現資料/API/執行錯誤；避免預期 abort、重複錯誤與 SDK 自身錯誤風暴 | error_source, error_message（固定安全代碼）, error_reason, request_id | G/P |

固定列舉：

- location method：geolocation、manual_address、auto_saved、radius_change；如區分僅 tab 暫存與長期記住位置，加 restore_source。
- filter_type：summary_card、discount_range、savings_range、sort_toggle、sort_clear，其他現行 UI 控制以明確列舉延伸。
- summary card：discounts、stores、products、promos，對應 7 天低價、新進駐店家、老店新菜、折扣活動。
- header action：refresh_data、all_products_search。
- deal action：store_link、item_link、price_history、outbound_order、outbound_map。
- error_source：api、geolocation、runtime；安全錯誤碼例如 permission_denied、position_unavailable、timeout、invalid_radius、address_not_found、data_load_failed、stale_request（預期取消不列為錯誤）、runtime_error。
- active_filters：僅已核准的結構化鍵，含分頁、降幅、現省、排序規則及現有適用篩選；不得含地址、原始 keyword 或精確座標。GA4 只傳簡化列舉；PostHog 可保留有限長的結構。

### 5.2 查詢、曝光與停留的正確性

- 搜尋 debounce 1000ms 只用於統計，不得把現有前端 250/300ms 等實際查詢 debounce 強制改慢。支援中文輸入法 composition、Enter 不重發、競態與失敗處理。
- 使用 query-generation/request correlation，記錄有效完成的結果；全庫搜尋若先顯示頁面、後續才有精確 count，等待有效 count 或標記 unknown，不得送出假的零結果或拿上一筆查詢數量。失敗單獨記錯誤/狀態，非 zero-result。
- 商品曝光和點擊以相同的樣本/商品 ID、查詢世代、曝光條件及時間窗統計，實際可見而非 DOM 總筆數；群組列需明確區分群組曝光與具體店家導流。
- 曝光採 IntersectionObserver，不對每筆 DOM 不斷輪詢；批次事件限制 items 數及大小。可依配額關閉曝光，關閉時不得拿點擊數冒充 CTR。若 PostHog 報表不能直接利用陣列計算個別曝光，採 SQL/HogQL 展開或經驗證的批次聚合，不額外建立 DB。
- CTR = 符合相同觀測條件的有效點擊次數 / 曝光次數；可另計 unique-session CTR。30% vs 50% 折扣區間使用同一口徑。一次點擊可同時代表 deal_clicked 和 outbound_clicked 兩種不同語意，報表不要相加當作兩次操作。
- 停留時間是目前分頁在前景可見時間，不是從進站到關閉的牆上時鐘差；visibilitychange、pagehide、pageshow/BFCache、分頁切換處理，避免重複結算。若要推估活躍時間，另標記 inactivity（例如 60 秒無互動，可配置）；不得將它與可見停留混為一談。
- scroll_depth 以有效分頁的最大可見比例（0–100）結算，短頁面定義 100 或另記不可捲動；避免每個 scroll event 都送資料。
- 原生 SPA history_change 未必能追蹤 FRT DOM tab，故改用手動 page()；如監測 history/hash/path/query 變化，僅用已允許的邏輯畫面名稱，去重且不可傳原始 query/hash。GA4 關閉自動重複 page_view，PostHog 設 manual pageview + capture_pageleave；手動 section_exited 用於可見停留時長。
- 所有埋點不得阻止既有行為或要求事件送達才能刷新/下單。GA4 採支援的 beacon/非阻塞傳輸，PostHog 採 SDK 支援的 pageleave 及 unload 傳送；開發時確認版本行為。離站、斷網、瀏覽器限制或阻擋器仍可能失單，不能承諾 100%。

## 6. 隱私、遮蔽與安全（不可放寬的驗收條件）

1. 同意前不建立分析身分或送分析事件，不以隱藏方式錄影；提供明確拒絕與可再次撤回的入口。拒絕不妨礙所有網站功能。必要的隱私告知應含資料用途、供應商、保留期間及退出方式，依正式營運情境確認適用規範。錄影同意可獨立控制。
2. 地址表單、經緯度欄、動態地址候選清單、目前位置標籤、位置錯誤訊息、意見回饋輸入/聯絡方式/附圖、未來任何會員區，皆不進入 autocapture/replay。用實際 SDK 支援的 blocker/class/selector，不能只遮 input。
3. 所有流向分析 provider 的「使用者」緯度/經度至多二位小數（台灣緯度約 1.1 km、經度約 1 km 網格），只是模糊位置而非不可逆匿名；只在定位成功且使用者同意的 PostHog 事件送出，GA4 使用其原生大致地區維度，不傳自訂座標。不可把精確座標藏在 URL、DOM attributes、event properties 或錄影網路 log。
4. 不送手動輸入的完整地址、電話、email、姓名、帳密、token、回饋文字、精確 IP 屬性、任意 URL query/hash、原始 exception stack 或 API response/request body。實作需檢查 SDK 自動送出的 current URL、referrer、campaign、初始屬性、exception、network log、DOM attribute 與錄影 snapshot；拒絕不安全資料，不依賴後台刪除。
5. 自由文字搜尋欄可能被輸入地址、電話等。預設不解除錄影遮蔽。keyword 欄僅在可靠驗證為公開商品/店家名稱或受控詞彙時送出經限制的詞；其他（包括未確認的零結果關鍵字）只送 keyword_length、result_count、is_zero_result、分類，不送原文。若將來想收集更多零結果詞，先討論獨立安全方案，而非打開任意文字錄影。
6. PostHog replay：maskAllInputs=true、預設遮蔽文字，明確阻擋敏感區域；關閉 console、network body/header/URL 捕捉（必要時使用遮蔽函式，測試其當前 SDK 支援）、canvas、檔案上傳內容、其他無關自動抓取。Mask text 不能代替 block sensitive DOM；DOM attributes 也可能含個資。查詢 URL 含不明敏感參數時不啟動 replay。先在測試專案驗證 Network payload 和實際錄影，再開正式抽樣。不得以 ph-no-mask 直接暴露自由文字。
7. Autocapture 採互動元素白名單及文本/屬性遮蔽，忽略地址、回饋、會員及 analytics 同意控制；排除自動重複計數、敏感 URL。GA4 enhanced measurement 應評估關閉表單/站內搜尋及重複 pageview/外連事件，禁止廣告個人化及 signals（除非日後明確核准）。
8. 僅保留分析所需資料，限制後台帳號權限，設置可用的最短合理保留期（建議事件 90 天起步、錄影 14–30 天；依方案支援度確認）。不保證平台免費方案一定支援自訂保留期；若無法符合隱私要求，在啟用前先回報。
9. 所有 debug console 日誌同樣必須使用已清潔 payload；測試使用虛構地址及聯絡資訊。避免無該必要資訊時收集實際位置。

## 7. 免費額度、採樣與效能策略

PostHog 公開免費月額度目前為產品分析 1,000,000 events、web replay 5,000 recordings；其他產品（feature flags、error tracking 等）有獨立額度，須在啟用時依官方最新 pricing 核對。GA4 標準版不代表無任何產品限制，若日後有外部 BigQuery/export 等新功能或成本，另立需求。

- 必須遵守零新增固定或用量費用；使用不綁付款方式的免費方案，若既有帳號有付費設定，確認各產品預算/上限皆為 $0 且無自動升級或超額收費。Free plan 用完額度可能丟棄資料，應明確接受不能保證完整留存。
- 不自行繞過計量或跨帳號規避免費限制；若高流量超出免費額度，先降低採樣或關閉高頻功能。
- PostHog 每月估算 = sessions × 每 session 完整事件數（含 autocapture、pageviews、web vitals、狂點、熱點及其他 SDK 計量事件）× P 採樣率；replays = 符合錄影同意條件的 sessions × P replay 採樣率（兩種取樣不得混為一談）。
- 建議先留 20% 安全空間：每月 ≤ 800,000 事件、≤ 4,000 recordings，實測 3–7 日後以實際 session/事件量重估。估算不是硬限制，最終以供應商的計量/方案控制為準。
- 例：每日 3,000 次 session、每次 15 筆，30 天約 135 萬筆；若 PostHog 60% 取樣，約 81 萬筆仍略高於預算；應再調低取樣或關閉冗餘 autocapture。5% replay 若所有 session 都同意，約 4,500 段，需再調低。這是估算，非目前 FRT 流量。
- 降量順序：先減少重複與無意義 autocapture → 降 replay 抽樣/關閉 → 降曝光及熱點等非核心訊號 → 按整段 session 一致降低 PostHog 核心漏斗採樣。核心漏斗的前後兩端必須用相同樣本。GA4 保留全量「符合分析同意」的核心流量與重要事件，不用 PostHog 樣本代表全部使用者。
- 錯誤事件依安全原因與請求/時間窗去重或限流；不捕捉分析 SDK 自己的失敗，不產生無限循環。
- 並行、延後且非阻塞載入 SDK；優先正常網站載入及定位。未啟用或 Debug 模式不載入第三方 SDK。隊列僅有限記憶體與時效，滿/過期可捨棄；不以長期本地儲存私密資訊補送。確認頁面離開可用的 SDK 可靠傳輸選項，不手寫無限重傳。
- 使用者不需要為分析增加 Cloudflare Workers / SB / R2 / HF 資料傳輸；不可把高頻行為送回商品分片或爬蟲資料庫。
- 監控分析用量與告警（80%、100%）；每月定期核對儀表板，將採樣與產品配額更新記錄在規格或部署設定。不需增加專用排程或伺服器。

## 8. 儀表板與指標

初始建議六組報表（在供應商後台建立，無須做自己的管理站）：

| 報表 | 主要資訊 / 切分 |
|---|---|
| 流量大盤（GA4） | DAU/WAU/MAU、sessions、新/回訪、來源/媒介、SEO、裝置、瀏覽器、縣市/大致區域、日期/小時；人口統計不強制開啟 Google Signals |
| 使用者漏斗（PostHog） | session_started → location_started → location_searched(success=true) → data_load_completed(success=true) → section_viewed/keyword_searched/filter_applied → deal_clicked → outbound_clicked。auto_saved 回訪與首次手動定位分支分開；轉換窗先採同 session，另看 7 日回訪；同一 session 先後順序與去重 |
| 功能使用（PostHog） | 分頁 unique sessions、每 session 使用率、可見停留中位數/P90、排序使用率、篩選折疊/開啟、複製成功率、翻頁、群組展開、價格歷史 |
| 商品偏好（PostHog） | 公開商品/店家曝光、點擊、CTR、折扣 band、順位、搜尋零結果率、優惠類別、模糊區域。樣本不足與 keyword 隱私遮蔽須標示 |
| 體驗與異常（PostHog） | 定位、資料載入、搜尋耗時 P50/P75/P95；依 method/browser/device 分組，權限拒絕、逾時、回退率、Web Vitals(LCP/INP/CLS)、Rage Click、Heatmap、可用的抽樣 Replay |
| 留存與改版（PostHog） | 以首次符合定義的有效訪問為 cohort，D1/D7/D30 回訪（或有效查詢事件），新舊使用者分開；分頁、來源、地區、裝置、版本比較；未來 A/B 測試需穩定隨機分組、曝光事件、樣本量與 guardrail，不在本次啟用實驗 |

轉換率分母要清楚（session vs user）；依資料同意與抽樣範圍標示，直接流量可能含來源遺失；GA4 和 PostHog 計量因時區、同意、SDK 與抽樣不同，無須強求完全相同。報表時區統一 Asia/Taipei。以台灣時間看早餐/午餐/晚餐時段，避免將區域座標當實際住家地址。

可定義初始營運指標：定位成功率（成功終態 / 有結果的定位意圖，取消與未回應另列）、資料載入成功率（成功 / 已結束有效請求）、關鍵字零結果率（已知精確 count=0 / 已知精確 count 的有效查詢）、導流率（至少有一次 outbound_clicked 的 session / 具備成功資料載入的 session）。成功指標不能被尚未完成、失敗、取消或過期請求誤分類。

## 9. 實作與驗收流程（待核准，不在這次文件提交執行）

### Phase 1｜基礎與 Debug
- 根據最新 MAIN 再核對所有實際 UI 及 request lifecycle，使用單一 schema/transport。
- 建置公開設定、Provider adapter、host gate、consent、error isolation、cache bust；無 ID/無同意全站照常運作。
- 接入完整事件語意，先 Debug 模式開發，實際資料仍走既有 CF client。

### Phase 2｜測試資料與真實瀏覽器驗證
- 使用 .env.example 複製為 .env，ANALYTICS_DEBUG=true；依現有純前端路徑建置，使用 localhost 靜態伺服器打開（不可當 file://）。開 DevTools Console/Network，逐一操作下列情境。
- 測試版 GA4/PostHog 獨立 project 或 measurement ID；非 Debug 的 SDK 網路發送需另外在明確測試環境驗證。正式 ID 不可用於本機測試。
- 檢查所有自動事件、payload、SDK 錄影、頁面實際操作是否符合規格；不要僅以 console success 判定正式已送達。

| 驗收情境 | 預期 |
|---|---|
| 首訪／拒絕／啟用／撤回 | 拒絕前無第三方分析請求及錄影；同意後才能初始化；撤回立即停止，不影響網站 |
| 取得目前位置（成功/拒絕/逾時/取消） | 一筆開始與一個正確終態、耗時；精確座標及原始錯誤文字不出現 |
| 手動地址成功/不存在/多選候選/失敗 | 查詢及 UI 不變；僅輸出代碼與二位座標，不錄地址；候選等待不誤計失敗 |
| 記住位置恢復／半徑變更至 5km | method 正確；不改既有儲存與半徑設定、不用 analytics 查詢位置 |
| 搜尋輸入、中文組字、快速改字、Enter | 1 秒停輸或 Enter 才形成統計事件，舊結果不覆蓋，原搜尋延遲不變 |
| 搜尋零筆、unknown count、異常 | 真正 0 才記零結果；unknown 排除零結果分母；過期請求不當錯誤 |
| 四卡、篩選、排序、多欄開關、清除 | 事件無雙發；active_filters 為最終已套用狀態且不含自由文字 |
| 切分頁、背景/回前景、BFCache、關閉 | section 過渡和時間/深度合理，不重算背景或連續 unload |
| 檢視商品、快捲、重繪、翻頁、群組展開 | 真實曝光才記錄，採樣、去重、順位與商品身份對得上 |
| 商品店家及外連（左鍵/中鍵/觸控）、價格歷史 | 事件正確、導向不等待，外連只保留核准域名；不可宣稱成交 |
| 複製表格有資料/無資料/失敗 | 列數、成功狀態符合實際剪貼簿結果；不收表格全文 |
| 頂部更新／全部商品搜尋 | 各一次正確 action、更新頁面後仍能正常操作 |
| 網路、定位、執行錯誤及 SDK 掛掉 | 原網站可操作、錯誤有安全代碼、沒有無限重發、GA4 與 PostHog 互不拖累 |
| 拒絕錄影但同意統計／同意抽樣錄影 | 尊重各開關；重播不含輸入、地址、回饋、網路內容或敏感屬性 |
| Debug / 缺 ID / 無效 HOST / 預覽 / GH 鏡像 | 不送任何正式事件；設定只在核准環境生效 |
| 未來 identify/reset 測試 | 使用虛構 opaque ID，不傳身份資料，重置後新 session 不關聯舊會員 |
| 行動版、Safari、LINE 內嵌情境、Chrome | 原定位/搜尋/排序/複製/外連/價格歷史與載入同意畫面無回歸；隱私選項可操作 |
| 建置與部署回歸 | 生成資產與快取版本正確；正式網站前端可單獨部署，不爬資料、不重新切片、不修改 DB |

### Phase 3｜正式設定與驗證
- 確認 GA4 property、web stream、PostHog project region、免費帳號和用量控制。
- 關閉 GA4 重複 enhanced measurement（尤其站内搜尋/外連/表單）及不必要廣告訊號；PostHog 關閉未通過隱私驗收之自動捕捉，配置 replay sample / masking / web vitals / heatmap。
- 設定 GA4 自訂維度/事件、PostHog 漏斗/留存/分析面板；匯總圖上的資料口徑清楚。
- 正式部署前實際通過受影響測試；經既定 pages.yml 純前端 workflow_dispatch，source_run_id 留空（前端部署），禁止觸發 crawler/DB/data deploy。
- 驗證正式 request 及日誌、GA4 Realtime/DebugView（獨立測試環境驗證 DebugView）、PostHog 活動事件/實際 Replay；回報版本、Commit SHA、具體測試結果以及尚待觀察項目。
- 預設未啟用錄影，完成資料外洩檢查並經使用者確認再啟用。數日後依真實用量重設取樣；未達資料量不宣稱報表已能證明結論。

### 回滾
- ANALYTICS_ENABLED=false 後重新執行純前端部署即可停用新收集；若某 provider 故障，可僅移除該公開 ID 或關閉該 adapter。
- 回滾不影響分片、爬蟲、資料庫或網站原功能；必要時 revert analytics 專用 commit。
- 停用不等於刪除既存供應商分析資料，刪除或保留依既有政策另行處理。

## 10. 正式開發前需確認

- 建立 GA4 Measurement ID 與 PostHog Project Token、region；不需提供私人 API key。
- 同意/拒絕及抽樣錄影的呈現方式與使用者告知文案。
- Replay 起始抽樣比例（建議最多 5%，先估算後調整），是否啟用熱點及 autocapture。
- 搜尋字詞是否接受安全白名單策略（尤其零結果字詞不得直接記原文）。
- 主要轉換定義（本版以成功載入、有效商品點擊、外部導流為主，不稱為成交）。
- 不開放新計費服務；正式免費額度及保留期設定確認。

## 11. 官方文件（實作時再核對最新 SDK 與額度）

- PostHog Pricing：https://posthog.com/pricing
- PostHog Billing limits：https://posthog.com/docs/billing/limits-alerts
- PostHog JavaScript SDK：https://posthog.com/docs/libraries/js
- PostHog SPA pageviews：https://posthog.com/tutorials/single-page-app-pageviews
- PostHog Replay privacy：https://posthog.com/docs/session-replay/privacy
- GA4 gtag.js reference：https://developers.google.com/tag-platform/gtagjs/reference
- GA4 collection limits：https://support.google.com/analytics/answer/9267744

## 12. 版本紀錄

- V1.0：彙整 Gemini、ChatGPT 與使用者討論的第一版規格。新增統一追蹤、21 種事件、六組報表、匿名/會員預留、隱私隔離、免費配額/取樣、FRT 靜態部署接入位置及測試驗收。這一版僅提交 Markdown，尚未修改程式或部署。
