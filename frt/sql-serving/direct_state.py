"""Read verified per-store State frames directly for the existing FRT SQL encoder."""
from collections import defaultdict
from functools import lru_cache
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"src"), str(ROOT/"src/fr_db")]
import zstandard as zstd
from compact_checkpoint import KINDS, text_uuid
from fr_db.compact_web_adapter import DecodedSource
from relational_overlay_v9 import project_overlay_inventory
from state_pack import read_index, load_shop


class StateCollection:
    def __init__(self, directory, plan):
        self.directory = Path(directory)
        self.pack = self.directory/"stores.pack.zst"
        self.index = read_index((self.directory/"stores.index.json.zst").read_bytes())
        with (self.directory/"verified.json.zst").open("rb") as f:
            with zstd.ZstdDecompressor().stream_reader(f) as stream:
                self.manifest = json.load(io.TextIOWrapper(stream, encoding="utf-8"))
        m = self.manifest
        if (m["format"] != "frt-db16-verified-state-v1"
                or m["source_run_id"] != plan["source_run_id"]
                or m["metadata"]["latest_batch"] != plan["batch_id"]
                or m["counts"]["stores"] != len(self.index)
                or not set(self.index).issubset(plan["weights"])):
            raise ValueError("Verified State identity mismatch")
        cursor = 0
        for offset, size, sha in sorted(self.index.values()):
            if offset != cursor or size <= 0 or len(sha) != 64:
                raise ValueError("Verified State index is not contiguous")
            cursor += size
        if cursor != self.pack.stat().st_size:
            raise ValueError("Verified State size mismatch")
        self.meta = m["metadata"]
        self._file = self.pack.open("rb")

    def ids(self):
        return sorted(self.index)

    def metadata(self):
        return self.meta

    def batch_rows(self):
        return self.manifest["batches"]

    def stats(self):
        return self.manifest["counts"]

    @lru_cache(maxsize=2)
    def shop(self, sid):
        def read(offset, size):
            self._file.seek(offset)
            return self._file.read(size)
        shop = load_shop(sid, self.index, read)
        if shop is None:
            raise ValueError("Missing verified State")
        # Match CompactStore.put_shop's original SKU ordinal contract.
        shop[1].sort(key=lambda p: p["product_uuid"])
        return shop

    def shops(self):
        for sid in self.ids():
            yield self.shop(sid)

    def close(self):
        self.shop.cache_clear()
        self._file.close()


class ShopRows:
    def __init__(self, collection, sc, pc):
        self.collection, self.sc, self.pc = collection, sc, pc

    @lru_cache(maxsize=2)
    def __getitem__(self, sid):
        store, products, _ = self.collection.shop(text_uuid(sid))
        return [store[c] for c in self.sc], [[p[c] for c in self.pc] for p in products]


class HistoryRows:
    def __init__(self, collection, keys):
        self.collection = collection
        self.indices = {tuple(key): i for i, key in enumerate(keys)}

    def __getitem__(self, sid):
        store, products, quotes = self.collection.shop(text_uuid(sid))
        ids = {p["product_uuid"]: i for i, p in enumerate(products)}
        groups = defaultdict(lambda: defaultdict(int))
        for batch, s, pid, at, menu, kind, buy, free, received, original, payable, _ in quotes:
            fields = (menu, KINDS.index(kind), buy, free, received, original, payable)
            key = (batch, at)
            bit = 1 << self.indices[key]
            ordinal = ids[pid]
            if s != store["store_uuid"] or groups[ordinal][fields] & bit:
                raise ValueError("Invalid verified historical observation")
            groups[ordinal][fields] |= bit
        return {ordinal: [[list(fields), mask.to_bytes((mask.bit_length()+7)//8, "little")]
                          for fields, mask in sorted(variants.items())]
                for ordinal, variants in sorted(groups.items())}


def load_serving_source(collection):
    m = collection.manifest
    sc, pc = m["store_columns"], m["product_columns"]
    keys = m["batch_keys"]
    logical = SimpleNamespace(parts=[SimpleNamespace(d=m["tokens"])], meta=collection.meta,
                              shops=collection.shops, stats=collection.stats,
                              batch_rows=collection.batch_rows)
    projection = project_overlay_inventory(logical, include_sql_links=False)
    rows = projection["store_full_rows"]
    return DecodedSource(
        meta_rows={"format": "foodradar-relational-overlay-v9", "counts": dict(projection["counts"]),
                   "batch": collection.meta["latest_batch"],
                   "original_bytes": collection.pack.stat().st_size,
                   "source_codec": "compact-original-v3", "inventory_materialized": False,
                   "inventory_source": "canonical-compact-product-rows"},
        dicts={"__crawl_batches": [list(r) for r in collection.batch_rows()],
               "__batch_keys": [list(k) for k in keys],
               "__metadata": [list(r) for r in sorted(collection.meta.items())]},
        f_shops=projection["fast_shops"], store_rows={int(r[0]): bytes(r[1]) for r in rows},
        price_rows=projection["price_by_id"], raw_stores=ShopRows(collection, sc, pc),
        raw_ph=HistoryRows(collection, keys), p_idx={c: i for i,c in enumerate(pc)},
        s_idx={c: i for i,c in enumerate(sc)}, ck_names=[]
    ), rows
