"""Read verified per-store State frames directly for the existing FRT SQL encoder."""
from collections import defaultdict
from functools import lru_cache
import io
import json
import shutil
import tempfile
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"src"), str(ROOT/"src/fr_db")]
import msgpack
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
        self._serving_caches = []
        self.frame_decodes = 0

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
        self.frame_decodes += 1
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
        for cache in self._serving_caches:cache.close()
        self._serving_caches.clear()
        self._file.close()


def history_rows(store,products,quotes,indices):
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


class ServingCache:
    """Project each verified State shop once into reusable, disk-backed compact rows.

    Only two decoded stores/history maps are held by the readers. The private
    scratch files are never uploaded or treated as canonical State. A disk
    reserve preserves the old streaming path if scratch space is insufficient.
    """
    RESERVE = 2 * 1024**3
    def __init__(self, collection, sc, pc, keys):
        self.collection,self.sc,self.pc=collection,sc,pc
        self.indices={tuple(key):i for i,key in enumerate(keys)}
        self.limit=max(0,shutil.disk_usage(collection.directory).free-self.RESERVE)
        self.used=0;self.entries={};self.history_entries={}
        self.rowfile=tempfile.TemporaryFile(dir=collection.directory)
        try:self.histfile=tempfile.TemporaryFile(dir=collection.directory)
        except BaseException:
            self.rowfile.close();raise
        self.closed=False;self.fallback_reads=0

    def project_rows(self, store, products):
        return [[store[c] for c in self.sc], [[p[c] for c in self.pc] for p in products]]

    def _append(self, file, data):
        offset=file.tell()
        file.write(data)
        return offset,len(data)

    def shops(self):
        for sid in self.collection.ids():
            store,products,quotes=self.collection.shop(sid)
            # Keep original canonical shop immutable for verification/fallback.
            if self.used < self.limit:
                # Parse nested catalog once; both inventory and subsequent
                # encoder passes reuse the same decoded object representation.
                products=[{**p,"catalog_web":json.loads(p.get("catalog_web") or "{}")} for p in products]
                rows=msgpack.packb(self.project_rows(store,products),use_bin_type=True)
                history=msgpack.packb(history_rows(store,products,quotes,self.indices),use_bin_type=True)
                size=len(rows)+len(history)
                if size<=self.limit-self.used:
                    self.entries[sid]=self._append(self.rowfile,rows)
                    self.history_entries[sid]=self._append(self.histfile,history)
                    self.used+=size
                else:self.limit=self.used
            yield store,products,quotes
        self.rowfile.flush();self.histfile.flush()
        print("FRT_STATE_CACHE="+json.dumps({"stores":len(self.entries),"total":len(self.collection.index),
              "scratch_bytes":self.used,"frame_decodes":self.collection.frame_decodes}),flush=True)

    @staticmethod
    def _read(file, span):
        offset,size=span
        file.seek(offset)
        data=file.read(size)
        if len(data)!=size:raise ValueError("Truncated State serving cache")
        return msgpack.unpackb(data,raw=False,strict_map_key=False)

    def rows(self,sid):
        sid=text_uuid(sid)
        if sid in self.entries:return self._read(self.rowfile,self.entries[sid])
        self.fallback_reads+=1
        store,products,_=self.collection.shop(sid)
        return self.project_rows(store,products)

    def history(self,sid):
        sid=text_uuid(sid)
        if sid in self.history_entries:return self._read(self.histfile,self.history_entries[sid])
        self.fallback_reads+=1
        return history_rows(*self.collection.shop(sid),self.indices)

    def close(self):
        if not self.closed:
            self.rowfile.close();self.histfile.close();self.closed=True
            print("FRT_STATE_CACHE_END="+json.dumps({"stores":len(self.entries),"scratch_bytes":self.used,
                  "fallback_reads":self.fallback_reads,"frame_decodes":self.collection.frame_decodes}),flush=True)


class ShopRows:
    def __init__(self, collection, sc, pc, cache=None):
        self.collection, self.sc, self.pc, self.cache = collection, sc, pc, cache

    @lru_cache(maxsize=2)
    def __getitem__(self, sid):
        if self.cache is not None:return self.cache.rows(sid)
        store, products, _ = self.collection.shop(text_uuid(sid))
        return [store[c] for c in self.sc], [[p[c] for c in self.pc] for p in products]


class HistoryRows:
    def __init__(self, collection, keys, cache=None):
        self.collection,self.cache=collection,cache
        self.indices={tuple(key):i for i,key in enumerate(keys)}

    @lru_cache(maxsize=2)
    def __getitem__(self, sid):
        if self.cache is not None:return self.cache.history(sid)
        return history_rows(*self.collection.shop(text_uuid(sid)),self.indices)


def load_serving_source(collection,*,reuse_parsed=True):
    m = collection.manifest
    sc, pc = m["store_columns"], m["product_columns"]
    keys = m["batch_keys"]
    cache=ServingCache(collection,sc,pc,keys) if reuse_parsed else None
    if cache is not None:collection._serving_caches.append(cache)
    logical = SimpleNamespace(parts=[SimpleNamespace(d=m["tokens"])], meta=collection.meta,
                              shops=cache.shops if cache is not None else collection.shops, stats=collection.stats,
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
        price_rows=projection["price_by_id"], raw_stores=ShopRows(collection, sc, pc, cache),
        raw_ph=HistoryRows(collection, keys, cache), p_idx={c: i for i,c in enumerate(pc)},
        s_idx={c: i for i,c in enumerate(sc)}, ck_names=[]
    ), rows
