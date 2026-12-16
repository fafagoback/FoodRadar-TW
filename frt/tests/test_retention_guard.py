import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from retention_guard import require_cloudflare_reader

REPO = "hub-google/Foodradar-TW"
DB = {"batch": "20261202183000", "sha256": "a"*64,
      "format": "foodradar-relational-overlay-v9", "path": "DB/previews/test/catalog.db"}
VERSION = {"storage": "huggingface-single-sqlite", "data_revision": "sqlite-v9",
           "batch": "20261201183000", "asset_hash": "b"*20}
CONFIG = "ENABLE_SQLITE: true, HF_SQLITE_POINTER: 'DB/current.json'"
READER = "https://huggingface.co/datasets/" + REPO + "/resolve/main/ foodradar-relational-overlay-v9"


class ProductionGuardTests(unittest.TestCase):
    def test_production_build_can_precede_current_data(self):
        with patch("retention_guard.read_url", side_effect=[
                json.dumps(VERSION), CONFIG, READER, json.dumps(DB), json.dumps(VERSION)]) as read:
            self.assertEqual(require_cloudflare_reader(DB, REPO), VERSION)
            self.assertIn("_assets/" + "b"*20 + "/config.js", read.call_args_list[1].args[0])

    def test_refuse_wrong_dataset(self):
        with patch("retention_guard.read_url", side_effect=[json.dumps(VERSION), CONFIG, "wrong"]):
            with self.assertRaisesRegex(RuntimeError, "compatible FRT"):
                require_cloudflare_reader(DB, REPO)

    def test_refuse_pointer_race(self):
        with patch("retention_guard.read_url", side_effect=[
                json.dumps(VERSION), CONFIG, READER, json.dumps({**DB, "sha256": "c"*64})]):
            with self.assertRaisesRegex(RuntimeError, "pointer changed"):
                require_cloudflare_reader(DB, REPO)

    def test_refuse_production_rollout_race(self):
        with patch("retention_guard.read_url", side_effect=[
                json.dumps(VERSION), CONFIG, READER, json.dumps(DB), json.dumps({**VERSION,"batch":DB["batch"]})]):
            with self.assertRaisesRegex(RuntimeError, "deployment changed"):
                require_cloudflare_reader(DB, REPO)


if __name__ == "__main__":
    unittest.main()
