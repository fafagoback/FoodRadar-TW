"""Build Cloudflare Pages static geo-grid shards directly from verified DB16 State.

Zero Supabase, zero SQLite, zero V10/CJK/sql_native_codec round-trip.
Reads precomputed per-store frt-shard-prep-v1 frames produced by the 15 DB workers
and builds immutable, gzip-compressed geo cells, binary FRTL item-link blocks, and
lossless price history buckets in parallel across DB16 CPU cores.
"""
import argparse
import gzip
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import uuid
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "src/fr_db"), str(ROOT / "frt/sql-serving"), str(ROOT / "frt/cf-static")]

try:
    import orjson as _orjson

    def _json_bytes(obj):
        return _orjson.dumps(obj, option=_orjson.OPT_NON_STR_KEYS)

    def _json_loads(raw):
        return _orjson.loads(raw)
except ImportError:
    def _json_bytes(obj):
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def _json_loads(raw):
        return json.loads(raw)


GRID_DEG = 0.04
HIST_BUCKETS = 256
# Exact Cloudflare Pages 25 MiB single-file limit (26,214,400 bytes); split any file >= MAX_FILE_BYTES.
MAX_FILE_BYTES = 25 * 1024 * 1024
LINK_BLOCK_TARGET_BYTES = 1_500_000
MAX_QUAD_DEPTH = 3
GZIP_LEVEL = 6


def cell_key(lat, lon):
    return f"{math.floor(lat / GRID_DEG)}_{math.floor(lon / GRID_DEG)}"


def _put_varint(buf, value):
    v = int(value)
    if v < 0:
        raise ValueError(f"Negative varint value: {v}")
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            buf.append(b | 0x80)
        else:
            buf.append(b)
            break


def encode_link_block(stores_entries):
    """Encode spatially clustered store item deep-links into compact binary FRTL v1 format."""
    uuids = []
    umap = {}
    encoded_stores = []
    for sid, entries in stores_entries:
        if not entries:
            continue
        mapped = []
        for ord0, item_b, sec_b, sub_b in entries:
            si = umap.get(sec_b)
            if si is None:
                si = len(uuids)
                umap[sec_b] = si
                uuids.append(sec_b)
            sbi = umap.get(sub_b)
            if sbi is None:
                sbi = len(uuids)
                umap[sub_b] = sbi
                uuids.append(sub_b)
            mapped.append((ord0, si, sbi, item_b))
        encoded_stores.append((sid, mapped))

    buf = bytearray(b"FRTL\x01")
    _put_varint(buf, len(uuids))
    for u in uuids:
        buf.extend(u)
    _put_varint(buf, len(encoded_stores))
    for sid, mapped in encoded_stores:
        _put_varint(buf, sid)
        _put_varint(buf, len(mapped))
        prev_ord = 0
        for ord0, si, sbi, item_b in mapped:
            _put_varint(buf, ord0 - prev_ord)
            prev_ord = ord0
            _put_varint(buf, si)
            _put_varint(buf, sbi)
            buf.extend(item_b)
    return bytes(buf)


def compress_gz_json(obj):
    return gzip.compress(_json_bytes(obj), compresslevel=GZIP_LEVEL, mtime=0)


def write_gz_bytes(path, raw):
    gz = gzip.compress(raw, compresslevel=GZIP_LEVEL, mtime=0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gz)
    return len(gz)


def write_gz_json(path, obj):
    gz = compress_gz_json(obj)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gz)
    return len(gz)


def _repack_cell_subset(parent_names, parent_descs, store_records):
    """Repack a subset of stores into a self-contained cell payload with compact local tables."""
    names = []
    nmap = {}
    descs = []
    dmap = {}
    stores_out = []
    items_out_map = {}
    total_products = 0

    for sid, _lat, _lon, st_row, items in store_records:
        stores_out.append(st_row)
        remapped = []
        for it in items:
            row = list(it)
            ntext = parent_names[row[1]]
            ni = nmap.get(ntext)
            if ni is None:
                ni = len(names)
                nmap[ntext] = ni
                names.append(ntext)
            row[1] = ni
            di = row[10]
            if di >= 0:
                dtext = parent_descs[di]
                ndi = dmap.get(dtext)
                if ndi is None:
                    ndi = len(descs)
                    dmap[dtext] = ndi
                    descs.append(dtext)
                row[10] = ndi
            remapped.append(row)
        if remapped or str(sid) in items_out_map:
            items_out_map[str(sid)] = remapped
        total_products += len(remapped)

    return {
        "names": names,
        "descs": descs,
        "stores": stores_out,
        "items": items_out_map,
    }, total_products


def _bisect_cell_chunks(parent_names, parent_descs, store_records, max_file_bytes):
    """Recursively bisect store_records (or a single store's items) until every gzipped part < max_file_bytes."""
    payload, _ = _repack_cell_subset(parent_names, parent_descs, store_records)
    gz = compress_gz_json(payload)
    if len(gz) < max_file_bytes:
        return [gz]
    if len(store_records) > 1:
        mid = len(store_records) // 2
        return (
            _bisect_cell_chunks(parent_names, parent_descs, store_records[:mid], max_file_bytes)
            + _bisect_cell_chunks(parent_names, parent_descs, store_records[mid:], max_file_bytes)
        )
    sid, lat, lon, st_row, items = store_records[0]
    if len(items) <= 1:
        raise ValueError(f"Single item in store {sid} exceeds max_file_bytes ({len(gz)} >= {max_file_bytes})")
    mid = len(items) // 2
    left = [(sid, lat, lon, st_row, items[:mid])]
    right = [(sid, lat, lon, st_row, items[mid:])]
    return (
        _bisect_cell_chunks(parent_names, parent_descs, left, max_file_bytes)
        + _bisect_cell_chunks(parent_names, parent_descs, right, max_file_bytes)
    )


def _write_cell_multiparts(cells_dir, key, parent_names, parent_descs, store_records, max_file_bytes):
    ordered = sorted(store_records, key=lambda r: r[0])
    chunks = _bisect_cell_chunks(parent_names, parent_descs, ordered, max_file_bytes)
    cells_dir.mkdir(parents=True, exist_ok=True)
    total_bytes = 0
    if len(chunks) == 1:
        (cells_dir / f"{key}.json.gz").write_bytes(chunks[0])
        total_bytes = len(chunks[0])
    else:
        for pi, gz in enumerate(chunks):
            (cells_dir / f"{key}_p{pi}.json.gz").write_bytes(gz)
            total_bytes += len(gz)
    total_products = sum(len(r[4]) for r in ordered)
    meta = {"stores": len(ordered), "products": total_products, "bytes": total_bytes}
    if len(chunks) > 1:
        meta["parts"] = len(chunks)
    return meta


def _split_cell_recursive(cells_dir, key, lat0, lat1, lon0, lon1, parent_names, parent_descs, store_records, max_file_bytes, depth):
    """Quadtree-subdivide a cell exceeding max_file_bytes, falling back to multi-part bisection."""
    payload, total_products = _repack_cell_subset(parent_names, parent_descs, store_records)
    gz = compress_gz_json(payload)
    if len(gz) < max_file_bytes:
        cells_dir.mkdir(parents=True, exist_ok=True)
        (cells_dir / f"{key}.json.gz").write_bytes(gz)
        leaf = {
            "k": key,
            "b": [round(lat0, 6), round(lat1, 6), round(lon0, 6), round(lon1, 6)],
            "stores": len(store_records),
            "products": total_products,
            "bytes": len(gz),
        }
        return [leaf], {str(r[0]): key for r in store_records}

    if depth < MAX_QUAD_DEPTH and len(store_records) > 1:
        mid_lat = (lat0 + lat1) / 2.0
        mid_lon = (lon0 + lon1) / 2.0
        quads = [
            (0, lat0, mid_lat, lon0, mid_lon, []),
            (1, lat0, mid_lat, mid_lon, lon1, []),
            (2, mid_lat, lat1, lon0, mid_lon, []),
            (3, mid_lat, lat1, mid_lon, lon1, []),
        ]
        for rec in store_records:
            qi = (2 if rec[1] >= mid_lat else 0) + (1 if rec[2] >= mid_lon else 0)
            quads[qi][5].append(rec)
        non_empty = [q for q in quads if q[5]]
        if len(non_empty) >= 2:
            leaves = []
            updates = {}
            for qi, q_lat0, q_lat1, q_lon0, q_lon1, q_recs in non_empty:
                sub_leaves, sub_updates = _split_cell_recursive(
                    cells_dir, f"{key}_q{qi}", q_lat0, q_lat1, q_lon0, q_lon1,
                    parent_names, parent_descs, q_recs, max_file_bytes, depth + 1,
                )
                leaves.extend(sub_leaves)
                updates.update(sub_updates)
            return leaves, updates

    mp_meta = _write_cell_multiparts(cells_dir, key, parent_names, parent_descs, store_records, max_file_bytes)
    leaf = {
        "k": key,
        "b": [round(lat0, 6), round(lat1, 6), round(lon0, 6), round(lon1, 6)],
        "stores": mp_meta["stores"],
        "products": mp_meta["products"],
        "bytes": mp_meta["bytes"],
    }
    if mp_meta.get("parts", 1) > 1:
        leaf["parts"] = mp_meta["parts"]
    return [leaf], {str(r[0]): key for r in store_records}


def write_cell_shard(cells_dir, ck, local_names, local_descs, cell_store_arr, cell_items, max_file_bytes):
    """Write a geo cell; automatically quadtree/multi-part split if gzipped size >= max_file_bytes."""
    payload = {
        "names": local_names,
        "descs": local_descs,
        "stores": cell_store_arr,
        "items": cell_items,
    }
    gz = compress_gz_json(payload)
    total_products = sum(len(v) for v in cell_items.values())
    if len(gz) < max_file_bytes:
        cells_dir.mkdir(parents=True, exist_ok=True)
        (cells_dir / f"{ck}.json.gz").write_bytes(gz)
        return {"stores": len(cell_store_arr), "products": total_products, "bytes": len(gz)}, {}

    ri_s, ci_s = ck.split("_")
    lat0 = int(ri_s) * GRID_DEG
    lon0 = int(ci_s) * GRID_DEG
    lat1 = lat0 + GRID_DEG
    lon1 = lon0 + GRID_DEG
    store_records = [(st[0], st[5], st[6], st, cell_items.get(str(st[0]), [])) for st in cell_store_arr]

    leaves, updates = _split_cell_recursive(
        cells_dir, ck, lat0, lat1, lon0, lon1,
        local_names, local_descs, store_records, max_file_bytes, depth=0,
    )
    if len(leaves) == 1 and leaves[0]["k"] == ck:
        meta = {
            "stores": len(cell_store_arr),
            "products": total_products,
            "bytes": leaves[0]["bytes"],
        }
        if leaves[0].get("parts", 1) > 1:
            meta["parts"] = leaves[0]["parts"]
        return meta, {}

    return {
        "stores": len(cell_store_arr),
        "products": total_products,
        "bytes": sum(l["bytes"] for l in leaves),
        "sub": leaves,
    }, updates


def _bisect_hist_chunks(items_sorted, max_file_bytes):
    gz = compress_gz_json(dict(items_sorted))
    if len(gz) < max_file_bytes:
        return [gz]
    if len(items_sorted) <= 1:
        raise ValueError(f"Single store history exceeds max_file_bytes ({len(gz)} >= {max_file_bytes})")
    mid = len(items_sorted) // 2
    return (
        _bisect_hist_chunks(items_sorted[:mid], max_file_bytes)
        + _bisect_hist_chunks(items_sorted[mid:], max_file_bytes)
    )


def write_hist_bucket(hist_dir, bi, bdata, max_file_bytes):
    gz = compress_gz_json(bdata)
    hist_dir.mkdir(parents=True, exist_ok=True)
    if len(gz) < max_file_bytes:
        (hist_dir / f"{bi:03d}.json.gz").write_bytes(gz)
        return bi, len(gz), 1
    items_sorted = sorted(bdata.items(), key=lambda kv: int(kv[0]))
    chunks = _bisect_hist_chunks(items_sorted, max_file_bytes)
    total = 0
    for pi, chunk in enumerate(chunks):
        (hist_dir / f"{bi:03d}_p{pi}.json.gz").write_bytes(chunk)
        total += len(chunk)
    return bi, total, len(chunks)


# ---------------------------------------------------------------------------
# Parallel worker state for ProcessPoolExecutor (zero IPC of large payloads)
# ---------------------------------------------------------------------------
_W = {}


def _init_worker(state_dir_str, plan, globals_ctx):
    from direct_state import StateCollection
    _W["state"] = StateCollection(Path(state_dir_str), plan)
    _W["ctx"] = globals_ctx


def _remap_opt(idx, local_list, global_map):
    return idx if idx < 0 else global_map[local_list[idx]]


def _build_cell_worker(task):
    ck, entries = task
    state = _W["state"]
    ctx = _W["ctx"]
    cells_dir = Path(ctx["cells_dir"])
    max_file_bytes = ctx["max_file_bytes"]
    cat_map = ctx["cat_map"]
    price_map = ctx["price_map"]
    ts_map = ctx["ts_map"]
    ev_map = ctx["ev_map"]
    npromo_map = ctx["npromo_map"]
    avail_map = ctx["avail_map"]
    clabel_map = ctx["clabel_map"]
    store_search = ctx["store_search"]

    local_names = []
    local_name_map = {}
    local_descs = []
    local_desc_map = {}

    def intern_name(text):
        idx = local_name_map.get(text)
        if idx is None:
            idx = len(local_names)
            local_name_map[text] = idx
            local_names.append(text)
        return idx

    def intern_desc(text):
        idx = local_desc_map.get(text)
        if idx is None:
            idx = len(local_descs)
            local_desc_map[text] = idx
            local_descs.append(text)
        return idx

    cell_store_arr = []
    cell_items = {}
    cell_links = []
    cell_products = 0

    for sid, uuid_str in entries:
        prep = state.shard_prep(uuid_str)
        st = prep["store"]
        name_rank, search_norm = store_search[str(sid)]
        sm_ts = prep["ts"]
        h_first = _remap_opt(st["h_first"], sm_ts, ts_map)
        h_last = _remap_opt(st["h_last"], sm_ts, ts_map)
        summ = st["summary"]
        cell_store_arr.append([
            sid, uuid_str, st["name"], st["city"], st["locality"],
            st["lat"], st["lon"], st["rating"], st["review_count"], name_rank, search_norm,
            summ[0], summ[1], summ[2], summ[3],
            summ[4], summ[5], summ[6], summ[7],
            h_first, h_last, st["total_products"], st["address"], st["store_url"],
        ])

        p_items = prep["items"]
        if not p_items:
            continue

        # Local-to-global remapping arrays for this store
        s_names = [intern_name(s) for s in prep["names"]]
        s_descs = [intern_desc(s) for s in prep["descs"]]
        s_cats = [cat_map[s] for s in prep["cats"]]
        s_prices = [price_map[tuple(pr)] for pr in prep["prices"]]
        s_ts = [ts_map[s] for s in sm_ts]
        s_ev = [ev_map[s] for s in prep["ev"]]
        s_npromo = [npromo_map[s] for s in prep["npromo"]]
        s_avail = [avail_map[s] for s in prep["avail"]]
        s_clabel = [clabel_map[s] for s in prep["clabel"]]

        remapped_items = []
        for row in p_items:
            r = list(row)
            r[1] = s_names[r[1]]
            r[2] = -1 if r[2] < 0 else s_cats[r[2]]
            r[3] = s_prices[r[3]]
            r[8] = -1 if r[8] < 0 else s_ts[r[8]]
            r[9] = -1 if r[9] < 0 else s_ts[r[9]]
            r[10] = r[10] if r[10] < 0 else s_descs[r[10]]
            r[20] = -1 if r[20] < 0 else s_ts[r[20]]
            r[21] = -1 if r[21] < 0 else s_ts[r[21]]
            r[23] = -1 if r[23] < 0 else s_ev[r[23]]
            r[30] = r[30] if r[30] < 0 else s_npromo[r[30]]
            r[31] = r[31] if r[31] < 0 else s_avail[r[31]]
            r[32] = r[32] if r[32] < 0 else s_clabel[r[32]]
            r[33] = -1 if r[33] < 0 else s_ts[r[33]]
            r[34] = -1 if r[34] < 0 else s_ts[r[34]]
            remapped_items.append(r)

        cell_items[str(sid)] = remapped_items
        cell_products += len(remapped_items)

        if prep["links"]:
            cell_links.append((sid, [(int(o), bytes(ib), bytes(sb), bytes(subb)) for o, ib, sb, subb in prep["links"]]))

    meta, sc_updates = write_cell_shard(
        cells_dir, ck, local_names, local_descs, cell_store_arr, cell_items, max_file_bytes
    )
    return ck, meta, sc_updates, cell_links, len(cell_store_arr), cell_products


def _remap_mask_hex(mask_bytes, mapping, cache):
    cached = cache.get(mask_bytes)
    if cached is not None:
        return cached
    bits = int.from_bytes(mask_bytes, "little")
    value = 0
    while bits:
        bit = bits & -bits
        i = bit.bit_length() - 1
        value |= mapping[i]
        bits ^= bit
    out = value.to_bytes((value.bit_length() + 7) // 8, "little").hex()
    cache[mask_bytes] = out
    return out


def _build_hist_worker(task):
    bi, entries = task
    state = _W["state"]
    ctx = _W["ctx"]
    hist_dir = Path(ctx["hist_dir"])
    max_file_bytes = ctx["max_file_bytes"]
    batch_key_index = ctx["batch_key_index"]

    bdata = {}
    for sid, uuid_str in entries:
        prep = state.shard_prep(uuid_str)
        ph = prep["hist"]
        if not ph:
            continue
        mapping = [1 << batch_key_index[tuple(k)] for k in prep["keys"]]
        cache = {}
        store_hist = {}
        for ord0, variants in ph.items():
            out_vars = [
                [_remap_mask_hex(bytes(v[0]), mapping, cache), v[1], v[2], v[3], v[4], v[5], v[6]]
                for v in variants
            ]
            if out_vars:
                store_hist[str(ord0)] = out_vars
        if store_hist:
            bdata[str(sid)] = store_hist

    return write_hist_bucket(hist_dir, bi, bdata, max_file_bytes)


def build_from_state(state_dir: Path, plan: dict, roster: dict, out_dir: Path, *, max_file_bytes: int = MAX_FILE_BYTES, workers: int | None = None) -> dict:
    """Build static geo-grid shards directly from verified DB16 State + worker shard-prep frames."""
    from direct_state import StateCollection
    from fr_db.delivery_projection import build_delivery_index

    t0 = time.monotonic()
    state_dir = Path(state_dir)
    out_dir = Path(out_dir)
    if workers is None:
        workers = min(4, max(1, os.cpu_count() or 1))

    state = StateCollection(state_dir, plan)
    try:
        batch = state.meta["latest_batch"]
        crawl_batches = [list(r) for r in state.batch_rows()]
        batch_keys = [list(k) for k in state.manifest["batch_keys"]]
        batch_key_index = {tuple(k): i for i, k in enumerate(batch_keys)}
        metadata_obj = dict(state.meta)
        source_bytes = state.pack.stat().st_size

        cats_set, ts_set, ev_set = set(), set(), set()
        npromo_set, avail_set, clabel_set = set(), set(), set()
        prices_map_rev = {}

        geo_stores_input = []
        uuid_bytes_to_sid = {}
        store_uuid_to_id = {}
        store_cell = {}
        cells_store_ids = defaultdict(list)
        hist_bucket_ids = defaultdict(list)

        content_hash = hashlib.sha256()
        content_hash.update(batch.encode("utf-8"))
        all_uuids = state.ids()
        total_stores = len(all_uuids)

        for sid, uuid_str in enumerate(all_uuids, 1):
            prep = state.shard_prep(uuid_str)
            st = prep["store"]
            raw_sha = state.index[uuid_str][2]
            content_hash.update(uuid_str.encode("ascii") + raw_sha.encode("ascii"))

            uuid_bytes_to_sid[uuid.UUID(uuid_str).bytes] = sid
            geo_stores_input.append([sid, st["name"], st["locality"], st["address"]])

            cats_set.update(prep["cats"])
            ts_set.update(prep["ts"])
            ev_set.update(prep["ev"])
            npromo_set.update(prep["npromo"])
            avail_set.update(prep["avail"])
            clabel_set.update(prep["clabel"])
            for pr in prep["prices"]:
                t = tuple(pr)
                if t not in prices_map_rev:
                    prices_map_rev[t] = len(prices_map_rev) + 1

            if st["active"] and st["lat"] is not None and st["lon"] is not None:
                ck = cell_key(st["lat"], st["lon"])
                store_cell[str(sid)] = ck
                store_uuid_to_id[uuid_str] = sid
                cells_store_ids[ck].append((sid, uuid_str))
                hist_bucket_ids[sid % HIST_BUCKETS].append((sid, uuid_str))

        t_scan = time.monotonic()
        print(f"FRT_DIRECT_SCAN stores={total_stores} active={len(store_cell)} cells={len(cells_store_ids)} frame_decodes={state.frame_decodes} sec={t_scan - t0:.2f}", flush=True)
    finally:
        state.close()

    cat_arr = sorted(cats_set)
    cat_map = {s: i for i, s in enumerate(cat_arr)}
    ts_arr = sorted(ts_set)
    ts_map = {s: i for i, s in enumerate(ts_arr)}
    ev_arr = sorted(ev_set)
    ev_map = {s: i for i, s in enumerate(ev_arr)}
    npromo_arr = sorted(npromo_set)
    npromo_map = {s: i for i, s in enumerate(npromo_arr)}
    avail_arr = sorted(avail_set)
    avail_map = {s: i for i, s in enumerate(avail_arr)}
    clabel_arr = sorted(clabel_set)
    clabel_map = {s: i for i, s in enumerate(clabel_arr)}

    tokens = {
        "ts": ts_arr,
        "ptype": [],
        "ev": ev_arr,
        "pdir": [],
        "avail": avail_arr,
        "npromo": npromo_arr,
        "clabel": clabel_arr,
    }
    prices_map = {pid: list(pr) for pr, pid in prices_map_rev.items()}

    # Build delivery index & run local Node geo_rank.mjs (~2s, zero git fetch / zero npm install)
    delivery = build_delivery_index(roster, roster["source"], uuid_bytes_to_sid)
    if delivery["source"]["batch_id"] != batch:
        raise ValueError("Delivery source and serving batch differ")
    content_hash.update(delivery["roster_sha256"].encode("ascii"))
    sha = content_hash.hexdigest()
    gen = f"{batch}_{sha[:16]}"

    with tempfile.TemporaryDirectory(prefix="frt-geo-rank-") as tmp:
        geo_in = Path(tmp) / "in.json"
        geo_out = Path(tmp) / "out.json"
        geo_in.write_bytes(_json_bytes({
            "stores": geo_stores_input,
            "delivery_points": delivery["points"],
            "timestamps": ts_arr,
        }))
        subprocess.run(
            ["node", "--max-old-space-size=2048", str(ROOT / "frt/cf-static/geo_rank.mjs"), str(geo_in), str(geo_out)],
            check=True,
            timeout=300,
        )
        geo_res = _json_loads(geo_out.read_bytes())

    t_geo = time.monotonic()
    delivery_triangles = geo_res["triangles"]
    delivery_points = geo_res["points"]
    store_search = geo_res["store_search"]
    times_arr = geo_res["times"]

    data_root = out_dir / "data" / gen
    cells_dir = data_root / "cells"
    links_dir = data_root / "links"
    hist_dir = data_root / "hist"
    cells_dir.mkdir(parents=True, exist_ok=True)
    hist_dir.mkdir(parents=True, exist_ok=True)

    globals_ctx = {
        "cells_dir": str(cells_dir),
        "hist_dir": str(hist_dir),
        "max_file_bytes": max_file_bytes,
        "cat_map": cat_map,
        "price_map": prices_map_rev,
        "ts_map": ts_map,
        "ev_map": ev_map,
        "npromo_map": npromo_map,
        "avail_map": avail_map,
        "clabel_map": clabel_map,
        "store_search": store_search,
        "batch_key_index": batch_key_index,
    }

    cell_tasks = sorted(cells_store_ids.items())
    hist_tasks = [(bi, hist_bucket_ids.get(bi, [])) for bi in range(HIST_BUCKETS)]

    cells_meta = {}
    total_active_stores = 0
    total_active_products = 0
    store_link_block = {}
    link_block_sizes = []
    link_buf = []
    link_est_bytes = 0
    link_target_bytes = min(LINK_BLOCK_TARGET_BYTES, max(1024, max_file_bytes // 2))

    def _write_link_blocks(stores_entries):
        if not stores_entries:
            return
        raw = encode_link_block(stores_entries)
        gz = gzip.compress(raw, compresslevel=GZIP_LEVEL, mtime=0)
        if len(gz) >= max_file_bytes:
            if len(stores_entries) > 1:
                mid = len(stores_entries) // 2
                _write_link_blocks(stores_entries[:mid])
                _write_link_blocks(stores_entries[mid:])
                return
            raise ValueError(
                f"Single store {stores_entries[0][0]} link block exceeds max_file_bytes ({len(gz)} >= {max_file_bytes})"
            )
        bi = len(link_block_sizes)
        links_dir.mkdir(parents=True, exist_ok=True)
        (links_dir / f"{bi:03d}.bin.gz").write_bytes(gz)
        link_block_sizes.append(len(gz))
        for sid0, _ in stores_entries:
            store_link_block[str(sid0)] = bi

    def flush_links():
        nonlocal link_buf, link_est_bytes
        if not link_buf:
            return
        _write_link_blocks(link_buf)
        link_buf = []
        link_est_bytes = 0

    use_pool = workers > 1 and (len(cell_tasks) > 1 or len(hist_tasks) > 1)
    if use_pool:
        with ProcessPoolExecutor(
            max_workers=workers,
            initializer=_init_worker,
            initargs=(str(state_dir), plan, globals_ctx),
        ) as pool:
            for ck, meta, sc_updates, cell_links, n_st, n_pr in pool.map(_build_cell_worker, cell_tasks, chunksize=4):
                cells_meta[ck] = meta
                if sc_updates:
                    store_cell.update(sc_updates)
                total_active_stores += n_st
                total_active_products += n_pr
                for sid0, entries0 in cell_links:
                    link_buf.append((sid0, entries0))
                    link_est_bytes += len(entries0) * 18 + 8
                    if link_est_bytes >= link_target_bytes:
                        flush_links()
            flush_links()
            t_cells = time.monotonic()
            hist_results = list(pool.map(_build_hist_worker, hist_tasks, chunksize=8))
    else:
        _init_worker(str(state_dir), plan, globals_ctx)
        try:
            for task in cell_tasks:
                ck, meta, sc_updates, cell_links, n_st, n_pr = _build_cell_worker(task)
                cells_meta[ck] = meta
                if sc_updates:
                    store_cell.update(sc_updates)
                total_active_stores += n_st
                total_active_products += n_pr
                for sid0, entries0 in cell_links:
                    link_buf.append((sid0, entries0))
                    link_est_bytes += len(entries0) * 18 + 8
                    if link_est_bytes >= link_target_bytes:
                        flush_links()
            flush_links()
            t_cells = time.monotonic()
            hist_results = [_build_hist_worker(task) for task in hist_tasks]
        finally:
            if "state" in _W:
                _W["state"].close()
            _W.clear()

    t_hist = time.monotonic()
    total_cell_bytes = sum(cell["bytes"] for cell in cells_meta.values())
    total_link_bytes = sum(link_block_sizes)
    total_hist_bytes = sum(r[1] for r in hist_results)
    hist_parts = {str(r[0]): r[2] for r in hist_results if r[2] > 1}

    manifest_out = {
        "format": "cf-static-shards-v1",
        "generation": gen,
        "batch": batch,
        "sha256": sha,
        "grid_deg": GRID_DEG,
        "hist_buckets": HIST_BUCKETS,
        "link_blocks": len(link_block_sizes),
        "meta": metadata_obj,
        "crawl_batches": crawl_batches,
        "batch_keys": batch_keys,
        "tokens": tokens,
        "prices": prices_map,
        "categories": cat_arr,
        "times": times_arr,
        "delivery_triangles": delivery_triangles,
        "delivery_points": delivery_points,
        "cells": cells_meta,
        "store_cell": store_cell,
        "store_link_block": store_link_block,
        "store_uuid_to_id": store_uuid_to_id,
    }
    if hist_parts:
        manifest_out["hist_parts"] = hist_parts
    manifest_bytes = write_gz_json(data_root / "manifest.json.gz", manifest_out)
    (out_dir / "data" / "latest.json").write_text(
        json.dumps({"generation": gen, "batch": batch, "sha256": sha, "manifest": f"data/{gen}/manifest.json.gz"}, separators=(",", ":")),
        encoding="utf-8",
    )
    (out_dir / "_headers").write_text(
        "/*\n  Access-Control-Allow-Origin: *\n"
        "/data/:gen/*\n  Cache-Control: public, max-age=31536000, immutable\n"
        "/data/latest.json\n  Cache-Control: no-store\n",
        encoding="utf-8",
    )

    # Hard gate: guarantee every emitted file stays strictly under Cloudflare Pages' 25 MiB limit.
    max_emitted_bytes = 0
    for p in data_root.rglob("*"):
        if p.is_file():
            sz = p.stat().st_size
            if sz > max_emitted_bytes:
                max_emitted_bytes = sz
            if sz >= max_file_bytes:
                raise ValueError(
                    f"Shard file exceeds Cloudflare Pages limit ({max_file_bytes:,} B): "
                    f"{p.relative_to(data_root)} ({sz:,} B)"
                )

    t_end = time.monotonic()
    timing = {
        "scan": round(t_scan - t0, 2),
        "geo_rank": round(t_geo - t_scan, 2),
        "cells_and_links": round(t_cells - t_geo, 2),
        "history": round(t_hist - t_cells, 2),
        "manifest_and_gate": round(t_end - t_hist, 2),
        "total": round(t_end - t0, 2),
    }
    summary = {
        "generation": gen,
        "batch": batch,
        "sha256": sha,
        "total_stores": total_stores,
        "stores": total_active_stores,
        "products": total_active_products,
        "cells": len(cells_meta),
        "cell_bytes": total_cell_bytes,
        "link_bytes": total_link_bytes,
        "link_blocks": len(link_block_sizes),
        "hist_bytes": total_hist_bytes,
        "manifest_bytes": manifest_bytes,
        "max_file_bytes": max_emitted_bytes,
        "total_bytes": total_cell_bytes + total_link_bytes + total_hist_bytes + manifest_bytes,
        "source_bytes": source_bytes,
        "timing": timing,
    }
    print("FRT_CF_SHARDS=" + json.dumps(summary), flush=True)
    return summary
