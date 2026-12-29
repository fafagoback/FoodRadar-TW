"""Verify DB16 Step 17 prebuilt row-cache skips State re-decoding and is bit-exact."""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

if not hasattr(os, "pwrite"):
    _pwrite_lock = threading.Lock()
    def _win_pwrite(fd, data, offset):
        with _pwrite_lock:
            os.lseek(fd, offset, os.SEEK_SET)
            return os.write(fd, data)
    os.pwrite = _win_pwrite

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("frt/sql-serving", "src", "src/fr_db", "tests", "scripts")]
import zstandard as zstd
from db_store_result import compute_store
import direct_db16
from direct_db16 import merge_verified
from direct_state import StateCollection, ServingCache
from native import build_native
from state_pack import encode_shop
import sys as _sys; _sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/core"))
from _fixtures import document
from verified_prices import quote_from_native_item

BATCHES = ["20261124133219", "20261125133219"]
NOW = "2026-11-25T13:32:19+08:00"
PID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def _fixture(root, ids, *, preprocessed=True):
    root.mkdir()
    plan = {
        "source_run_id": "123",
        "stores": len(ids),
        "weights": dict.fromkeys(ids, 1),
        "batch_id": BATCHES[-1],
        "selected_batches": BATCHES,
        "previous": None,
        "retention_at": NOW,
    }
    registry = []
    for i, sid in enumerate(ids):
        snapshots = []
        for j, batch in enumerate(BATCHES):
            doc = document(sid, [PID])
            item = doc["hasMenu"]["hasMenuSection"][0]["hasMenuItem"][0]
            price = 100 if j == 0 else 70
            item["offers"]["price"] = price
            item["verified_price"] = quote_from_native_item({
                "uuid": PID,
                "title": item["name"],
                "price": price * 100,
                "catalogItemAnalyticsData": {"promoType": None},
            })
            snapshots.append((batch, doc, False))
        record = compute_store(sid, snapshots, retention_at=datetime.fromisoformat(NOW))
        shop = record.pop("shop")
        raw, frame = encode_shop(sid, shop)
        record["frame"] = [0, len(frame), hashlib.sha256(raw).hexdigest(), hashlib.sha256(frame).hexdigest()]
        if preprocessed:
            from frt_serving_preprocess import prepare_shop, encode_prepared, latest_for_plan
            payload = encode_prepared(prepare_shop(shop, latest_for_plan(plan), record["frame"][2]))
            record["serving"] = [0, len(payload), hashlib.sha256(payload).hexdigest()]
        line = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        name = f"frt-db-output-123-{i:02d}"
        path = root / name
        path.mkdir()
        (path / "state.frames.zst").write_bytes(frame)
        if preprocessed:
            (path / "serving.frames.zst").write_bytes(payload)
        (path / "stores.jsonl.zst").write_bytes(zstd.ZstdCompressor().compress(line))
        registry.append({
            "status": "completed",
            "store_uuid": sid,
            "result": {"artifact": name, "sha256": hashlib.sha256(line).hexdigest()},
        })
    return plan, registry


def _roster(ids):
    source = {
        "batch_id": BATCHES[-1],
        "source_run_id": "123",
        "source_sha": "a" * 40,
        "discovery_sha256": "b" * 64,
        "raw_receipt_sha256": "c" * 64,
    }
    roster = {
        "format": "delivery-roster-v1",
        "source": source,
        "points": [["100001", 25.03, 121.56, sorted(ids)]],
    }
    roster["sha256"] = hashlib.sha256(
        json.dumps(roster, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    return roster


class DB16RowCacheTests(unittest.TestCase):
    def test_prebuilt_row_cache_skips_state_decode_and_matches_exactly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ids = [str(uuid.UUID(int=i + 1, version=4)) for i in range(6)]
            plan, registry = _fixture(root / "artifacts", ids, preprocessed=True)
            report = merge_verified(root / "artifacts", registry, root / "direct", plan, workers=2)
            self.assertEqual(report["worker_preprocessed_stores"], len(ids))
            self.assertEqual(report["row_cache_stores"], len(ids))
            self.assertGreater(report["row_cache_bytes"], 0)

            roster = _roster(ids)
            state_cached = StateCollection(root / "direct/state", plan)
            try:
                r_cached = build_native(state_cached, root / "native-cached", roster)
                self.assertEqual(state_cached.frame_decodes, 0)
                cache = state_cached._serving_caches[0]
                self.assertEqual(len(cache.prebuilt_rows), len(ids))
                self.assertEqual(cache.fallback_reads, 0)
            finally:
                state_cached.close()

            # Remove local row-cache and verify legacy decode path produces bit-exact output.
            (root / "direct/state/row-cache-index.json.zst").unlink()
            shutil.rmtree(root / "direct/state/row-cache")
            state_legacy = StateCollection(root / "direct/state", plan)
            try:
                r_legacy = build_native(state_legacy, root / "native-legacy", roster)
                self.assertEqual(state_legacy.frame_decodes, len(ids))
            finally:
                state_legacy.close()

            self.assertEqual(r_cached, r_legacy)
            for path in (root / "native-cached").iterdir():
                self.assertEqual(path.read_bytes(), (root / "native-legacy" / path.name).read_bytes(), path.name)

    def test_disk_pressure_and_unprepared_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ids = [str(uuid.UUID(int=i + 10, version=4)) for i in range(4)]
            plan, registry = _fixture(root / "artifacts", ids, preprocessed=True)
            with patch.object(direct_db16, "ROW_CACHE_RESERVE", 1 << 62):
                report_tight = merge_verified(root / "artifacts", registry, root / "tight", plan, workers=2)
            self.assertEqual(report_tight["row_cache_stores"], 0)
            self.assertFalse((root / "tight/state/row-cache-index.json.zst").exists())
            self.assertFalse((root / "tight/state/row-cache").exists())

            roster = _roster(ids)
            state = StateCollection(root / "tight/state", plan)
            try:
                with patch.object(ServingCache, "RESERVE", 1 << 62):
                    build_native(state, root / "tight-native", roster)
                self.assertGreater(state.frame_decodes, len(ids))
            finally:
                state.close()


if __name__ == "__main__":
    unittest.main()
