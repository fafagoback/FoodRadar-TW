import base64
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import artifact_vault
import frt_crypto


class TestArtifactVault(unittest.TestCase):
    def setUp(self):
        self.key = base64.b64encode(os.urandom(32)).decode("ascii")
        self.wrong_key = base64.b64encode(os.urandom(32)).decode("ascii")

    def test_pack_unpack_directory_matches_upload_artifact_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            src = t / "data" / "cf-shards"
            (src / "data").mkdir(parents=True)
            (src / "release-state.json").write_text('{"ok":true}', encoding="utf-8")
            (src / "data" / "latest.json").write_text('{"gen":"g1"}', encoding="utf-8")

            stage = t / "stage"
            bundle = artifact_vault.pack_paths([str(src)], stage, master_key=self.key)
            self.assertTrue(frt_crypto.is_encrypted_file(bundle))

            out = t / "restored"
            artifact_vault.unpack_bundle(stage, out, master_key=self.key)
            self.assertEqual((out / "release-state.json").read_text(encoding="utf-8"), '{"ok":true}')
            self.assertEqual((out / "data" / "latest.json").read_text(encoding="utf-8"), '{"gen":"g1"}')

            with self.assertRaises(frt_crypto.CryptoError):
                artifact_vault.unpack_bundle(stage, t / "bad", master_key=self.wrong_key)

    def test_pack_unpack_single_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            f = t / "data" / "fr-db-source.json"
            f.parent.mkdir(parents=True)
            f.write_text('{"batch":"20261228"}', encoding="utf-8")
            stage = t / "stage"
            artifact_vault.pack_paths([str(f)], stage, master_key=self.key)
            out = t / "dest"
            artifact_vault.unpack_bundle(stage, out, master_key=self.key)
            self.assertEqual((out / "fr-db-source.json").read_text(encoding="utf-8"), '{"batch":"20261228"}')

    def test_encrypt_decrypt_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            src = t / "worker"
            src.mkdir()
            (src / "finalize.json").write_text('{"artifact":"frt-db-output-1"}', encoding="utf-8")
            (src / "stores.jsonl.zst").write_bytes(b"binary-payload-12345")

            enc_dir = t / "enc"
            dec_dir = t / "dec"
            self.assertEqual(artifact_vault.encrypt_dir(src, enc_dir, master_key=self.key), 2)
            self.assertTrue(frt_crypto.is_encrypted_file(enc_dir / "finalize.json"))
            self.assertNotIn(b"frt-db-output-1", (enc_dir / "finalize.json").read_bytes())

            self.assertEqual(artifact_vault.decrypt_dir(enc_dir, dec_dir, master_key=self.key), 2)
            self.assertEqual((dec_dir / "finalize.json").read_text(encoding="utf-8"), '{"artifact":"frt-db-output-1"}')
            self.assertEqual((dec_dir / "stores.jsonl.zst").read_bytes(), b"binary-payload-12345")

    def test_unpack_pattern_multiple_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            stage = t / "stage"
            for shard in ("frt-discovery-01", "frt-discovery-02"):
                src = t / "src" / shard
                src.mkdir(parents=True)
                (src / "part.json").write_text(f'{{"shard":"{shard}"}}', encoding="utf-8")
                artifact_vault.pack_paths([str(src)], stage / shard, master_key=self.key)

            out = t / "discovery-parts"
            artifact_vault.unpack_bundle(stage, out, master_key=self.key, merge_multiple=False)
            self.assertEqual((out / "frt-discovery-01" / "part.json").read_text(encoding="utf-8"), '{"shard":"frt-discovery-01"}')
            self.assertEqual((out / "frt-discovery-02" / "part.json").read_text(encoding="utf-8"), '{"shard":"frt-discovery-02"}')

    def test_decrypt_dir_unpacks_payload_frte_seed_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            pool_file = t / "data" / "pool.sqlite"
            pool_file.parent.mkdir(parents=True)
            pool_file.write_bytes(b"SQLite format 3\x00test-seed")

            stage = t / "stage"
            artifact_vault.pack_paths([str(pool_file)], stage, master_key=self.key)

            out = t / "recovered"
            count = artifact_vault.decrypt_dir(stage, out, master_key=self.key)
            self.assertEqual(count, 1)
            self.assertEqual((out / "pool.sqlite").read_bytes(), b"SQLite format 3\x00test-seed")
            self.assertFalse((out / artifact_vault.BUNDLE_FILENAME).exists())

    def test_unpack_bundle_decrypts_per_file_encrypted_dir_and_rejects_plaintext(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            src = t / "src"
            src.mkdir()
            (src / "pool.sqlite").write_bytes(b"SQLite format 3\x00checkpoint")

            enc_dir = t / "enc"
            artifact_vault.encrypt_dir(src, enc_dir, master_key=self.key)

            out = t / "restored"
            artifact_vault.unpack_bundle(enc_dir, out, master_key=self.key)
            self.assertEqual((out / "pool.sqlite").read_bytes(), b"SQLite format 3\x00checkpoint")

            plain_dir = t / "plain"
            plain_dir.mkdir()
            (plain_dir / "pool.sqlite").write_bytes(b"plaintext-not-encrypted")
            with self.assertRaises(frt_crypto.CryptoError):
                artifact_vault.unpack_bundle(plain_dir, t / "fail", master_key=self.key)


if __name__ == "__main__":
    unittest.main()
