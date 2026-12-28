import base64
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import frt_crypto


class TestFrtCrypto(unittest.TestCase):
    def setUp(self):
        self.key = base64.b64encode(os.urandom(32)).decode("ascii")
        self.wrong_key = base64.b64encode(os.urandom(32)).decode("ascii")

    def test_empty_and_small_roundtrip(self):
        for payload in (b"", b"x", b'{"hello":"world"}' * 10):
            enc = frt_crypto.encrypt_bytes(payload, context=frt_crypto.CONTEXT_HF_LIVE, master_key=self.key)
            self.assertTrue(frt_crypto.is_encrypted_header(enc))
            self.assertEqual(len(enc), frt_crypto.encrypted_size(len(payload)))
            dec = frt_crypto.decrypt_bytes(enc, context=frt_crypto.CONTEXT_HF_LIVE, master_key=self.key)
            self.assertEqual(dec, payload)

    def test_plaintext_rejected_strictly(self):
        with self.assertRaises(frt_crypto.CryptoError):
            frt_crypto.decrypt_bytes(b'{"plain": true}', master_key=self.key)

    def test_wrong_key_and_wrong_context_rejected(self):
        enc = frt_crypto.encrypt_bytes(b"secret payload", context=frt_crypto.CONTEXT_HF_LIVE, master_key=self.key)
        with self.assertRaises(frt_crypto.CryptoError):
            frt_crypto.decrypt_bytes(enc, context=frt_crypto.CONTEXT_HF_LIVE, master_key=self.wrong_key)
        with self.assertRaises(frt_crypto.CryptoError):
            frt_crypto.decrypt_bytes(enc, context=frt_crypto.CONTEXT_HF_ARCHIVE, master_key=self.key)

    def test_tamper_and_truncation_rejected(self):
        enc = bytearray(frt_crypto.encrypt_bytes(b"A" * 5000, chunk_size=1024, master_key=self.key))
        # Flip one byte in ciphertext body
        tampered = bytearray(enc)
        tampered[-5] ^= 0x01
        with self.assertRaises(frt_crypto.CryptoError):
            frt_crypto.decrypt_bytes(bytes(tampered), master_key=self.key)
        # Truncated stream
        with self.assertRaises(frt_crypto.CryptoError):
            frt_crypto.decrypt_bytes(bytes(enc[:-1]), master_key=self.key)
        # Trailing garbage
        with self.assertRaises(frt_crypto.CryptoError):
            frt_crypto.decrypt_bytes(bytes(enc) + b"\x00", master_key=self.key)

    def test_encrypted_range_adapter_cross_chunk(self):
        # 3.5 chunks with 1024-byte chunks
        plain = os.urandom(1024 * 3 + 517)
        enc = frt_crypto.encrypt_bytes(plain, chunk_size=1024, master_key=self.key)
        self.assertEqual(len(enc), frt_crypto.encrypted_size(len(plain), chunk_size=1024))

        def raw_fetch(offset: int, length: int) -> bytes:
            return enc[offset : offset + length]

        adapter = frt_crypto.EncryptedRangeAdapter(raw_fetch, master_key=self.key)
        self.assertEqual(adapter.plaintext_size, len(plain))
        for start, length in (
            (0, 10),
            (1020, 16),        # crosses chunk 0 -> 1
            (1024, 1024),      # exact chunk 1
            (500, 2600),       # spans chunks 0, 1, 2, 3
            (len(plain) - 17, 17),  # tail of final partial chunk
            (0, len(plain)),   # whole file
        ):
            self.assertEqual(adapter.read_range(start, length), plain[start : start + length])

    def test_decrypting_reader_and_sha256_stream(self):
        plain = os.urandom(300_000)
        enc = frt_crypto.encrypt_bytes(plain, chunk_size=65536, master_key=self.key)
        reader = frt_crypto.DecryptingReader(io.BytesIO(enc), master_key=self.key)
        out = bytearray()
        while True:
            part = reader.read(7777)
            if not part:
                break
            out.extend(part)
        self.assertEqual(bytes(out), plain)

        chunks = [enc[i : i + 12345] for i in range(0, len(enc), 12345)]
        digest, size = frt_crypto.sha256_decrypted_stream(chunks, master_key=self.key)
        self.assertEqual(size, len(plain))
        self.assertEqual(digest, hashlib.sha256(plain).hexdigest())

    def test_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            src = t / "in.bin"
            enc = t / "mid.frte"
            dec = t / "out.bin"
            data = os.urandom(150_000)
            src.write_bytes(data)
            frt_crypto.encrypt_file(src, enc, chunk_size=32768, master_key=self.key)
            self.assertTrue(frt_crypto.is_encrypted_file(enc))
            frt_crypto.decrypt_file(enc, dec, master_key=self.key)
            self.assertEqual(dec.read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
