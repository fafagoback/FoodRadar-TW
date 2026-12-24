# Offline Golden Oracle (pinned baseline)

Base: `fafagoback/FoodRadar-TW@7512e7fd361087d63df2ebf4eab646a5e35d880f`. Run commands from the repository root in fresh directories. No real data, remote HTTP, HF access, crawlers, workflow dispatch, deployment or release receipt are involved. Install the repo's pinned dependencies first. The JS projection uses the same node, ICU and `project.mjs` on both sides. This is a deterministic synthetic integration suite, **not a production measurement**.

```sh
(cd frt/sql-serving/reader-core && npm ci --ignore-scripts --no-audit --no-fund)
Q=frt/rust-shard-builder/qa
# Choose a fresh workspace on a filesystem with >4 GiB free for DB16 to build its optional row-cache.
D=$(mktemp -d)
python3 -B "$Q/fixture.py" "$D/edge" --journey --prepared --sparse-middle
python3 -B "$Q/golden.py" "$D/edge" "$D/edge-cold"
python3 -B "$Q/golden.py" "$D/edge" "$D/edge-prepared" --mode prepared
cmp "$D"/edge-{cold,prepared}/sha256.json
python3 -B "$Q/fixture.py" "$D/mid" --prepared --sparse-middle --stores 72 --items 80 --max-items 768 --history 24
python3 -B "$Q/golden.py" "$D/mid" "$D/mid-cold"
python3 -B "$Q/golden.py" "$D/mid" "$D/mid-prepared" --mode prepared
cmp "$D"/mid-{cold,prepared}/sha256.json
# HIGH-ENTROPY split stress (description padding is synthetic and is not a realistic speed/memory profile)
python3 -B "$Q/fixture.py" "$D/high" --sparse-middle --stores 32 --items 12 --max-items 24 --history 3 --entropy 205000
python3 -B "$Q/golden.py" "$D/high" "$D/high-cold"
```

- The two fixture views hold identical copies (hardlinks) of `stores.pack.zst`, `stores.index.json.zst`, `verified.json.zst`. Optional `prepared-state/` includes the original worker `prepare_shop` + DB16 row-cache artifacts; the ordinary `state/` view has only the three required input files. Proof of actual fast-path use is `prepared_stores`, `row_cached_stores`, and 0 raw frame decodes; low disk space can legitimately disable the row-cache.
- Generation uses a fixed clock (2026-12-24 06:05 UTC+8), fixed UUIDv5 identifiers, real schema rows seeded with `compute_store`, and per-store retention/real DB16 verification. Cutoff minus 1s quotes are discarded; exact-cutoff quotes survive and are checked by the independent output oracle. Scoped store at exactly 23h is searchable, +1s is not. A removed SKU retains history in State but is excluded from public cells, histories and links; public ordinals are newly assigned after filtering and sorting, so they need not have holes. Sold-out means *no verified price*, not necessarily unsearchable. Also covers missing coordinates/inactive/non-equivalent product links, common tokens across cells, BOGO, seven-day price drops, local/shared descriptions, Chinese/numeric/emoji strings, and high-density cells.
- `--journey` enables synthetic Uber URL **strings** and far/local membership across three real scan points (100074/100094/100095). Use centroid in `expect.json` to check real frontend navigation and item deep links without navigating externally. This is test data, not evidence of delivery coverage.
- `golden.py` runs real `build_native(static=True,direct_static=True)`, unmodified `project.mjs --static-only` with lockfile dependencies installed, then real `build_from_native` at production gzip/size defaults. It does **not** call top-level `release()` which has remote side effects. Each run includes the static projection. `work/native` and `work/projection` are preserved solely for postmortem/oracle use. **Do not** use generated Python search, links, detail, history or native manifest output as candidate evidence of a Rust State encoder.
- `golden.json` reports unrounded stage/CPU timings, Python RSS and largest completed child RSS (not simultaneous tree RSS); these include offline State+native+projection+shards, exclude dependency installation, fixture creation, hash/oracle tests and official State upload. Logical retained intermediate bytes are not disk high-water; do not call them peak scratch. `sha256.json` covers every output path including empty history buckets, `_headers`, latest and manifest.
- Independent business oracle `golden.verify_business(fixture,out)` can be called on candidate and reference independently. Joins deterministic unique-per-store product names/UUIDs to original State; decompresses history bit masks, checks six quote fields and exact batch/time for each visible SKU, verifies all three UUIDs per FRTL link and checks missing links. Full cross-engine tests must additionally validate every field, JS order, layout, manifest hashes and size.
- Rebuilt the journey fixture from scratch with `PYTHONHASHSEED=53`: three core State files, plan, roster, expectations and 263 published file hashes identical to the first construction. Synthetic worker sidecars are optional and authentic; no scheduled production run was reproduced.

## Pinned measurements / hard-size gate

See `qa/golden-reference.json` (generated measured results, not expectations fabricated from timing goals). Each baseline uses Python 3.12 and Node 24 here. Several agents were building concurrently; compare paired, CPU-affined reruns rather than these pilot times for a speed claim.

| profile | State stores / products / observations | Published stores / products / decoded observations | Cells / links / histories / manifest (B) | Largest file / whole tree (B) |
|---|---|---|---|---|
| journey | 12 / 260 / 2,599 | 9 / 223 / 2,230 | 4,035 / 3,748 / 6,725 / 65,418 | 65,418 / 80,288 |
| medium | 72 / 6,448 / 154,751 | 69 / 6,207 / 148,968 | 38,579 / 96,411 / 26,329 / 68,006 | 96,411 / 229,687 |
| real 25 MiB | 32 / 396 / 1,187 | 29 / 359 / 1,077 | 37,276,658 / 6,065 / 8,180 / 66,219 | 16,152,383 / 37,357,484 |

Split stress runs at the **real 26,214,400-byte ceiling**, not a lowered mock threshold. `625_3037` (26 stores/311 products) produces `q1` (25 stores, two multipart files) and `q3` (one store/11 products). No file equals or exceeds 25 MiB. Five cell files total across three primary cells. This stresses cell splitting, not a 25 MiB history or links file; reference repo also has forced-low-cap split/fatal tests for other classes. Production is not modified to fit the fixture.
