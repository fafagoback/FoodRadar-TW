# FRT Analytics V3.0 實作狀態（2026-12-24）
規格：[FRT_ANALYTICS.md](FRT_ANALYTICS.md)。這是開發中的程式提交，不是分期上線或 V3 驗收報告。正式收集一律禁止（overlay 僅允許 enabled+debug），既有資料及網站流程不變。

## 目前程式
- 32 個事件 registry、集中 API、兩家 adapter 初稿、識別與 session、host / opt-out / debug 閘門、採樣、清潔資料、有限記憶體佇列。
- 定位開始/結果/取消、資料載入、列表搜尋與結果、卡片及篩選、頁面、可見性與曝光、點擊、導流、剪貼簿、回饋入口、錯誤、實驗分組/曝光介面。
- FRT-only 建置 overlay、about 隱私與退出、靜態 assets cache bust、Actions 公開配置。
- MONSTERPORT 統一分析識別使用 product=frt；正式 GA4 與 PostHog 應使用共用專案下的正確資料來源設定，而非擅自建立新計費專案。

## 已執行的檢查
- node --test frt/tests/analytics.test.cjs：5 項通過。
- Python compile、JS syntax 檢查通過。
- 從 GitHub 讀取固定 FR web/core SHA 的原始文字檔，以本機 fixture 代替 fetch，實際執行 FRT overlay 及 finalize，通過。非完整 Actions npm build 或 live smoke test。
- 本機 Chromium 啟動失敗（/usr/lib/chromium/chromium 不存在），未通過完整瀏覽器驗收。

## 正式啟用前必須完成，不得宣稱已交付
- 逐一核驗 32 事件觸發與 typed/enum/schema 完整性、查詢終態/取消與 delayed count、曝光/CTR 多分頁、可見/跨 tab 時間、Web Vitals、SDK payload、真實錄影遮蔽與配額、A/B 結果與 fixture。
- 目前禁止 Replay；熱點為安全控制 ID 的自訂事件初稿，未驗收 SDK 原生診斷。會員與實驗介面尚須測試。
- GA4/PostHog 官方 SDK 行為及免費限額、設定/報表、報表字典與可攜查詢、供應商後台權限與實際事件送達尚未核驗。
- 禁止在上述完成前解除 analytics_overlay.py 正式啟用閘門；禁止手動注入正式事件或部署。完成後才依 V3.0 的純前端部署及驗收流程正式上線。
