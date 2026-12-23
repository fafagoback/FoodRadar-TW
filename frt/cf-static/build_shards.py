"""Build Cloudflare Pages static geo-grid shards directly from DB16 native rows + projection.

Zero Supabase, zero Postgres spool, zero hex/adaptive round-trips.
Produces immutable, gzip-compressed geo cells and lossless price history buckets
ready for Cloudflare Pages (`wrangler pages deploy`) and GitHub Pages.
"""
import argparse, base64, gzip, hashlib, json, math, sys, urllib.parse, uuid
from collections import defaultdict, deque
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import msgpack

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "frt/sql-serving"))
from sql_native_codec import decode as native_decode

GRID_DEG = 0.04
HIST_BUCKETS = 256
# Exact Cloudflare Pages 25 MiB single-file limit (26,214,400 bytes); split any file >= MAX_FILE_BYTES.
MAX_FILE_BYTES = 25 * 1024 * 1024
LINK_BLOCK_TARGET_BYTES = 1_500_000
MAX_QUAD_DEPTH = 3


def cell_key(lat, lon):
    return f"{math.floor(lat / GRID_DEG)}_{math.floor(lon / GRID_DEG)}"


def _b64_to_uuid_bytes(b64):
    if not isinstance(b64, str) or not b64:
        return None
    pad = "=" * ((4 - (len(b64) % 4)) % 4)
    try:
        raw = base64.urlsafe_b64decode(b64 + pad)
    except Exception:
        return None
    return raw if len(raw) == 16 else None


def _str_to_uuid_bytes(u):
    if not isinstance(u, str) or not u:
        return None
    try:
        return uuid.UUID(u).bytes
    except ValueError:
        return None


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


def jsonlines(path):
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def read_bin_table(native_dir, table, manifest):
    spec = manifest["tables"][table]
    key_col = "id" if table in ("shop_chunks", "history_chunks", "uuid_chunks") else "key"
    h = hashlib.sha256()
    offset = 0
    rows = []
    with (native_dir / f"{table}.jsonl").open(encoding="utf-8") as f, (native_dir / f"{table}.bin").open("rb") as blob:
        for line in f:
            d = json.loads(line)
            start, size = d["payload"]
            if type(start) is not int or type(size) is not int or start != offset or size <= 0:
                raise ValueError(f"Invalid binary payload range in {table}")
            raw = blob.read(size)
            if len(raw) != size:
                raise ValueError(f"Truncated binary payload in {table}")
            offset += size
            h.update(raw)
            rows.append((d[key_col], raw))
        if blob.read(1) or offset != spec["payload_bytes"] or h.hexdigest() != spec["payload_sha256"]:
            raise ValueError(f"Binary payload checksum mismatch in {table}")
    return rows


class ChunkReader:
    """Validate the complete binary stream once; decode only chunks in use.

    With geographic cell order, most consecutive stores reuse the same chunk.
    The bound applies to decoded chunks, not the number of stores in State.
    """
    def __init__(self, directory, table, manifest, decoder):
        spec = manifest["tables"][table]
        self.path = directory / (table + ".bin")
        self.decoder = decoder
        self.ranges = {}
        offset = 0
        identity = hashlib.sha256()
        with (directory / (table + ".jsonl")).open(encoding="utf-8") as index, self.path.open("rb") as stream:
            for line in index:
                row = json.loads(line)
                start, size = row["payload"]
                if row["id"] in self.ranges or type(start) is not int or type(size) is not int or start != offset or size <= 0:
                    raise ValueError("Invalid chunk range")
                left = size
                while left:
                    data = stream.read(min(left, 1024 * 1024))
                    if not data:
                        raise ValueError("Truncated chunk")
                    identity.update(data)
                    left -= len(data)
                self.ranges[row["id"]] = (start, size)
                offset += size
            if stream.read(1) or offset != spec["payload_bytes"] or identity.hexdigest() != spec["payload_sha256"] or len(self.ranges) != spec["rows"]:
                raise ValueError("Binary payload checksum mismatch in " + table)
        self._cached = lru_cache(maxsize=4)(self._decode)

    def _decode(self, key):
        start, size = self.ranges[key]
        with self.path.open("rb") as stream:
            stream.seek(start)
            data = stream.read(size)
        if len(data) != size:
            raise ValueError("Truncated verified chunk")
        return self.decoder(data)

    def get(self, key, default=None):
        if key not in self.ranges:
            return default
        return self._cached(key)

    def close(self):
        self._cached.cache_clear()


def unpack_mp(raw):
    return msgpack.unpackb(raw, raw=False, strict_map_key=False)


def expand_store_url(rem, name, uuid_bytes):
    prefix = "https://www.ubereats.com/tw/store/"
    if isinstance(rem, list):
        v = rem[0]
        return None if v is None else "" if v == "" else v[1:] if v.startswith("!") else prefix + v
    slug = urllib.parse.quote((name or "") if rem is None else rem, safe="~!*'()")
    return prefix + slug + "/" + base64.urlsafe_b64encode(uuid_bytes).decode("ascii").rstrip("=")


def unpack_col(c, n):
    k, v = c
    if k == 0:
        return v
    if k == 1:
        return [v] * n
    if k == 3:
        b = v
        return [(b[i >> 3] >> (i & 7)) & 1 for i in range(n)]
    if k == 5:
        return list(v)
    if k == 6:
        d, idx, vals = v
        out = [d] * n
        for i, x in zip(idx, vals):
            out[i] = x
        return out
    raise ValueError(f"Unsupported native col kind {k}")


def decompact_float(v):
    if v is None:
        return None
    if isinstance(v, list):
        return float(v[0])
    return float(v) if v >= 0 else -float(v) / 100.0


def decompact_cents(v):
    if v is None:
        return None
    if isinstance(v, list):
        return int(math.floor(float(v[0]) * 100.0 + 0.5))
    return int(round(float(v) * 100.0)) if v >= 0 else int(-v)


def num_dec(v):
    if v is None:
        return None
    if isinstance(v, list):
        return float(v[0])
    return float(v) / 100.0


def short_url(v, store_url):
    if v is None:
        return store_url
    if isinstance(v, list):
        return None
    if v == "":
        return ""
    if v.startswith("!"):
        return v[1:]
    return "https://www.ubereats.com/tw/store/" + v


def compress_gz_json(obj):
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return gzip.compress(raw, compresslevel=9, mtime=0)


def write_gz_bytes(path, raw):
    gz = gzip.compress(raw, compresslevel=9, mtime=0)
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
    # Pathological single store exceeding max_file_bytes: split its items list across parts.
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

    # All stores fell into one quadrant or reached max quadtree depth -> multi-part split.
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
        # Did not quadtree-subdivide (fell back directly to multi-part on ck)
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
    total_bytes = 0
    for pi, chunk_gz in enumerate(chunks):
        (hist_dir / f"{bi:03d}_p{pi}.json.gz").write_bytes(chunk_gz)
        total_bytes += len(chunk_gz)
    return bi, total_bytes, len(chunks)


def build_from_native(native_dir, proj_dir, out_dir, *, max_file_bytes=MAX_FILE_BYTES):
    with ThreadPoolExecutor(max_workers=4) as writers:
        return _build(native_dir, proj_dir, out_dir, writers, max_file_bytes=max_file_bytes)


def _build(native_dir, proj_dir, out_dir, writers, *, max_file_bytes=MAX_FILE_BYTES):
    native_dir = Path(native_dir)
    proj_dir = Path(proj_dir)
    out_dir = Path(out_dir)

    manifest_src = json.loads((native_dir / "manifest.json").read_text(encoding="utf-8"))
    if (
        manifest_src.get("format") != "frt-native-transient-msgpack-v1"
        or manifest_src.get("detail_codec") not in ("native-indexed-v2", "direct-msgpack-v1")
        or manifest_src.get("dictionary_codec") != "plain-text-msgpack-v1"
        or manifest_src.get("search_codec") != "sql-store-columns-v1"
    ):
        raise ValueError("Unsupported native row format for direct static shard build")

    decode_detail = unpack_mp if manifest_src["detail_codec"] == "direct-msgpack-v1" else native_decode
    meta_map = {r["key"]: json.loads(r["value"]) for r in jsonlines(native_dir / "relational_meta.jsonl")}
    batch = meta_map["batch"]
    sha = manifest_src["sha256"]
    gen = f"{batch}_{sha[:16]}"

    # Load geo projection & store search metadata
    geo = json.loads((proj_dir / "geo.json").read_text(encoding="utf-8"))
    geo_cols = [
        "id", "lat", "lon", "active", "products", "current_count", "ref_count",
        "promos", "new_stores", "new_products", "deals", "max_savings", "rating",
    ]
    geo_by_id = {}
    for raw in geo["geo"]:
        if len(raw) != len(geo_cols):
            raise ValueError("Geo projection width mismatch")
        v = dict(zip(geo_cols, raw))
        v["active"] = bool(v["active"])
        geo_by_id[v["id"]] = v
    master = {r["id"]: r for r in jsonlines(proj_dir / "store-search.jsonl")}
    if set(geo_by_id) != set(master):
        raise ValueError("Store and geo ID mismatch")
    kept_stores = {sid for sid, q in geo_by_id.items() if q["active"] or q["products"] > 0}
    delivery_triangles = geo["triangles"]
    delivery_points = {
        str(r[0]): [r[1], r[2], [i for i in r[3] if i in kept_stores]]
        for r in geo["points"]
    }
    times_arr = json.loads((proj_dir / "timestamps.json").read_text(encoding="utf-8"))

    # Dictionary tables (direct MessagePack)
    dict_rows = read_bin_table(native_dir, "dictionary", manifest_src)
    tokens = None
    metadata_obj = {}
    crawl_batches = []
    batch_keys = []
    prod_names = {}
    cat_names = {}
    shared_descs = {}
    for k, raw in dict_rows:
        val = unpack_mp(raw)
        if k == "__tokens":
            tokens = val
        elif k == "__metadata":
            metadata_obj = {mk: mv for mk, mv in val}
        elif k == "__crawl_batches":
            crawl_batches = val
        elif k == "__batch_keys":
            batch_keys = val
        elif k == "shared_descs":
            for i, s in enumerate(val):
                shared_descs[i] = s
        elif k.startswith("product_name:"):
            seg = int(k.split(":")[1])
            for i, s in enumerate(val):
                prod_names[seg * 2048 + i] = s
        elif k.startswith("category:"):
            seg = int(k.split(":")[1])
            for i, s in enumerate(val):
                cat_names[seg * 2048 + i] = s

    max_cat = max(cat_names.keys(), default=-1)
    cat_arr = [cat_names.get(i, "") for i in range(max_cat + 1)]

    # Store base rows (needed before expanding header URLs)
    stores_raw = list(jsonlines(native_dir / "relational_stores.jsonl"))
    store_lookup = {}
    for st in stores_raw:
        uhex = st["uuid"][2:] if isinstance(st["uuid"], str) and st["uuid"].startswith("\\x") else bytes(st["uuid"]).hex()
        store_lookup[st["id"]] = (st["name"], bytes.fromhex(uhex), uhex)

    # Frontend index: store headers + direct deal cards
    idx_rows = read_bin_table(native_dir, "relational_frontend_index", manifest_src)
    idx_map = dict(idx_rows)
    geo_manifest = unpack_mp(idx_map["geo_manifest"])
    header_keys = {x[0] for x in geo_manifest["headers"]}
    headers = {}
    deals_by_store = {}
    for k, raw in idx_rows:
        if k in header_keys:
            for h in unpack_mp(raw):
                h = list(h)
                sid = h[0]
                sname, ubytes, _ = store_lookup[sid]
                h[5] = expand_store_url(h[5], sname, ubytes)
                headers[sid] = h
        elif k.startswith("sql-deal:"):
            sid = int(k.split(":")[1])
            deals_by_store[sid] = {row[0]: (row[1], row[2]) for row in decode_detail(raw)}

    # Prices
    prices_map = {
        r["id"]: [r["original_cents"], r["effective_cents"], r["quantity"], r["promotion"]]
        for r in jsonlines(native_dir / "relational_prices.jsonl")
    }

    # Search rows (columnar per store from projection/search.jsonl)
    search_by_store = {}
    for r in jsonlines(proj_dir / "search.jsonl"):
        search_by_store[r[0]] = r

    # Shop chunks (native-indexed-v2 binary)
    shop_chunks_decoded = ChunkReader(native_dir, "shop_chunks", manifest_src, decode_detail)

    # Optional per-item Uber Eats deep-link metadata (item_b64, section_uuid, subsection_uuid)
    item_links_by_store = {}
    links_path = native_dir / "item-links.jsonl"
    if links_path.is_file():
        for sid, uuids, entries in jsonlines(links_path):
            item_links_by_store[sid] = {ord0: (item_b64, uuids[si], uuids[sbi]) for ord0, item_b64, si, sbi in entries}

    # Group active stores into geo-grid cells
    cells_stores = defaultdict(list)
    store_cell = {}
    store_uuid_to_id = {}
    store_price_cents_by_ord = {}

    for st in stores_raw:
        sid = st["id"]
        if sid not in kept_stores:
            continue
        q = geo_by_id[sid]
        m_sr = master[sid]
        lat, lon, active, rating = q["lat"], q["lon"], q["active"], q["rating"]
        if not active or lat is None or lon is None:
            continue
        ck = cell_key(lat, lon)
        store_cell[str(sid)] = ck
        _, _, uhex = store_lookup[sid]
        uuid_str = f"{uhex[:8]}-{uhex[8:12]}-{uhex[12:16]}-{uhex[16:20]}-{uhex[20:]}"
        store_uuid_to_id[uuid_str] = sid
        h = headers.get(sid) or [sid, -1, -1, 0, "", "", 0, 0, 0, 0]
        cells_stores[ck].append((st, q, m_sr, uuid_str, lat, lon, rating, h))

    data_root = out_dir / "data" / gen
    cells_dir = data_root / "cells"
    links_dir = data_root / "links"
    hist_dir = data_root / "hist"
    cells_meta = {}
    total_active_stores = 0
    total_active_products = 0

    store_link_block = {}
    link_block_sizes = []
    link_buf = []
    link_est_bytes = 0
    link_target_bytes = min(LINK_BLOCK_TARGET_BYTES, max(1024, max_file_bytes // 2))

    pending_links = deque()

    def compress_link_blocks(stores_entries):
        if not stores_entries:
            return []
        gz = gzip.compress(encode_link_block(stores_entries), compresslevel=9, mtime=0)
        if len(gz) >= max_file_bytes:
            if len(stores_entries) > 1:
                mid = len(stores_entries) // 2
                return compress_link_blocks(stores_entries[:mid]) + compress_link_blocks(stores_entries[mid:])
            raise ValueError(
                f"Single store {stores_entries[0][0]} link block exceeds max_file_bytes ({len(gz)} >= {max_file_bytes})"
            )
        return [(gz, [sid for sid, _ in stores_entries])]

    def finish_links():
        for gz, ids in pending_links.popleft().result():
            bi = len(link_block_sizes)
            links_dir.mkdir(parents=True, exist_ok=True)
            (links_dir / f"{bi:03d}.bin.gz").write_bytes(gz)
            link_block_sizes.append(len(gz))
            for sid0 in ids:
                store_link_block[str(sid0)] = bi

    def flush_links():
        nonlocal link_buf, link_est_bytes
        if not link_buf:
            return
        if len(pending_links) >= 2:
            finish_links()
        pending_links.append(writers.submit(compress_link_blocks, link_buf))
        link_buf = []
        link_est_bytes = 0

    pending_cells = deque()

    def finish_cell():
        key, job = pending_cells.popleft()
        meta, sc_updates = job.result()
        cells_meta[key] = meta
        if sc_updates:
            store_cell.update(sc_updates)

    for ck, entries in sorted(cells_stores.items()):
        local_names = []
        local_name_map = {}
        local_descs = []
        local_desc_map = {}

        def intern_name(text):
            if text is None:
                text = ""
            idx = local_name_map.get(text)
            if idx is None:
                idx = len(local_names)
                local_name_map[text] = idx
                local_names.append(text)
            return idx

        def intern_desc(text):
            if text is None:
                return -1
            if text == "":
                return -2
            idx = local_desc_map.get(text)
            if idx is None:
                idx = len(local_descs)
                local_desc_map[text] = idx
                local_descs.append(text)
            return idx

        cell_store_arr = []
        cell_items = {}
        cell_products = 0

        # Geographic chunks use Morton order while cell output preserves
        # store order. Read each relevant chunk once per cell, keeping only
        # that cell's records, rather than repeatedly decoding random chunks.
        detail_by_store = {}
        for st, q, m_sr, uuid_str, lat, lon, rating, h in sorted(entries, key=lambda row: row[-1][6]):
            sid = st["id"]
            sr = search_by_store.get(sid)
            if not sr or not sr[1]:
                continue
            chunk = shop_chunks_decoded.get(h[6])
            rec = chunk[3][h[7]] if chunk and h[7] < len(chunk[3]) else None
            detail_by_store[sid] = (rec, chunk[2] if chunk else [])
        for st, q, m_sr, uuid_str, lat, lon, rating, h in entries:
            sid = st["id"]
            cell_store_arr.append([
                sid, uuid_str, st["name"], st["city"] or "", st["locality"] or "",
                lat, lon, rating, st["review_count"] or 0, m_sr["name_rank"], m_sr["search_norm"],
                q["products"], q["current_count"], q["ref_count"], q["promos"],
                q["new_stores"], q["new_products"], q["deals"], q["max_savings"],
                h[1], h[2], h[3], h[4] or "", h[5] or "",
            ])

            sr = search_by_store.get(sid)
            if not sr or not sr[1]:
                continue
            _, name_ids, category_ids, price_ids, flags_arr, disc_arr, sav_arr, ver_arr, seen_ids, first_ids = sr
            n = len(name_ids)

            rec, chunk_descs = detail_by_store.pop(sid)
            sm = rec[0] if rec else [-1, -1, 0]
            cols = rec[1] if rec else None

            if cols:
                c_dr = unpack_col(cols[3], n)
                c_price = unpack_col(cols[4], n)
                c_mq_price = unpack_col(cols[5], n)
                c_mq_eff = unpack_col(cols[6], n)
                c_eff = unpack_col(cols[7], n)
                c_qty = unpack_col(cols[8], n)
                c_mq_qty = unpack_col(cols[9], n)
                c_ptype = unpack_col(cols[10], n)
                c_mq_ptype = unpack_col(cols[11], n)
                c_url = unpack_col(cols[12], n)
                c_first = unpack_col(cols[13], n)
                c_last = unpack_col(cols[15], n)
                c_bf = unpack_col(cols[18], n)
                c_ev = unpack_col(cols[19], n)
                c_ref = unpack_col(cols[20], n)
                c_sd_ref = unpack_col(cols[21], n)
                c_sd_pct = unpack_col(cols[22], n)
                c_sd_amt = unpack_col(cols[23], n)
                c_vd_pct = unpack_col(cols[33], n)
                c_disp_orig = unpack_col(cols[34], n)
                c_npromo = unpack_col(cols[35], n)
                c_avail = unpack_col(cols[36], n)
                c_clabel = unpack_col(cols[37], n)
            else:
                c_dr = [-1] * n
                c_price = c_mq_price = c_mq_eff = c_eff = c_qty = c_mq_qty = [0] * n
                c_ptype = c_mq_ptype = c_first = c_last = c_bf = c_ev = [0] * n
                c_url = [None] * n
                c_ref = c_sd_ref = [-99] * n
                c_sd_pct = c_sd_amt = c_vd_pct = [0] * n
                c_disp_orig = c_npromo = c_avail = c_clabel = [-1] * n

            s_deals = deals_by_store.get(sid, {})
            s_links = item_links_by_store.pop(sid, None) or {}
            store_url = h[5] or ""
            items_out = []
            price_cents_arr = []
            active_store_links = []

            for ord0 in range(n):
                flags = flags_arr[ord0]
                if not (flags & 1):
                    price_cents_arr.append(0)
                    continue
                pr = prices_map[price_ids[ord0]]
                has_vprice = bool((flags & 128) and pr[1] > 0)
                price0 = pr[0] / 100.0 if c_price[ord0] == 0 else decompact_float(c_price[ord0][0])
                price_cents_arr.append(int(math.floor((price0 or 0.0) * 100.0 + 0.5)))
                mq_price = price0 if c_mq_price[ord0] == 0 else decompact_float(c_mq_price[ord0][0])
                mq_eff = (pr[1] / 100.0 if has_vprice else None) if c_mq_eff[ord0] == 0 else decompact_float(c_mq_eff[ord0][0])
                v_eff = c_eff[ord0]
                eff = price0 if v_eff == 0 else (None if v_eff == -1 else (mq_eff if v_eff == 1 else decompact_float(v_eff[0])))
                qty = pr[2] if c_qty[ord0] == 0 else int(c_qty[ord0][0])
                mq_qty = (pr[2] if has_vprice else None) if c_mq_qty[ord0] == 0 else int(c_mq_qty[ord0][0])
                ptype = pr[3] if c_ptype[ord0] == 0 else tokens["ptype"][c_ptype[ord0][0]]
                mq_ptype = ptype if c_mq_ptype[ord0] == 0 else tokens["ptype"][c_mq_ptype[ord0][0]]
                u0 = short_url(c_url[ord0], store_url)
                u_ov = None if u0 == store_url else u0
                first_ts_id = seen_ids[ord0] if c_first[ord0] == 0 else c_first[ord0][0]
                last_ts_id = c_last[ord0]
                dr = c_dr[ord0]
                desc_val = None if dr == -1 else ("" if dr == -2 else (shared_descs.get(dr, "") if dr >= 0 else chunk_descs[-dr - 3]))
                disp_orig = None if c_disp_orig[ord0] in (-1, -2) else decompact_cents(c_disp_orig[ord0][0])
                ref0 = price0 if c_ref[ord0] == -99 else decompact_float(c_ref[ord0])
                sd_ref = ref0 if c_sd_ref[ord0] == -99 else (price0 if c_sd_ref[ord0] == -98 else decompact_float(c_sd_ref[ord0]))
                disc_val = disc_arr[ord0] or 0.0
                sav_val = sav_arr[ord0] or 0.0
                ver_val = ver_arr[ord0] or 0.0
                sd_pct = disc_val if c_sd_pct[ord0] == 0 else num_dec(c_sd_pct[ord0][0])
                sd_amt = sav_val if c_sd_amt[ord0] == 0 else num_dec(c_sd_amt[ord0][0])
                vd_pct = None if c_vd_pct[ord0] == 0 else num_dec(c_vd_pct[ord0][0])

                deal_info = None
                if ord0 in s_deals:
                    d_started, d_card = s_deals[ord0]
                    deal_info = [
                        d_started, num_dec(d_card[1]), num_dec(d_card[2]), num_dec(d_card[3]),
                        d_card[4] or "", d_card[5] or "", int(d_card[6]) if d_card[6] else 1,
                    ]

                raw_link = s_links.get(ord0)
                if raw_link:
                    item_b = _b64_to_uuid_bytes(raw_link[0])
                    sec_b = _str_to_uuid_bytes(raw_link[1])
                    sub_b = _str_to_uuid_bytes(raw_link[2])
                    if item_b and sec_b and sub_b:
                        active_store_links.append((ord0, item_b, sec_b, sub_b))

                row = [
                    ord0,
                    intern_name(prod_names.get(name_ids[ord0], "")),
                    category_ids[ord0],
                    price_ids[ord0],
                    flags,
                    disc_val,
                    sav_val,
                    ver_val,
                    seen_ids[ord0],
                    first_ids[ord0],
                    intern_desc(desc_val),
                    price0, mq_price, mq_eff, eff,
                    qty, mq_qty, ptype, mq_ptype,
                    u_ov, first_ts_id, last_ts_id,
                    c_bf[ord0], c_ev[ord0],
                    ref0, sd_ref, sd_pct, sd_amt, vd_pct, disp_orig,
                    c_npromo[ord0], c_avail[ord0], c_clabel[ord0],
                    sm[0], sm[1], sm[2],
                ]
                if deal_info is not None:
                    row.append(deal_info)
                items_out.append(row)
            cell_products += len(items_out)
            cell_items[str(sid)] = items_out
            store_price_cents_by_ord[sid] = price_cents_arr
            if active_store_links:
                link_buf.append((sid, active_store_links))
                link_est_bytes += len(active_store_links) * 18 + 8
                if link_est_bytes >= link_target_bytes:
                    flush_links()

        # Keep a bounded number of immutable cell payloads while gzip runs.
        if len(pending_cells) >= 4:
            finish_cell()
        job = writers.submit(
            write_cell_shard, cells_dir, ck, local_names, local_descs,
            cell_store_arr, cell_items, max_file_bytes,
        )
        pending_cells.append((ck, job))
        total_active_stores += len(cell_store_arr)
        total_active_products += cell_products

    while pending_cells:
        finish_cell()
    flush_links()
    while pending_links:
        finish_links()
    total_cell_bytes = sum(cell["bytes"] for cell in cells_meta.values())
    total_link_bytes = sum(link_block_sizes)

    shop_chunks_decoded.close()
    del shop_chunks_decoded
    item_links_by_store.clear()

    # Build lossless history buckets (all crawl batch observations preserved)
    hist_chunks_decoded = ChunkReader(native_dir, "history_chunks", manifest_src, decode_detail)
    buckets = [{} for _ in range(HIST_BUCKETS)]
    # The output store order is retained below, but decoding in chunk order
    # avoids rereading the same giant history frame for random store UUIDs.
    history_order = sorted(store_cell, key=lambda sid: (headers.get(int(sid)) or [0]*10)[8])
    for sid_str in history_order:
        sid = int(sid_str)
        h = headers.get(sid)
        if not h or len(h) < 10 or not h[8]:
            continue
        hc = hist_chunks_decoded.get(h[8])
        if not hc or h[9] >= len(hc):
            continue
        rec = hc[h[9]]
        if not rec:
            continue
        ids, offsets, mids_c, menus_c, masks, one, two, three, combined, exM_c, exP_c, exBuy_c, exFree_c, exRaw = rec
        total = offsets[-1]
        mids = unpack_col(mids_c, total)
        menus = unpack_col(menus_c, total)
        exM = unpack_col(exM_c, len(combined)) if combined else []
        exP = unpack_col(exP_c, len(two)) if two else []
        exBuy = unpack_col(exBuy_c, len(one)) if one else []
        exFree = unpack_col(exFree_c, len(one)) if one else []
        comb_idx = {v: i for i, v in enumerate(combined)}
        one_idx = {v: i for i, v in enumerate(one)}
        two_idx = {v: i for i, v in enumerate(two)}
        three_idx = {v: i for i, v in enumerate(three)}
        masks_hex = [bytes(m).hex() for m in masks]
        cur_prices = store_price_cents_by_ord.get(sid, [])

        store_hist = {}
        for ix, ord0 in enumerate(ids):
            cur_p = cur_prices[ord0] if ord0 < len(cur_prices) else 0
            variants = []
            for v in range(offsets[ix], offsets[ix + 1]):
                m = menus[v]
                if m in (-1, -2):
                    menu = decompact_cents(exM[comb_idx[v]])
                    if menu is None:
                        menu = cur_p
                    if m == -1:
                        kind0 = 1
                        buy0 = int(exBuy[one_idx[v]])
                        free0 = int(exFree[one_idx[v]])
                        received = buy0 + free0
                        payable = menu * buy0
                    else:
                        kind0 = 2
                        buy0, free0, received = 1, 0, 1
                        payable = decompact_cents(exP[two_idx[v]]) or 0
                elif m == -3:
                    f = exRaw[three_idx[v]]
                    menu, kind0, buy0, free0, received, payable = int(f[0]), int(f[1]), int(f[2]), int(f[3]), int(f[4]), int(f[6])
                else:
                    kind0 = 0
                    menu = decompact_cents(m)
                    if menu is None:
                        menu = cur_p
                    buy0, free0, received, payable = 1, 0, 1, menu
                if menu > 0 and received > 0 and payable > 0:
                    variants.append([masks_hex[mids[v]], menu, kind0, buy0, free0, received, payable])
            if variants:
                store_hist[str(ord0)] = variants
        if store_hist:
            buckets[sid % HIST_BUCKETS][sid_str] = store_hist

    hist_chunks_decoded.close()
    del hist_chunks_decoded
    # Restore the exact previous serialization order and compressed sizes.
    ordered_buckets = [{} for _ in range(HIST_BUCKETS)]
    for sid_str in store_cell:
        bi = int(sid_str) % HIST_BUCKETS
        records = buckets[bi].pop(sid_str, None)
        if records is not None:
            ordered_buckets[bi][sid_str] = records
    buckets = ordered_buckets

    def _write_history(pair):
        bi, bdata = pair
        return write_hist_bucket(hist_dir, bi, bdata, max_file_bytes)

    hist_results = list(writers.map(_write_history, enumerate(buckets)))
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
    # Scope immutable caching strictly to versioned shard directories so /data/latest.json
    # never inherits conflicting immutable headers on Cloudflare Pages.
    # Allow cross-origin reads from both CF Pages primary UI and GitHub Pages backup UI.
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

    summary = {
        "generation": gen,
        "batch": batch,
        "sha256": sha,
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
        "source_bytes": manifest_src.get("source_bytes", 0),
    }
    print("FRT_CF_SHARDS=" + json.dumps(summary), flush=True)
    return summary


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--native", type=Path, required=True)
    p.add_argument("--projection", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    build_from_native(a.native, a.projection, a.out)


if __name__ == "__main__":
    main()
