import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
import state_checkpoint as checkpoint
from compact_checkpoint import _pack, binary_uuid
from compact_direct import COMPACT_SCHEMA
from compact_payload import PayloadCodec

REPO = "hub-google/Foodradar-TW"
FORMAT = "foodradar-checkpoint-v4"
TARGET = "8ab9f58be8eb50149fae42c2b27aac02902bdcd98298db099ac490d7a0c0cff1"
PRIOR = "03188ab6f4d72fe17ff7aa556202aa4e9832aa77387d8f004c6df4010b13bdbb"
OLDER = "73999c831d541318c7c14377aa17b459e2394ff7549d991a17ceb50d334809d6"
FR_TARGET = "229c8ad3fee0031b6fb290092f01c7eb86fdd6742a05c4e449c44e109a38ba9d"
FR_PRIOR = "03ff7191e793860b924c7ba1e95110bc485454b3b01197d4e7a4dada323529fc"


class FRTCheckpointCaptureCompatTests(unittest.TestCase):
    def test_exact_pair_and_no_transitive_closure(self):
        def accepts(repo, source, fmt=FORMAT):
            return checkpoint.compatible_direct_contract(
                {"format": fmt, "repo_id": repo, "contract_digest": source}, ROOT
            )

        self.assertEqual(checkpoint.direct_contract_digest(ROOT), TARGET)
        self.assertTrue(accepts(REPO, TARGET))
        self.assertTrue(accepts(REPO, PRIOR))
        self.assertFalse(accepts(REPO, OLDER))
        self.assertFalse(accepts(REPO, "0" * 64))
        self.assertFalse(accepts("hub-google/FoodRadar", PRIOR))
        self.assertFalse(accepts(REPO, PRIOR, "foodradar-checkpoint-v3"))
        with patch.object(checkpoint, "direct_contract_digest", return_value="a" * 64):
            self.assertFalse(accepts(REPO, PRIOR))
        with patch.object(checkpoint, "direct_contract_digest", return_value=PRIOR):
            self.assertTrue(accepts(REPO, OLDER))
        with patch.object(checkpoint, "direct_contract_digest", return_value=FR_TARGET):
            self.assertTrue(accepts("hub-google/FoodRadar", FR_PRIOR))

    def test_restore_preserves_compact_wire_and_manifest_barriers(self):
        batch = "20261203013838"
        timestamp = "2026-12-03T01:38:38+08:00"
        sid = "073d94de-cfa2-4f9f-96ad-000000000001"
        pid = "073d94de-cfa2-4f9f-96ad-000000000002"
        rows = [(f"Raw/{batch}/manifest.json", {}, "1" * 64)]
        cfg = {"hf_repo_id": REPO, "hf_folder": "Raw"}
        codec = PayloadCodec()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            db = folder / "serving.compact.db"
            conn = sqlite3.connect(db)
            try:
                conn.executescript(COMPACT_SCHEMA)
                dictionary = {
                    "__store_columns": [],
                    "__product_columns": ["product_uuid"],
                    "__batch_keys": [[batch, timestamp]],
                    "__crawl_batches": [[batch]],
                    "__metadata": [["latest_batch", batch]],
                }
                conn.executemany("INSERT INTO dictionary VALUES (?,?)", [(k, _pack(v)) for k, v in dictionary.items()])
                conn.execute("INSERT INTO shop_state VALUES (?,?)", (binary_uuid(sid), codec.pack([[], [[binary_uuid(pid)]]])))
                conn.execute("INSERT INTO price_history VALUES (?,?)", (
                    binary_uuid(sid), codec.pack([[0, [[[12900, 0, 1, 0, 1, 12900, 12900], bytes([1])]]]])
                ))
                conn.commit()
            finally:
                conn.close()
            manifest = {
                "repo_id": REPO, "folder": "Raw", "format": FORMAT, "contract_digest": PRIOR,
                "batch_id": batch, "manifest_count": 1, "manifest_digest": checkpoint.manifest_digest(rows),
                "stores": 1, "products": 1, "observations": 1, "verified_batches": 1,
                "compact_sha256": checkpoint.digest_file(db),
            }

            def restore(**fields):
                (folder / "manifest.json").write_text(json.dumps({**manifest, **fields}), encoding="utf-8")
                return checkpoint.restore_direct(rows, cfg, folder, ROOT)

            for digest in (TARGET, PRIOR):
                restored = restore(contract_digest=digest)
                self.assertIsNotNone(restored)
                state, restored_batch, count = restored
                try:
                    self.assertEqual((restored_batch, count), (batch, 1))
                    self.assertEqual(state.stats(), {"stores": 1, "products": 1, "observations": 1})
                    quote = next(state.quote_shops())[0]
                    self.assertEqual(quote[:5], (batch, sid, pid, timestamp, 12900))
                    self.assertEqual(quote[10], 12900)
                finally:
                    state.close()
            self.assertIsNone(restore(compact_sha256="0" * 64))
            self.assertIsNone(restore(manifest_count=2))
            self.assertIsNone(restore(contract_digest=OLDER))
