# FRT Analytics canonical 指標（V3，查詢範本）

PostHog [儀表板](https://us.posthog.com/project/838931/dashboard/2553119) 已建立；`analytics-posthog-reports.json` 為 API 讀回的報表定義。GA4 查詢：`analytics-ga4-reports.json`；GA4 Admin API dry-run：`analytics_ga4_setup.py`。

目前 PostHog 未收到 FRT 正式事件，以下 custom HogQL 為依照程式 schema 的待驗證範本，不是已跑出實際數據的報表。正式接收資料後須校驗 JSON array、時間欄、SDK person mapping、dashboard filters 與 sample_version，再建立 SQL insight；不得拿 Native SDK 漏斗冒充同 canonical session 漏斗。所有比例分母為零顯示 null；時間以 Asia/Taipei；抽樣更動需依 sample_version 分層。

## 北極星：WVU
```sql
SELECT toStartOfWeek(toTimeZone(timestamp,'Asia/Taipei'),1) AS week,
       properties.sample_version AS sample_version,
       uniqExact(properties.analytics_visitor_id) AS wvu
FROM events
WHERE {filters} AND properties.product='frt' AND properties.environment='production'
  AND event='value_reached' AND properties.analytics_visitor_id IS NOT NULL
GROUP BY week, sample_version ORDER BY week LIMIT 1000
```

## 營運完整性：定位及載入 request
```sql
SELECT kind, sample_version, countIf(started=1) AS started,
       countIf(started=1 AND completed=1 AND ok=1 AND cancelled=0) AS successful,
       countIf(started=1 AND completed=1 AND ok=0 AND cancelled=0) AS failed,
       countIf(started=1 AND cancelled=1) AS cancelled,
       countIf(started=1 AND completed=0 AND cancelled=0) AS unknown,
       successful / nullIf(started,0) AS success_rate
FROM (
 SELECT if(event IN ('location_started','location_searched','location_cancelled'),'location','data') AS kind,
        properties.sample_version AS sample_version, properties.request_id AS request_id,
        max(event IN ('location_started','data_load_started')) AS started,
        max(event IN ('location_searched','data_load_completed')) AS completed,
        max(event IN ('location_searched','data_load_completed') AND properties.success=true) AS ok,
        max(event='location_cancelled' OR properties.status='cancelled') AS cancelled
 FROM events WHERE {filters} AND properties.product='frt' AND properties.environment='production'
 AND properties.request_id IS NOT NULL AND event IN ('location_started','location_searched','location_cancelled','data_load_started','data_load_completed')
 GROUP BY kind,sample_version,request_id
) GROUP BY kind,sample_version LIMIT 1000
```

## 零結果比例、遮蔽比例
```sql
SELECT properties.sample_version AS sample_version,
       uniqExactIf(properties.query_id, properties.result_count_status='known') AS known,
       uniqExactIf(properties.query_id, properties.result_count_status='known' AND properties.result_count=0) AS zero_results,
       uniqExactIf(properties.query_id, properties.is_redacted=true) AS redacted,
       uniqExact(properties.query_id) AS observed,
       zero_results / nullIf(known,0) AS zero_result_rate,
       redacted / nullIf(observed,0) AS redacted_rate
FROM events WHERE {filters} AND properties.product='frt' AND properties.environment='production' AND event='keyword_searched'
GROUP BY sample_version LIMIT 1000
```

## 導流率（有效 session 分母）
```sql
SELECT sample_version,countIf(value=1) AS value_sessions,
       countIf(value=1 AND outbound=1) AS outbound_sessions,
       outbound_sessions / nullIf(value_sessions,0) AS outbound_rate
FROM (
 SELECT properties.sample_version AS sample_version, properties.analytics_session_id AS sid,
        max(event='value_reached') AS value,max(event='outbound_clicked') AS outbound
 FROM events WHERE {filters} AND properties.product='frt' AND properties.environment='production'
 AND properties.analytics_session_id IS NOT NULL AND event IN ('value_reached','outbound_clicked')
 GROUP BY sample_version,sid
) GROUP BY sample_version LIMIT 1000
```

## 資料品質（重複、缺 ID 及事件版本）
```sql
SELECT event,properties.event_schema_version AS schema_version,properties.sample_version AS sample_version,
 count() AS rows,uniqExactIf(properties.event_id,properties.event_id IS NOT NULL) AS unique_event_ids,
 countIf(properties.event_id IS NULL) AS missing_event_id,
 countIf(properties.analytics_session_id IS NULL) AS missing_session_id,
 rows-missing_event_id-unique_event_ids AS duplicate_rows
FROM events WHERE {filters} AND properties.product='frt' AND properties.environment='production'
GROUP BY event,schema_version,sample_version LIMIT 1000
```

## 其餘報表精確口徑
- 同 session 漏斗：以 canonical session ID 分組，順序取每步首次有效 timestamp；每一步只接受前一步時間之後的有效事件。定位和載入需 success=true。按 auto_saved 與手動定位切分。
- 曝光 CTR：展開 deal_impression.items，每個 impression_id 唯一，與 deal_clicked.impression_id 交集；僅分母內才計入嚴格 CTR。按 sample_version、折扣 band、商品及店家分組；不能用曝光批次取代曝光數。
- 停留：依 interval_id 去重後合計 session 各 panel 的可見與活躍時間，P50/P75/P90；section_exited 單獨按 interval 計算，不加總兩種來源。
- 留存：以 canonical visitor 的首次 value_reached 台灣日期為 day 0，觀察滿 1/7/30 日者為分母；每位 visitor 單日去重。Native 留存為 SDK person 近似報表。
- 實驗：以 experiment/version/variant 分組，曝光過的 canonical visitor 為分母；分組數、曝光數、首次價值、導流及錯誤率需同一實驗觀察窗；無正式實驗不輸出勝率。
- 免費用量：PostHog 供應商 billing 為準，不能用部分事件趨勢取代帳務；免費事件 100 萬、錄影 5 千，80% 起評估降低抽樣；無付款方式。尚未配置外部告警。
