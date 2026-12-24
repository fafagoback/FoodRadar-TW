/* Canonical V3.0 event registry. */
window.FRT_ANALYTICS_SCHEMA = Object.freeze({
  "visitor_first_observed": {
    "definition": "新建匿名訪客 ID 時一次；不是首次真實訪問",
    "fields": [
      "entry_panel",
      "source_category",
      "identity_status"
    ],
    "ga4": false,
    "version": 1
  },
  "session_started": {
    "definition": "邏輯 session 首次開始（GA4 直接使用原生 session_start，不重複自建）；refresh 不開新 session",
    "fields": [
      "landing_panel",
      "source_category",
      "entry_path",
      "data_generation"
    ],
    "ga4": false,
    "version": 1
  },
  "location_started": {
    "definition": "每次有效定位/地址解析意圖一次；包含自動恢復及有效半徑變更",
    "fields": [
      "request_id",
      "method",
      "radius_km",
      "remember_location"
    ],
    "ga4": false,
    "version": 1
  },
  "location_searched": {
    "definition": "同 request 成功或明確失敗唯一終態；取消另計",
    "fields": [
      "request_id",
      "method",
      "radius_km",
      "location_region",
      "remember_location",
      "success",
      "duration_ms",
      "error_reason"
    ],
    "ga4": true,
    "version": 1
  },
  "data_load_completed": {
    "definition": "同 request 結束；成功、失敗或已取消分開（帶入 `data_generation` 區分資料版本）",
    "fields": [
      "load_type",
      "request_id",
      "duration_ms",
      "success",
      "status",
      "store_count",
      "result_count",
      "data_generation",
      "error_reason"
    ],
    "ga4": true,
    "version": 1
  },
  "section_viewed": {
    "definition": "真正進入或切換有效功能分頁，初次定位畫面也計；同狀態去重",
    "fields": [
      "panel",
      "from_panel"
    ],
    "ga4": false,
    "version": 1
  },
  "section_exited": {
    "definition": "離開分頁/隱藏/關閉時結算單次可見停留區間與最大捲動深度；避免背景灌水",
    "fields": [
      "panel",
      "duration_ms",
      "scroll_depth",
      "exit_reason"
    ],
    "ga4": false,
    "version": 1
  },
  "search_completed": {
    "definition": "有效 query 終態一次，區分 success/empty/error/cancelled/unknown；keyword_searched 為字詞分析子集，不重複作查詢成功計數",
    "fields": [
      "query_id",
      "search_type",
      "status",
      "result_count",
      "result_count_status",
      "duration_ms"
    ],
    "ga4": false,
    "version": 1
  },
  "keyword_searched": {
    "definition": "連續輸入停止 1000ms 或 Enter；與最終有效查詢結果配對；經 PII 過濾器清潔後才送出原文",
    "fields": [
      "query_id",
      "keyword",
      "keyword_length",
      "is_redacted",
      "result_count",
      "is_zero_result",
      "result_count_status",
      "duration_ms"
    ],
    "ga4": false,
    "version": 1
  },
  "filter_applied": {
    "definition": "統計卡、降幅、現省、排序切換/清除，以及其他既有有效篩選；狀態變更後收集",
    "fields": [
      "filter_type",
      "filter_value",
      "active_filters",
      "sort_rules"
    ],
    "ga4": false,
    "version": 1
  },
  "value_reached": {
    "definition": "同一 canonical session 首次成功呈現至少一筆可用優惠結果、且畫面前景可見時一次；不把預載或僅 API 成功算入",
    "fields": [
      "value_type",
      "query_id",
      "time_to_value_ms",
      "data_generation"
    ],
    "ga4": true,
    "version": 1
  },
  "deal_clicked": {
    "definition": "真實點擊商品、店名、價格歷史或導流；同一 click action 去重",
    "fields": [
      "public_store_id",
      "public_item_id",
      "store_name",
      "item_name",
      "discount_rate",
      "discount_band",
      "savings_amount",
      "position_index",
      "search_radius_km",
      "action_name",
      "query_id",
      "impression_id",
      "exposure_eligible",
      "action_id"
    ],
    "ga4": true,
    "version": 1
  },
  "outbound_clicked": {
    "definition": "點擊 Google Maps/外送平台/核准導流；capture phase、支援中鍵、不阻擋",
    "fields": [
      "destination_type",
      "outbound_url",
      "public_store_id",
      "public_item_id",
      "position_index",
      "query_id",
      "action_id",
      "impression_id"
    ],
    "ga4": true,
    "version": 1
  },
  "table_copied": {
    "definition": "按下複製表格並回報剪貼簿操作結果；無資料、讀取中、權限失敗也可區分",
    "fields": [
      "row_count",
      "active_filters",
      "success",
      "error_reason"
    ],
    "ga4": false,
    "version": 1
  },
  "header_action_clicked": {
    "definition": "右上更新資料／全部商品搜尋按鈕真實點擊一次",
    "fields": [
      "action_name"
    ],
    "ga4": false,
    "version": 1
  },
  "app_error_occurred": {
    "definition": "目前有效的使用者請求出現資料/API/執行錯誤；避免預期 abort、重複錯誤與 SDK 自身錯誤風暴",
    "fields": [
      "error_source",
      "error_message",
      "error_reason",
      "request_id"
    ],
    "ga4": true,
    "version": 1
  },
  "session_engagement_measured": {
    "definition": "切頁、隱藏、閒置或低頻間隔結算未送出的可見/活躍增量；interval_id 去重及跨 tab 防重",
    "fields": [
      "panel",
      "visible_duration_ms",
      "active_duration_ms",
      "interval_id",
      "exit_reason"
    ],
    "ga4": false,
    "version": 1
  },
  "deal_impression": {
    "definition": "前景有效商品在 viewport 可見 ≥50% 持續 ≥1秒；同 query-generation 去重並批次合併",
    "fields": [
      "query_id",
      "impression_batch_id",
      "items",
      "row_count"
    ],
    "ga4": false,
    "version": 1
  },
  "location_cancelled": {
    "definition": "主動取消、被新意圖取代或可確認中斷；同 request 唯一終態，未送達標 unknown",
    "fields": [
      "request_id",
      "method",
      "duration_ms",
      "reason"
    ],
    "ga4": false,
    "version": 1
  },
  "data_load_started": {
    "definition": "初次或刷新範圍後實際開始資料讀取",
    "fields": [
      "load_type",
      "request_id"
    ],
    "ga4": false,
    "version": 1
  },
  "search_started": {
    "definition": "每個有效搜尋意圖一次",
    "fields": [
      "query_id",
      "search_type",
      "keyword_length"
    ],
    "ga4": false,
    "version": 1
  },
  "external_browser_clicked": {
    "definition": "iPhone/LINE 內嵌等提示的外部瀏覽器操作",
    "fields": [
      "browser_context",
      "action_name"
    ],
    "ga4": false,
    "version": 1
  },
  "filter_panel_toggled": {
    "definition": "手機篩選區展開/收合",
    "fields": [
      "expanded"
    ],
    "ga4": false,
    "version": 1
  },
  "deal_group_expanded": {
    "definition": "群組店家展開或收合",
    "fields": [
      "expanded",
      "group_count",
      "public_item_id"
    ],
    "ga4": false,
    "version": 1
  },
  "price_history_viewed": {
    "definition": "歷史價格浮層真正顯示（與點擊分開）",
    "fields": [
      "public_item_id",
      "public_store_id",
      "success",
      "duration_ms"
    ],
    "ga4": false,
    "version": 1
  },
  "pagination_changed": {
    "definition": "有效翻頁或跳頁",
    "fields": [
      "from_page",
      "to_page",
      "action_name"
    ],
    "ga4": false,
    "version": 1
  },
  "experiment_exposed": {
    "definition": "具資格實驗訪客真正接觸 variant 首次觸發；assignment 不等同 exposure",
    "fields": [
      "experiment_id",
      "experiment_version",
      "variant",
      "assignment_unit"
    ],
    "ga4": false,
    "version": 1
  },
  "feedback_opened": {
    "definition": "開啟既有意見回饋入口，不收內容",
    "fields": [
      "panel",
      "entry_point"
    ],
    "ga4": false,
    "version": 1
  },
  "web_vital_measured": {
    "definition": "標準 LCP/INP/CLS 生命週期結算；同 navigation 指標 ID 最終值去重",
    "fields": [
      "metric_name",
      "metric_value",
      "metric_id",
      "navigation_type",
      "rating"
    ],
    "ga4": false,
    "version": 1
  },
  "rage_click_detected": {
    "definition": "白名單控制短時間重複點擊；同 episode 去重，不收文字與 DOM 內容",
    "fields": [
      "control_id",
      "click_count",
      "duration_ms"
    ],
    "ga4": false,
    "version": 1
  },
  "experiment_assigned": {
    "definition": "具資格訪客首次穩定分組，真正曝光另計",
    "fields": [
      "experiment_id",
      "experiment_version",
      "variant",
      "assignment_unit"
    ],
    "ga4": false,
    "version": 1
  },
  "heatmap_interaction": {
    "definition": "已驗收的抽樣熱點收集，避免自訂及 SDK 原生重複記錄",
    "fields": [
      "panel",
      "safe_control_id",
      "interaction_type"
    ],
    "ga4": false,
    "version": 1
  }
});
