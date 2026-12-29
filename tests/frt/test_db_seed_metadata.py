import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
sys.path.insert(0, str((Path(__file__).resolve().parents[2] / "frt")))
from db_seed_metadata import package, choose, ARTIFACT, FULL_ARTIFACT


class SeedMetadataTest(unittest.TestCase):
    def test_only_metadata_and_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            h = root / "inputs/history"
            h.mkdir(parents=True)
            (h / "prepared.json").write_text("{}")
            def entry(name, data):
                p = h / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
                return {"local": "history/" + name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            raw = {"manifest":entry("raw/1/manifest.json", b"{}"),
                   "index":entry("raw/1/capture.index.json.zst", b"index"),
                   "frames":entry("raw/1/capture.frames.zst", b"large")}
            previous = {"state":{"index":entry("prior/stores.index.json.zst", b"prior-index"),
                                 "pack":entry("prior/stores.pack.zst", b"large-state")}}
            plan = root / "plan.json"
            plan.write_text(json.dumps({"direct_raw":{"1":raw},"previous":previous}))
            package(plan, root/"inputs", root/"metadata")
            self.assertEqual({str(p.relative_to(root/"metadata")) for p in (root/"metadata").rglob("*") if p.is_file()},
                             {"prepared.json","raw/1/manifest.json","raw/1/capture.index.json.zst","prior/stores.index.json.zst"})
            (h/"prior/stores.index.json.zst").write_bytes(b"bad")
            with self.assertRaises(ValueError):
                package(plan, root/"inputs", root/"invalid")
        with patch.dict("os.environ", {"GITHUB_REPOSITORY":"owner/repo"}):
            for names, expected in [(FULL_ARTIFACT, FULL_ARTIFACT), (ARTIFACT+"\n"+FULL_ARTIFACT, ARTIFACT)]:
                with patch("db_seed_metadata.subprocess.check_output", return_value=names):
                    self.assertEqual(choose("123"), expected)
            with patch("db_seed_metadata.subprocess.check_output", return_value=""):
                with self.assertRaises(ValueError):
                    choose("123")
