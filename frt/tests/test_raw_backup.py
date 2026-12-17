import hashlib
import io
import json
import os
from pathlib import Path
import random
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import zstandard as zstd

from raw_archive import FramedRawReader, FramedRawWriter
from raw_capture import archive_and_upload
from raw_backup import split_capture, verify_backup


BATCH = "20261217084528"
FEED = "feed/shard-00/1/page-0001-attempt-01-status-200.body"
MENU = "stores/a/menu.body"
CATALOG = "stores/a/catalog.body"
RETRY = "stores/a/catalog-retry.body"
FAILED = "stores/b/error.body"


def response(name, data):
    return name, data, hashlib.sha256(data).hexdigest()


class RawBackupTests(unittest.TestCase):
    def setup_capture(self, root, *, repeated=None):
        frames = root / "capture.frames.zst"
        index = root / "capture.index.json.zst"
        if repeated is None:
            repeated = random.Random(20261217).randbytes(32 * 1024)
        bodies = {FEED: b"feed", MENU: b"menu", CATALOG: b"catalog",
                  RETRY: repeated, FAILED: repeated}
        with FramedRawWriter(frames, index) as writer:
            writer.add_non_db(*response(FEED, bodies[FEED]))
            writer.add_store_group("a", [response(p, bodies[p]) for p in (MENU, CATALOG, RETRY)])
            writer.add_store_group("b", [response(FAILED, bodies[FAILED])])
            writer.finalize(batch_id=BATCH)
        stores = [{"store_uuid": "a", "success": True, "response_path": MENU,
                   "catalog_responses": [{"path": CATALOG}]},
                  {"store_uuid": "b", "success": False, "response_path": FAILED}]
        return frames, index, stores, writer.checks, bodies

    def test_mixed_frames_keep_feed_and_db_evidence_and_archive_original_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            frames, index, stores, checks, bodies = self.setup_capture(Path(folder))
            backup, receipt, active = split_capture(frames, index, stores, checks, BATCH)
            self.assertEqual(set(active), {FEED, MENU, CATALOG})
            self.assertEqual(receipt["responses"], 2)
            self.assertEqual(receipt["sha256"], hashlib.sha256(backup.read_bytes()).hexdigest())
            with FramedRawReader(frames, index) as reader:
                self.assertEqual(reader.index["stores"]["b"], {})
                self.assertEqual(set(reader.entries), set(active))
                for name in active:
                    self.assertEqual(reader.extractfile(name).read(), bodies[name])
            with zstd.ZstdDecompressor().stream_reader(io.BytesIO(backup.read_bytes())) as source:
                with tarfile.open(fileobj=source, mode="r|") as archive:
                    restored = {m.name: archive.extractfile(m).read() for m in archive}
            self.assertEqual(restored, {name: bodies[name] for name in (RETRY, FAILED)})

    def test_resume_recreates_active_indexes_without_rewriting_backup(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            frames, index, stores, checks, _ = self.setup_capture(Path(first))
            _, receipt, active = split_capture(frames, index, stores, checks, BATCH)
            again_frames, again_index, stores, checks, _ = self.setup_capture(Path(second))
            backup, resumed_receipt, resumed_active = split_capture(
                again_frames, again_index, stores, checks, BATCH, receipt
            )
            self.assertFalse(backup.exists())
            self.assertEqual((active, receipt), (resumed_active, resumed_receipt))
            self.assertEqual(again_frames.read_bytes(), frames.read_bytes())
            self.assertEqual(again_index.read_bytes(), index.read_bytes())

    def test_preserve_original_layout_if_backup_would_be_larger(self):
        with tempfile.TemporaryDirectory() as folder:
            frames, index, stores, checks, _ = self.setup_capture(Path(folder), repeated=b"error")
            original = frames.read_bytes(), index.read_bytes()
            self.assertIsNone(split_capture(frames, index, stores, checks, BATCH))
            self.assertEqual((frames.read_bytes(), index.read_bytes()), original)
            self.assertFalse(frames.with_name("backup.tar.zst").exists())

    def test_verify_backup_checks_hf_digest_and_size(self):
        api = Mock()
        path = f"Raw/{BATCH}/backup.tar.zst"
        receipt = {"path": path, "bytes": 42, "sha256": "test"}
        api.get_paths_info.return_value = [SimpleNamespace(size=42, lfs={"sha256": "test"})]
        verify_backup(api, "test/repo", BATCH, receipt)
        api.hf_hub_download.assert_not_called()
        api.get_paths_info.return_value[0].lfs["sha256"] = "wrong"
        with self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
            verify_backup(api, "test/repo", BATCH, receipt)

    def test_publication_includes_active_raw_and_backup_in_one_hf_commit(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            frames, index, stores, checks, _ = self.setup_capture(root)
            packed = split_capture(frames, index, stores, checks, BATCH)
            backup, receipt, active = packed
            api = Mock()
            api.file_exists.return_value = False

            def paths_info(repo, paths, **kwargs):
                path = root / Path(paths[0]).name
                return [SimpleNamespace(size=path.stat().st_size,
                                        lfs={"sha256": hashlib.sha256(path.read_bytes()).hexdigest()})]

            api.get_paths_info.side_effect = paths_info
            config = {"hf_repo_id": "hub-google/Foodradar-TW", "hf_folder": "Raw",
                      "project": "frt", "_frt_raw_backup": packed}
            with patch("huggingface_hub.HfApi", return_value=api), patch.dict(os.environ, HF_TOKEN="test"):
                archive_and_upload(root, config, BATCH, stores, 1, False,
                                   prepared_archive=frames, prepared_index=index, verified_responses=checks)

            api.create_commit.assert_called_once()
            prefix = f"Raw/{BATCH}"
            operations = api.create_commit.call_args.kwargs["operations"]
            self.assertEqual({op.path_in_repo for op in operations}, {
                f"{prefix}/{name}" for name in (frames.name, index.name, "manifest.json", backup.name)
            })
            manifest = json.loads((root / "manifest.json").read_bytes())
            self.assertEqual(manifest["responses"], active)
            self.assertEqual(manifest["backup"], receipt)


if __name__ == "__main__":
    unittest.main()
