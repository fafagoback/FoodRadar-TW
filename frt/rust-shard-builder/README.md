# DB16：已驗證 State → CF 靜態地理分片（隔離 Rust 原型）

**不是正式發布工具。** 基線為 FoodRadar-TW `7512e7fd361087d63df2ebf4eab646a5e35d880f`。不呼叫爬蟲、HF、發佈、清理，不變更既有工作流程或前端。禁止將本實驗輸出直接當作正式成品。

## 使用與重現

以 repo 根目錄執行。需要 Linux、Python 3.11（本機開發另外驗證 3.12）、Node 22、和 Rust/Cargo。Python 依 repo requirements.txt 安裝，另裝 psutil；使用 `npm ci --ignore-scripts --prefix frt/sql-serving/reader-core` 安裝原 JS lockfile。Rust `Cargo.lock` 固定，system zlib 是 gzip codec。

```sh
Q=frt/rust-shard-builder/qa
C=frt/rust-shard-builder
D=$(mktemp -d)
python3 -B "$Q/fixture.py" "$D/input" --prepared --sparse-middle --journey
python3 -B "$Q/golden.py" "$D/input" "$D/python"
cargo build --release --locked --manifest-path "$C/Cargo.toml"
"$C/target/release/frt-shard-builder" \
  --state "$D/input/state" --plan "$D/input/plan.json" --roster "$D/input/roster.json" \
  --repo-root "$PWD" --out "$D/rust" --tmp "$D/scratch" --threads 4 \
  --identity-audit "$D/eight-tables.json"
python3 -B "$Q/parity.py" "$D/python/out" "$D/rust"
node "$Q/client-parity.mjs" "$D/python/out" "$D/rust"
```

`--state` 含 `stores.pack.zst`、`stores.index.json.zst`、`verified.json.zst`；plan 提供已驗證的批次語境（23h scoped），roster 提供既有外送覆蓋資料。輸出目錄必須不存在。`--identity-audit` 選填，寫本機八表 digest 診斷，不參與成品。CLI **不接受** Python Golden SHA 或預打包搜尋、商品、連結、歷史資料。

要重現同機完整比較，先 `cargo fetch --locked --manifest-path frt/rust-shard-builder/Cargo.toml`，再 `bash frt/rust-shard-builder/qa/run-bench.sh /絕對路徑/尚未存在的目錄`。記錄 cold Python、真正 DB16 worker sidecar Python、獨立 Rust；相同 CPU affinity 逐個執行，不同輪改變先後順序。詳細 fixture 與資料邊界見 [qa/FIXTURES.md](qa/FIXTURES.md)。QA 只使用合成資料；壓力切割夾具不能用作正式速度預測。

## 實作與限制

- `source.rs`：驗證 index 與每店 frame、以 bounded batch 建立全站共用字典與穩定價錢 ID。商品先由 canonical UUID 排序，再按全站類別/品名 token 排序。已下架商品不會由舊歷史重新出現。
- `products.rs`：還原 36／37 欄商品、優惠卡、觀測時間遮罩及 item/section/subsection；`writer.rs` 寫 cell、FRTL 二進位、256 history buckets。使用同一 4-worker Rayon pool；gzip level 9、mtime 0；嚴格小於 26,214,400 bytes。
- `legacy_*.rs`：對八張舊 native 表在記憶體中串流做相同的 MessagePack、JSONL offsets 與 checksum，因此 generation 真正由資料算出，不讀 Python 中介或 oracle。原 12M 商品的 search.jsonl／item-links.jsonl 不建立。原生身分並非單純的 State hash，所以仍有重算成本。
- `project-metadata.mjs`：使用同一份 reader-core、seed_mesh 與 Node ICU 排序；對 project.mjs 源碼 SHA、排名程式段設防漂移保護。只接收店家、時間與外送 metadata，不讓 SQL 搜尋熱點偷偷回到 JS。
- 正式輸出必須與 Python 逐檔相等。驗收包含現用前端、全輸出 byte identity、總量、分項、最大 gzip、重複產出，以及真實 >25 MiB 的切割壓測。測試不會發送任何外部商品連結。
- 峰值不是固定常數：全域字串池／索引、4 店 frame、最大單格、最多 2 個等待壓縮的 cell、部分 deal/index payloads 和至多 4 個 history 桶都需 RAM。分桶 scratch 與 RSS/CPU 一起量測；不可從小型樣本斷言 300M 筆一定不 OOM 或 3–6 分鐘。
- 無 feature flag、無整合正式 release.py、無遠端 State 讀寫；待人員檢視同機結果後再決定。
