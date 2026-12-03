# FoodRadar-TW（FRT／省錢怪獸）

## 正式流程

FR 為共用爬蟲、價格、ABA 與資料編碼核心；FRT 以 config.json 的不可變 SHA 釘選共用核心，並保留全台 1,558 個 UE 探索點、FRT 獨立任務池及網站位置篩選。

- **01 資料爬取與更新**：15 台爬蟲、16 彙整 Raw；DB 00 建池，DB 01–15 處理店家價格、歷史及上下架，DB 16 合併後直接編碼 SQL 資料，發布 Supabase，保存增量 State。工作機內部 SQLite 僅供計算，不建立網站用 SQLite。
- **02 網站部署**：驗證 SB 已啟用的批次，建立靜態網站及資源版本。GitHub Pages 測試站與 Cloudflare Pages 正式站共用 SQL API。無 HF 網站 DB、無瀏覽器 SQLite WASM。
- **03 清理**：保留目前 State、60 天 Raw；確認兩站均切換 SB 且批次一致，才刪除 HF 舊網站 DB 與過期檔案。不自動重寫 HF Git 歷史。

## 資料來源

- HF hub-google/Foodradar-TW：Raw 與增量 State。
- Supabase：frt_catalog schema 內的 FRT_ 資料表及批次指標；所有商品查詢、篩選、排序於伺服器完成，瀏覽器只取得結果。
- 以 GitHub OIDC 驗證發布者，資料表不向 anon/authenticated 開放。新批次先分區匯入、驗證，再切換指標；失敗不得替換舊批次。
- GitHub Pages：https://fafagoback.github.io/FoodRadar-TW/
- Cloudflare Pages：https://discount.monsterport.com/ （release 分支）

## 驗收

完整資料筆數、區塊 SHA、六地理範圍、商品 API 結果及更新冪等性須驗證；feature 分支的 validation workflow 只供切換前測試，不屬於正式排程。不可在驗證失敗或 SB 空間不足時切換正式資料來源。
