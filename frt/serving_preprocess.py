"""FRT-only worker serving preparation. Canonical State and global V3 IDs stay unchanged."""
import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import msgpack
import zstandard as zstd
from compact_checkpoint import KINDS, binary_uuid
from compact_web_v2 import _collect_token_candidates
from relational_overlay_v9 import project_overlay_inventory

FIELDS = ("product_name", "category", "description")
FORMAT = "frt-serving-preprocess-v1"
TW = timezone(timedelta(hours=8))

def latest_for_plan(plan):
    times = [str(row[1]) for row in (plan.get("previous") or {}).get("batches", []) if row[1]]
    times.extend(datetime.strptime(b, "%Y%m%d%H%M%S").replace(tzinfo=TW).isoformat()
                 for b in plan["selected_batches"])
    if not times:
        raise ValueError("Missing verified source date")
    return max(times)

def scoped_for_plan(plan):
    staged = (plan.get("staged") or {}).get(plan.get("batch_id")) or {}
    if "scoped" in staged:
        return bool(staged["scoped"])
    meta = (plan.get("previous") or {}).get("metadata") or {}
    if "scoped" in meta:
        return str(meta["scoped"]).lower() in ("1", "true", "yes")
    if not plan.get("selected_batches") and plan.get("previous"):
        batches = plan["previous"].get("batches") or []
        stores = int(plan.get("stores") or len(plan.get("weights") or {}))
        if batches and stores and int(batches[-1][2] or 0) < stores:
            return True
    return False

def history_rows(store, products, quotes, indices):
    ids = {p["product_uuid"]: i for i, p in enumerate(products)}
    groups = defaultdict(lambda: defaultdict(int))
    for batch, s, pid, at, menu, kind, buy, free, received, original, payable, _ in quotes:
        fields = (menu, KINDS.index(kind), buy, free, received, original, payable)
        bit = 1 << indices[(batch, at)]
        ordinal = ids[pid]
        if s != store["store_uuid"] or groups[ordinal][fields] & bit:
            raise ValueError("Invalid verified historical observation")
        groups[ordinal][fields] |= bit
    return {ordinal: [[list(fields), mask.to_bytes((mask.bit_length()+7)//8, "little")]
                      for fields, mask in sorted(variants.items())]
            for ordinal, variants in sorted(groups.items())}

def prepare_shop(shop, latest, raw_sha, *, scoped=False):
    store, products, quotes = shop
    products = sorted(products, key=lambda p: p["product_uuid"])
    products = [{**p, "catalog_web": json.loads(p.get("catalog_web") or "{}")
                 if isinstance(p.get("catalog_web"), str) else p.get("catalog_web") or {}}
                for p in products]
    sid = store["store_uuid"]
    tokens = {field: sorted({p[field] for p in products if isinstance(p.get(field), str)})
              for field in FIELDS}
    counts = {"stores": 1, "products": len(products), "observations": len(quotes)}
    logical = SimpleNamespace(scoped=scoped, parts=[SimpleNamespace(d=tokens)], shops=lambda: iter([(store, products, quotes)]),
                              stats=lambda: counts, batch_rows=lambda: [(None, latest)])
    projection = project_overlay_inventory(logical, include_definitions=True)
    raw_id = binary_uuid(sid)
    source = SimpleNamespace(f_shops=projection["fast_shops"], store_rows={1: raw_id},
                             raw_stores={raw_id: (store, products)},
                             get_s=lambda row, key: row.get(key),
                             get_p=lambda row, key: row.get(key))
    *candidates, freq = _collect_token_candidates(source)
    keys = sorted({(q[0], q[3]) for q in quotes}, key=lambda k: (k[1], k[0]))
    history = history_rows(store, products, quotes, {key:i for i,key in enumerate(keys)})
    return {"format": FORMAT, "sid": sid, "raw_sha": raw_sha, "latest": latest, "scoped": bool(scoped),
            "counts": counts, "tokens": tokens, "defs": [list(row[1:]) for row in projection["def_rows"]],
            "store": list(projection["store_full_rows"][0]), "quick": projection["fast_shops"][0],
            "prices": list(projection["price_by_id"].items()), "candidates": [sorted(s) for s in candidates],
            "freq": list(freq.items()), "keys": keys, "history": history}

def encode_prepared(data):
    return zstd.ZstdCompressor(level=3).compress(msgpack.packb(data, use_bin_type=True))

def decode_prepared(frame, sid, raw_sha, latest, *, scoped=False):
    data = msgpack.unpackb(zstd.ZstdDecompressor().decompress(frame), raw=False, strict_map_key=False)
    if (data.get("format") != FORMAT or data.get("sid") != sid or data.get("raw_sha") != raw_sha
            or data.get("latest") != latest or bool(data.get("scoped", False)) != bool(scoped)
            or data["counts"]["stores"] != 1
            or data["store"][1] != binary_uuid(sid)):
        raise ValueError("Worker serving preparation identity mismatch")
    return data

def remap_history(data, indices):
    # Local bit masks are remapped to the verified, globally sorted batch indices.
    mapping = [1 << indices[tuple(key)] for key in data["keys"]]
    cache = {}
    def remap(mask):
        if mask in cache:
            return cache[mask]
        bits = int.from_bytes(mask, "little")
        value = 0
        while bits:
            bit = bits & -bits
            i = bit.bit_length() - 1
            if i >= len(mapping):
                raise ValueError("Invalid local historical batch index")
            value |= mapping[i]
            bits ^= bit
        result = value.to_bytes((value.bit_length()+7)//8, "little")
        cache[mask] = result
        return result
    return {ordinal: [[list(fields), remap(mask)] for fields, mask in variants]
            for ordinal, variants in data["history"].items()}

def merge_projection(prepared, tokens, source_counts):
    """Same ID order as project_overlay_inventory and _build_token_pools.

    Store UUID order determines original price IDs; rating/store-ID order determines
    frequency ties. The final encoder still chooses every global ID and V3 codec.
    """
    maps = {f: {str(x):i for i,x in enumerate(tokens[f])} for f in FIELDS}
    definitions, prices, full, fast = set(), {}, [], []
    candidates = [set() for _ in range(10)]
    frequencies, counts = {}, Counter()
    for store_id, data in enumerate(prepared, 1):
        local_maps = [[maps[f][str(x)] for x in data["tokens"][f]] for f in FIELDS]
        def token(field, value):
            # The original overlay looks up str(value or "") globally. A missing
            # field in this store may resolve to the real empty-string token from
            # another store; do not mistake local absence for global absence.
            return maps[FIELDS[field]].get("", -1) if value == -1 else local_maps[field][value]
        for a,b,c in data["defs"]:
            definitions.add((token(0,a), token(1,b), token(2,c)))
        price_map = {}
        for local, price in data["prices"]:
            price = tuple(price)
            if price not in prices:
                prices[price] = len(prices)+1
            price_map[local] = prices[price]
        row = list(data["store"]);row[0] = store_id
        full.append(tuple(row))
        quick = data["quick"];quick[0] = store_id
        for p in quick[11]:
            p[1] = token(0,p[1]);p[2] = token(1,p[2]);p[3] = price_map[p[3]]
        fast.append(quick)
        if len(data["candidates"]) != len(candidates):
            raise ValueError("Invalid worker token candidates")
        for target, values in zip(candidates, data["candidates"]):
            target.update(values)
        frequencies[store_id] = [(price_map[k],n) for k,n in data["freq"]]
        counts["stores"] += 1
        counts["links"] += len(quick[11])
        counts["observations"] += data["counts"]["observations"]
        if len(quick[11]) != data["counts"]["products"]:
            raise ValueError("Worker serving product count differs")
    counts["definitions"] = len(definitions)
    counts["prices"] = len(prices)
    if any(counts[a] != source_counts[b] for a,b in
           (("stores","stores"),("links","products"),("observations","observations"))):
        raise ValueError("Worker serving inventory differs")
    fast.sort(key=lambda s: (-(float(s[6]) if s[6] is not None else 0),s[0]))
    freq = Counter()
    for s in fast:
        for price,n in frequencies[s[0]]:
            freq[price] += n
    return {"store_full_rows": full, "fast_shops": fast, "price_by_id": {v:k for k,v in prices.items()},
            "counts": counts, "token_candidates": (*candidates, freq)}
