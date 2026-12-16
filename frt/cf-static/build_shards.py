"""Build Cloudflare Pages static geo-grid shards from a verified FRT SQL spool.

Produces zero-cost, immutable, gzip-compressed geo cells and lossless price history
buckets ready for `wrangler pages deploy` (Direct Upload, unlimited bandwidth).
"""
import argparse, gzip, hashlib, json, math, os, sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "frt/sql-serving"))
from sql_native_codec import decode as native_decode

GRID_DEG = 0.04
HIST_BUCKETS = 256


def cell_key(lat, lon):
    return f"{math.floor(lat / GRID_DEG)}_{math.floor(lon / GRID_DEG)}"


def read_spool_table(spool, table):
    folder = spool / table
    if not folder.is_dir():
        return []
    rows = []
    for p in sorted(folder.glob("*.json")):
        rows.extend(json.loads(p.read_text(encoding="utf-8")))
    return rows


def decode_hex(s):
    return bytes.fromhex(s[2:]) if isinstance(s, str) and s.startswith("\\x") else bytes(s)


def merge_parts(rows, key_field="key"):
    groups = defaultdict(list)
    for r in rows:
        k = r[key_field]
        if key_field == "key":
            base = k.split(":part:")[0]
            groups[base].append((k, decode_hex(r["payload"])))
        else:
            base = k // 1024
            groups[base].append((k, decode_hex(r["payload"])))
    out = {}
    for base, parts in groups.items():
        parts.sort(key=lambda x: x[0])
        out[base] = b"".join(p for _, p in parts)
    return out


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


def write_gz_json(path, obj):
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    gz = gzip.compress(raw, compresslevel=9, mtime=0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gz)
    return len(gz)


def build_from_spool(spool, out_dir):
    manifest_src = json.loads((spool.parent / "manifest.json").read_text(encoding="utf-8"))
    batch = manifest_src["batch"]
    sha = manifest_src["sha256"]
    gen = f"{batch}_{sha[:16]}"

    meta_rows = read_spool_table(spool, "FRT_relational_meta")
    meta_map = {r["key"]: json.loads(r["value"]) for r in meta_rows}
    delivery_triangles = meta_map.get("delivery_triangles", [])

    dict_blobs = merge_parts(read_spool_table(spool, "FRT_dictionary"), "key")
    idx_blobs = merge_parts(read_spool_table(spool, "FRT_relational_frontend_index"), "key")
    shop_blobs = merge_parts(read_spool_table(spool, "FRT_shop_chunks"), "id")
    hist_blobs = merge_parts(read_spool_table(spool, "FRT_history_chunks"), "id")

    tokens = native_decode(dict_blobs["__tokens"])
    metadata_list = native_decode(dict_blobs["__metadata"])
    metadata_obj = {k: v for k, v in metadata_list}
    crawl_batches = native_decode(dict_blobs["__crawl_batches"])
    batch_keys = native_decode(dict_blobs["__batch_keys"])

    # Global product names, categories, shared descriptions
    prod_names = {}
    cat_names = {}
    shared_descs = {}
    for k, blob in dict_blobs.items():
        if k.startswith("product_name:"):
            seg = int(k.split(":")[1])
            for i, val in enumerate(native_decode(blob)):
                prod_names[seg * 2048 + i] = val
        elif k.startswith("category:"):
            seg = int(k.split(":")[1])
            for i, val in enumerate(native_decode(blob)):
                cat_names[seg * 2048 + i] = val
        elif k.startswith("shared_descs:"):
            seg = int(k.split(":")[1])
            for i, val in enumerate(native_decode(blob)):
                shared_descs[seg * 2048 + i] = val

    max_cat = max(cat_names.keys(), default=-1)
    cat_arr = [cat_names.get(i, "") for i in range(max_cat + 1)]

    # Store headers and deal overlays
    headers = {}
    deals_by_store = {}
    for k, blob in idx_blobs.items():
        if k.startswith("h:"):
            seg = int(k.split(":")[1])
            for i, h in enumerate(native_decode(blob)):
                if h is not None:
                    headers[seg * 256 + i] = h
        elif k.startswith("d:"):
            sid = int(k.split(":")[1])
            deals_by_store[sid] = {row[0]: (row[1], row[2]) for row in native_decode(blob)}

    prices_rows = read_spool_table(spool, "FRT_relational_prices")
    prices_map = {r["id"]: [r["original_cents"], r["effective_cents"], r["quantity"], r["promotion"]] for r in prices_rows}

    time_rows = read_spool_table(spool, "FRT_search_time")
    max_t = max((r["id"] for r in time_rows), default=-1)
    times_arr = [None] * (max_t + 1)
    for r in time_rows:
        times_arr[r["id"]] = r["epoch_ms"]

    delivery_rows = read_spool_table(spool, "FRT_delivery_scope")
    delivery_points = {str(r["id"]): [r["lat"], r["lon"], r["store_ids"]] for r in delivery_rows}

    # Decode search_store rows
    search_by_store = {}
    for r in read_spool_table(spool, "FRT_search_store"):
        search_by_store[r["store_id"]] = r

    # Decode shop_chunks once
    shop_chunks_decoded = {cid: native_decode(blob) for cid, blob in shop_blobs.items()}

    # Group stores into geo-grid cells
    stores_rows = read_spool_table(spool, "FRT_relational_stores")
    cells_stores = defaultdict(list)
    store_cell = {}
    store_uuid_to_id = {}
    store_price_cents_by_ord = {}

    for st in stores_rows:
        sid = st["id"]
        lat = st["geo_lat"] if st["geo_override"] else st["lat"]
        lon = st["geo_lon"] if st["geo_override"] else st["lon"]
        active = st["geo_active"] if st["geo_override"] else (st["active"] != 0)
        if not active or lat is None or lon is None:
            continue
        ck = cell_key(lat, lon)
        store_cell[str(sid)] = ck
        uhex = st["uuid"][2:] if isinstance(st["uuid"], str) and st["uuid"].startswith("\\x") else bytes(st["uuid"]).hex()
        uuid_str = f"{uhex[:8]}-{uhex[8:12]}-{uhex[12:16]}-{uhex[16:20]}-{uhex[20:]}"
        store_uuid_to_id[uuid_str] = sid
        h = headers.get(sid) or [sid, -1, -1, 0, "", "", 0, 0, 0, 0]
        cells_stores[ck].append((st, uuid_str, lat, lon, h))

    data_root = out_dir / "data" / gen
    cells_dir = data_root / "cells"
    hist_dir = data_root / "hist"
    cells_meta = {}
    total_cell_bytes = 0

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

        for st, uuid_str, lat, lon, h in entries:
            sid = st["id"]
            rating = st["geo_rating"] if st["geo_override"] else st["rating"]
            cell_store_arr.append([
                sid, uuid_str, st["name"], st["city"] or "", st["locality"] or "",
                lat, lon, rating, st["review_count"] or 0, st["name_rank"], st["search_norm"],
                st["products"], st["current_count"], st["ref_count"], st["promos"],
                st["new_stores"], st["new_products"], st["deals"], st["max_savings"],
                h[1], h[2], h[3], h[4] or "", h[5] or ""
            ])

            sr = search_by_store.get(sid)
            if not sr or not sr["name_ids"]:
                continue
            n = len(sr["name_ids"])
            cell_products += n

            # Build sparse lookup dicts for disc/sav/ver (supports both compact sparse and legacy dense spools)
            if "disc_ords" in sr:
                disc_map = dict(zip(sr["disc_ords"], sr["disc_vals"]))
                sav_map = dict(zip(sr["disc_ords"], sr["sav_vals"]))
                ver_map = dict(zip(sr["ver_ords"], sr["ver_vals"]))
            else:
                disc_map = {i: v for i, v in enumerate(sr.get("discount_pct", [])) if v}
                sav_map = {i: v for i, v in enumerate(sr.get("savings", [])) if v}
                ver_map = {i: v for i, v in enumerate(sr.get("verified_pct", [])) if v}

            # Decode compact shop chunk record for this store
            chunk = shop_chunks_decoded.get(h[6])
            rec = chunk[3][h[7]] if chunk and h[7] < len(chunk[3]) else None
            chunk_descs = chunk[2] if chunk else []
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
            store_url = h[5] or ""
            items_out = []
            price_cents_arr = []

            for ord0 in range(n):
                flags = sr["flags"][ord0]
                if not (flags & 1):
                    price_cents_arr.append(0)
                    continue
                pr = prices_map[sr["price_ids"][ord0]]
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
                first_ts_id = sr["seen_ids"][ord0] if c_first[ord0] == 0 else c_first[ord0][0]
                last_ts_id = c_last[ord0]
                dr = c_dr[ord0]
                desc_val = None if dr == -1 else ("" if dr == -2 else (shared_descs.get(dr, "") if dr >= 0 else chunk_descs[-dr - 3]))
                disp_orig = None if c_disp_orig[ord0] in (-1, -2) else decompact_cents(c_disp_orig[ord0][0])
                ref0 = price0 if c_ref[ord0] == -99 else decompact_float(c_ref[ord0])
                sd_ref = ref0 if c_sd_ref[ord0] == -99 else (price0 if c_sd_ref[ord0] == -98 else decompact_float(c_sd_ref[ord0]))
                sd_pct = disc_map.get(ord0, 0.0) if c_sd_pct[ord0] == 0 else num_dec(c_sd_pct[ord0][0])
                sd_amt = sav_map.get(ord0, 0.0) if c_sd_amt[ord0] == 0 else num_dec(c_sd_amt[ord0][0])
                vd_pct = None if c_vd_pct[ord0] == 0 else num_dec(c_vd_pct[ord0][0])

                deal_info = None
                if ord0 in s_deals:
                    d_started, d_card = s_deals[ord0]
                    deal_info = [
                        d_started, num_dec(d_card[1]), num_dec(d_card[2]), num_dec(d_card[3]),
                        d_card[4] or "", d_card[5] or "", int(d_card[6]) if d_card[6] else 1
                    ]

                items_out.append([
                    ord0,
                    intern_name(prod_names.get(sr["name_ids"][ord0], "")),
                    sr["category_ids"][ord0],
                    sr["price_ids"][ord0],
                    flags,
                    disc_map.get(ord0, 0.0),
                    sav_map.get(ord0, 0.0),
                    ver_map.get(ord0, 0.0),
                    sr["seen_ids"][ord0],
                    sr["first_ids"][ord0],
                    intern_desc(desc_val),
                    price0, mq_price, mq_eff, eff,
                    qty, mq_qty, ptype, mq_ptype,
                    u_ov, first_ts_id, last_ts_id,
                    c_bf[ord0], c_ev[ord0],
                    ref0, sd_ref, sd_pct, sd_amt, vd_pct, disp_orig,
                    c_npromo[ord0], c_avail[ord0], c_clabel[ord0],
                    sm[0], sm[1], sm[2],
                    deal_info
                ])
            cell_items[str(sid)] = items_out
            store_price_cents_by_ord[sid] = price_cents_arr

        nbytes = write_gz_json(cells_dir / f"{ck}.json.gz", {
            "names": local_names,
            "descs": local_descs,
            "stores": cell_store_arr,
            "items": cell_items,
        })
        total_cell_bytes += nbytes
        cells_meta[ck] = {"stores": len(cell_store_arr), "products": cell_products, "bytes": nbytes}

    # Build lossless history buckets (all crawl batch observations preserved!)
    hist_chunks_decoded = {cid: native_decode(blob) for cid, blob in hist_blobs.items()}
    buckets = [{} for _ in range(HIST_BUCKETS)]
    for sid_str in store_cell:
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

    total_hist_bytes = 0
    for bi, bdata in enumerate(buckets):
        total_hist_bytes += write_gz_json(hist_dir / f"{bi:03d}.json.gz", bdata)

    manifest_out = {
        "format": "cf-static-shards-v1",
        "generation": gen,
        "batch": batch,
        "sha256": sha,
        "grid_deg": GRID_DEG,
        "hist_buckets": HIST_BUCKETS,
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
        "store_uuid_to_id": store_uuid_to_id,
    }
    manifest_bytes = write_gz_json(data_root / "manifest.json.gz", manifest_out)
    (out_dir / "data" / "latest.json").write_text(
        json.dumps({"generation": gen, "batch": batch, "sha256": sha, "manifest": f"data/{gen}/manifest.json.gz"}, separators=(",", ":")),
        encoding="utf-8",
    )
    (out_dir / "_headers").write_text(
        "/data/*\n  Cache-Control: public, max-age=31536000, immutable\n"
        "/data/latest.json\n  Cache-Control: no-store\n"
        "/version.json\n  Cache-Control: no-store\n",
        encoding="utf-8",
    )
    summary = {
        "generation": gen,
        "cells": len(cells_meta),
        "cell_bytes": total_cell_bytes,
        "hist_bytes": total_hist_bytes,
        "manifest_bytes": manifest_bytes,
        "total_bytes": total_cell_bytes + total_hist_bytes + manifest_bytes,
    }
    print("FRT_CF_SHARDS=" + json.dumps(summary), flush=True)
    return summary


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--spool", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    build_from_spool(a.spool, a.out)


if __name__ == "__main__":
    main()
