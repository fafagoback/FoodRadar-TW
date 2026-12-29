import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str((Path(__file__).resolve().parents[2] / "frt") / "cf-static"))
from finalize_site import finalize
from public_asset_guard import audit_public
import mirror_address

class PublicAssetGuardTests(unittest.TestCase):
    def test_web_release_does_not_expose_git_revision(self):
        commit = "a" * 40
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text('<script>window.release="__FOODRADAR_RELEASE__"</script><script src="app.js"></script>', encoding="utf-8")
            (root / "app.js").write_text('const FoodRadar = 1; console.log(FoodRadar);', encoding="utf-8")
            (root / "frt-analytics-config.js").write_text('window.cfg={"app_version":"__PUBLIC_SITE_VERSION__"};', encoding="utf-8")
            (root / "app.js.map").write_text("private source map", encoding="utf-8")
            meta = finalize(root, commit, data_base="https://data.example.test/", site_origin="https://example.test")
            self.assertNotIn("commit", meta)
            self.assertNotIn(commit[:12], meta["version"])
            self.assertIn(meta["version"], (root / "index.html").read_text())
            self.assertIn(meta["version"], (root / "frt-analytics-config.js").read_text())
            self.assertNotIn("FoodRadar", (root / "app.js").read_text())
            self.assertFalse((root / "app.js.map").exists())
            self.assertIn("Access-Control-Allow-Origin: *", (root / "_headers").read_text())
            audit_public(root, commit)

    def test_sorting_assets_share_release_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text('<link href="style.css"><script src="app.js"></script><script src="responsive-dashboard.js"></script>', encoding="utf-8")
            (root / "style.css").write_text(".frt-table-sort{}", encoding="utf-8")
            (root / "app.js").write_text('const path = "./frt-static-client.js";', encoding="utf-8")
            (root / "responsive-dashboard.js").write_text('const path = "./app-ui.js";', encoding="utf-8")
            (root / "frt-static-client.js").write_text('const path = "./app-pricing.js";', encoding="utf-8")
            meta = finalize(root, "local", data_base="https://data.example.test/", site_origin="https://example.test")
            tag = meta["asset_hash"]
            html = (root / "index.html").read_text()
            for asset in ("style.css", "app.js", "responsive-dashboard.js"):
                self.assertIn(f"{asset}?v={tag}", html)
            for source, target in (("app.js", "frt-static-client.js"), ("responsive-dashboard.js", "app-ui.js"), ("frt-static-client.js", "app-pricing.js")):
                self.assertIn(f"./{target}?v={tag}", (root / source).read_text())

    def test_rejects_internal_host_and_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = root / "manifest.json.gz"
            for leak in ("https://huggingface.co/datasets/example", "https://lab-google.github.io/Address/", "fafagoback", "FoodRadar-TW"):
                p.write_bytes(gzip.compress(json.dumps({"source": leak}).encode()))
                with self.assertRaises(ValueError):
                    audit_public(root)
            p.write_bytes(gzip.compress(b'{"source":"https://github.com/openaddresses/openaddresses"}'))
            audit_public(root)

    def test_address_mirror_preserves_data_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rev = "0123456789abcdef"
            manifest = json.dumps({"revision":rev,"total":1,"buckets":["abc"]}).encode()
            assets = {
                "data/manifest.json": manifest,
                "engine.mjs": b"export const engine=1;",
                "fallback-batch.mjs": b"export const fallback=1;",
                "data/admin.json": b'{"roads":{}}',
                "google-batch/config.json": b"{}",
                "google-batch/public-key.json": b"{}",
                f"data/{rev}/abc.json.gz": gzip.compress(b"[]"),
            }
            with patch.object(mirror_address, "fetch", side_effect=lambda p: assets[p]):
                mirror_address.mirror(root)
            for path, content in assets.items():
                self.assertEqual((root / path).read_bytes(), content)
            audit_public(root)

if __name__ == "__main__":
    unittest.main()
