"""Read verified per-store State frames and worker shard-prep frames directly."""
from contextlib import ExitStack
from functools import lru_cache
import hashlib
import io
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "src/fr_db"), str(ROOT / "frt/cf-static")]
import zstandard as zstd
from shard_prep import decode_shard_prep, prepare_store_shard, scoped_for_plan
from state_pack import load_shop, read_index

try:
    import orjson as _orjson
    _loads = _orjson.loads
except ImportError:
    _loads = json.loads


class StateCollection:
    def __init__(self, directory, plan):
        self.scoped = scoped_for_plan(plan)
        self.directory = Path(directory)
        self.pack = self.directory / "stores.pack.zst"
        self.index = read_index((self.directory / "stores.index.json.zst").read_bytes())
        with (self.directory / "verified.json.zst").open("rb") as f:
            with zstd.ZstdDecompressor().stream_reader(f) as stream:
                self.manifest = _loads(stream.read())
        m = self.manifest
        if (
            m["format"] != "frt-db16-verified-state-v1"
            or m["source_run_id"] != plan["source_run_id"]
            or m["metadata"]["latest_batch"] != plan["batch_id"]
            or m["counts"]["stores"] != len(self.index)
            or not set(self.index).issubset(plan["weights"])
        ):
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
            self.frame_decodes = 0
            self.prepared_index = {}
            self.prepared_files = {}
            self.prepared_stack = ExitStack()
            path = self.directory / "serving-index.json.zst"
            if path.is_file():
                with path.open("rb") as f, zstd.ZstdDecompressor().stream_reader(f) as stream:
                    self.prepared_index = _loads(stream.read())
                if not set(self.prepared_index).issubset(self.index):
                    raise ValueError("Worker serving roster mismatch")
            self.latest = max(str(row[1]) for row in self.batch_rows() if row[1])
        except BaseException:
            self._file.close()
            raise

    def shard_prep(self, sid):
        """Read precomputed worker shard-prep frame, or compute directly from State."""
        if sid in self.prepared_index:
            filename, offset, size, digest = self.prepared_index[sid]
            if Path(filename).name != filename or offset < 0 or size <= 0:
                raise ValueError("Unsafe worker serving range")
            if filename not in self.prepared_files:
                self.prepared_files[filename] = self.prepared_stack.enter_context(
                    (self.directory / "serving-workers" / filename).open("rb")
                )
            fp = self.prepared_files[filename]
            fp.seek(offset)
            frame = fp.read(size)
            if len(frame) != size or hashlib.sha256(frame).hexdigest() != digest:
                raise ValueError("Corrupted verified serving frame")
            try:
                return decode_shard_prep(frame, sid, self.index[sid][2], self.latest, scoped=self.scoped)
            except ValueError as exc:
                # Gracefully fall back if a resume artifact used an older serving frame format.
                if "identity mismatch" not in str(exc):
                    raise
        return prepare_store_shard(self.shop(sid), self.latest, self.index[sid][2], scoped=self.scoped)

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
        shop[1].sort(key=lambda p: p["product_uuid"])
        return shop

    def shops(self):
        for sid in self.ids():
            yield self.shop(sid)

    def close(self):
        self.shop.cache_clear()
        self._file.close()
        self.prepared_stack.close()
