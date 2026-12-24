# Reproducing the public generation identity without the native files

Pinned reference: `7512e7fd361087d63df2ebf4eab646a5e35d880f`. The path under test is `build_native(static=True, direct_static=True)`, the unchanged `project.mjs --static-only`, then `build_from_native`. This note concerns compatibility with that producer only.

## Why identical catalog results alone cannot pass

`frt/cf-static/build_shards.py` uses `<batch>_<first 16 hex chars of native.sha256>` as the public generation directory. The complete 64-character native identity also appears in both `data/latest.json` and the compressed public manifest. It is **not** the SHA of the final cells or the verified State. A different generation changes URLs/cache identity even when all products decode the same. Supplying the Python SHA to Rust would be a circular test: production-equivalent parity must generate it independently.

The prototype's default engine instead reconstructs **exact** bytes for the legacy hash sinks from the verified State/plan/roster. A whole native directory is neither an input nor an output. For diagnosis, `--identity-audit <new-file>` emits table descriptors; compare them *after* the candidate exits to the Python Golden's `work/native/manifest.json`. The audit file is outside the public tree.

## Eight legacy tables: source, ordering and stream contents

| Native table (hash order) | Source and exact row/payload dependency |
|---|---|
| `dictionary` | Lexicographic key order. Direct MessagePack values of `__batch_keys`, `__crawl_batches`, sorted `__metadata` pairs, `__tokens` with original field insertion order, `category:%06d` / `product_name:%06d` segments of 2,048, and `shared_descs`. In the pinned **static** path the old cross-chunk collection loop is skipped and the wire list is empty; the State's global description dictionary still exists. The Rust chunk builder borrows global description IDs, then produces precisely the legacy local wire codes. |
| `history_chunks` | Morton-ordered eligible stores with history on at least one retained product; groups of 256 such stores, ID starting at 1. SKU UUID ordinal, public category/name/original ordinal, sorted seven-field price variants and globally indexed little-endian batch masks are distinct orderings. The chunk encodes ordered ordinals/offsets, mask dictionary, menu codes, typed sparse/binary columns, exception arrays and raw variants. The old menu sentinels and compact prices cannot be recovered by guessing from decoded public prices. |
| `relational_frontend_index` | Lexicographic key order of packed bytes, not numeric store order of `sql-deal:<sid>`. Includes delivery point blocks (16 points, delta-varint numeric member IDs), directory + roster source, geo arrays/manifest, store headers (128 per block), and per-deal cards. Header coordinates refer to the legacy *shop/history chunk indexes*, not geographic cell IDs. All stores enter the geo/header inventory, even inactive stores and stores without coordinates. Retained products in a no-coordinate store still contribute to native search counts, though they are not published as CF items. |
| `relational_meta` | Keys sorted. Each value is itself a **string containing Python's default-spaced, sorted JSON**, then encoded inside the outer compact JSONL object. Includes `original_bytes` = the size of the verified *compressed* stores pack, full inventory counts/definitions, searchable counts (not public-only), native frontend payload bytes, chunk counts, source/codec metadata. Recompressing an otherwise identical State can legitimately change generation. |
| `relational_prices` | Global remapped price IDs in numeric order, row columns `id,original_cents,effective_cents,quantity,promotion`. Frequency counts and deterministic first-occurrence tie breaks govern ID mapping, including fallback when no products are eligible. |
| `relational_stores` | Numeric store ID order from sorted canonical store UUIDs. Old UUID byte columns are encoded as the literal backslash-x prefix plus lowercase hexadecimal, not a JSON array or string UUID. Numeric types/nulls retained. |
| `shop_chunks` | In Morton+store-ID order, active stores that have at least one searchable SKU, **including no-coordinate eligible shops**. First 16 shops, then groups of 96; IDs from 1. Within each shop: category token, name token, original index. Exact description-in-chunk table, packed per-store metadata, numeric exceptions, optional/null distinctions, stripped constant columns and typed columns must match. |
| `uuid_chunks` | In this pinned static mode the shared UUID pool is empty, hence **zero rows**. The descriptor still includes the SHA of the empty JSONL stream and of the empty binary stream; the table is never omitted. Item deep links remain real outputs in FRTL, not this table. |

Reference implementations: `frt/sql-serving/native.py:127–236,333–409`, `frt/sql-serving/direct_state.py:292–328`, `src/compact_web_v2.py:_pack_v3_records`, `src/compact_web_v10.py:build_frontend_blocks`, `frt/cf-static/build_shards.py:build_from_native`.

## Ordering, parallelism and memory

1. Each row index is a compact UTF-8 JSON object with Python's recursively sorted keys, no whitespace, and one LF. Five tables (dictionary, history chunks, frontend index, shop chunks, UUID chunks) carry binary payloads. Their index rows contain the cumulative **byte offset and length** in payload order. Integral floats versus integers, MessagePack binary versus array/string, map insertion order inside MessagePack, and null versus an absent optional field can all matter. Native raw MessagePack is **not gzipped**.
2. Workers can compute pool candidates, per-shop inventories, detail columns, history masks and deal rows concurrently. Immutable global IDs are shared. `encode_traced` sends the same product ordinal, raw row, encoded values and verified history to both chunk compatibility and frontend-index summaries. This avoids another full product/quote traversal just to compute the index identity.
3. Feed each table's index row bytes and optional payload bytes to separate, ordinary incremental SHA-256 contexts **in canonical order**. Combine tables in sorted table-name order, feeding ASCII name, one NUL, the 32 raw bytes of the index digest, then (for a binary table) the 32 raw bytes of the payload digest. Neither hex text nor a hash-of-per-store-hashes is interchangeable. A serializer can stream the original bytes to these sinks without writing the original native files. The canonical order imposes ordered assembly, not single-threaded computation of independent stores.
4. The original `search.jsonl` has its own independently recorded bytes/SHA/count, checked by the pinned JS direct-search reader. It is **not** one of the eight identity inputs. `item-links.jsonl` is outside the identity as well. Therefore correct generation doesn't prove either search or deep-link parity: run all-store/all-item decode and frontend journeys in addition to SHA checks. The candidate does not emit either large JSONL.
5. The CPU/RSS cost of recreating these transient encodings in memory counts towards the **Rust end-to-end** time. The largest measured legacy payload/chunk need not be ≤25 MiB: it is never a published CF file. The strict cap applies separately to every actual emitted gzip. Chunk bounds are in stores for these old intermediates, not a provable RAM bound independent of SKU/quote/description skew.

## Independent checks (not production acceptance)

For `edge-cold` in `qa/golden-reference.json`, a direct read of all reference index/payload files, with the recipe above, reproduced `239f88466c9f40ea82cbe1e2b48ec63f8a98f03f68b6ab466f94043cff105b57`. The binary lengths are dictionary 4,154; history 1,890; frontend index 105,421; shop 5,940; UUID 0. Its independent public count is 223 versus **235** native searchable products before the no-coordinate CF exclusion.

An additional 262-store run actually crossed **every** old store grouping boundary. The two independent encoders matched all eight table descriptors, the full generation SHA, all 263 public files including 261 gzip streams, total bytes (130,904), family sizes and maximum file (74,288). There were 1,050 verified products, 3,149 observations, 259 published stores, 1,037 public products and 1,036 links. Native shop chunks: 4 rows/57,383 payload bytes; history: 2 rows/15,612 bytes; frontend index: 372 rows/184,472 bytes. Reproduce in new empty directories (offline after dependency installation):

```sh
P=frt/rust-shard-builder
D=$(mktemp -d)
python3 -B "$P/qa/fixture.py" "$D/fixture" --stores 262 --items 4 --max-items 6 --history 3 --sparse-middle
python3 -B "$P/qa/golden.py" "$D/fixture" "$D/python"
cargo build --manifest-path "$P/Cargo.toml" --locked --release
"$P/target/release/frt-shard-builder" --state "$D/fixture/state" --plan "$D/fixture/plan.json" --roster "$D/fixture/roster.json" --out "$D/rust" --threads 4 --identity-audit "$D/audit.json"
python3 -B "$P/qa/parity.py" "$D/python/out" "$D/rust"
python3 - "$D" <<'PY'
import json, pathlib, sys
r = pathlib.Path(sys.argv[1]); load = lambda p: json.loads(p.read_text())
a = load(r / "audit.json"); oracle = load(r / "python/work/native/manifest.json")
assert len(a["tables"]) == 8 and a["tables"] == oracle["tables"]
assert a["sha256"] == oracle["sha256"] == "ca231289fdb702e804eda70646f0c9f526b8e3c7c905d39ae051888def601bcc"
PY
```

The eight-table replay resolves the former *identity* gap. It does not establish production-sized memory headroom, GitHub Actions performance, or the 3–6 minute full-island target. Consult the measured benchmark before considering integration. No new generation scheme, feature flag, workflow, HF write or deployment is authorized by these tests.
