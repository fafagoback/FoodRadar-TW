"""DB16: validate committed store frames and build State directly, without SQLite."""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
from contextlib import nullcontext
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "src/fr_db")]
import msgpack
import zstandard as zstd
from compact_checkpoint import KINDS, OMITTED
from db_16 import artifact_registry
from db_task_pool import DBTaskPool
from db_failure_policy import terminal_counts, terminal_registry, build_fallback, FALLBACK_ARTIFACT
from pool_identity import identity
from price_retention import retention_cutoff
from release_policy import require_failure_budget
from state_pack import FORMAT, load_shop

FIELDS = ("product_name", "category", "description")
TW = timezone(timedelta(hours=8))
DOWNLOAD_WORKERS = 15
# Large-shop JSON parsing is CPU/RAM-bound; don't run fifteen decoders on four cores.
VALIDATION_WORKERS = min(4, max(1, os.cpu_count() or 1))
# Keep comfortable disk headroom while writing optional local row-cache for release.py.
ROW_CACHE_RESERVE = 4 * 1024**3
ROW_CACHE_FORMAT = "frt-db16-row-cache-v1"


def validate_shop(sid, shop):
    store, products, quotes = shop
    if store["store_uuid"] != sid:
        raise ValueError("Cross-store header")
    ids = set()
    sc = set(store) - {"store_uuid", "state_hash"}
    pc = set()
    tokens = {k: set() for k in FIELDS}
    parsed_catalogs = []
    for product in products:
        pid = product["product_uuid"]
        if not pid or pid in ids or product["store_uuid"] != sid:
            raise ValueError("Cross-store or duplicate SKU")
        ids.add(pid)
        columns = set(product) - OMITTED
        if pc and pc != columns:
            raise ValueError("Inconsistent product schema")
        pc = columns
        for key in FIELDS:
            value = product.get(key)
            if isinstance(value, str):
                tokens[key].add(value)
        catalog = json.loads(product.get("catalog_web") or "{}")
        if not isinstance(catalog, dict) or "image_url" in catalog:
            raise ValueError("Worker catalog is not normalized")
        parsed_catalogs.append(catalog)
    keys, observations = set(), set()
    for q in quotes:
        batch, store_id, pid, at, menu, kind, buy, free, received, original, payable, _ = q
        if store_id != sid or pid not in ids or kind not in KINDS or menu <= 0 or received <= 0:
            raise ValueError("Invalid store price observation")
        if (batch, pid) in observations:
            raise ValueError("Duplicate store price observation")
        observations.add((batch, pid))
        keys.add((batch, at))
    return sc, pc, tokens, keys, parsed_catalogs


def _pack_projected_rows(store, products, parsed_catalogs, sc_sorted, pc_sorted):
    order = sorted(range(len(products)), key=lambda i: products[i]["product_uuid"])
    store_row = [store[c] for c in sc_sorted]
    prod_rows = [
        [parsed_catalogs[i] if c == "catalog_web" else products[i][c] for c in pc_sorted]
        for i in order
    ]
    return msgpack.packb([store_row, prod_rows], use_bin_type=True)


def scan_artifact(path, expected, cutoff, selected, row_cache_dir=None):
    artifact = path.name
    counts = Counter()
    by_batch = {batch: Counter() for batch in selected}
    seen, frames, keys = set(), [], set()
    prepared = {}
    row_cache_entries = {}
    row_cache_name = artifact + ".bin"
    row_cache_ok = row_cache_dir is not None and shutil.disk_usage(row_cache_dir).free > ROW_CACHE_RESERVE
    tokens = {k: set() for k in FIELDS}
    sc, pc = set(), set()
    sc_sorted, pc_sorted = None, None
    source = path / "state.frames.zst"
    sidecar = path / "serving.frames.zst"
    with source.open("rb") as frame_fp, (path / "stores.jsonl.zst").open("rb") as record_fp, (
        sidecar.open("rb") if sidecar.is_file() else nullcontext(None)
    ) as serving_fp, (
        (row_cache_dir / row_cache_name).open("xb") if row_cache_ok else nullcontext(None)
    ) as row_fp:
        length = source.stat().st_size
        sidecar_length = sidecar.stat().st_size if serving_fp is not None else 0
        with zstd.ZstdDecompressor().stream_reader(record_fp) as stream:
            with io.TextIOWrapper(stream, encoding="utf-8") as records:
                for line in records:
                    record = json.loads(line)
                    sid = record["store_uuid"]
                    if sid not in expected:
                        # Stale/uncommitted recovery records are not published.
                        continue
                    if sid in seen or hashlib.sha256(line.encode("utf-8")).hexdigest() != expected[sid]:
                        raise ValueError("Duplicate or corrupted committed record: " + sid)
                    retention = record.get("retention") or {}
                    if retention.get("cutoff") != cutoff or "frame" not in record or "shop" in record:
                        raise ValueError("Missing normalized worker retention proof")
                    counts["retired_observations"] += int(retention["removed_observations"])
                    for k, v in retention["lifecycle"].items():
                        counts[k] += int(v)
                    if record["frame"] is not None:
                        offset, size, sha, compressed_sha = record["frame"]
                        if offset < 0 or size <= 0 or offset + size > length:
                            raise ValueError("Invalid worker frame range")
                        frame_fp.seek(offset)
                        frame = frame_fp.read(size)
                        if len(frame) != size or hashlib.sha256(frame).hexdigest() != compressed_sha:
                            raise ValueError("Corrupted worker State frame")
                        shop = load_shop(sid, {sid: [0, size, sha]}, lambda a, b: frame[a:a+b])
                        s_cols, p_cols, local_tokens, local_keys, parsed_catalogs = validate_shop(sid, shop)
                        if (sc and sc != s_cols) or (pc and p_cols and pc != p_cols):
                            raise ValueError("Inconsistent committed State schema")
                        if not sc:
                            sc_sorted = sorted(s_cols)
                        if not pc and p_cols:
                            pc_sorted = sorted(p_cols)
                        sc.update(s_cols)
                        pc.update(p_cols)
                        for k in FIELDS:
                            tokens[k].update(local_tokens[k])
                        keys.update(local_keys)
                        if record.get("serving") is not None:
                            pos, n, digest = record["serving"]
                            if serving_fp is None or pos < 0 or n <= 0 or pos+n > sidecar_length:
                                raise ValueError("Invalid worker serving frame range")
                            serving_fp.seek(pos)
                            payload = serving_fp.read(n)
                            if len(payload) != n or hashlib.sha256(payload).hexdigest() != digest:
                                raise ValueError("Corrupted worker serving frame")
                            prepared[sid] = [pos, n, digest]
                        if row_fp is not None and row_cache_ok:
                            if len(row_cache_entries) % 256 == 0 and shutil.disk_usage(row_cache_dir).free <= ROW_CACHE_RESERVE:
                                row_cache_ok = False
                            else:
                                try:
                                    packed = _pack_projected_rows(shop[0], shop[1], parsed_catalogs, sc_sorted, pc_sorted or [])
                                    rc_pos = row_fp.tell()
                                    row_fp.write(packed)
                                    row_cache_entries[sid] = [row_cache_name, rc_pos, len(packed), sha, len(shop[1]), len(shop[2])]
                                except OSError:
                                    row_cache_ok = False
                        frames.append((sid, offset, size, sha, compressed_sha))
                        counts["stores"] += 1
                        counts["products"] += len(shop[1])
                        counts["history_prices"] += len(shop[2])
                    else:
                        counts["excluded_no_history"] += 1
                    for batch, values in record.get("counts", {}).items():
                        if batch not in by_batch:
                            raise ValueError("Unknown historical batch")
                        by_batch[batch].update(values)
                    seen.add(sid)
    if seen != set(expected):
        raise ValueError("Committed artifact store roster incomplete: " + artifact)
    if row_cache_dir is not None and not row_cache_entries:
        (row_cache_dir / row_cache_name).unlink(missing_ok=True)
    return source, frames, counts, by_batch, sc, pc, tokens, keys, prepared, row_cache_entries


def merge_verified(directory, registry, output, plan, *, workers=VALIDATION_WORKERS, fallback=None, failures=()):
    if not 1 <= workers <= 15:
        raise ValueError("Invalid DB16 parallelism")
    started = time.monotonic()
    expected, groups = set(), defaultdict(dict)
    for row in registry:
        sid = row["store_uuid"]
        meta = row.get("result") or {}
        if (row["status"] != "completed" or sid in expected or not meta.get("artifact")
                or not meta.get("sha256") or Path(meta["artifact"]).name != meta["artifact"]
                or not meta["artifact"].startswith("frt-db-output-")):
            raise ValueError("Invalid or duplicate committed DB registry")
        expected.add(sid)
        groups[meta["artifact"]][sid] = meta["sha256"]
    fallback = fallback or {}
    failed_ids = {row["store_uuid"] for row in failures}
    if (len(failed_ids) != len(failures) or failed_ids != set(fallback)
            or any(row["status"] != "failed" for row in failures)
            or expected & failed_ids
            or expected | failed_ids != set(plan["weights"])
            or len(expected) + len(failed_ids) != plan["stores"]):
        raise ValueError("Committed and quarantined DB roster differs from plan")
    require_failure_budget(len(failed_ids), plan["stores"])
    committed_count = len(expected)
    if fallback:
        groups[FALLBACK_ARTIFACT] = fallback
        expected.update(failed_ids)
    cutoff = retention_cutoff(datetime.fromisoformat(plan["retention_at"]))
    selected = plan["selected_batches"]
    output.mkdir(parents=True, exist_ok=False)
    sd = output / "state"
    sd.mkdir()
    counts, by_batch = Counter(), {batch: Counter() for batch in selected}
    index, copy_jobs, tokens, keys = {}, [], {k: set() for k in FIELDS}, set()
    sc, pc, cursor, verified = set(), set(), 0, 0
    prepared_index = {}
    prepared_dir = sd / "serving-workers"
    row_cache_index = {}
    row_cache_dir = sd / "row-cache"
    row_cache_dir.mkdir()
    cache_destination = row_cache_dir if shutil.disk_usage(row_cache_dir).free > ROW_CACHE_RESERVE else None

    names = sorted(groups)
    # Independent worker files can decode Python records on different cores.
    # Consume results in artifact order with a bounded sliding window so
    # stragglers do not stall idle cores while keeping offsets deterministic.
    from collections import deque
    executor = ProcessPoolExecutor if workers > 1 and len(names) > 1 else ThreadPoolExecutor
    with executor(max_workers=workers) as pool:
        pending = deque()
        it = iter(names)
        for _ in range(min(workers, len(names))):
            name = next(it)
            pending.append(pool.submit(scan_artifact, directory/name, groups[name], cutoff, selected,
                                       row_cache_dir=cache_destination))
        while pending:
            future = pending.popleft()
            next_name = next(it, None)
            if next_name is not None:
                pending.append(pool.submit(scan_artifact, directory/next_name, groups[next_name], cutoff, selected,
                                           row_cache_dir=cache_destination))
            source, frames, local, batch_counts, s_cols, p_cols, ts, ks, prepared, rc_entries = future.result()
            if (sc and s_cols and sc != s_cols) or (pc and p_cols and pc != p_cols):
                raise ValueError("Cross-worker schema mismatch")
            sc.update(s_cols)
            pc.update(p_cols)
            counts.update(local)
            for batch, counter in batch_counts.items():
                by_batch[batch].update(counter)
            for key in FIELDS:
                tokens[key].update(ts[key])
            keys.update(ks)
            if prepared:
                prepared_dir.mkdir(exist_ok=True)
                filename = source.parent.name + ".zst"
                os.link(source.parent / "serving.frames.zst", prepared_dir / filename)
                for sid, span in prepared.items():
                    if sid in prepared_index:
                        raise ValueError("Duplicate worker serving record")
                    prepared_index[sid] = [filename, *span]
            if rc_entries:
                for sid, span in rc_entries.items():
                    if sid in row_cache_index:
                        raise ValueError("Duplicate row-cache record")
                    row_cache_index[sid] = span
            jobs = []
            for sid, offset, size, sha, compressed_sha in frames:
                if sid in index:
                    raise ValueError("Duplicate State across workers")
                index[sid] = [cursor, size, sha]
                jobs.append((offset, size, cursor, compressed_sha))
                cursor += size
            copy_jobs.append((source, jobs))
            verified += len(frames) + local["excluded_no_history"]
            if len(copy_jobs) % workers == 0 or not pending:
                print(f"DB16 店家驗證：{verified:,}/{len(expected):,}；壓縮成果 {cursor/1048576:,.2f} MiB", flush=True)
    if verified != len(expected) or len(index) != counts["stores"]:
        raise ValueError("Verified State store inventory mismatch")
    previous = plan.get("previous") or {}
    metadata = dict(previous.get("metadata") or {})
    batches = list(previous.get("batches") or [])
    for batch in selected:
        when = datetime.strptime(batch, "%Y%m%d%H%M%S").replace(tzinfo=TW).isoformat()
        cnt = by_batch[batch]
        batches.append([batch, when, cnt["stores"], cnt["products"],
                        cnt["fallback_stores"], cnt["fallback_products"]])
    for batch, expected_count in plan.get("batch_stores", {}).items():
        cnt = by_batch[batch]
        if cnt["_task"] != expected_count or cnt["_observed"] + cnt["_excluded"] != expected_count:
            raise ValueError("Verified Raw store accounting differs")
        require_failure_budget(cnt["_excluded"], expected_count)
        total = cnt["_observed"]
        if not total or (total >= 50 and cnt["_menu"] == 0):
            raise ValueError("Unusable verified menu batch")
        if total >= 100 and 9 <= int(batch[8:10]) <= 22 and cnt["_valid"]*20 < total and cnt["_banner"]*10 >= total*9 and cnt["_menu"]*10 < total:
            raise ValueError("Suspected broken delivery-location capture")
    # Missing timestamps in older Raw must not inherit a different batch time.
    if plan.get("discovery_started_at"):
        metadata["discovery_started_at"]=plan["discovery_started_at"]
    elif plan.get("selected_batches"):
        metadata.pop("discovery_started_at",None)
    if plan.get("selected_batches"):
        if plan.get("staged", {}).get(plan["batch_id"], {}).get("scoped", False):
            metadata["scoped"] = "1"
        else:
            metadata.pop("scoped", None)
    metadata.update(latest_batch=plan["batch_id"], raw_source="Raw/",
                    raw_snapshot_count=str(len(batches)), history_retention_days="60",
                    price_history_cutoff=cutoff, price_history_retention_days="60")
    pack = sd / "stores.pack.zst"
    # Disjoint offsets permit true simultaneous writes. No recompression, no SQLite.
    with pack.open("xb") as fp:
        fd = fp.fileno()
        os.ftruncate(fd, cursor)

        def copy(job):
            source, ranges = job
            with source.open("rb") as src:
                for offset, size, dest, sha in ranges:
                    src.seek(offset)
                    left, written = size, 0
                    digest = hashlib.sha256()
                    while left:
                        data = src.read(min(left, 1024*1024))
                        if not data:
                            raise ValueError("Truncated verified frame")
                        left -= len(data)
                        digest.update(data)
                        view = memoryview(data)
                        while view:
                            n = os.pwrite(fd, view, dest + written)
                            if n <= 0:
                                raise OSError("Incomplete positional State write")
                            written += n
                            view = view[n:]
                    if digest.hexdigest() != sha or written != size:
                        raise ValueError("State frame changed after verification")
        with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as pool:
            for _ in pool.map(copy, copy_jobs):
                pass
    if pack.stat().st_size != cursor:
        raise ValueError("Final State pack length mismatch")
    encoder = zstd.ZstdCompressor(level=12)
    def write_zst(path, value):
        # Stream JSON so a large token dictionary never needs one extra full copy.
        with path.open("xb") as out, encoder.stream_writer(out, closefd=False) as writer:
            for chunk in json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).iterencode(value):
                writer.write(chunk.encode("utf-8"))
    # read_index uses one-shot decompress, so its existing content-size contract stays intact.
    (sd/"stores.index.json.zst").write_bytes(encoder.compress(json.dumps(
        {"format": FORMAT, "stores": index}, separators=(",", ":")).encode()))
    report = {**dict(counts), "verified_tasks": verified, "artifacts": len(names),
              "committed_tasks": committed_count, "failed_tasks": len(failed_ids),
              "quarantined_stores": [{"store_uuid": row["store_uuid"], "reason": (row.get("result") or {}).get("reason", "unknown")} for row in failures],
              "state_pack_bytes": cursor, "working_sqlite_bytes": 0,
              "validation_workers": workers, "merge_workers": DOWNLOAD_WORKERS,
              "run_seconds": round(time.monotonic()-started, 3)}
    manifest = {"format": "frt-db16-verified-state-v1", "source_run_id": plan["source_run_id"],
                "metadata": metadata, "batches": batches, "store_columns": sorted(sc),
                "product_columns": sorted(pc), "tokens": {k: sorted(v) for k,v in tokens.items()},
                "batch_keys": sorted(keys, key=lambda k: (k[1], k[0])),
                "counts": {"stores": counts["stores"], "products": counts["products"],
                           "observations": counts["history_prices"]}}
    write_zst(sd/"verified.json.zst", manifest)
    if prepared_index:
        write_zst(sd/"serving-index.json.zst", prepared_index)
    if row_cache_index:
        write_zst(sd/"row-cache-index.json.zst", {
            "format": ROW_CACHE_FORMAT,
            "store_columns": manifest["store_columns"],
            "product_columns": manifest["product_columns"],
            "stores": row_cache_index,
        })
    else:
        row_cache_dir.rmdir()
    report["worker_preprocessed_stores"] = len(prepared_index)
    report["worker_preprocessed_bytes"] = sum(p.stat().st_size for p in prepared_dir.glob("*.zst"))
    report["row_cache_stores"] = len(row_cache_index)
    report["row_cache_bytes"] = sum(p.stat().st_size for p in row_cache_dir.glob("*.bin")) if row_cache_dir.is_dir() else 0
    (output/"report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"DB16 完成：{verified:,} 間已核對；{committed_count:,} 間成功提交，{len(failed_ids):,} 間保留歷史；{workers} 路驗證、15 路平行合併", flush=True)
    return report


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--plan", type=Path, default=ROOT/"data/frt-db-plan.json")
    p.add_argument("--artifacts", type=Path, default=ROOT/"data/db-artifacts")
    p.add_argument("--output", type=Path, default=ROOT/"data/db16")
    a = p.parse_args()
    plan = json.loads(a.plan.read_text())
    if plan["source_run_id"] != identity(plan)[0]:
        raise ValueError("DB16 source identity mismatch")
    pool = DBTaskPool(plan=plan)
    status = pool.status()
    _, failed = terminal_counts(status, plan["stores"])
    if failed:
        rows, failures = terminal_registry(pool, plan, status)
        fallback = build_fallback(a.artifacts, plan, failures)
        merge_verified(a.artifacts, rows, a.output, plan, fallback=fallback, failures=failures)
    else:
        rows = artifact_registry(a.artifacts, pool, plan)
        merge_verified(a.artifacts, rows, a.output, plan)


if __name__ == "__main__":
    main()
