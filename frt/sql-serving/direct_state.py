"""Read verified per-store State frames directly for the existing FRT SQL encoder."""
from collections import defaultdict
from functools import lru_cache
import io
import json
import hashlib
from contextlib import ExitStack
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
from frt_serving_preprocess import (history_rows, prepare_shop, decode_prepared,
                                    remap_history, merge_projection, scoped_for_plan)


class StateCollection:
    def __init__(self, directory, plan):
        self.scoped = scoped_for_plan(plan)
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
        try:
            self._serving_caches = []
            self.frame_decodes = 0
            self.prepared_index = {}
            self.prepared_files = {}
            self.prepared_stack = ExitStack()
            path = self.directory / "serving-index.json.zst"
            if path.is_file():
                with path.open("rb") as f, zstd.ZstdDecompressor().stream_reader(f) as stream:
                    self.prepared_index = json.load(io.TextIOWrapper(stream, encoding="utf-8"))
                if not set(self.prepared_index).issubset(self.index):
                    raise ValueError("Worker serving roster mismatch")
            self.row_cache_index = {}
            self.row_cache_files = {}
            self.row_cache_stack = ExitStack()
            rc_path = self.directory / "row-cache-index.json.zst"
            if rc_path.is_file() and (self.directory / "row-cache").is_dir():
                with rc_path.open("rb") as f, zstd.ZstdDecompressor().stream_reader(f) as stream:
                    rc = json.load(io.TextIOWrapper(stream, encoding="utf-8"))
                if (rc.get("format") == "frt-db16-row-cache-v1"
                        and rc.get("store_columns") == m["store_columns"]
                        and rc.get("product_columns") == m["product_columns"]
                        and isinstance(rc.get("stores"), dict)
                        and set(rc["stores"]).issubset(self.index)):
                    self.row_cache_index = rc["stores"]
            self.latest = max(str(row[1]) for row in self.batch_rows() if row[1])
        except BaseException:
            self._file.close()
            raise

    def _read_prepared_frame(self, sid):
        filename, offset, size, digest = self.prepared_index[sid]
        if Path(filename).name != filename or offset < 0 or size <= 0:
            raise ValueError("Unsafe worker serving range")
        if filename not in self.prepared_files:
            self.prepared_files[filename] = self.prepared_stack.enter_context(
                (self.directory / "serving-workers" / filename).open("rb"))
        fp = self.prepared_files[filename]
        fp.seek(offset);frame = fp.read(size)
        if len(frame) != size or hashlib.sha256(frame).hexdigest() != digest:
            raise ValueError("Corrupted verified serving frame")
        return decode_prepared(frame, sid, self.index[sid][2], self.latest, scoped=self.scoped)

    def prepared(self, sid, shop):
        if sid not in self.prepared_index:
            return prepare_shop(shop, self.latest, self.index[sid][2], scoped=self.scoped)
        data = self._read_prepared_frame(sid)
        if data["counts"]["products"] != len(shop[1]) or data["counts"]["observations"] != len(shop[2]):
            raise ValueError("Worker serving counts differ from State")
        return data

    def prepared_cached(self, sid):
        filename, offset, size, raw_sha, prod_count, obs_count = self.row_cache_index[sid]
        if Path(filename).name != filename or offset < 0 or size <= 0 or raw_sha != self.index[sid][2]:
            raise ValueError("Row-cache identity mismatch")
        data = self._read_prepared_frame(sid)
        if data["counts"]["products"] != prod_count or data["counts"]["observations"] != obs_count:
            raise ValueError("Worker serving counts differ from State")
        return data

    def read_row_cache(self, sid):
        filename, offset, size, _, _, _ = self.row_cache_index[sid]
        if Path(filename).name != filename or offset < 0 or size <= 0:
            raise ValueError("Unsafe row-cache range")
        if filename not in self.row_cache_files:
            self.row_cache_files[filename] = self.row_cache_stack.enter_context(
                (self.directory / "row-cache" / filename).open("rb"))
        fp = self.row_cache_files[filename]
        fp.seek(offset)
        payload = fp.read(size)
        if len(payload) != size:
            raise ValueError("Truncated prebuilt row-cache")
        return msgpack.unpackb(payload, raw=False, strict_map_key=False)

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
        self.prepared_stack.close()
        self.row_cache_stack.close()



class ServingCache:
    """Project each verified State shop once into reusable, disk-backed compact rows.

    Only two decoded stores/history maps are held by the readers. The private
    scratch files are never uploaded or treated as canonical State. A disk
    reserve preserves the old streaming path if scratch space is insufficient.
    """
    RESERVE = 2 * 1024**3
    def __init__(self, collection, sc, pc, keys, *, static_only=False):
        self.collection,self.sc,self.pc=collection,sc,pc
        self.static_only=static_only
        self.indices={tuple(key):i for i,key in enumerate(keys)}
        self.limit=max(0,shutil.disk_usage(collection.directory).free-self.RESERVE)
        self.used=0;self.entries={};self.history_entries={};self.prebuilt_rows=set()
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

    def needs_history(self, data):
        if not self.static_only or data is None:
            return True
        quick = data["quick"]
        # Identical eligibility to pinned _pack_v3_records / build_frontend_blocks.
        # State and the worker record itself are still retained and validated.
        return bool(quick[8] and any(int(product[4]) & 1 for product in quick[11]))

    def shops(self, prepared=False):
        for sid in self.collection.ids():
            if prepared and sid in self.collection.prepared_index and sid in self.collection.row_cache_index:
                data = self.collection.prepared_cached(sid)
                self.prebuilt_rows.add(sid)
                if self.used < self.limit and self.needs_history(data):
                    grouped = remap_history(data, self.indices)
                    history = msgpack.packb(grouped, use_bin_type=True)
                    size = len(history)
                    if size <= self.limit - self.used:
                        self.history_entries[sid] = self._append(self.histfile, history)
                        self.used += size
                    else:
                        self.limit = self.used
                yield data
                continue
            store,products,quotes=self.collection.shop(sid)
            data=self.collection.prepared(sid,(store,products,quotes)) if prepared else None
            # Keep original canonical shop immutable for verification/fallback.
            if self.used < self.limit:
                # Parse nested catalog once; both inventory and subsequent
                # encoder passes reuse the same decoded object representation.
                products=[{**p,"catalog_web":json.loads(p.get("catalog_web") or "{}")} for p in products]
                rows=msgpack.packb(self.project_rows(store,products),use_bin_type=True)
                history = None
                if self.needs_history(data):
                    grouped=remap_history(data,self.indices) if prepared else history_rows(store,products,quotes,self.indices)
                    history=msgpack.packb(grouped,use_bin_type=True)
                size=len(rows)+(len(history) if history is not None else 0)
                if size<=self.limit-self.used:
                    self.entries[sid]=self._append(self.rowfile,rows)
                    if history is not None:
                        self.history_entries[sid]=self._append(self.histfile,history)
                    self.used+=size
                else:self.limit=self.used
            yield data if prepared else (store,products,quotes)
        self.rowfile.flush();self.histfile.flush()
        print("FRT_STATE_CACHE="+json.dumps({"stores":len(self.entries)+len(self.prebuilt_rows),
              "prebuilt_rows":len(self.prebuilt_rows),"total":len(self.collection.index),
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
        if sid in self.prebuilt_rows:return self.collection.read_row_cache(sid)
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
            print("FRT_STATE_CACHE_END="+json.dumps({"stores":len(self.entries)+len(self.prebuilt_rows),
                  "prebuilt_rows":len(self.prebuilt_rows),"scratch_bytes":self.used,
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


def load_serving_source(collection,*,reuse_parsed=True,static_only=False):
    m = collection.manifest
    sc, pc = m["store_columns"], m["product_columns"]
    keys = m["batch_keys"]
    cache=ServingCache(collection,sc,pc,keys,static_only=static_only) if reuse_parsed else None
    if cache is not None:collection._serving_caches.append(cache)
    logical = SimpleNamespace(scoped=collection.scoped, parts=[SimpleNamespace(d=m["tokens"])], meta=collection.meta,
                              shops=cache.shops if cache is not None else collection.shops, stats=collection.stats,
                              batch_rows=collection.batch_rows)
    if cache is not None and collection.prepared_index:
        projection = merge_projection(cache.shops(prepared=True), m["tokens"], collection.stats())
        print("FRT_WORKER_PREPROCESS="+json.dumps({"stores":len(collection.prepared_index),
              "total":len(collection.index)}),flush=True)
    else:
        projection = project_overlay_inventory(logical, include_sql_links=False)
    rows = projection["store_full_rows"]
    source = DecodedSource(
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
    )
    if 'token_candidates' in projection:
        source.token_candidates = projection['token_candidates']
    return source, rows
