# FRT 429 離線政策實驗（僅隔離分支）

此實驗絕不呼叫 Uber 或其他上游 API，也沒有正式爬取、HF、DB、網站部署、工作流派發。只有 GitHub Actions checkout 與小型結果 artifact；benchmark 本身以 Python audit hook 禁止 socket、process spawning。沒有任何 production config 的改動。現役 workflow 觸發不符合此 branch。

## 可重現設計

- 15 台虛擬工作機、每台 8 個 producer 容量、每組 3,600 筆獨立工作、3 個 seed；同一個 seed 的工作 ID、assigned worker、RTT 和 retry delay 序列完全固定。
- 4 套 mock：固定 60 秒窗、滑動 60 秒窗、延長懲罰窗（無 header）、錯 header。故意設造的每 60 秒 2,100 次配額與定點 429 是測試資料，**不是 Uber 實測、平台限額估計、或建議設定**。兩個固定工作 ID 的首次回應在所有組都是合成 429。
- 四個 rate 配置 A 原 8→6→4.17、B 4、C 3.5、D 3；各自比較：
  1. legacy_real：直接執行原始 AdaptiveRateLimiter 與 response_retry_after 函數 AST、原始 TieredRatePolicy 類別。真實 wait 只在 mock 的 due 時刻叫用，且 response 回給實際 epoch。未執行 production HTTP client/完整爬蟲。
  2. local_backoff_only：首次用保守等待與逐次降低 cap，不自動提速；每機仍獨立，因此故意不符合 mock 的共享 scope；用於定位政策因素。
  3. shared_known_cap：相同保守政策，另以 mock 明示配額和保留量對整池一致限額、共享冷卻。這裡的 scope 是人工指定，不能套到未獲授權的 API。
- 發送與回應是獨立 event；首次 429 response 被處理之後禁止新的相關 admission，已在途 response 不等同重送。固定 window 和 sliding 在 boundary 不同，直接單元測試證明；另外驗證延長懲罰、HTTP 429 和 app429、HTTP-date/秒數/缺失/壞 header、401/403 完全停止、40 次成功不消除舊限流。
- 144 組結果，完整欄位寫 CSV，摘要提供三次平均。原始 benchmark 比較所有工作完成比例、重試數、兩類429、前一個限流回應後新發送數、各 60 秒窗口峰值、有效吞吐、合成完成時間、在途峰值、唯一成功工作數。工作機累計冷卻不是 wall time，suite RSS 也不代表正式爬蟲 RAM。

只有合成 mock policy 的合約通過才代表測試成功，**不能據此判斷真實 Uber 429 何時重算或何種速度能避免平台限流**。真實 endpoint 必須依其適用的官方授權、配額與明示限制，且被動檢視自然既有流量 header，不主動找隱藏限額。

## 本地執行（不需套件安裝、沒有上游連線）

```sh
python3 -I -B frt/rate-limit-lab/benchmark.py --output rate-limit-lab-output
```
