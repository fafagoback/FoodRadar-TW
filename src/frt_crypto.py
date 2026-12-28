"""FRTE1 chunked authenticated encryption (AES-256-GCM + HKDF-SHA256).

Format (all integers big-endian):
  Header (40 bytes):
    0..8   : MAGIC = b"FRTE1\\x00\\x00\\x01"
    8..12  : chunk_size (uint32, default 262144 = 256 KiB)
    12..16 : flags (uint32, reserved = 0)
    16..24 : plaintext_size (uint64)
    24..40 : file_salt (16 random bytes)
  Body:
    N chunks where N = 1 if plaintext_size == 0 else ceil(plaintext_size / chunk_size).
    Each chunk i has:
      nonce = b"\\x00\\x00\\x00\\x00" + uint64(i)
      aad   = header_bytes + uint64(i) + uint8(1 if i == N - 1 else 0)
      body  = AES-256-GCM(file_key, nonce, plaintext_chunk, aad)  # len = pt_len + 16

Properties:
- O(1) memory streaming encrypt/decrypt for multi-GB files.
- Exact plaintext <-> ciphertext byte-range mapping for HTTP 206 Range readers.
- Strict fail-closed: refuses plaintext files and refuses missing/wrong FRT_DATA_KEY.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import struct
from pathlib import Path
from typing import BinaryIO, Callable, Iterable, Iterator

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = b"FRTE1\x00\x00\x01"
HEADER_STRUCT = struct.Struct(">8sIIQ16s")
HEADER_SIZE = HEADER_STRUCT.size  # 40 bytes
TAG_SIZE = 16
DEFAULT_CHUNK_SIZE = 256 * 1024  # 256 KiB
KEY_ENV_VAR = "FRT_DATA_KEY"

CONTEXT_HF_LIVE = "hf-live"
CONTEXT_HF_ARCHIVE = "hf-archive"
CONTEXT_ARTIFACT = "artifact-bundle"


class CryptoError(ValueError):
    """Raised when encryption key is missing, header is invalid, or authentication fails."""


def _load_master_key(master_key: str | bytes | None = None) -> bytes:
    raw = master_key if master_key is not None else os.environ.get(KEY_ENV_VAR, "")
    if isinstance(raw, bytes):
        if len(raw) < 16:
            raise CryptoError(f"{KEY_ENV_VAR} must be at least 16 bytes")
        return raw
    text = str(raw).strip()
    if not text:
        raise CryptoError(f"Missing required encryption key environment variable: {KEY_ENV_VAR}")
    # Support base64, urlsafe-base64, hex, or raw high-entropy passphrase.
    try:
        decoded = base64.b64decode(text, validate=True)
        if len(decoded) >= 16:
            return decoded
    except Exception:
        pass
    try:
        decoded = bytes.fromhex(text)
        if len(decoded) >= 16:
            return decoded
    except Exception:
        pass
    encoded = text.encode("utf-8")
    if len(encoded) < 16:
        raise CryptoError(f"{KEY_ENV_VAR} is too short; use at least 16 bytes (e.g. openssl rand -base64 32)")
    return encoded


def _derive_file_key(master_key: bytes, file_salt: bytes, context: str) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=file_salt,
        info=f"frte1:{context}".encode("utf-8"),
    )
    return hkdf.derive(master_key)


def _chunk_nonce(chunk_index: int) -> bytes:
    return b"\x00\x00\x00\x00" + struct.pack(">Q", chunk_index)


def _chunk_aad(header: bytes, chunk_index: int, is_final: bool) -> bytes:
    return header + struct.pack(">QB", chunk_index, 1 if is_final else 0)


def chunk_count(plaintext_size: int, chunk_size: int = DEFAULT_CHUNK_SIZE) -> int:
    if plaintext_size < 0 or chunk_size <= 0:
        raise CryptoError("Invalid plaintext_size or chunk_size")
    if plaintext_size == 0:
        return 1
    return (plaintext_size + chunk_size - 1) // chunk_size


def encrypted_size(plaintext_size: int, chunk_size: int = DEFAULT_CHUNK_SIZE) -> int:
    return HEADER_SIZE + plaintext_size + TAG_SIZE * chunk_count(plaintext_size, chunk_size)


def is_encrypted_header(data: bytes) -> bool:
    return len(data) >= len(MAGIC) and data[: len(MAGIC)] == MAGIC


def is_encrypted_file(path: Path | str) -> bool:
    with Path(path).open("rb") as fp:
        return is_encrypted_header(fp.read(len(MAGIC)))


def parse_header(header: bytes) -> tuple[int, int, int, bytes]:
    if len(header) != HEADER_SIZE:
        raise CryptoError(f"Invalid FRTE1 header length: {len(header)}")
    magic, chunk_size, flags, plaintext_size, file_salt = HEADER_STRUCT.unpack(header)
    if magic != MAGIC:
        raise CryptoError("Not an FRTE1 encrypted stream (plaintext rejected)")
    if chunk_size <= 0 or chunk_size > 64 * 1024 * 1024:
        raise CryptoError(f"Invalid FRTE1 chunk_size: {chunk_size}")
    if flags != 0:
        raise CryptoError(f"Unsupported FRTE1 flags: {flags}")
    return chunk_size, flags, plaintext_size, file_salt


def encrypt_bytes(
    data: bytes | bytearray | memoryview,
    *,
    context: str = CONTEXT_HF_LIVE,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    master_key: str | bytes | None = None,
) -> bytes:
    buf = io.BytesIO()
    raw = bytes(data)
    encrypt_stream(
        io.BytesIO(raw),
        buf,
        plaintext_size=len(raw),
        context=context,
        chunk_size=chunk_size,
        master_key=master_key,
    )
    return buf.getvalue()


def decrypt_bytes(
    data: bytes | bytearray | memoryview,
    *,
    context: str = CONTEXT_HF_LIVE,
    master_key: str | bytes | None = None,
) -> bytes:
    buf = io.BytesIO()
    decrypt_stream(io.BytesIO(bytes(data)), buf, context=context, master_key=master_key)
    return buf.getvalue()


def encrypt_stream(
    src: BinaryIO,
    dst: BinaryIO,
    *,
    plaintext_size: int,
    context: str = CONTEXT_HF_LIVE,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    master_key: str | bytes | None = None,
) -> int:
    mk = _load_master_key(master_key)
    file_salt = os.urandom(16)
    header = HEADER_STRUCT.pack(MAGIC, chunk_size, 0, plaintext_size, file_salt)
    aes = AESGCM(_derive_file_key(mk, file_salt, context))
    dst.write(header)
    written = HEADER_SIZE

    if plaintext_size == 0:
        ct = aes.encrypt(_chunk_nonce(0), b"", _chunk_aad(header, 0, True))
        dst.write(ct)
        return written + len(ct)

    total_chunks = chunk_count(plaintext_size, chunk_size)
    remaining = plaintext_size
    for idx in range(total_chunks):
        want = min(chunk_size, remaining)
        chunk = _read_exact(src, want)
        if len(chunk) != want:
            raise CryptoError(f"Unexpected EOF while encrypting chunk {idx}: expected {want}, got {len(chunk)}")
        remaining -= want
        ct = aes.encrypt(_chunk_nonce(idx), chunk, _chunk_aad(header, idx, idx == total_chunks - 1))
        dst.write(ct)
        written += len(ct)
    extra = src.read(1)
    if extra:
        raise CryptoError("Input stream exceeded declared plaintext_size")
    return written


def decrypt_stream(
    src: BinaryIO,
    dst: BinaryIO,
    *,
    context: str = CONTEXT_HF_LIVE,
    master_key: str | bytes | None = None,
) -> int:
    mk = _load_master_key(master_key)
    header = _read_exact(src, HEADER_SIZE)
    chunk_size, _flags, plaintext_size, file_salt = parse_header(header)
    aes = AESGCM(_derive_file_key(mk, file_salt, context))

    if plaintext_size == 0:
        ct = _read_exact(src, TAG_SIZE)
        if len(ct) != TAG_SIZE:
            raise CryptoError("Truncated FRTE1 empty payload")
        try:
            aes.decrypt(_chunk_nonce(0), ct, _chunk_aad(header, 0, True))
        except Exception as exc:
            raise CryptoError("FRTE1 authentication failed") from exc
        if src.read(1):
            raise CryptoError("Trailing bytes after FRTE1 stream")
        return 0

    total_chunks = chunk_count(plaintext_size, chunk_size)
    remaining = plaintext_size
    written = 0
    for idx in range(total_chunks):
        pt_len = min(chunk_size, remaining)
        ct_len = pt_len + TAG_SIZE
        ct = _read_exact(src, ct_len)
        if len(ct) != ct_len:
            raise CryptoError(f"Truncated FRTE1 chunk {idx}: expected {ct_len}, got {len(ct)}")
        try:
            pt = aes.decrypt(_chunk_nonce(idx), ct, _chunk_aad(header, idx, idx == total_chunks - 1))
        except Exception as exc:
            raise CryptoError(f"FRTE1 authentication failed at chunk {idx}") from exc
        dst.write(pt)
        written += len(pt)
        remaining -= pt_len
    if src.read(1):
        raise CryptoError("Trailing bytes after FRTE1 stream")
    return written


def encrypt_file(
    src_path: Path | str,
    dst_path: Path | str,
    *,
    context: str = CONTEXT_HF_LIVE,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    master_key: str | bytes | None = None,
) -> int:
    src = Path(src_path)
    dst = Path(dst_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    size = src.stat().st_size
    with src.open("rb") as fin, dst.open("wb") as fout:
        return encrypt_stream(fin, fout, plaintext_size=size, context=context, chunk_size=chunk_size, master_key=master_key)


def decrypt_file(
    src_path: Path | str,
    dst_path: Path | str,
    *,
    context: str = CONTEXT_HF_LIVE,
    master_key: str | bytes | None = None,
) -> int:
    src = Path(src_path)
    dst = Path(dst_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as fin, dst.open("wb") as fout:
        return decrypt_stream(fin, fout, context=context, master_key=master_key)


def decrypt_iter(
    chunks: Iterable[bytes],
    *,
    context: str = CONTEXT_HF_LIVE,
    master_key: str | bytes | None = None,
) -> Iterator[bytes]:
    """Incrementally decrypt an iterable of raw ciphertext byte chunks (e.g. requests.iter_content)."""
    mk = _load_master_key(master_key)
    buf = bytearray()
    it = iter(chunks)

    def _fill(n: int) -> bool:
        while len(buf) < n:
            try:
                part = next(it)
            except StopIteration:
                return False
            if part:
                buf.extend(part)
        return True

    if not _fill(HEADER_SIZE):
        raise CryptoError("Truncated FRTE1 header")
    header = bytes(buf[:HEADER_SIZE])
    del buf[:HEADER_SIZE]
    chunk_size, _flags, plaintext_size, file_salt = parse_header(header)
    aes = AESGCM(_derive_file_key(mk, file_salt, context))

    if plaintext_size == 0:
        if not _fill(TAG_SIZE):
            raise CryptoError("Truncated FRTE1 empty payload")
        ct = bytes(buf[:TAG_SIZE])
        del buf[:TAG_SIZE]
        try:
            aes.decrypt(_chunk_nonce(0), ct, _chunk_aad(header, 0, True))
        except Exception as exc:
            raise CryptoError("FRTE1 authentication failed") from exc
        if buf or _fill(1):
            raise CryptoError("Trailing bytes after FRTE1 stream")
        return

    total_chunks = chunk_count(plaintext_size, chunk_size)
    remaining = plaintext_size
    for idx in range(total_chunks):
        pt_len = min(chunk_size, remaining)
        ct_len = pt_len + TAG_SIZE
        if not _fill(ct_len):
            raise CryptoError(f"Truncated FRTE1 chunk {idx}")
        ct = bytes(buf[:ct_len])
        del buf[:ct_len]
        try:
            pt = aes.decrypt(_chunk_nonce(idx), ct, _chunk_aad(header, idx, idx == total_chunks - 1))
        except Exception as exc:
            raise CryptoError(f"FRTE1 authentication failed at chunk {idx}") from exc
        remaining -= pt_len
        yield pt

    if buf or _fill(1):
        raise CryptoError("Trailing bytes after FRTE1 stream")


class DecryptingReader(io.RawIOBase):
    """File-like sequential reader wrapping a raw FRTE1 binary stream."""

    def __init__(self, raw_stream: BinaryIO, *, context: str = CONTEXT_HF_LIVE, master_key: str | bytes | None = None):
        self._raw = raw_stream
        self._gen = decrypt_iter(self._raw_chunks(), context=context, master_key=master_key)
        self._buf = bytearray()
        self._eof = False

    def _raw_chunks(self) -> Iterator[bytes]:
        while True:
            data = self._raw.read(1024 * 1024)
            if not data:
                break
            yield data

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        if size == 0:
            return b""
        if size is None or size < 0:
            out = bytearray(self._buf)
            self._buf.clear()
            if not self._eof:
                for chunk in self._gen:
                    out.extend(chunk)
                self._eof = True
            return bytes(out)
        while len(self._buf) < size and not self._eof:
            try:
                self._buf.extend(next(self._gen))
            except StopIteration:
                self._eof = True
                break
        res = bytes(self._buf[:size])
        del self._buf[:size]
        return res

    def readinto(self, b: bytearray | memoryview) -> int:
        data = self.read(len(b))
        n = len(data)
        b[:n] = data
        return n


class EncryptedRangeAdapter:
    """Translates plaintext byte-range reads onto an FRTE1 ciphertext range fetcher."""

    def __init__(
        self,
        raw_fetch: Callable[[int, int], bytes],
        *,
        context: str = CONTEXT_HF_LIVE,
        master_key: str | bytes | None = None,
    ):
        self._raw_fetch = raw_fetch
        self._context = context
        self._mk = _load_master_key(master_key)
        header = raw_fetch(0, HEADER_SIZE)
        chunk_size, _flags, plaintext_size, file_salt = parse_header(header)
        self._header = header
        self.chunk_size = chunk_size
        self.plaintext_size = plaintext_size
        self._total_chunks = chunk_count(plaintext_size, chunk_size)
        self._aes = AESGCM(_derive_file_key(self._mk, file_salt, context))

    def read_range(self, offset: int, length: int) -> bytes:
        if offset < 0 or length < 0 or offset + length > self.plaintext_size:
            raise ValueError(f"Plaintext range out of bounds: {offset}+{length} > {self.plaintext_size}")
        if length == 0:
            return b""
        first_chunk = offset // self.chunk_size
        last_chunk = (offset + length - 1) // self.chunk_size

        ct_stride = self.chunk_size + TAG_SIZE
        ct_start = HEADER_SIZE + first_chunk * ct_stride

        # Compute exact ciphertext length for chunks [first_chunk .. last_chunk].
        ct_len = 0
        chunk_pt_lens: list[int] = []
        for idx in range(first_chunk, last_chunk + 1):
            pt_start = idx * self.chunk_size
            pt_len = min(self.chunk_size, self.plaintext_size - pt_start)
            chunk_pt_lens.append(pt_len)
            ct_len += pt_len + TAG_SIZE

        raw_ct = self._raw_fetch(ct_start, ct_len)
        if len(raw_ct) != ct_len:
            raise CryptoError(f"Short encrypted range read: expected {ct_len}, got {len(raw_ct)}")

        out = bytearray()
        pos = 0
        for rel_i, pt_len in enumerate(chunk_pt_lens):
            idx = first_chunk + rel_i
            piece_len = pt_len + TAG_SIZE
            ct_piece = raw_ct[pos : pos + piece_len]
            pos += piece_len
            try:
                pt = self._aes.decrypt(
                    _chunk_nonce(idx),
                    ct_piece,
                    _chunk_aad(self._header, idx, idx == self._total_chunks - 1),
                )
            except Exception as exc:
                raise CryptoError(f"FRTE1 range authentication failed at chunk {idx}") from exc
            out.extend(pt)

        rel_offset = offset - first_chunk * self.chunk_size
        return bytes(out[rel_offset : rel_offset + length])


def sha256_decrypted_stream(
    chunks: Iterable[bytes],
    *,
    context: str = CONTEXT_HF_LIVE,
    master_key: str | bytes | None = None,
) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    for pt in decrypt_iter(chunks, context=context, master_key=master_key):
        h.update(pt)
        total += len(pt)
    return h.hexdigest(), total


def _read_exact(stream: BinaryIO, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        part = stream.read(n - len(buf))
        if not part:
            break
        buf.extend(part)
    return bytes(buf)
