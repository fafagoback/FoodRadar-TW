import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("db_input_repair", Path(__file__).resolve().parents[2] / "src" / "fr_db" / "frt_db_input_repair.py")
repair = importlib.util.module_from_spec(spec)
spec.loader.exec_module(repair)


class DBInputRepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_RUN_ID": "100",
                    "FRT_DB_REPAIR_HISTORY_RUN": "98", "FRT_DB_REPAIR_RAW_RUN": "99"}
        self.payload = b"complete-original-input"
        self.item = {"local": "history/prior/stores.pack.zst", "bytes": len(self.payload),
                     "sha256": hashlib.sha256(self.payload).hexdigest()}

    def test_original_artifact_retry_and_atomic_repair(self):
        target = self.root / self.item["local"]
        target.parent.mkdir(parents=True)
        target.write_bytes(b"truncated")
        calls = []
        def download(run, name, folder):
            calls.append((run, name))
            p = folder / "prior/stores.pack.zst"
            p.parent.mkdir()
            # A same-size corrupt file must not pass digest verification.
            p.write_bytes(b"x" * len(self.payload) if len(calls) == 1 else self.payload)
            self.assertEqual(target.read_bytes(), b"truncated")
        self.assertEqual(repair.repair_input(self.root, self.item, env=self.env,
                         download=download, sleep=lambda _: None), target)
        self.assertEqual(calls, [("98", "fr-db-historical-inputs")] * 2)
        self.assertEqual(target.read_bytes(), self.payload)

    def test_bad_input_never_replaces_existing(self):
        target = self.root / self.item["local"]
        target.parent.mkdir(parents=True)
        target.write_bytes(b"bad")
        def download(run, name, folder):
            p = folder / "prior/stores.pack.zst"
            p.parent.mkdir()
            p.write_bytes(b"still-corrupt")
        with self.assertRaises(RuntimeError):
            repair.repair_input(self.root, self.item, env=self.env, download=download, sleep=lambda _: None)
        self.assertEqual(target.read_bytes(), b"bad")

    def test_missing_current_input_recovered_from_correct_run(self):
        item = {**self.item, "local": "current/capture.frames.zst"}
        def download(run, name, folder):
            self.assertEqual((run, name), ("99", "fr-current-raw"))
            (folder / "capture.frames.zst").write_bytes(self.payload)
        path = repair.repair_input(self.root, item, env=self.env, download=download)
        self.assertEqual(path.read_bytes(), self.payload)

    def test_metadata_and_legacy_artifact_routing(self):
        self.assertEqual(repair.artifact_source("current/manifest.json", self.env)[:2],
                         ("99", "fr-current-raw-metadata"))
        self.assertEqual(repair.artifact_source("legacy/frt-hf-index-1/index.json", self.env)[:2],
                         ("100", "frt-hf-index-1"))

    def test_path_escape_rejected_before_download(self):
        with self.assertRaises(ValueError):
            repair.repair_input(self.root, {**self.item, "local": "../outside"}, env=self.env,
                                download=lambda *_: self.fail("unexpected download"))


if __name__ == "__main__":
    unittest.main()
