"""FRT Hugging Face Storage Bucket archive: ZIP_STORED staging, LPT-sharded ZSTD-15 compaction, and bit-for-bit restore.

Design invariants:
- Standard GitHub Actions runner safe (4 vCPU / 16 GB RAM / ~25-30 GB free disk / 6h timeout).
- Never loads multiple manifest.json files into RAM; streams per batch and indexes shard entries in temp SQLite.
- Staging packages use ZIP_STORED outer containers so cross-day compaction reads only needed shard frames via HTTP Range.
- Fail-Closed commit-last: verify local SHA-256 -> upload -> verify remote SHA-256 -> update & verify ledger -> delete source.
"""
from __future__ import annotations

import argparse
import calendar
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timedelta, timezone
import hashlib
import heapq
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
import sys
import tempfile
from threading import Event, Thread
import time
from typing import Any, Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
import zipfile

import zstandard as zstd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from raw_archive import FRAMED_INDEX_FORMAT, FramedRawReader, FramedRawWriter

TW = timezone(timedelta(hours=8))
BATCH_RE = re.compile(r"^\d{14}$")
RAW_PATH_RE = re.compile(r"^Raw/(\d{14})/(.+)$")

STAGING_FORMAT = "frt-staging-zip-v1"
ARCHIVE_FORMAT = "frt-archive-v1"
LEDGER_FORMAT = "frt-archive-ledger-v1"
MANIFEST_BUNDLE_FORMAT = "frt-manifest-bundle-v1"
LEDGER_PATH = "ledger/archive-index.json"
NON_DB_STORE_KEY = "__non_db__"
RESTORE_SPOOL_MEMORY_BYTES = 16 * 1024 * 1024
RESTORE_HEARTBEAT_SECONDS = 30

TIER_RANK = {"legacy": 0, "L1": 1, "L2": 2, "L3": 3, "L4": 4}
DETERMINISTIC_SHARD_SCHEME = "deterministic-blake2b-v1"
DEFAULT_TIERED_SHARDS = 64
DEFAULT_TIERED_WORKERS = 8

ZSTD_ARCHIVE_LEVEL = 15
ZSTD_WINDOW_LOG = 27
ZSTD_ENABLE_LDM = True
ZSTD_MANIFEST_LEVEL = 15


def deterministic_shard_id(store_uuid: str, num_shards: int = DEFAULT_TIERED_SHARDS) -> int:
    """Pure deterministic bucket assignment so a store always lands in the same shard across all tiers."""
    if num_shards < 1:
        raise ValueError("num_shards must be >= 1")
    digest = hashlib.blake2b(str(store_uuid).encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") % num_shards


def worker_shard_ids(worker_id: int, num_workers: int, num_shards: int) -> list[int]:
    """Partition [0..num_shards-1] evenly across num_workers workers."""
    if num_workers < 1 or worker_id < 0 or worker_id >= num_workers:
        raise ValueError(f"Invalid worker_id={worker_id} for num_workers={num_workers}")
    return [sid for sid in range(num_shards) if (sid * num_workers) // num_shards == worker_id]


def load_config(root: Path = ROOT) -> dict[str, Any]:
    import hf_storage
    return hf_storage.load_storage_config(root)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fp:
        while True:
            chunk = fp.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def batch_tw_datetime(batch_id: str) -> datetime:
    if not BATCH_RE.fullmatch(batch_id):
        raise ValueError(f"Invalid 14-digit batch_id: {batch_id}")
    return datetime.strptime(batch_id, "%Y%m%d%H%M%S").replace(tzinfo=TW)


def batch_tw_date(batch_id: str) -> date:
    return batch_tw_datetime(batch_id).date()


def zstd_archive_compressor() -> zstd.ZstdCompressor:
    params = zstd.ZstdCompressionParameters.from_level(
        ZSTD_ARCHIVE_LEVEL,
        window_log=ZSTD_WINDOW_LOG,
        enable_ldm=ZSTD_ENABLE_LDM,
        write_checksum=True,
    )
    return zstd.ZstdCompressor(compression_params=params)


def zstd_manifest_compress(data: bytes) -> bytes:
    return zstd.ZstdCompressor(
        level=ZSTD_MANIFEST_LEVEL,
        write_checksum=True,
        write_content_size=True,
    ).compress(data)


def zstd_decompress_bytes(data: bytes) -> bytes:
    with zstd.ZstdDecompressor().stream_reader(io.BytesIO(data)) as reader:
        return reader.read()


# ---------------------------------------------------------------------------
# Byte-range readers (Local, HTTP Range, and Remote ZIP_STORED over Range)
# ---------------------------------------------------------------------------

class RangeReader:
    """Minimal random-access byte-range interface."""

    size: int

    def read_range(self, offset: int, length: int) -> bytes:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


class LocalRangeReader(RangeReader):
    def __init__(self, path: Path):
        self.path = Path(path)
        self.size = self.path.stat().st_size
        self._fp = self.path.open("rb")

    def read_range(self, offset: int, length: int) -> bytes:
        if offset < 0 or length < 0 or offset + length > self.size:
            raise ValueError(f"Range out of bounds: {offset}+{length} > {self.size}")
        if length == 0:
            return b""
        self._fp.seek(offset)
        data = self._fp.read(length)
        if len(data) != length:
            raise IOError(f"Short local read: expected {length}, got {len(data)}")
        return data

    def close(self) -> None:
        self._fp.close()


class HttpRangeReader(RangeReader):
    """HTTP Range reader with retries and FRTE1 decryption for HF Dataset and HF Bucket resolve URLs."""

    def __init__(
        self,
        url: str,
        *,
        token: str | None = None,
        size: int | None = None,
        timeout: int = 60,
        crypto_context: str = "hf-archive",
    ):
        import frt_crypto
        self.url = url
        self.token = token
        self.timeout = timeout
        self.bytes_downloaded = 0
        self.request_count = 0
        self._raw_size = int(size) if size is not None else self._probe_size()
        self._adapter = frt_crypto.EncryptedRangeAdapter(
            self._raw_read_range,
            context=crypto_context,
        )
        self.size = self._adapter.plaintext_size

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"User-Agent": "FRT-Archive/1.0", "Accept-Encoding": "identity"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if extra:
            headers.update(extra)
        return headers

    def _probe_size(self) -> int:
        req = Request(self.url, headers=self._headers(), method="HEAD")
        for attempt in range(5):
            try:
                with urlopen(req, timeout=self.timeout) as resp:
                    linked = resp.headers.get("X-Linked-Size")
                    length = linked or resp.headers.get("Content-Length")
                    if length is None:
                        raise IOError(f"Missing Content-Length for {self.url}")
                    return int(length)
            except (HTTPError, URLError, TimeoutError) as exc:
                if isinstance(exc, HTTPError) and exc.code not in (429, 500, 502, 503, 504):
                    raise
                if attempt == 4:
                    raise
                time.sleep(min(30, 2 ** attempt))
        raise IOError(f"Failed to probe size: {self.url}")

    def _raw_read_range(self, offset: int, length: int) -> bytes:
        if offset < 0 or length < 0 or offset + length > self._raw_size:
            raise ValueError(f"HTTP Range out of bounds: {offset}+{length} > {self._raw_size}")
        if length == 0:
            return b""
        end = offset + length - 1
        req = Request(self.url, headers=self._headers({"Range": f"bytes={offset}-{end}"}), method="GET")
        for attempt in range(5):
            try:
                with urlopen(req, timeout=self.timeout) as resp:
                    if resp.status not in (200, 206):
                        raise IOError(f"Unexpected HTTP {resp.status} for Range request")
                    data = resp.read()
                    if resp.status == 200 and len(data) != length:
                        data = data[offset : offset + length]
                    if len(data) != length:
                        raise IOError(f"Short HTTP range read: expected {length}, got {len(data)}")
                    self.bytes_downloaded += len(data)
                    self.request_count += 1
                    return data
            except (HTTPError, URLError, TimeoutError, IOError) as exc:
                if isinstance(exc, HTTPError) and exc.code not in (429, 500, 502, 503, 504):
                    raise
                if attempt == 4:
                    raise
                time.sleep(min(30, 2 ** attempt))
        raise IOError(f"Failed HTTP range read: {self.url}")

    def read_range(self, offset: int, length: int) -> bytes:
        return self._adapter.read_range(offset, length)


class RemoteZipRangeReader:
    """Read ZIP_STORED members and arbitrary sub-ranges inside them using only tail + member Range reads."""

    def __init__(self, reader: RangeReader):
        self.reader = reader
        self.members: dict[str, tuple[int, int, int]] = {}  # name -> (data_offset, size, compress_type)
        self._parse_central_directory()

    def _parse_central_directory(self) -> None:
        tail_len = min(self.reader.size, 65557)
        tail_offset = self.reader.size - tail_len
        tail = self.reader.read_range(tail_offset, tail_len)
        eocd_pos = tail.rfind(b"PK\x05\x06")
        if eocd_pos < 0:
            raise ValueError("Invalid ZIP: EOCD signature not found")
        _, _, _, _, total_entries, cd_size, cd_offset, _ = struct.unpack_from("<4sHHHHIIH", tail, eocd_pos)

        # Handle ZIP64 EOCD locator if present.
        if cd_offset == 0xFFFFFFFF or cd_size == 0xFFFFFFFF or total_entries == 0xFFFF:
            loc_pos = eocd_pos - 20
            if loc_pos < 0 or tail[loc_pos : loc_pos + 4] != b"PK\x06\x07":
                raise ValueError("Invalid ZIP64: locator not found")
            _, _, z64_eocd_offset, _ = struct.unpack_from("<4sIQI", tail, loc_pos)
            z64 = self.reader.read_range(z64_eocd_offset, 56)
            if z64[:4] != b"PK\x06\x06":
                raise ValueError("Invalid ZIP64: EOCD record not found")
            _, _, _, _, _, _, _, total_entries, cd_size, cd_offset = struct.unpack_from("<4sQHHIIQQQQ", z64, 0)

        cd = self.reader.read_range(cd_offset, cd_size)
        pos = 0
        raw_entries: list[tuple[str, int, int, int]] = []
        for _ in range(total_entries):
            if cd[pos : pos + 4] != b"PK\x01\x02":
                raise ValueError("Invalid ZIP central directory entry")
            (
                _sig, _ver_made, _ver_need, _flags, compress_type,
                _mtime, _mdate, _crc, comp_size, uncomp_size,
                name_len, extra_len, comment_len, _disk, _iattr, _eattr, local_hdr_offset,
            ) = struct.unpack_from("<4sHHHHHHIIIHHHHHII", cd, pos)
            pos += 46
            name = cd[pos : pos + name_len].decode("utf-8")
            pos += name_len
            extra = cd[pos : pos + extra_len]
            pos += extra_len + comment_len

            if comp_size == 0xFFFFFFFF or uncomp_size == 0xFFFFFFFF or local_hdr_offset == 0xFFFFFFFF:
                ep = 0
                while ep + 4 <= len(extra):
                    hid, hlen = struct.unpack_from("<HH", extra, ep)
                    ep += 4
                    field = extra[ep : ep + hlen]
                    ep += hlen
                    if hid == 0x0001:
                        fp = 0
                        if uncomp_size == 0xFFFFFFFF:
                            (uncomp_size,) = struct.unpack_from("<Q", field, fp)
                            fp += 8
                        if comp_size == 0xFFFFFFFF:
                            (comp_size,) = struct.unpack_from("<Q", field, fp)
                            fp += 8
                        if local_hdr_offset == 0xFFFFFFFF:
                            (local_hdr_offset,) = struct.unpack_from("<Q", field, fp)
                            fp += 8
                        break
            raw_entries.append((name, local_hdr_offset, comp_size, compress_type))

        for name, local_hdr_offset, comp_size, compress_type in raw_entries:
            lhdr = self.reader.read_range(local_hdr_offset, 30)
            if lhdr[:4] != b"PK\x03\x04":
                raise ValueError(f"Invalid ZIP local header for {name}")
            lname_len, lextra_len = struct.unpack_from("<HH", lhdr, 26)
            data_offset = local_hdr_offset + 30 + lname_len + lextra_len
            self.members[name] = (data_offset, comp_size, compress_type)

    def read_member(self, name: str) -> bytes:
        data_offset, size, compress_type = self.members[name]
        if compress_type != zipfile.ZIP_STORED:
            raise ValueError(f"Member {name} is not ZIP_STORED (compress_type={compress_type})")
        return self.reader.read_range(data_offset, size)

    def read_member_range(self, name: str, sub_offset: int, length: int) -> bytes:
        data_offset, size, compress_type = self.members[name]
        if compress_type != zipfile.ZIP_STORED:
            raise ValueError(f"Member {name} is not ZIP_STORED (compress_type={compress_type})")
        if sub_offset < 0 or length < 0 or sub_offset + length > size:
            raise ValueError(f"Sub-range out of bounds for {name}: {sub_offset}+{length} > {size}")
        return self.reader.read_range(data_offset + sub_offset, length)

    def close(self) -> None:
        self.reader.close()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


# ---------------------------------------------------------------------------
# Staging single-batch ZIP_STORED pack & verify
# ---------------------------------------------------------------------------

def pack_staging_zip(batch_id: str, source_dir: Path, output_zip: Path) -> dict[str, Any]:
    """Pack a Raw/<batch_id>/ directory into one ZIP_STORED file with zstd-compressed manifest/extras."""
    if not BATCH_RE.fullmatch(batch_id):
        raise ValueError(f"Invalid batch_id: {batch_id}")
    source_dir = Path(source_dir)
    output_zip = Path(output_zip)
    output_zip.parent.mkdir(parents=True, exist_ok=True)

    files = sorted(p for p in source_dir.rglob("*") if p.is_file())
    rel_names = {p.relative_to(source_dir).as_posix() for p in files}
    required = {"manifest.json", "capture.index.json.zst", "capture.frames.zst"}
    missing = required - rel_names
    if missing:
        raise ValueError(f"Batch {batch_id} missing required Raw files: {sorted(missing)}")

    entries: list[dict[str, Any]] = []
    tmp_zip = output_zip.with_suffix(output_zip.suffix + ".tmp")
    try:
        with tempfile.TemporaryDirectory(prefix=f"frt-stage-{batch_id}-") as tmpdir:
            tmp_path = Path(tmpdir)
            with zipfile.ZipFile(tmp_zip, mode="w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
                for file_path in files:
                    rel = file_path.relative_to(source_dir).as_posix()
                    orig_size = file_path.stat().st_size
                    orig_sha = sha256_file(file_path)

                    if rel == "manifest.json":
                        member = "manifest.json.zst"
                        comp_path = tmp_path / "manifest.json.zst"
                        _zstd_compress_file(file_path, comp_path, level=ZSTD_MANIFEST_LEVEL)
                        zf.write(comp_path, arcname=member)
                        stored_size = comp_path.stat().st_size
                        stored_sha = sha256_file(comp_path)
                        wrapped_zstd = True
                    elif rel in ("capture.index.json.zst", "capture.frames.zst"):
                        member = rel
                        zf.write(file_path, arcname=member)
                        stored_size = orig_size
                        stored_sha = orig_sha
                        wrapped_zstd = False
                    else:
                        if rel.endswith(".zst"):
                            member = f"extras/{rel}"
                            zf.write(file_path, arcname=member)
                            stored_size = orig_size
                            stored_sha = orig_sha
                            wrapped_zstd = False
                        else:
                            member = f"extras/{rel}.zst"
                            comp_path = tmp_path / (rel.replace("/", "_") + ".zst")
                            _zstd_compress_file(file_path, comp_path, level=ZSTD_MANIFEST_LEVEL)
                            zf.write(comp_path, arcname=member)
                            stored_size = comp_path.stat().st_size
                            stored_sha = sha256_file(comp_path)
                            wrapped_zstd = True

                    entries.append({
                        "original_path": rel,
                        "member": member,
                        "original_bytes": orig_size,
                        "original_sha256": orig_sha,
                        "stored_bytes": stored_size,
                        "stored_sha256": stored_sha,
                        "wrapped_zstd": wrapped_zstd,
                    })

                meta = {
                    "format": STAGING_FORMAT,
                    "batch_id": batch_id,
                    "created_at_utc": datetime.now(timezone.utc).isoformat(),
                    "files": entries,
                }
                zf.writestr(
                    "package-meta.json",
                    json.dumps(meta, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8"),
                )
        tmp_zip.replace(output_zip)
    except Exception:
        tmp_zip.unlink(missing_ok=True)
        raise

    meta["zip_bytes"] = output_zip.stat().st_size
    meta["zip_sha256"] = sha256_file(output_zip)
    return meta


def _zstd_compress_file(src: Path, dst: Path, *, level: int = ZSTD_MANIFEST_LEVEL) -> None:
    cctx = zstd.ZstdCompressor(level=level, write_checksum=True)
    with Path(src).open("rb") as inp, Path(dst).open("wb") as out:
        cctx.copy_stream(inp, out)


def verify_staging_zip(zip_path: Path) -> dict[str, Any]:
    """Stream-verify every member of a staging ZIP_STORED package against its recorded original SHA-256."""
    zip_path = Path(zip_path)
    with zipfile.ZipFile(zip_path, "r") as zf:
        meta = json.loads(zf.read("package-meta.json").decode("utf-8"))
        if meta.get("format") != STAGING_FORMAT:
            raise ValueError(f"Unsupported staging format: {meta.get('format')}")
        dctx = zstd.ZstdDecompressor()
        for entry in meta["files"]:
            info = zf.getinfo(entry["member"])
            if info.compress_type != zipfile.ZIP_STORED:
                raise ValueError(f"Staging member {entry['member']} must be ZIP_STORED")
            h_stored = hashlib.sha256()
            h_orig = hashlib.sha256()
            orig_bytes = 0
            stored_bytes = 0
            with zf.open(info, "r") as fp:
                if entry["wrapped_zstd"]:
                    # Hash stored bytes and decompressed original bytes in one pass.
                    buf = io.BytesIO()
                    while True:
                        chunk = fp.read(1024 * 1024)
                        if not chunk:
                            break
                        h_stored.update(chunk)
                        stored_bytes += len(chunk)
                        buf.write(chunk)
                    buf.seek(0)
                    with dctx.stream_reader(buf) as reader:
                        while True:
                            plain = reader.read(1024 * 1024)
                            if not plain:
                                break
                            h_orig.update(plain)
                            orig_bytes += len(plain)
                else:
                    while True:
                        chunk = fp.read(1024 * 1024)
                        if not chunk:
                            break
                        h_stored.update(chunk)
                        h_orig.update(chunk)
                        stored_bytes += len(chunk)
                        orig_bytes += len(chunk)
            if stored_bytes != entry["stored_bytes"] or h_stored.hexdigest() != entry["stored_sha256"]:
                raise ValueError(f"Stored checksum mismatch for {entry['member']}")
            if orig_bytes != entry["original_bytes"] or h_orig.hexdigest() != entry["original_sha256"]:
                raise ValueError(f"Original checksum mismatch for {entry['original_path']}")
    meta["zip_bytes"] = zip_path.stat().st_size
    meta["zip_sha256"] = sha256_file(zip_path)
    return meta


def unpack_staging_zip(zip_path: Path, out_dir: Path) -> dict[str, Any]:
    """Restore exact original Raw/<batch>/ files from a staging ZIP_STORED package."""
    meta = verify_staging_zip(zip_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    dctx = zstd.ZstdDecompressor()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for entry in meta["files"]:
            dst = out_dir / entry["original_path"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(entry["member"], "r") as src, dst.open("wb") as out:
                if entry["wrapped_zstd"]:
                    dctx.copy_stream(src, out)
                else:
                    shutil.copyfileobj(src, out, length=1024 * 1024)
            if sha256_file(dst) != entry["original_sha256"]:
                raise ValueError(f"Restored file SHA-256 mismatch: {entry['original_path']}")
    return meta


# ---------------------------------------------------------------------------
# Batch source abstraction (reads index + frame byte-ranges from Local, Dataset HTTP, or Bucket ZIP HTTP)
# ---------------------------------------------------------------------------

class BatchSource:
    """Unified streaming/Range access to one batch's index, manifest, frames, and extras."""

    def __init__(self, batch_id: str):
        self.batch_id = batch_id

    def read_index(self) -> dict[str, Any]:
        raise NotImplementedError

    def read_frame_bytes(self, frame_offset: int, frame_size: int) -> bytes:
        raise NotImplementedError

    def copy_frames_to(
        self,
        needed_frames: list[tuple[int, int]],
        out_fp,
        work_dir: Path,
    ) -> dict[tuple[int, int], int]:
        """Copy requested (frame_offset, frame_size) slices into out_fp and return {(foff, fsize): local_offset}."""
        locs: dict[tuple[int, int], int] = {}
        for foff, fsize in needed_frames:
            loc = out_fp.tell()
            out_fp.write(self.read_frame_bytes(foff, fsize))
            locs[(foff, fsize)] = loc
        return locs

    def read_manifest_zst(self) -> tuple[bytes, str, int]:
        """Return (compressed manifest.json.zst bytes, original_manifest_sha256, original_manifest_bytes)."""
        raise NotImplementedError

    def list_extras(self) -> list[dict[str, Any]]:
        """Return list of extra files: {original_path, data_zst, original_sha256, original_bytes}."""
        return []

    def close(self) -> None:
        pass


class LocalRawDirBatchSource(BatchSource):
    """Reads directly from a local Raw/<batch_id>/ directory."""

    def __init__(self, batch_id: str, raw_dir: Path):
        super().__init__(batch_id)
        self.raw_dir = Path(raw_dir)
        self._frames_reader: LocalRangeReader | None = None

    def read_index(self) -> dict[str, Any]:
        idx_bytes = (self.raw_dir / "capture.index.json.zst").read_bytes()
        obj = json.loads(zstd_decompress_bytes(idx_bytes))
        if obj.get("format") != FRAMED_INDEX_FORMAT:
            raise ValueError(f"Unsupported index format in {self.batch_id}")
        return obj

    def read_frame_bytes(self, frame_offset: int, frame_size: int) -> bytes:
        if self._frames_reader is None:
            self._frames_reader = LocalRangeReader(self.raw_dir / "capture.frames.zst")
        return self._frames_reader.read_range(frame_offset, frame_size)

    def read_manifest_zst(self) -> tuple[bytes, str, int]:
        plain = (self.raw_dir / "manifest.json").read_bytes()
        return zstd_manifest_compress(plain), sha256_bytes(plain), len(plain)

    def list_extras(self) -> list[dict[str, Any]]:
        extras = []
        base = {"manifest.json", "capture.index.json.zst", "capture.frames.zst"}
        for p in sorted(self.raw_dir.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(self.raw_dir).as_posix()
            if rel in base:
                continue
            raw = p.read_bytes()
            extras.append({
                "original_path": rel,
                "data_zst": zstd_manifest_compress(raw),
                "original_sha256": sha256_bytes(raw),
                "original_bytes": len(raw),
            })
        return extras

    def close(self) -> None:
        if self._frames_reader is not None:
            self._frames_reader.close()
            self._frames_reader = None


class StagingZipBatchSource(BatchSource):
    """Reads from a local or remote Bucket staging/<batch_id>.frtraw.zip via RangeReader (or Xet batch download)."""

    def __init__(
        self,
        batch_id: str,
        range_reader_factory: Callable[[], RangeReader],
        *,
        bucket_download: tuple[Any, str, str] | None = None,
    ):
        super().__init__(batch_id)
        self._factory = range_reader_factory
        self._bucket_download = bucket_download
        self._zip: RemoteZipRangeReader | None = None
        self._meta: dict[str, Any] | None = None

    def _open(self) -> RemoteZipRangeReader:
        if self._zip is None:
            self._zip = RemoteZipRangeReader(self._factory())
        return self._zip

    def _get_meta(self) -> dict[str, Any]:
        if self._meta is None:
            self._meta = json.loads(self._open().read_member("package-meta.json").decode("utf-8"))
        return self._meta

    def read_index(self) -> dict[str, Any]:
        idx_zst = self._open().read_member("capture.index.json.zst")
        obj = json.loads(zstd_decompress_bytes(idx_zst))
        if obj.get("format") != FRAMED_INDEX_FORMAT:
            raise ValueError(f"Unsupported index format in staging {self.batch_id}")
        return obj

    def read_frame_bytes(self, frame_offset: int, frame_size: int) -> bytes:
        return self._open().read_member_range("capture.frames.zst", frame_offset, frame_size)

    def copy_frames_to(
        self,
        needed_frames: list[tuple[int, int]],
        out_fp,
        work_dir: Path,
    ) -> dict[tuple[int, int], int]:
        if not needed_frames:
            return {}
        if self._bucket_download is None:
            return super().copy_frames_to(needed_frames, out_fp, work_dir)
        api, bucket_id, remote_path = self._bucket_download
        with tempfile.TemporaryDirectory(prefix=f"frt-st-{self.batch_id}-", dir=work_dir) as btmp:
            local_zip = Path(btmp) / f"{self.batch_id}.frtraw.zip"
            _bucket_download_decrypted(api, bucket_id, remote_path, local_zip)
            locs: dict[tuple[int, int], int] = {}
            with RemoteZipRangeReader(LocalRangeReader(local_zip)) as rzr:
                for foff, fsize in needed_frames:
                    loc = out_fp.tell()
                    out_fp.write(rzr.read_member_range("capture.frames.zst", foff, fsize))
                    locs[(foff, fsize)] = loc
            return locs

    def read_manifest_zst(self) -> tuple[bytes, str, int]:
        meta = self._get_meta()
        entry = next(e for e in meta["files"] if e["original_path"] == "manifest.json")
        data_zst = self._open().read_member(entry["member"])
        if sha256_bytes(data_zst) != entry["stored_sha256"]:
            raise ValueError(f"Staging manifest checksum mismatch for {self.batch_id}")
        return data_zst, entry["original_sha256"], entry["original_bytes"]

    def list_extras(self) -> list[dict[str, Any]]:
        meta = self._get_meta()
        base = {"manifest.json", "capture.index.json.zst", "capture.frames.zst"}
        extras = []
        for entry in meta["files"]:
            if entry["original_path"] in base:
                continue
            data = self._open().read_member(entry["member"])
            if not entry["wrapped_zstd"]:
                data = zstd_manifest_compress(data)
            extras.append({
                "original_path": entry["original_path"],
                "data_zst": data,
                "original_sha256": entry["original_sha256"],
                "original_bytes": entry["original_bytes"],
            })
        return extras

    def close(self) -> None:
        if self._zip is not None:
            self._zip.close()
            self._zip = None


class DatasetHttpBatchSource(BatchSource):
    """Reads directly from HF Dataset Raw/<batch_id>/ via hf_hub_download (Xet CAS, zero per-frame 429)."""

    def __init__(
        self,
        batch_id: str,
        repo_id: str,
        revision: str,
        *,
        token: str | None = None,
        endpoint: str = "https://huggingface.co",
        extra_paths: list[str] | None = None,
    ):
        super().__init__(batch_id)
        self.repo_id = repo_id
        self.revision = revision
        self.token = token
        self.endpoint = endpoint.rstrip("/")
        self.extra_paths = list(extra_paths or [])
        self._frames_reader: HttpRangeReader | None = None

    def _download_temp(self, rel_path: str, tmp_dir: Path) -> Path:
        import hf_storage
        full_path = f"Raw/{self.batch_id}/{rel_path}"
        if hf_storage.is_bucket_backend():
            dst = tmp_dir / rel_path
            return hf_storage.download_file(_hf_api(self.token), full_path, dest=dst)
        from huggingface_hub import hf_hub_download
        dl = hf_hub_download(
            self.repo_id,
            full_path,
            repo_type="dataset",
            revision=self.revision,
            token=self.token,
            local_dir=tmp_dir,
        )
        return Path(dl)

    def read_index(self) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix=f"frt-idx-{self.batch_id}-") as tmpdir:
            idx_path = self._download_temp("capture.index.json.zst", Path(tmpdir))
            obj = json.loads(zstd_decompress_bytes(idx_path.read_bytes()))
        if obj.get("format") != FRAMED_INDEX_FORMAT:
            raise ValueError(f"Unsupported dataset index format in {self.batch_id}")
        return obj

    def read_frame_bytes(self, frame_offset: int, frame_size: int) -> bytes:
        import hf_storage
        full_path = f"Raw/{self.batch_id}/capture.frames.zst"
        if hf_storage.is_bucket_backend():
            url = hf_storage.resolve_url(full_path)
        else:
            url = f"{self.endpoint}/datasets/{self.repo_id}/resolve/{self.revision}/{quote(full_path, safe='/')}"
        if self._frames_reader is None:
            self._frames_reader = HttpRangeReader(url, token=self.token, crypto_context="hf-live")
        return self._frames_reader.read_range(frame_offset, frame_size)

    def copy_frames_to(
        self,
        needed_frames: list[tuple[int, int]],
        out_fp,
        work_dir: Path,
    ) -> dict[tuple[int, int], int]:
        if not needed_frames:
            return {}
        with tempfile.TemporaryDirectory(prefix=f"frt-ds-{self.batch_id}-", dir=work_dir) as btmp:
            frames_path = self._download_temp("capture.frames.zst", Path(btmp))
            locs: dict[tuple[int, int], int] = {}
            with frames_path.open("rb") as src_fp:
                for foff, fsize in needed_frames:
                    src_fp.seek(foff)
                    data = src_fp.read(fsize)
                    if len(data) != fsize:
                        raise IOError(f"Short frame read in {self.batch_id}: expected {fsize}, got {len(data)}")
                    loc = out_fp.tell()
                    out_fp.write(data)
                    locs[(foff, fsize)] = loc
            return locs

    def read_manifest_zst(self) -> tuple[bytes, str, int]:
        with tempfile.TemporaryDirectory(prefix=f"frt-man-{self.batch_id}-") as tmpdir:
            mpath = self._download_temp("manifest.json", Path(tmpdir))
            sha = sha256_file(mpath)
            size = mpath.stat().st_size
            comp_path = Path(tmpdir) / "manifest.json.zst"
            _zstd_compress_file(mpath, comp_path, level=ZSTD_MANIFEST_LEVEL)
            return comp_path.read_bytes(), sha, size

    def list_extras(self) -> list[dict[str, Any]]:
        extras = []
        for rel in self.extra_paths:
            with tempfile.TemporaryDirectory(prefix=f"frt-ex-{self.batch_id}-") as tmpdir:
                epath = self._download_temp(rel, Path(tmpdir))
                raw = epath.read_bytes()
            extras.append({
                "original_path": rel,
                "data_zst": zstd_manifest_compress(raw),
                "original_sha256": sha256_bytes(raw),
                "original_bytes": len(raw),
            })
        return extras

    def close(self) -> None:
        if self._frames_reader is not None:
            self._frames_reader.close()
            self._frames_reader = None


# ---------------------------------------------------------------------------
# LPT Load-Balanced Sharding Plan (anti-skew)
# ---------------------------------------------------------------------------

def plan_archive_shards(batch_sources: list[BatchSource], num_shards: int) -> dict[str, Any]:
    """Compute balanced store->shard assignment using LPT over per-store raw bytes from capture.index.json.zst."""
    if num_shards < 1:
        raise ValueError("num_shards must be >= 1")
    store_bytes: dict[str, int] = {}
    batches_meta: list[dict[str, Any]] = []

    for src in batch_sources:
        idx = src.read_index()
        b_stores = idx.get("stores") or {}
        b_non_db = idx.get("non_db_responses") or {}
        b_responses = 0
        b_raw_bytes = 0
        for sid, rmap in b_stores.items():
            s_total = sum(int(entry[3]) for entry in rmap.values())
            store_bytes[sid] = store_bytes.get(sid, 0) + s_total
            b_responses += len(rmap)
            b_raw_bytes += s_total
        if b_non_db:
            nd_total = sum(int(entry[3]) for entry in b_non_db.values())
            store_bytes[NON_DB_STORE_KEY] = store_bytes.get(NON_DB_STORE_KEY, 0) + nd_total
            b_responses += len(b_non_db)
            b_raw_bytes += nd_total
        batches_meta.append({
            "batch_id": src.batch_id,
            "stores": len(b_stores),
            "responses": b_responses,
            "raw_bytes": b_raw_bytes,
        })
        del idx

    # LPT greedy bin-packing: assign largest stores first to the currently lightest shard.
    shard_loads = [0] * num_shards
    shard_store_counts = [0] * num_shards
    store_to_shard: dict[str, int] = {}
    for sid, weight in sorted(store_bytes.items(), key=lambda kv: (-kv[1], kv[0])):
        target = min(range(num_shards), key=lambda i: (shard_loads[i], i))
        store_to_shard[sid] = target
        shard_loads[target] += weight
        shard_store_counts[target] += 1

    return {
        "format": "frt-shard-plan-v1",
        "num_shards": num_shards,
        "batches": batches_meta,
        "store_to_shard": store_to_shard,
        "shard_estimated_raw_bytes": shard_loads,
        "shard_store_counts": shard_store_counts,
    }


def _response_kind(response_name: str) -> str:
    base = response_name.rsplit("/", 1)[-1]
    if base.endswith(".body"):
        base = base[:-5]
    return base.split("-", 1)[0]


# ---------------------------------------------------------------------------
# Streaming Cross-Day Shard Compression + Local Bit-for-Bit Verification
# ---------------------------------------------------------------------------

def build_archive_shard(
    shard_id: int,
    shard_plan: dict[str, Any],
    batch_sources: list[BatchSource],
    output_pack_path: Path,
    output_meta_path: Path,
    *,
    work_dir: Path | None = None,
) -> dict[str, Any]:
    """Build one ZSTD-15 (window_log=27, LDM) solid shard with SQLite temp indexing & full SHA-256 verification."""
    store_to_shard: dict[str, int] = shard_plan["store_to_shard"]
    owned_stores = {sid for sid, sh in store_to_shard.items() if sh == shard_id}
    output_pack_path = Path(output_pack_path)
    output_meta_path = Path(output_meta_path)
    output_pack_path.parent.mkdir(parents=True, exist_ok=True)
    output_meta_path.parent.mkdir(parents=True, exist_ok=True)

    source_by_batch = {src.batch_id: src for src in batch_sources}

    with tempfile.TemporaryDirectory(prefix=f"frt-shard-{shard_id:02d}-", dir=work_dir) as tmpdir:
        db_path = Path(tmpdir) / "shard_index.sqlite"
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA journal_mode=OFF")
        conn.execute("PRAGMA synchronous=OFF")
        conn.execute(
            """
            CREATE TABLE entries (
                store_uuid TEXT NOT NULL,
                response_kind TEXT NOT NULL,
                batch_id TEXT NOT NULL,
                response_name TEXT NOT NULL,
                frame_offset INTEGER NOT NULL,
                frame_size INTEGER NOT NULL,
                inner_offset INTEGER NOT NULL,
                inner_size INTEGER NOT NULL,
                sha256 TEXT NOT NULL
            )
            """
        )

        total_responses = 0
        # 1. Stream each batch's index one by one into SQLite (tiny RAM footprint).
        for src in batch_sources:
            idx = src.read_index()
            rows: list[tuple[Any, ...]] = []
            for sid, rmap in (idx.get("stores") or {}).items():
                if sid not in owned_stores:
                    continue
                for rname, entry in rmap.items():
                    foff, fsize, ioff, isize, sha = entry
                    rows.append((sid, _response_kind(rname), src.batch_id, rname, int(foff), int(fsize), int(ioff), int(isize), str(sha)))
            if NON_DB_STORE_KEY in owned_stores:
                for rname, entry in (idx.get("non_db_responses") or {}).items():
                    foff, fsize, ioff, isize, sha = entry
                    rows.append((NON_DB_STORE_KEY, _response_kind(rname), src.batch_id, rname, int(foff), int(fsize), int(ioff), int(isize), str(sha)))
            if rows:
                conn.executemany("INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?)", rows)
                conn.commit()
                total_responses += len(rows)
            del idx, rows

        conn.execute("CREATE INDEX idx_cluster ON entries(store_uuid, response_kind, batch_id, response_name)")
        conn.execute("CREATE INDEX idx_batch_frame ON entries(batch_id, frame_offset, frame_size)")
        conn.commit()

        # 2. Collect ONLY this shard's compressed frames one batch at a time into local shard_frames.bin
        #    (1 high-speed Xet download per batch, immediately deleting each batch file; zero HTTP 429).
        tmp_path = Path(tmpdir)
        shard_frames_path = tmp_path / "shard_frames.bin"
        frame_locs: dict[tuple[str, int, int], int] = {}
        with shard_frames_path.open("wb") as frames_out:
            for src in batch_sources:
                needed = conn.execute(
                    "SELECT DISTINCT frame_offset, frame_size FROM entries WHERE batch_id = ? ORDER BY frame_offset",
                    (src.batch_id,),
                ).fetchall()
                if not needed:
                    continue
                batch_locs = src.copy_frames_to([(int(o), int(s)) for o, s in needed], frames_out, tmp_path)
                for (foff, fsize), loc in batch_locs.items():
                    frame_locs[(src.batch_id, foff, fsize)] = loc

        # 3. Stream unique bodies ordered by (store_uuid, response_kind, batch_id, response_name) into ZSTD-15 LDM.
        seen_sha: set[str] = set()
        unique_records: list[list[Any]] = []  # [sha256, raw_len]
        batch_mappings: dict[str, dict[str, str]] = {}  # batch_id -> {response_name: sha256}
        store_mappings: dict[str, dict[str, list[str]]] = {}  # batch_id -> {store_uuid: [response_names]}
        dedup_hits = 0
        unique_raw_bytes = 0
        total_raw_bytes = 0

        dctx = zstd.ZstdDecompressor()
        cctx = zstd_archive_compressor()
        frame_cache_key: tuple[str, int, int] | None = None
        frame_cache_raw: bytes = b""

        tmp_pack = output_pack_path.with_suffix(output_pack_path.suffix + ".tmp")
        try:
            with shard_frames_path.open("rb") as frames_in, \
                 tmp_pack.open("wb") as raw_out, \
                 cctx.stream_writer(raw_out, closefd=False) as writer:
                cursor = conn.execute(
                    """
                    SELECT store_uuid, batch_id, response_name, frame_offset, frame_size, inner_offset, inner_size, sha256
                    FROM entries
                    ORDER BY store_uuid, response_kind, batch_id, response_name
                    """
                )
                for sid, bid, rname, foff, fsize, ioff, isize, expected_sha in cursor:
                    total_raw_bytes += isize
                    batch_mappings.setdefault(bid, {})[rname] = expected_sha
                    store_mappings.setdefault(bid, {}).setdefault(sid, []).append(rname)
                    if expected_sha in seen_sha:
                        dedup_hits += 1
                        continue

                    fkey = (bid, foff, fsize)
                    if fkey != frame_cache_key:
                        frames_in.seek(frame_locs[fkey])
                        comp_frame = frames_in.read(fsize)
                        if len(comp_frame) != fsize:
                            raise IOError(f"Short local shard frame read: {bid}@{foff}+{fsize}")
                        frame_cache_raw = dctx.decompress(comp_frame)
                        frame_cache_key = fkey

                    body = frame_cache_raw[ioff : ioff + isize]
                    if len(body) != isize or sha256_bytes(body) != expected_sha:
                        raise ValueError(f"Source body SHA-256 mismatch: {bid}/{rname}")

                    writer.write(struct.pack("<I", isize))
                    writer.write(body)
                    seen_sha.add(expected_sha)
                    unique_records.append([expected_sha, isize])
                    unique_raw_bytes += isize
            tmp_pack.replace(output_pack_path)
        except Exception:
            tmp_pack.unlink(missing_ok=True)
            raise
        finally:
            frame_cache_raw = b""
            conn.close()
            shard_frames_path.unlink(missing_ok=True)

    # 3. Fail-Closed local streaming read-back verification of every unique body SHA-256.
    verify_archive_shard(output_pack_path, unique_records)

    pack_bytes = output_pack_path.stat().st_size
    pack_sha = sha256_file(output_pack_path)
    shard_meta = {
        "format": "frt-archive-shard-v1",
        "shard_id": shard_id,
        "pack_filename": output_pack_path.name,
        "pack_bytes": pack_bytes,
        "pack_sha256": pack_sha,
        "total_responses": total_responses,
        "unique_responses": len(unique_records),
        "dedup_hits": dedup_hits,
        "total_raw_bytes": total_raw_bytes,
        "unique_raw_bytes": unique_raw_bytes,
        "unique_bodies": unique_records,
        "batch_mappings": batch_mappings,
        "store_mappings": store_mappings,
    }
    meta_bytes = zstd_manifest_compress(
        json.dumps(shard_meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    output_meta_path.write_bytes(meta_bytes)
    return {
        "shard_id": shard_id,
        "pack_filename": output_pack_path.name,
        "pack_bytes": pack_bytes,
        "pack_sha256": pack_sha,
        "meta_filename": output_meta_path.name,
        "meta_bytes": len(meta_bytes),
        "meta_sha256": sha256_bytes(meta_bytes),
        "total_responses": total_responses,
        "unique_responses": len(unique_records),
        "dedup_hits": dedup_hits,
        "total_raw_bytes": total_raw_bytes,
        "unique_raw_bytes": unique_raw_bytes,
    }


def _read_exact(stream: io.BufferedIOBase, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise IOError(f"Unexpected EOF: needed {n} bytes, got {len(buf)}")
        buf.extend(chunk)
    return bytes(buf)


def verify_archive_shard(pack_path: Path, unique_records: list[list[Any]]) -> None:
    """Stream-decompress a shard pack and verify every single unique body's length and SHA-256."""
    dctx = zstd.ZstdDecompressor()
    with Path(pack_path).open("rb") as raw_in, dctx.stream_reader(raw_in) as reader:
        for idx, (expected_sha, expected_len) in enumerate(unique_records):
            hdr = _read_exact(reader, 4)
            (body_len,) = struct.unpack("<I", hdr)
            if body_len != expected_len:
                raise ValueError(f"Shard {pack_path.name} record #{idx} length mismatch: {body_len} != {expected_len}")
            h = hashlib.sha256()
            remaining = body_len
            while remaining > 0:
                chunk = reader.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise IOError(f"Shard {pack_path.name} truncated inside record #{idx}")
                h.update(chunk)
                remaining -= len(chunk)
            if h.hexdigest() != expected_sha:
                raise ValueError(f"Shard {pack_path.name} record #{idx} SHA-256 mismatch")
        if reader.read(1):
            raise ValueError(f"Shard {pack_path.name} has trailing unindexed bytes")


# ---------------------------------------------------------------------------
# Tiered Deterministic Sharding, K-Way Streaming Merge & Solid Manifest Bundle
# ---------------------------------------------------------------------------

def build_deterministic_raw_shard(
    shard_id: int,
    num_shards: int,
    batch_sources: list[BatchSource],
    output_pack_path: Path,
    output_meta_path: Path,
    *,
    work_dir: Path | None = None,
) -> dict[str, Any]:
    """Build one deterministic shard directly from Raw/Staging BatchSources (no global store_to_shard map needed)."""
    output_pack_path = Path(output_pack_path)
    output_meta_path = Path(output_meta_path)
    output_pack_path.parent.mkdir(parents=True, exist_ok=True)
    output_meta_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=f"frt-dshard-{shard_id:02d}-", dir=work_dir) as tmpdir:
        db_path = Path(tmpdir) / "shard_index.sqlite"
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA journal_mode=OFF")
        conn.execute("PRAGMA synchronous=OFF")
        conn.execute(
            """
            CREATE TABLE entries (
                store_uuid TEXT NOT NULL,
                response_kind TEXT NOT NULL,
                batch_id TEXT NOT NULL,
                response_name TEXT NOT NULL,
                frame_offset INTEGER NOT NULL,
                frame_size INTEGER NOT NULL,
                inner_offset INTEGER NOT NULL,
                inner_size INTEGER NOT NULL,
                sha256 TEXT NOT NULL
            )
            """
        )

        total_responses = 0
        non_db_owned = deterministic_shard_id(NON_DB_STORE_KEY, num_shards) == shard_id
        for src in batch_sources:
            idx = src.read_index()
            rows: list[tuple[Any, ...]] = []
            for sid, rmap in (idx.get("stores") or {}).items():
                if deterministic_shard_id(sid, num_shards) != shard_id:
                    continue
                for rname, entry in rmap.items():
                    foff, fsize, ioff, isize, sha = entry
                    rows.append((sid, _response_kind(rname), src.batch_id, rname, int(foff), int(fsize), int(ioff), int(isize), str(sha)))
            if non_db_owned:
                for rname, entry in (idx.get("non_db_responses") or {}).items():
                    foff, fsize, ioff, isize, sha = entry
                    rows.append((NON_DB_STORE_KEY, _response_kind(rname), src.batch_id, rname, int(foff), int(fsize), int(ioff), int(isize), str(sha)))
            if rows:
                conn.executemany("INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?)", rows)
                conn.commit()
                total_responses += len(rows)
            del idx, rows

        conn.execute("CREATE INDEX idx_cluster ON entries(store_uuid, response_kind, batch_id, response_name)")
        conn.execute("CREATE INDEX idx_batch_frame ON entries(batch_id, frame_offset, frame_size)")
        conn.commit()

        tmp_path = Path(tmpdir)
        shard_frames_path = tmp_path / "shard_frames.bin"
        frame_locs: dict[tuple[str, int, int], int] = {}
        with shard_frames_path.open("wb") as frames_out:
            for src in batch_sources:
                needed = conn.execute(
                    "SELECT DISTINCT frame_offset, frame_size FROM entries WHERE batch_id = ? ORDER BY frame_offset",
                    (src.batch_id,),
                ).fetchall()
                if not needed:
                    continue
                batch_locs = src.copy_frames_to([(int(o), int(s)) for o, s in needed], frames_out, tmp_path)
                for (foff, fsize), loc in batch_locs.items():
                    frame_locs[(src.batch_id, foff, fsize)] = loc

        seen_sha: set[str] = set()
        unique_records: list[list[Any]] = []
        batch_mappings: dict[str, dict[str, str]] = {}
        store_mappings: dict[str, dict[str, list[str]]] = {}
        dedup_hits = 0
        unique_raw_bytes = 0
        total_raw_bytes = 0

        dctx = zstd.ZstdDecompressor()
        cctx = zstd_archive_compressor()
        frame_cache_key: tuple[str, int, int] | None = None
        frame_cache_raw: bytes = b""

        tmp_pack = output_pack_path.with_suffix(output_pack_path.suffix + ".tmp")
        try:
            with shard_frames_path.open("rb") as frames_in, \
                 tmp_pack.open("wb") as raw_out, \
                 cctx.stream_writer(raw_out, closefd=False) as writer:
                cursor = conn.execute(
                    """
                    SELECT store_uuid, batch_id, response_name, frame_offset, frame_size, inner_offset, inner_size, sha256
                    FROM entries
                    ORDER BY store_uuid, response_kind, batch_id, response_name
                    """
                )
                for sid, bid, rname, foff, fsize, ioff, isize, expected_sha in cursor:
                    total_raw_bytes += isize
                    batch_mappings.setdefault(bid, {})[rname] = expected_sha
                    store_mappings.setdefault(bid, {}).setdefault(sid, []).append(rname)
                    if expected_sha in seen_sha:
                        dedup_hits += 1
                        continue

                    fkey = (bid, foff, fsize)
                    if fkey != frame_cache_key:
                        frames_in.seek(frame_locs[fkey])
                        comp_frame = frames_in.read(fsize)
                        if len(comp_frame) != fsize:
                            raise IOError(f"Short local shard frame read: {bid}@{foff}+{fsize}")
                        frame_cache_raw = dctx.decompress(comp_frame)
                        frame_cache_key = fkey

                    body = frame_cache_raw[ioff : ioff + isize]
                    if len(body) != isize or sha256_bytes(body) != expected_sha:
                        raise ValueError(f"Source body SHA-256 mismatch: {bid}/{rname}")

                    writer.write(struct.pack("<I", isize))
                    writer.write(body)
                    seen_sha.add(expected_sha)
                    unique_records.append([expected_sha, isize])
                    unique_raw_bytes += isize
            tmp_pack.replace(output_pack_path)
        except Exception:
            tmp_pack.unlink(missing_ok=True)
            raise
        finally:
            frame_cache_raw = b""
            conn.close()
            shard_frames_path.unlink(missing_ok=True)

    verify_archive_shard(output_pack_path, unique_records)
    pack_bytes = output_pack_path.stat().st_size
    pack_sha = sha256_file(output_pack_path)
    shard_meta = {
        "format": "frt-archive-shard-v1",
        "shard_id": shard_id,
        "shard_scheme": DETERMINISTIC_SHARD_SCHEME,
        "num_shards": num_shards,
        "pack_filename": output_pack_path.name,
        "pack_bytes": pack_bytes,
        "pack_sha256": pack_sha,
        "total_responses": total_responses,
        "unique_responses": len(unique_records),
        "dedup_hits": dedup_hits,
        "total_raw_bytes": total_raw_bytes,
        "unique_raw_bytes": unique_raw_bytes,
        "unique_bodies": unique_records,
        "batch_mappings": batch_mappings,
        "store_mappings": store_mappings,
    }
    meta_bytes = zstd_manifest_compress(
        json.dumps(shard_meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    output_meta_path.write_bytes(meta_bytes)
    return {
        "shard_id": shard_id,
        "pack_filename": output_pack_path.name,
        "pack_bytes": pack_bytes,
        "pack_sha256": pack_sha,
        "meta_filename": output_meta_path.name,
        "meta_bytes": len(meta_bytes),
        "meta_sha256": sha256_bytes(meta_bytes),
        "total_responses": total_responses,
        "unique_responses": len(unique_records),
        "dedup_hits": dedup_hits,
        "total_raw_bytes": total_raw_bytes,
        "unique_raw_bytes": unique_raw_bytes,
    }


def _compute_sha_sort_keys(shard_meta: dict[str, Any]) -> dict[str, tuple[str, str, str, str]]:
    """Derive each unique body's canonical (store_uuid, response_kind, batch_id, response_name) sort key."""
    sha_keys: dict[str, tuple[str, str, str, str]] = {}
    batch_mappings = shard_meta.get("batch_mappings") or {}
    store_mappings = shard_meta.get("store_mappings") or {}
    for bid, s_map in store_mappings.items():
        b_map = batch_mappings.get(bid) or {}
        for sid, rnames in s_map.items():
            for rname in rnames:
                sha = b_map.get(rname)
                if not sha:
                    continue
                key = (sid, _response_kind(rname), bid, rname)
                prev = sha_keys.get(sha)
                if prev is None or key < prev:
                    sha_keys[sha] = key
    return sha_keys


def merge_sorted_shard_packs(
    shard_id: int,
    source_shard_pairs: list[tuple[Path, Path]],
    output_pack_path: Path,
    output_meta_path: Path,
    *,
    num_shards: int = DEFAULT_TIERED_SHARDS,
) -> dict[str, Any]:
    """Zero-disk-explosion K-Way streaming merge of sorted (pack, meta) pairs into one ZSTD-15 LDM shard."""
    output_pack_path = Path(output_pack_path)
    output_meta_path = Path(output_meta_path)
    output_pack_path.parent.mkdir(parents=True, exist_ok=True)
    output_meta_path.parent.mkdir(parents=True, exist_ok=True)

    metas: list[dict[str, Any]] = []
    batch_mappings: dict[str, dict[str, str]] = {}
    store_mappings: dict[str, dict[str, list[str]]] = {}
    total_responses = 0
    total_raw_bytes = 0

    for pack_p, meta_p in source_shard_pairs:
        meta = json.loads(zstd_decompress_bytes(Path(meta_p).read_bytes()))
        metas.append(meta)
        sha_to_len = {sha: int(length) for sha, length in meta.get("unique_bodies") or []}
        for bid, b_map in (meta.get("batch_mappings") or {}).items():
            target_b = batch_mappings.setdefault(bid, {})
            for rname, sha in b_map.items():
                if rname in target_b:
                    if target_b[rname] != sha:
                        raise ValueError(f"Conflicting SHA-256 for {bid}/{rname} during K-Way merge")
                    continue
                target_b[rname] = sha
                total_responses += 1
                total_raw_bytes += sha_to_len.get(sha, 0)
        for bid, s_map in (meta.get("store_mappings") or {}).items():
            target_s = store_mappings.setdefault(bid, {})
            for sid, rnames in s_map.items():
                existing = target_s.setdefault(sid, [])
                existing_set = set(existing)
                for rname in rnames:
                    if rname not in existing_set:
                        existing.append(rname)
                        existing_set.add(rname)

    # Open K sequential Zstd decompression streams (never unpack bodies to disk).
    raw_files: list[io.BufferedReader] = []
    streams: list[Any] = []
    iters: list[tuple[list[list[Any]], dict[str, tuple[str, str, str, str]], int]] = []
    heap: list[tuple[tuple[str, str, str, str], int, str, int, bytes]] = []

    def _read_next(src_idx: int) -> None:
        ubodies, skeys, pos = iters[src_idx]
        if pos >= len(ubodies):
            if streams[src_idx].read(1):
                raise ValueError(f"Source shard #{src_idx} has trailing unindexed bytes")
            return
        expected_sha, expected_len = ubodies[pos]
        iters[src_idx] = (ubodies, skeys, pos + 1)
        (body_len,) = struct.unpack("<I", _read_exact(streams[src_idx], 4))
        if body_len != expected_len:
            raise ValueError(f"Source shard #{src_idx} record #{pos} length mismatch: {body_len} != {expected_len}")
        body = _read_exact(streams[src_idx], body_len)
        if sha256_bytes(body) != expected_sha:
            raise ValueError(f"Source shard #{src_idx} record #{pos} SHA-256 mismatch")
        skey = skeys.get(expected_sha, (NON_DB_STORE_KEY, "", "", expected_sha))
        heapq.heappush(heap, (skey, src_idx, expected_sha, body_len, body))

    seen_sha: set[str] = set()
    unique_records: list[list[Any]] = []
    unique_raw_bytes = 0
    tmp_pack = output_pack_path.with_suffix(output_pack_path.suffix + ".tmp")
    try:
        for idx, ((pack_p, _meta_p), meta) in enumerate(zip(source_shard_pairs, metas)):
            fp = Path(pack_p).open("rb")
            raw_files.append(fp)
            streams.append(zstd.ZstdDecompressor().stream_reader(fp))
            iters.append((meta.get("unique_bodies") or [], _compute_sha_sort_keys(meta), 0))
            _read_next(idx)

        cctx = zstd_archive_compressor()
        with tmp_pack.open("wb") as raw_out, cctx.stream_writer(raw_out, closefd=False) as writer:
            while heap:
                _skey, src_idx, sha, body_len, body = heapq.heappop(heap)
                if sha not in seen_sha:
                    writer.write(struct.pack("<I", body_len))
                    writer.write(body)
                    seen_sha.add(sha)
                    unique_records.append([sha, body_len])
                    unique_raw_bytes += body_len
                _read_next(src_idx)
        tmp_pack.replace(output_pack_path)
    except Exception:
        tmp_pack.unlink(missing_ok=True)
        raise
    finally:
        for st in streams:
            try:
                st.close()
            except Exception:
                pass
        for fp in raw_files:
            try:
                fp.close()
            except Exception:
                pass

    # Fail-Closed local streaming read-back SHA-256 verification.
    verify_archive_shard(output_pack_path, unique_records)
    pack_bytes = output_pack_path.stat().st_size
    pack_sha = sha256_file(output_pack_path)
    dedup_hits = max(0, total_responses - len(unique_records))
    shard_meta = {
        "format": "frt-archive-shard-v1",
        "shard_id": shard_id,
        "shard_scheme": DETERMINISTIC_SHARD_SCHEME,
        "num_shards": num_shards,
        "pack_filename": output_pack_path.name,
        "pack_bytes": pack_bytes,
        "pack_sha256": pack_sha,
        "total_responses": total_responses,
        "unique_responses": len(unique_records),
        "dedup_hits": dedup_hits,
        "total_raw_bytes": total_raw_bytes,
        "unique_raw_bytes": unique_raw_bytes,
        "unique_bodies": unique_records,
        "batch_mappings": batch_mappings,
        "store_mappings": store_mappings,
    }
    meta_bytes = zstd_manifest_compress(
        json.dumps(shard_meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    output_meta_path.write_bytes(meta_bytes)
    return {
        "shard_id": shard_id,
        "pack_filename": output_pack_path.name,
        "pack_bytes": pack_bytes,
        "pack_sha256": pack_sha,
        "meta_filename": output_meta_path.name,
        "meta_bytes": len(meta_bytes),
        "meta_sha256": sha256_bytes(meta_bytes),
        "total_responses": total_responses,
        "unique_responses": len(unique_records),
        "dedup_hits": dedup_hits,
        "total_raw_bytes": total_raw_bytes,
        "unique_raw_bytes": unique_raw_bytes,
    }


def extract_legacy_archive_for_shards(
    legacy_shards_iter: Iterable[tuple[Path, Path]],
    target_shard_ids: list[int],
    num_shards: int,
    out_dir: Path,
) -> dict[int, tuple[Path, Path]]:
    """Stream-convert a legacy (LPT) archive into deterministic temp shards for target_shard_ids (1 legacy shard at a time)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target_set = set(target_shard_ids)
    per_shard_packs: dict[int, list[tuple[Path, Path]]] = {sid: [] for sid in target_shard_ids}

    for legacy_idx, (pack_p, meta_p) in enumerate(legacy_shards_iter):
        meta = json.loads(zstd_decompress_bytes(Path(meta_p).read_bytes()))
        batch_mappings = meta.get("batch_mappings") or {}
        store_mappings = meta.get("store_mappings") or {}

        # Determine which unique body shas are needed by each target_shard_id.
        sha_to_targets: dict[str, set[int]] = {}
        sub_bm: dict[int, dict[str, dict[str, str]]] = {}
        sub_sm: dict[int, dict[str, dict[str, list[str]]]] = {}
        for bid, s_map in store_mappings.items():
            b_map = batch_mappings.get(bid) or {}
            for sid, rnames in s_map.items():
                t_sh = deterministic_shard_id(sid, num_shards)
                if t_sh not in target_set:
                    continue
                sub_sm.setdefault(t_sh, {}).setdefault(bid, {}).setdefault(sid, []).extend(rnames)
                bm_dst = sub_bm.setdefault(t_sh, {}).setdefault(bid, {})
                for rname in rnames:
                    sha = b_map.get(rname)
                    if sha:
                        bm_dst[rname] = sha
                        sha_to_targets.setdefault(sha, set()).add(t_sh)

        if not sha_to_targets:
            continue

        # Open temp writers only for target shards touched by this legacy shard.
        touched = sorted(sub_bm.keys())
        fps: dict[int, io.BufferedWriter] = {}
        writers: dict[int, Any] = {}
        ubodies_out: dict[int, list[list[Any]]] = {t_sh: [] for t_sh in touched}
        raw_bytes_out: dict[int, int] = {t_sh: 0 for t_sh in touched}
        pack_paths: dict[int, Path] = {}
        try:
            for t_sh in touched:
                pp = out_dir / f"leg-{legacy_idx:02d}-s{t_sh:02d}.frtarc.zst"
                pack_paths[t_sh] = pp
                fp = pp.open("wb")
                fps[t_sh] = fp
                writers[t_sh] = zstd.ZstdCompressor(level=3, write_checksum=True).stream_writer(fp, closefd=False)

            dctx = zstd.ZstdDecompressor()
            with Path(pack_p).open("rb") as raw_in, dctx.stream_reader(raw_in) as reader:
                for expected_sha, expected_len in meta.get("unique_bodies") or []:
                    (body_len,) = struct.unpack("<I", _read_exact(reader, 4))
                    if body_len != expected_len:
                        raise ValueError(f"Legacy shard #{legacy_idx} length mismatch")
                    dst_shards = sha_to_targets.get(expected_sha)
                    if dst_shards:
                        body = _read_exact(reader, body_len)
                        if sha256_bytes(body) != expected_sha:
                            raise ValueError(f"Legacy shard #{legacy_idx} body SHA-256 mismatch")
                        hdr = struct.pack("<I", body_len)
                        for t_sh in dst_shards:
                            writers[t_sh].write(hdr)
                            writers[t_sh].write(body)
                            ubodies_out[t_sh].append([expected_sha, body_len])
                            raw_bytes_out[t_sh] += body_len
                    else:
                        remaining = body_len
                        while remaining > 0:
                            chunk = reader.read(min(remaining, 1024 * 1024))
                            if not chunk:
                                raise IOError("Truncated legacy shard stream")
                            remaining -= len(chunk)
        finally:
            for w in writers.values():
                try:
                    w.close()
                except Exception:
                    pass
            for fp in fps.values():
                try:
                    fp.close()
                except Exception:
                    pass

        for t_sh in touched:
            mp = out_dir / f"leg-{legacy_idx:02d}-s{t_sh:02d}.meta.json.zst"
            m_obj = {
                "format": "frt-archive-shard-v1",
                "shard_id": t_sh,
                "unique_bodies": ubodies_out[t_sh],
                "batch_mappings": sub_bm[t_sh],
                "store_mappings": sub_sm[t_sh],
            }
            mp.write_bytes(zstd_manifest_compress(json.dumps(m_obj, separators=(",", ":")).encode("utf-8")))
            per_shard_packs[t_sh].append((pack_paths[t_sh], mp))

    # Collapse per-legacy-shard temp pieces into at most 1 sorted temp pack per target shard.
    result: dict[int, tuple[Path, Path]] = {}
    for t_sh, pieces in per_shard_packs.items():
        if not pieces:
            continue
        if len(pieces) == 1:
            result[t_sh] = pieces[0]
        else:
            merged_p = out_dir / f"legacy-merged-s{t_sh:02d}.frtarc.zst"
            merged_m = out_dir / f"legacy-merged-s{t_sh:02d}.meta.json.zst"
            merge_sorted_shard_packs(t_sh, pieces, merged_p, merged_m, num_shards=num_shards)
            for pp, mp in pieces:
                pp.unlink(missing_ok=True)
                mp.unlink(missing_ok=True)
            result[t_sh] = (merged_p, merged_m)
    return result


def pack_manifest_bundle(
    manifest_iter: Iterable[tuple[str, bytes, str, int]],
    output_bundle_path: Path,
    output_index_path: Path,
) -> dict[str, Any]:
    """Pack multiple batch manifest.json payloads into one solid ZSTD-15 bundle with verified read-back."""
    output_bundle_path = Path(output_bundle_path)
    output_index_path = Path(output_index_path)
    output_bundle_path.parent.mkdir(parents=True, exist_ok=True)
    output_index_path.parent.mkdir(parents=True, exist_ok=True)

    records: list[dict[str, Any]] = []
    cctx = zstd_archive_compressor()
    tmp_bundle = output_bundle_path.with_suffix(output_bundle_path.suffix + ".tmp")
    try:
        with tmp_bundle.open("wb") as raw_out, cctx.stream_writer(raw_out, closefd=False) as writer:
            for seq, (bid, plain_bytes, expected_sha, expected_len) in enumerate(manifest_iter):
                if len(plain_bytes) != expected_len or sha256_bytes(plain_bytes) != expected_sha:
                    raise ValueError(f"Manifest integrity mismatch before bundling: {bid}")
                writer.write(struct.pack("<I", expected_len))
                writer.write(plain_bytes)
                records.append({
                    "batch_id": bid,
                    "seq": seq,
                    "manifest_bytes": expected_len,
                    "manifest_sha256": expected_sha,
                })
        tmp_bundle.replace(output_bundle_path)
    except Exception:
        tmp_bundle.unlink(missing_ok=True)
        raise

    verify_manifest_bundle(output_bundle_path, records)
    bundle_sha = sha256_file(output_bundle_path)
    bundle_bytes = output_bundle_path.stat().st_size
    index_obj = {
        "format": MANIFEST_BUNDLE_FORMAT,
        "bundle_filename": output_bundle_path.name,
        "bundle_sha256": bundle_sha,
        "bundle_bytes": bundle_bytes,
        "records": records,
    }
    idx_comp = zstd_manifest_compress(json.dumps(index_obj, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    output_index_path.write_bytes(idx_comp)
    return {
        "bundle_filename": output_bundle_path.name,
        "bundle_sha256": bundle_sha,
        "bundle_bytes": bundle_bytes,
        "index_filename": output_index_path.name,
        "index_sha256": sha256_bytes(idx_comp),
        "index_bytes": len(idx_comp),
        "count": len(records),
    }


def verify_manifest_bundle(bundle_path: Path, records: list[dict[str, Any]]) -> None:
    """Stream-verify every manifest payload in manifests-bundle.zst."""
    dctx = zstd.ZstdDecompressor()
    with Path(bundle_path).open("rb") as raw_in, dctx.stream_reader(raw_in) as reader:
        for rec in records:
            (mlen,) = struct.unpack("<I", _read_exact(reader, 4))
            if mlen != int(rec["manifest_bytes"]):
                raise ValueError(f"Manifest bundle length mismatch for {rec['batch_id']}")
            h = hashlib.sha256()
            remaining = mlen
            while remaining > 0:
                chunk = reader.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise IOError(f"Truncated manifest bundle inside {rec['batch_id']}")
                h.update(chunk)
                remaining -= len(chunk)
            if h.hexdigest() != rec["manifest_sha256"]:
                raise ValueError(f"Manifest bundle SHA-256 mismatch for {rec['batch_id']}")
        if reader.read(1):
            raise ValueError("Manifest bundle has trailing unindexed bytes")


def read_manifest_from_bundle(bundle_path: Path, index_path: Path, batch_id: str) -> bytes:
    """Stream-extract one batch's exact manifest.json bytes from manifests-bundle.zst."""
    idx_obj = json.loads(zstd_decompress_bytes(Path(index_path).read_bytes()))
    if idx_obj.get("format") != MANIFEST_BUNDLE_FORMAT:
        raise ValueError(f"Unsupported manifest bundle format: {idx_obj.get('format')}")
    if sha256_file(bundle_path) != idx_obj["bundle_sha256"]:
        raise ValueError("Manifest bundle SHA-256 mismatch")
    dctx = zstd.ZstdDecompressor()
    with Path(bundle_path).open("rb") as raw_in, dctx.stream_reader(raw_in) as reader:
        for rec in idx_obj["records"]:
            (mlen,) = struct.unpack("<I", _read_exact(reader, 4))
            if rec["batch_id"] == batch_id:
                plain = _read_exact(reader, mlen)
                if sha256_bytes(plain) != rec["manifest_sha256"]:
                    raise ValueError(f"Restored bundled manifest SHA-256 mismatch for {batch_id}")
                return plain
            remaining = mlen
            while remaining > 0:
                chunk = reader.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise IOError("Truncated manifest bundle")
                remaining -= len(chunk)
    raise KeyError(f"Batch {batch_id} not found in manifest bundle")


def assemble_archive_manifest(
    archive_id: str,
    window_start: str,
    window_end: str,
    batches_info: list[dict[str, Any]],
    shard_summaries: list[dict[str, Any]],
    output_manifest_path: Path,
    *,
    tier: str | None = None,
    shard_scheme: str | None = None,
    actual_start_tw: str | None = None,
    actual_end_tw: str | None = None,
    manifest_bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble lightweight top-level archives/<archive_id>/manifest.json.zst."""
    sorted_batches = sorted(batches_info, key=lambda b: b["batch_id"])
    manifest: dict[str, Any] = {
        "format": ARCHIVE_FORMAT,
        "archive_id": archive_id,
        "window_start_tw": window_start,
        "window_end_tw": window_end,
        "actual_start_tw": actual_start_tw or (batch_tw_date(sorted_batches[0]["batch_id"]).isoformat() if sorted_batches else window_start),
        "actual_end_tw": actual_end_tw or (batch_tw_date(sorted_batches[-1]["batch_id"]).isoformat() if sorted_batches else window_end),
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "compression": {
            "codec": "zstd",
            "level": ZSTD_ARCHIVE_LEVEL,
            "window_log": ZSTD_WINDOW_LOG,
            "enable_ldm": ZSTD_ENABLE_LDM,
        },
        "batches": sorted_batches,
        "shards": sorted(shard_summaries, key=lambda s: s["shard_id"]),
        "total_pack_bytes": sum(int(s["pack_bytes"]) for s in shard_summaries),
        "total_raw_bytes": sum(int(s["total_raw_bytes"]) for s in shard_summaries),
        "unique_raw_bytes": sum(int(s["unique_raw_bytes"]) for s in shard_summaries),
    }
    if tier:
        manifest["tier"] = tier
    if shard_scheme:
        manifest["shard_scheme"] = shard_scheme
    if manifest_bundle:
        manifest["manifest_bundle"] = manifest_bundle
    comp = zstd_manifest_compress(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8"))
    Path(output_manifest_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_manifest_path).write_bytes(comp)
    manifest["manifest_bytes"] = len(comp)
    manifest["manifest_sha256"] = sha256_bytes(comp)
    return manifest


# ---------------------------------------------------------------------------
# 100% Bit-for-Bit Restore & DB16 Raw Rebuild (from local archive dir or staging zip)
# ---------------------------------------------------------------------------

def restore_batch_from_archive_dir(
    archive_dir: Path,
    batch_id: str,
    out_dir: Path,
    *,
    rebuild_raw: bool = False,
) -> dict[str, Any]:
    """Restore one batch's exact manifest.json, extras, and HTTP bodies (optionally rebuilding DB16 Raw frames)."""
    archive_dir = Path(archive_dir)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    top_manifest = json.loads(zstd_decompress_bytes((archive_dir / "manifest.json.zst").read_bytes()))
    if top_manifest.get("format") != ARCHIVE_FORMAT:
        raise ValueError(f"Unsupported archive format: {top_manifest.get('format')}")

    batch_rec = next((b for b in top_manifest["batches"] if b["batch_id"] == batch_id), None)
    if batch_rec is None:
        raise KeyError(f"Batch {batch_id} not found in archive {archive_dir}")

    # 1. Restore & verify exact original manifest.json (supports v2 solid bundle and v1 per-batch member).
    bundle_info = top_manifest.get("manifest_bundle")
    if bundle_info and not batch_rec.get("manifest_member"):
        manifest_plain = read_manifest_from_bundle(
            archive_dir / bundle_info["bundle_filename"],
            archive_dir / bundle_info["index_filename"],
            batch_id,
        )
    else:
        manifest_zst_path = archive_dir / batch_rec["manifest_member"]
        manifest_plain = zstd_decompress_bytes(manifest_zst_path.read_bytes())
    if sha256_bytes(manifest_plain) != batch_rec["manifest_sha256"]:
        raise ValueError(f"Restored manifest.json SHA-256 mismatch for {batch_id}")
    (out_dir / "manifest.json").write_bytes(manifest_plain)
    manifest_obj = json.loads(manifest_plain.decode("utf-8"))
    expected_responses: dict[str, str] = manifest_obj.get("responses") or {}

    # 2. Restore & verify extras if any.
    for extra in batch_rec.get("extras") or []:
        extra_plain = zstd_decompress_bytes((archive_dir / extra["archive_member"]).read_bytes())
        if sha256_bytes(extra_plain) != extra["original_sha256"]:
            raise ValueError(f"Extra file SHA-256 mismatch: {extra['original_path']}")
        dst = out_dir / extra["original_path"]
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(extra_plain)

    # 3. Stream each shard that contains responses for this batch.
    restored_hashes: dict[str, str] = {}
    writer: FramedRawWriter | None = None
    if rebuild_raw:
        writer = FramedRawWriter(out_dir / "capture.frames.zst", out_dir / "capture.index.json.zst")

    try:
        for shard_info in top_manifest["shards"]:
            meta_path = archive_dir / shard_info["meta_filename"]
            if sha256_file(meta_path) != shard_info["meta_sha256"]:
                raise ValueError(f"Shard metadata SHA-256 mismatch: {shard_info['meta_filename']}")
            shard_meta = json.loads(zstd_decompress_bytes(meta_path.read_bytes()))
            b_map: dict[str, str] = (shard_meta.get("batch_mappings") or {}).get(batch_id) or {}
            if not b_map:
                continue

            pack_path = archive_dir / shard_info["pack_filename"]
            if sha256_file(pack_path) != shard_info["pack_sha256"]:
                raise ValueError(f"Shard pack SHA-256 mismatch: {shard_info['pack_filename']}")

            # Map needed sha256 -> list of response names in this batch.
            needed_by_sha: dict[str, list[str]] = {}
            for rname, sha in b_map.items():
                needed_by_sha.setdefault(sha, []).append(rname)

            # Group by store for FramedRawWriter when rebuilding DB16 Raw.
            b_store_map: dict[str, list[str]] = (shard_meta.get("store_mappings") or {}).get(batch_id) or {}
            rname_to_store: dict[str, str] = {}
            for sid, rnames in b_store_map.items():
                for rname in rnames:
                    rname_to_store[rname] = sid

            store_buffers: dict[str, list[tuple[str, bytes, str]]] = {}
            dctx = zstd.ZstdDecompressor()
            with pack_path.open("rb") as raw_in, dctx.stream_reader(raw_in) as reader:
                for expected_sha, expected_len in shard_meta["unique_bodies"]:
                    (body_len,) = struct.unpack("<I", _read_exact(reader, 4))
                    if body_len != expected_len:
                        raise ValueError("Corrupt shard stream length")
                    if expected_sha in needed_by_sha:
                        body = _read_exact(reader, body_len)
                        if sha256_bytes(body) != expected_sha:
                            raise ValueError(f"Restored body SHA-256 mismatch: {expected_sha}")
                        for rname in needed_by_sha[expected_sha]:
                            if rname in expected_responses and expected_responses[rname] != expected_sha:
                                raise ValueError(f"Manifest mismatch for {rname}")
                            restored_hashes[rname] = expected_sha
                            if rebuild_raw:
                                sid = rname_to_store.get(rname, NON_DB_STORE_KEY)
                                store_buffers.setdefault(sid, []).append((rname, body, expected_sha))
                            else:
                                dst = out_dir / "bodies" / rname
                                dst.parent.mkdir(parents=True, exist_ok=True)
                                dst.write_bytes(body)
                    else:
                        # Skip unneeded unique body without retaining it in RAM.
                        remaining = body_len
                        while remaining > 0:
                            chunk = reader.read(min(remaining, 1024 * 1024))
                            if not chunk:
                                raise IOError("Truncated shard stream")
                            remaining -= len(chunk)

            if writer is not None:
                for sid, members in store_buffers.items():
                    if sid == NON_DB_STORE_KEY:
                        for rname, body, sha in members:
                            writer.add_non_db(rname, body, sha)
                    else:
                        writer.add_store_group(sid, members)

        if expected_responses and set(restored_hashes) != set(expected_responses):
            missing = sorted(set(expected_responses) - set(restored_hashes))
            raise ValueError(f"Incomplete restore for {batch_id}: missing {len(missing)} responses (first: {missing[:3]})")

        rebuilt_info = None
        if writer is not None:
            rebuilt_info = writer.finalize(batch_id=batch_id)
            # Verify rebuilt DB16 Raw is readable via FramedRawReader.
            with FramedRawReader(out_dir / "capture.frames.zst", out_dir / "capture.index.json.zst") as fr:
                if len(fr.entries) != len(restored_hashes):
                    raise ValueError("Rebuilt FramedRawReader entry count mismatch")
    except Exception:
        if writer is not None and not writer._closed:
            writer._fp.close()
        raise

    return {
        "batch_id": batch_id,
        "restored_responses": len(restored_hashes),
        "rebuild_raw": rebuild_raw,
        "rebuilt_frames_sha256": rebuilt_info["frames_sha256"] if rebuilt_info else None,
        "rebuilt_index_sha256": rebuilt_info["index_sha256"] if rebuilt_info else None,
    }


# ---------------------------------------------------------------------------
# Schedule Anchor, Watermark Filtering, Ledger & 180-Day Expiration Logic
# ---------------------------------------------------------------------------

def empty_ledger() -> dict[str, Any]:
    return {
        "format": LEDGER_FORMAT,
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        "staging": {},
        "archives": {},
    }


def verified_archived_batches(ledger: dict[str, Any] | None) -> set[str]:
    """Return batch_ids that have verified remote SHA-256 in either staging or archives."""
    if not ledger or ledger.get("format") != LEDGER_FORMAT:
        return set()
    verified: set[str] = set()
    for bid, entry in (ledger.get("staging") or {}).items():
        if entry.get("verified") is True and entry.get("zip_sha256") and entry.get("remote_path"):
            verified.add(bid)
    for arch in (ledger.get("archives") or {}).values():
        if arch.get("verified") is True and arch.get("manifest_sha256"):
            for bid in arch.get("batches") or []:
                verified.add(bid)
    return verified


def extract_proven_batches(state_receipt: dict[str, Any]) -> set[str]:
    """Extract 14-digit batch IDs from State/current/receipt.json['batches'] (list of rows or strings)."""
    proven: set[str] = set()
    for item in state_receipt.get("batches") or []:
        if isinstance(item, str):
            bid = item
        elif isinstance(item, (list, tuple)) and item:
            bid = str(item[0])
        elif isinstance(item, dict):
            bid = str(item.get("batch_id") or "")
        else:
            continue
        if BATCH_RE.fullmatch(bid):
            proven.add(bid)
    return proven


def select_stage_candidates(
    dataset_paths: Iterable[str],
    state_receipt: dict[str, Any],
    ledger: dict[str, Any],
) -> list[str]:
    """Select Dataset Raw/<batch>/ that are <= watermark, proven in state_receipt['batches'], and not yet in ledger."""
    watermark = str(state_receipt.get("batch_id") or "")
    if not BATCH_RE.fullmatch(watermark):
        raise ValueError("Invalid State/current/receipt.json batch_id")
    proven_batches = extract_proven_batches(state_receipt)
    if not proven_batches:
        raise ValueError("State/current/receipt.json has empty batches list")

    already = verified_archived_batches(ledger)
    by_batch: dict[str, set[str]] = {}
    for p in dataset_paths:
        m = RAW_PATH_RE.fullmatch(p)
        if m:
            by_batch.setdefault(m.group(1), set()).add(m.group(2))

    required = {"manifest.json", "capture.index.json.zst", "capture.frames.zst"}
    candidates = []
    for bid, rels in sorted(by_batch.items()):
        if bid > watermark:
            continue
        if bid not in proven_batches:
            continue
        if bid in already:
            continue
        if not required.issubset(rels):
            continue
        candidates.append(bid)
    return candidates


def compute_due_compact_windows(
    ledger: dict[str, Any],
    now_tw: datetime,
    *,
    anchor_date_tw: str,
    interval_days: int = 14,
    force: bool = False,
) -> list[dict[str, Any]]:
    """Compute fixed 14-day TW windows that have staging batches ready for compaction."""
    if now_tw.tzinfo is None:
        now_tw = now_tw.replace(tzinfo=TW)
    else:
        now_tw = now_tw.astimezone(TW)
    today = now_tw.date()
    anchor = date.fromisoformat(anchor_date_tw)

    staging = ledger.get("staging") or {}
    archived_batches = set()
    for arch in (ledger.get("archives") or {}).values():
        if arch.get("verified") is True:
            archived_batches.update(arch.get("batches") or [])

    windows: dict[tuple[date, date], list[str]] = {}
    for bid, entry in sorted(staging.items()):
        if entry.get("verified") is not True or bid in archived_batches:
            continue
        bdate = batch_tw_date(bid)
        delta_days = (bdate - anchor).days
        idx = delta_days // interval_days
        win_start = anchor + timedelta(days=idx * interval_days)
        win_end = win_start + timedelta(days=interval_days - 1)
        if force or win_end < today:
            windows.setdefault((win_start, win_end), []).append(bid)

    result = []
    for (ws, we), bids in sorted(windows.items()):
        archive_id = f"{ws.strftime('%Y%m%d')}-{we.strftime('%Y%m%d')}"
        if archive_id in (ledger.get("archives") or {}) and ledger["archives"][archive_id].get("verified"):
            continue
        result.append({
            "archive_id": archive_id,
            "window_start_tw": ws.isoformat(),
            "window_end_tw": we.isoformat(),
            "batches": sorted(bids),
        })
    return result


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _archive_tier(arch_id: str, arch_entry: dict[str, Any]) -> str:
    t = str(arch_entry.get("tier") or "").strip()
    if t in TIER_RANK:
        return t
    if arch_id.startswith("L4-"):
        return "L4"
    if arch_id.startswith("L3-"):
        return "L3"
    if arch_id.startswith("L2-"):
        return "L2"
    if arch_id.startswith("L1-"):
        return "L1"
    return "legacy"


def compute_due_tiered_compaction(
    ledger: dict[str, Any],
    live_paths: Iterable[str],
    state_receipt: dict[str, Any],
    now_tw: datetime,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Range-driven one-shot cascading tiered planner (L4 Yearly > L3 S1 Half-Year > L2 Monthly > L1 H1 Half-Month).

    Never requires fixed child filenames; dynamically collects whatever lower-tier archives, staging zips,
    and proven live/Raw batches exist inside the target [window_start, window_end].
    Holds any window if incomplete or un-ingested (> watermark) live/Raw batches exist in that window.
    """
    if now_tw.tzinfo is None:
        now_tw = now_tw.replace(tzinfo=TW)
    else:
        now_tw = now_tw.astimezone(TW)
    today = now_tw.date()

    watermark = str(state_receipt.get("batch_id") or "")
    if not BATCH_RE.fullmatch(watermark):
        raise ValueError("Invalid State/current/receipt.json batch_id")
    watermark_date = batch_tw_date(watermark)
    proven_batches = extract_proven_batches(state_receipt)

    # 1. Inspect verified archives in ledger.
    archives = ledger.get("archives") or {}
    verified_archives: dict[str, dict[str, Any]] = {}
    all_archived_batches: set[str] = set()
    l4_batches: set[str] = set()
    for arch_id, arch in sorted(archives.items()):
        if arch.get("verified") is not True:
            continue
        bids = sorted(b for b in (arch.get("batches") or []) if BATCH_RE.fullmatch(str(b)))
        if not bids:
            continue
        tier = _archive_tier(arch_id, arch)
        verified_archives[arch_id] = {**arch, "_tier": tier, "_batches": bids}
        all_archived_batches.update(bids)
        if tier == "L4":
            l4_batches.update(bids)

    # 2. Inspect verified staging zips not yet covered by any verified archive.
    staging_uncovered: dict[str, dict[str, Any]] = {}
    for bid, entry in sorted((ledger.get("staging") or {}).items()):
        if not BATCH_RE.fullmatch(str(bid)):
            continue
        if entry.get("verified") is True and bid not in all_archived_batches:
            staging_uncovered[bid] = entry

    # 3. Inspect live/Raw/<batch>/ paths (split into proven vs pending/incomplete).
    by_batch: dict[str, set[str]] = {}
    for p in live_paths:
        m = RAW_PATH_RE.fullmatch(p)
        if m:
            by_batch.setdefault(m.group(1), set()).add(m.group(2))

    required = {"manifest.json", "capture.index.json.zst", "capture.frames.zst"}
    proven_live: dict[str, list[str]] = {}
    pending_live_dates: list[tuple[str, date]] = []
    for bid, rels in sorted(by_batch.items()):
        if bid in all_archived_batches or bid in staging_uncovered:
            continue
        bdate = batch_tw_date(bid)
        if bid > watermark or not required.issubset(rels) or (proven_batches and bid not in proven_batches):
            pending_live_dates.append((bid, bdate))
            continue
        proven_live[bid] = sorted(rels)

    # Determine date span of all items not yet in L4.
    unpromoted_dates: list[date] = []
    for arch in verified_archives.values():
        if arch["_tier"] != "L4":
            unpromoted_dates.extend(batch_tw_date(b) for b in arch["_batches"])
    unpromoted_dates.extend(batch_tw_date(b) for b in staging_uncovered)
    unpromoted_dates.extend(batch_tw_date(b) for b in proven_live)

    if not unpromoted_dates:
        return {"due": [], "held": []}

    min_date = min(unpromoted_dates)
    max_date = max(unpromoted_dates)

    # 4. Generate candidate closed windows in strictly highest-tier-first order (one-shot cascading!).
    #    - L4 Yearly (Jan 1..Dec 31): closed when Dec 31 < today (runs Jan 1)
    #    - L3 Half-Year S1 (Jan 1..Jun 30): closed when Jun 30 < today <= Dec 31 (runs Jul 1; S2 is absorbed by L4)
    #    - L2 Monthly (1st..month_end): closed when month_end < today (Jun absorbed by L3, Dec absorbed by L4)
    #    - L1 Half-Month H1 (1st..15th): closed when 15th < today <= month_end (runs 16th; H2 absorbed by L2/L3/L4)
    candidates: list[tuple[str, str, str, date, date]] = []
    for y in range(min_date.year, max_date.year + 1):
        y_end = date(y, 12, 31)
        if y_end < today or (force and y <= today.year):
            if y_end < today:
                candidates.append(("L4", f"L4-{y}", f"archives/L4/{y}/", date(y, 1, 1), y_end))
        s1_end = date(y, 6, 30)
        if s1_end < today and y_end >= today:
            candidates.append(("L3", f"L3-{y}-S1", f"archives/L3/{y}-S1/", date(y, 1, 1), s1_end))

    for y in range(min_date.year, max_date.year + 1):
        for m in range(1, 13):
            m_start = date(y, m, 1)
            m_end = _month_end(y, m)
            if m_end < today:
                # Skip months already covered by a higher closed window (past years -> L4; Jan-Jun after Jun 30 -> L3).
                if date(y, 12, 31) < today:
                    continue
                if m <= 6 and date(y, 6, 30) < today:
                    continue
                candidates.append(("L2", f"L2-{y}-{m:02d}", f"archives/L2/{y}-{m:02d}/", m_start, m_end))
            elif date(y, m, 15) < today:
                candidates.append(("L1", f"L1-{y}-{m:02d}-H1", f"archives/L1/{y}-{m:02d}-H1/", m_start, date(y, m, 15)))

    due: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []

    for tier, archive_id, prefix, ws, we in candidates:
        target_rank = TIER_RANK[tier]
        # Skip if this exact target archive already exists and has no new unpromoted items in [ws, we].
        src_archives: list[str] = []
        src_archive_batches: set[str] = set()
        for aid, arch in verified_archives.items():
            if TIER_RANK[arch["_tier"]] >= target_rank:
                continue
            abids = arch["_batches"]
            if all(ws <= batch_tw_date(b) <= we for b in abids):
                src_archives.append(aid)
                src_archive_batches.update(abids)

        src_staging = sorted(
            bid for bid in staging_uncovered
            if ws <= batch_tw_date(bid) <= we and bid not in src_archive_batches
        )
        src_live = sorted(
            bid for bid in proven_live
            if ws <= batch_tw_date(bid) <= we and bid not in src_archive_batches and bid not in src_staging
        )

        # Check if an archive of the same archive_id already exists (verified).
        if archive_id in verified_archives and not src_archives and not src_staging and not src_live:
            continue

        all_batches = sorted(src_archive_batches | set(src_staging) | set(src_live))
        if not all_batches:
            continue

        # Safety Hold 1: Never seal a window if any incomplete or un-ingested (> watermark) live/Raw batch falls in [ws, we].
        blocking_pending = [bid for bid, bdate in pending_live_dates if ws <= bdate <= we]
        if blocking_pending and not force:
            held.append({
                "tier": tier,
                "archive_id": archive_id,
                "window_start_tw": ws.isoformat(),
                "window_end_tw": we.isoformat(),
                "reason": "pending_live_batches_in_window",
                "blocking_batches": sorted(blocking_pending),
            })
            continue

        # Safety Hold 2: Wait for watermark to reach window_end (up to 3-day grace in case of multi-day crawl outage).
        if watermark_date < we and (today - we).days < 3 and not force:
            held.append({
                "tier": tier,
                "archive_id": archive_id,
                "window_start_tw": ws.isoformat(),
                "window_end_tw": we.isoformat(),
                "reason": "watermark_before_window_end",
                "watermark": watermark,
            })
            continue

        due.append({
            "tier": tier,
            "archive_id": archive_id,
            "prefix": prefix,
            "window_start_tw": ws.isoformat(),
            "window_end_tw": we.isoformat(),
            "actual_start_tw": batch_tw_date(all_batches[0]).isoformat(),
            "actual_end_tw": batch_tw_date(all_batches[-1]).isoformat(),
            "source_archives": sorted(src_archives),
            "staging_batches": src_staging,
            "live_raw_batches": src_live,
            "live_raw_files": {bid: proven_live[bid] for bid in src_live},
            "batches": all_batches,
        })

    return {"due": due, "held": held}


def select_expired_bucket_entries(
    ledger: dict[str, Any],
    watermark: str,
    now_tw: datetime,
    *,
    retention_days: int = 180,
) -> dict[str, list[str]]:
    """Select archives and uncompacted staging batches whose last batch TW date exceeds retention_days.

    When retention_days <= 0, automatic expiration is disabled (permanent retention).
    """
    if int(retention_days) <= 0:
        return {"archives": [], "staging": []}
    if now_tw.tzinfo is None:
        now_tw = now_tw.replace(tzinfo=TW)
    else:
        now_tw = now_tw.astimezone(TW)
    cutoff_date = (now_tw - timedelta(days=retention_days)).date()

    expired_archives: list[str] = []
    for arch_id, arch in sorted((ledger.get("archives") or {}).items()):
        batches = sorted(arch.get("batches") or [])
        if not batches:
            continue
        last_batch = batches[-1]
        if last_batch > watermark:
            continue
        end_date = date.fromisoformat(arch["window_end_tw"]) if arch.get("window_end_tw") else batch_tw_date(last_batch)
        if end_date < cutoff_date:
            expired_archives.append(arch_id)

    expired_staging: list[str] = []
    for bid in sorted((ledger.get("staging") or {}).keys()):
        if bid > watermark:
            continue
        if batch_tw_date(bid) < cutoff_date:
            expired_staging.append(bid)

    return {"archives": expired_archives, "staging": expired_staging}


# ---------------------------------------------------------------------------
# Hugging Face Bucket API Operations (Fail-Closed)
# ---------------------------------------------------------------------------

def _hf_api(token: str | None = None):
    from huggingface_hub import HfApi
    return HfApi(token=token or os.environ.get("HF_TOKEN"))


def bucket_resolve_url(bucket_id: str, remote_path: str, endpoint: str = "https://huggingface.co") -> str:
    return f"{endpoint.rstrip('/')}/buckets/{bucket_id}/resolve/{quote(remote_path.lstrip('/'), safe='/')}"


def _bucket_upload_encrypted(
    api,
    bucket_id: str,
    src: Path | bytes | bytearray,
    remote_path: str,
    *,
    context: str = "hf-archive",
) -> None:
    import frt_crypto
    with tempfile.TemporaryDirectory(prefix="frt-arc-up-") as tmpdir:
        enc_path = Path(tmpdir) / "payload.frte"
        if isinstance(src, (bytes, bytearray)):
            enc_path.write_bytes(frt_crypto.encrypt_bytes(bytes(src), context=context))
        else:
            frt_crypto.encrypt_file(Path(src), enc_path, context=context)
        api.batch_bucket_files(bucket_id, add=[(enc_path, remote_path)])


def _bucket_download_decrypted(
    api,
    bucket_id: str,
    remote_path: str,
    dest: Path,
    *,
    context: str = "hf-archive",
    progress=None,
) -> Path:
    import frt_crypto
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_enc = dest.with_name(f".{dest.name}.{os.getpid()}.enc.tmp")
    tmp_dec = dest.with_name(f".{dest.name}.{os.getpid()}.dec.tmp")
    tmp_enc.unlink(missing_ok=True)
    tmp_dec.unlink(missing_ok=True)
    try:
        name = Path(remote_path).name
        with progress.phase("download", name, tmp_enc) if progress else nullcontext():
            api.download_bucket_files(bucket_id, files=[(remote_path, tmp_enc)], raise_on_missing_files=True)
        with progress.phase("decrypt", name, tmp_dec) if progress else nullcontext():
            frt_crypto.decrypt_file(tmp_enc, tmp_dec, context=context)
        tmp_dec.replace(dest)
    except Exception:
        tmp_dec.unlink(missing_ok=True)
        raise
    finally:
        tmp_enc.unlink(missing_ok=True)
    return dest


def read_bucket_ledger(api, bucket_id: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="frt-ledger-") as tmpdir:
        local = Path(tmpdir) / "archive-index.json"
        try:
            _bucket_download_decrypted(api, bucket_id, LEDGER_PATH, local)
        except Exception:
            # Verify whether ledger simply does not exist yet.
            existing = {
                getattr(x, "path", "")
                for x in api.list_bucket_tree(bucket_id, prefix="ledger/", recursive=True)
                if getattr(x, "type", None) == "file"
            }
            if LEDGER_PATH not in existing:
                return empty_ledger()
            raise
        data = json.loads(local.read_text(encoding="utf-8"))
        if data.get("format") != LEDGER_FORMAT:
            raise ValueError(f"Unsupported ledger format: {data.get('format')}")
        return data


def write_bucket_ledger_verified(api, bucket_id: str, ledger: dict[str, Any]) -> str:
    ledger["updated_at_utc"] = datetime.now(timezone.utc).isoformat()
    payload = json.dumps(ledger, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    expected_sha = sha256_bytes(payload)
    _bucket_upload_encrypted(api, bucket_id, payload, LEDGER_PATH)
    with tempfile.TemporaryDirectory(prefix="frt-ledger-v-") as tmpdir:
        local = Path(tmpdir) / "archive-index.json"
        _bucket_download_decrypted(api, bucket_id, LEDGER_PATH, local)
        if sha256_file(local) != expected_sha:
            raise ValueError("Remote ledger read-back SHA-256 verification failed")
    return expected_sha


def upload_and_verify_bucket_file(api, bucket_id: str, local_path: Path, remote_path: str) -> tuple[str, int]:
    """Upload one encrypted file to Bucket and verify decrypted SHA-256 by streaming read-back."""
    local_path = Path(local_path)
    expected_sha = sha256_file(local_path)
    expected_bytes = local_path.stat().st_size
    _bucket_upload_encrypted(api, bucket_id, local_path, remote_path)
    with tempfile.TemporaryDirectory(prefix="frt-verify-") as tmpdir:
        dl = Path(tmpdir) / local_path.name
        _bucket_download_decrypted(api, bucket_id, remote_path, dl)
        actual_sha = sha256_file(dl)
        actual_bytes = dl.stat().st_size
        if actual_bytes != expected_bytes or actual_sha != expected_sha:
            raise ValueError(f"Remote read-back mismatch for {remote_path}: {actual_sha} != {expected_sha}")
    return expected_sha, expected_bytes


def read_dataset_state(api, repo_id: str) -> tuple[str, dict[str, Any], list[str]]:
    import hf_storage
    rev = hf_storage.head_rev(api, repo_override=repo_id)
    state = hf_storage.read_json(api, "State/current/receipt.json", rev=rev, repo_override=repo_id)
    if not state:
        raise FileNotFoundError("Missing State/current/receipt.json")
    paths = hf_storage.list_files(api, rev=rev, repo_override=repo_id)
    return rev, state, paths


# ---------------------------------------------------------------------------
# High-Level Workflows (Wave 0, Dry-Run, Stage, Plan/Build/Finalize, Expire, Restore)
# ---------------------------------------------------------------------------

def cmd_wave0_verify(args) -> None:
    """Self-contained Wave 0 Bucket permission, ZIP_STORED Range, compaction, and DB16 restore verification."""
    cfg = load_config()
    api = _hf_api()
    bucket_id = args.bucket_id or cfg["hf_archive_bucket_id"]
    api.create_bucket(bucket_id, private=bool(args.private), exist_ok=True)
    probe_prefix = f"_wave0_probe_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}/"

    with tempfile.TemporaryDirectory(prefix="frt-wave0-") as tmpdir:
        tmp = Path(tmpdir)
        # Synthesize 2 small realistic batches with shared store UUIDs.
        batches = ["20261226060000", "20261227060000"]
        staging_remotes: dict[str, str] = {}
        for bid in batches:
            raw_dir = tmp / "raw" / bid
            raw_dir.mkdir(parents=True)
            writer = FramedRawWriter(raw_dir / "capture.frames.zst", raw_dir / "capture.index.json.zst")
            responses: dict[str, str] = {}
            for s_idx in range(4):
                sid = f"00000000-0000-0000-0000-{s_idx:012d}"
                body = json.dumps({"store": sid, "batch": bid, "menu": ["item"] * 200}).encode("utf-8")
                sha = sha256_bytes(body)
                rname = f"store-{sid}.body"
                responses[rname] = sha
                writer.add_store_group(sid, [(rname, body, sha)])
            finfo = writer.finalize(batch_id=bid)
            manifest = {
                "format": "foodradar-immutable-http-body-v2",
                "batch_id": bid,
                "archive_path": f"Raw/{bid}/capture.frames.zst",
                "index_path": f"Raw/{bid}/capture.index.json.zst",
                "frames_sha256": finfo["frames_sha256"],
                "index_sha256": finfo["index_sha256"],
                "archive_sha256": finfo["frames_sha256"],
                "responses": responses,
            }
            (raw_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            zpath = tmp / f"{bid}.frtraw.zip"
            pack_staging_zip(bid, raw_dir, zpath)
            verify_staging_zip(zpath)
            rpath = f"{probe_prefix}staging/{bid}.frtraw.zip"
            upload_and_verify_bucket_file(api, bucket_id, zpath, rpath)
            staging_remotes[bid] = rpath

        # Test HTTP Range reads directly from Bucket staging ZIP_STORED files.
        sources = [
            StagingZipBatchSource(
                bid,
                lambda rp=rpath: HttpRangeReader(bucket_resolve_url(bucket_id, rp), token=api.token),
            )
            for bid, rpath in staging_remotes.items()
        ]
        try:
            plan = plan_archive_shards(sources, num_shards=2)
            arch_dir = tmp / "arch"
            arch_dir.mkdir()
            shards = []
            for sid in range(2):
                s = build_archive_shard(
                    sid, plan, sources,
                    arch_dir / f"pack-{sid:02d}.frtarc.zst",
                    arch_dir / f"shard-{sid:02d}.meta.json.zst",
                )
                shards.append(s)
            b_infos = []
            for src in sources:
                mzst, msha, mbytes = src.read_manifest_zst()
                mrel = f"manifests/{src.batch_id}.manifest.json.zst"
                (arch_dir / mrel).parent.mkdir(parents=True, exist_ok=True)
                (arch_dir / mrel).write_bytes(mzst)
                b_infos.append({
                    "batch_id": src.batch_id,
                    "manifest_member": mrel,
                    "manifest_sha256": msha,
                    "manifest_bytes": mbytes,
                    "extras": [],
                })
            assemble_archive_manifest("wave0-probe", "2026-12-26", "2026-12-27", b_infos, shards, arch_dir / "manifest.json.zst")
            restored = restore_batch_from_archive_dir(arch_dir, batches[0], tmp / "restored", rebuild_raw=True)
            print("FRT_WAVE0_RESTORE_OK", json.dumps(restored, ensure_ascii=False), flush=True)
        finally:
            for src in sources:
                src.close()
            # Clean up probe objects in Bucket.
            api.batch_bucket_files(bucket_id, delete=list(staging_remotes.values()))
    print("FRT_WAVE0_VERIFY_PASSED", json.dumps({"bucket_id": bucket_id, "private": bool(args.private)}), flush=True)


def cmd_dry_run(args) -> None:
    cfg = load_config()
    api = _hf_api()
    repo_id = cfg["hf_repo_id"]
    bucket_id = args.bucket_id or cfg["hf_archive_bucket_id"]
    rev, state, paths = read_dataset_state(api, repo_id)
    try:
        ledger = read_bucket_ledger(api, bucket_id)
    except Exception as exc:
        print(f"Bucket {bucket_id} not yet initialized ({exc}); simulating empty ledger.", flush=True)
        ledger = empty_ledger()

    stage_cands = select_stage_candidates(paths, state, ledger)
    now_tw = datetime.now(TW)
    tiered = compute_due_tiered_compaction(
        ledger,
        paths,
        state,
        now_tw,
        force=bool(args.force),
    )
    expired = select_expired_bucket_entries(
        ledger,
        state["batch_id"],
        now_tw,
        retention_days=int(cfg.get("hf_raw_archive_retention_days", 0)),
    )
    summary = {
        "dataset_rev": rev,
        "watermark": state["batch_id"],
        "state_proven_batches": len(state.get("batches") or []),
        "stage_candidates": stage_cands,
        "tiered_compaction": tiered,
        "expired_bucket_entries": expired,
    }
    print("FRT_ARCHIVE_DRY_RUN=" + json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


def cmd_stage(args) -> None:
    from huggingface_hub import hf_hub_download
    cfg = load_config()
    api = _hf_api()
    repo_id = cfg["hf_repo_id"]
    bucket_id = args.bucket_id or cfg["hf_archive_bucket_id"]
    api.create_bucket(bucket_id, private=bool(args.private), exist_ok=True)

    rev, state, paths = read_dataset_state(api, repo_id)
    ledger = read_bucket_ledger(api, bucket_id)
    candidates = select_stage_candidates(paths, state, ledger)
    if args.max_batches:
        candidates = candidates[: int(args.max_batches)]
    if not candidates:
        print("FRT_ARCHIVE_STAGE_NONE", json.dumps({"watermark": state["batch_id"]}), flush=True)
        return

    by_batch: dict[str, list[str]] = {}
    for p in paths:
        m = RAW_PATH_RE.fullmatch(p)
        if m and m.group(1) in candidates:
            by_batch.setdefault(m.group(1), []).append(m.group(2))

    for bid in candidates:
        print(f"[stage] packaging batch {bid} ...", flush=True)
        with tempfile.TemporaryDirectory(prefix=f"frt-stage-run-{bid}-") as tmpdir:
            tmp = Path(tmpdir)
            raw_dir = tmp / "raw"
            import hf_storage
            for rel in sorted(by_batch[bid]):
                dst = raw_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                if hf_storage.is_bucket_backend(cfg):
                    hf_storage.download_file(api, f"Raw/{bid}/{rel}", dest=dst, cfg=cfg, repo_override=repo_id)
                else:
                    dl = hf_hub_download(repo_id, f"Raw/{bid}/{rel}", repo_type="dataset", revision=rev, token=api.token)
                    shutil.copy2(dl, dst)
            zpath = tmp / f"{bid}.frtraw.zip"
            meta = pack_staging_zip(bid, raw_dir, zpath)
            verify_staging_zip(zpath)
            remote_path = f"staging/{bid}.frtraw.zip"
            remote_sha, remote_bytes = upload_and_verify_bucket_file(api, bucket_id, zpath, remote_path)
            ledger.setdefault("staging", {})[bid] = {
                "remote_path": remote_path,
                "zip_sha256": remote_sha,
                "zip_bytes": remote_bytes,
                "verified": True,
                "staged_at_utc": datetime.now(timezone.utc).isoformat(),
                "dataset_rev": rev,
                "files": len(meta["files"]),
            }
            write_bucket_ledger_verified(api, bucket_id, ledger)
            print("FRT_ARCHIVE_STAGED=" + json.dumps({"batch_id": bid, "zip_bytes": remote_bytes, "zip_sha256": remote_sha}), flush=True)


def cmd_plan_window(args) -> None:
    """Plan shard assignments (LPT) for either 'compact' (14-day) or 'backfill-history' (62 legacy batches)."""
    cfg = load_config()
    api = _hf_api()
    repo_id = cfg["hf_repo_id"]
    bucket_id = args.bucket_id or cfg["hf_archive_bucket_id"]
    api.create_bucket(bucket_id, private=bool(args.private), exist_ok=True)
    rev, state, paths = read_dataset_state(api, repo_id)
    ledger = read_bucket_ledger(api, bucket_id)

    plan_payload: dict[str, Any]
    if args.mode == "backfill-history":
        proven = extract_proven_batches(state)
        watermark = state["batch_id"]
        already = verified_archived_batches(ledger)
        by_batch: dict[str, set[str]] = {}
        for p in paths:
            m = RAW_PATH_RE.fullmatch(p)
            if m:
                by_batch.setdefault(m.group(1), set()).add(m.group(2))
        required = {"manifest.json", "capture.index.json.zst", "capture.frames.zst"}
        selected = sorted(
            bid for bid, rels in by_batch.items()
            if bid <= watermark
            and bid not in already
            and required.issubset(rels)
            and (args.include_pre_state or bid in proven)
        )
        if not selected:
            _emit_plan_output(args.out, active=False)
            return
        ws = batch_tw_date(selected[0]).isoformat()
        we = batch_tw_date(selected[-1]).isoformat()
        archive_id = f"history-{ws.replace('-', '')}-{we.replace('-', '')}"
        num_shards = int(args.shards or cfg.get("hf_archive_history_shards", 16))
        sources = [
            DatasetHttpBatchSource(
                bid, repo_id, rev, token=api.token,
                extra_paths=sorted(by_batch[bid] - required),
            )
            for bid in selected
        ]
        source_kind = "dataset"
        extra_map = {bid: sorted(by_batch[bid] - required) for bid in selected}
    else:
        due = compute_due_compact_windows(
            ledger,
            datetime.now(TW),
            anchor_date_tw=cfg.get("hf_archive_anchor_date_tw", "2026-12-28"),
            interval_days=int(cfg.get("hf_archive_compact_interval_days", 14)),
            force=bool(args.force),
        )
        if not due:
            _emit_plan_output(args.out, active=False)
            return
        win = due[0]
        selected = win["batches"]
        ws = win["window_start_tw"]
        we = win["window_end_tw"]
        archive_id = win["archive_id"]
        num_shards = int(args.shards or cfg.get("hf_archive_bucket_shards", 8))
        sources = [
            StagingZipBatchSource(
                bid,
                lambda rp=ledger["staging"][bid]["remote_path"]: HttpRangeReader(
                    bucket_resolve_url(bucket_id, rp), token=api.token
                ),
            )
            for bid in selected
        ]
        source_kind = "staging"
        extra_map = {}

    try:
        shard_plan = plan_archive_shards(sources, num_shards)
    finally:
        for s in sources:
            s.close()

    plan_payload = {
        "active": True,
        "mode": args.mode,
        "archive_id": archive_id,
        "window_start_tw": ws,
        "window_end_tw": we,
        "source_kind": source_kind,
        "repo_id": repo_id,
        "dataset_rev": rev,
        "bucket_id": bucket_id,
        "batches": selected,
        "extra_map": extra_map,
        "staging_remotes": {
            bid: ledger["staging"][bid]["remote_path"]
            for bid in selected if source_kind == "staging"
        },
        "shard_plan": shard_plan,
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(plan_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    # Also store plan in Bucket under archives/<archive_id>/_plan.json so matrix jobs can fetch it cleanly.
    _bucket_upload_encrypted(api, bucket_id, Path(args.out), f"archives/{archive_id}/_plan.json")
    _emit_plan_output(args.out, active=True, archive_id=archive_id, num_shards=num_shards)


def _emit_plan_output(out_path: str, *, active: bool, archive_id: str = "", num_shards: int = 0) -> None:
    if not active:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(json.dumps({"active": False}), encoding="utf-8")
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with Path(gh_out).open("a", encoding="utf-8") as fp:
            fp.write(f"active={'true' if active else 'false'}\n")
            fp.write(f"archive_id={archive_id}\n")
            fp.write(f"matrix={json.dumps({'shard_id': list(range(num_shards))})}\n")
    print("FRT_ARCHIVE_PLAN=" + json.dumps({"active": active, "archive_id": archive_id, "num_shards": num_shards}), flush=True)


def _build_sources_from_plan(plan_payload: dict[str, Any], token: str | None, api=None) -> list[BatchSource]:
    if plan_payload["source_kind"] == "dataset":
        return [
            DatasetHttpBatchSource(
                bid,
                plan_payload["repo_id"],
                plan_payload["dataset_rev"],
                token=token,
                extra_paths=(plan_payload.get("extra_map") or {}).get(bid) or [],
            )
            for bid in plan_payload["batches"]
        ]
    bucket_id = plan_payload["bucket_id"]
    hf_api = api or _hf_api(token)
    return [
        StagingZipBatchSource(
            bid,
            lambda rp=plan_payload["staging_remotes"][bid]: HttpRangeReader(
                bucket_resolve_url(bucket_id, rp), token=token
            ),
            bucket_download=(hf_api, bucket_id, plan_payload["staging_remotes"][bid]),
        )
        for bid in plan_payload["batches"]
    ]


def cmd_build_shard(args) -> None:
    api = _hf_api()
    bucket_id = args.bucket_id or load_config()["hf_archive_bucket_id"]
    archive_id = args.archive_id
    shard_id = int(args.shard_id)

    with tempfile.TemporaryDirectory(prefix=f"frt-build-s{shard_id:02d}-") as tmpdir:
        tmp = Path(tmpdir)
        plan_file = tmp / "_plan.json"
        _bucket_download_decrypted(api, bucket_id, f"archives/{archive_id}/_plan.json", plan_file)
        plan_payload = json.loads(plan_file.read_text(encoding="utf-8"))

        pack_name = f"pack-{shard_id:02d}.frtarc.zst"
        meta_name = f"shard-{shard_id:02d}.meta.json.zst"
        summary_name = f"_shard-{shard_id:02d}.summary.json"
        pack_path = tmp / pack_name
        meta_path = tmp / meta_name

        sources = _build_sources_from_plan(plan_payload, api.token)
        try:
            summary = build_archive_shard(shard_id, plan_payload["shard_plan"], sources, pack_path, meta_path, work_dir=tmp)
        finally:
            for s in sources:
                s.close()

        pack_sha, pack_bytes = upload_and_verify_bucket_file(api, bucket_id, pack_path, f"archives/{archive_id}/{pack_name}")
        meta_sha, meta_bytes = upload_and_verify_bucket_file(api, bucket_id, meta_path, f"archives/{archive_id}/{meta_name}")
        summary["pack_sha256"] = pack_sha
        summary["pack_bytes"] = pack_bytes
        summary["meta_sha256"] = meta_sha
        summary["meta_bytes"] = meta_bytes
        summary_path = tmp / summary_name
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        upload_and_verify_bucket_file(api, bucket_id, summary_path, f"archives/{archive_id}/{summary_name}")
        print("FRT_ARCHIVE_SHARD_DONE=" + json.dumps(summary, ensure_ascii=False), flush=True)


def cmd_finalize_window(args) -> None:
    api = _hf_api()
    bucket_id = args.bucket_id or load_config()["hf_archive_bucket_id"]
    archive_id = args.archive_id

    with tempfile.TemporaryDirectory(prefix="frt-finalize-") as tmpdir:
        tmp = Path(tmpdir)
        plan_file = tmp / "_plan.json"
        _bucket_download_decrypted(api, bucket_id, f"archives/{archive_id}/_plan.json", plan_file)
        plan_payload = json.loads(plan_file.read_text(encoding="utf-8"))
        num_shards = int(plan_payload["shard_plan"]["num_shards"])

        # 1. Verify all shard summaries exist.
        shard_summaries = []
        for sid in range(num_shards):
            sf = tmp / f"_shard-{sid:02d}.summary.json"
            _bucket_download_decrypted(api, bucket_id, f"archives/{archive_id}/_shard-{sid:02d}.summary.json", sf)
            shard_summaries.append(json.loads(sf.read_text(encoding="utf-8")))

        # 2. Upload per-batch compressed manifests & extras (one batch at a time to keep RAM low).
        batches_info = []
        sources = _build_sources_from_plan(plan_payload, api.token)
        try:
            for src in sources:
                mzst, msha, mbytes = src.read_manifest_zst()
                mrel = f"manifests/{src.batch_id}.manifest.json.zst"
                mlocal = tmp / f"{src.batch_id}.manifest.json.zst"
                mlocal.write_bytes(mzst)
                m_remote_sha, m_remote_bytes = upload_and_verify_bucket_file(api, bucket_id, mlocal, f"archives/{archive_id}/{mrel}")
                mlocal.unlink(missing_ok=True)
                del mzst

                extras_info = []
                for ex in src.list_extras():
                    erel = f"extras/{src.batch_id}/{ex['original_path']}.zst"
                    elocal = tmp / (src.batch_id + "_" + ex["original_path"].replace("/", "_") + ".zst")
                    elocal.write_bytes(ex["data_zst"])
                    e_sha, e_bytes = upload_and_verify_bucket_file(api, bucket_id, elocal, f"archives/{archive_id}/{erel}")
                    elocal.unlink(missing_ok=True)
                    extras_info.append({
                        "original_path": ex["original_path"],
                        "archive_member": erel,
                        "original_sha256": ex["original_sha256"],
                        "original_bytes": ex["original_bytes"],
                        "stored_sha256": e_sha,
                        "stored_bytes": e_bytes,
                    })
                batches_info.append({
                    "batch_id": src.batch_id,
                    "manifest_member": mrel,
                    "manifest_sha256": msha,
                    "manifest_bytes": mbytes,
                    "manifest_stored_sha256": m_remote_sha,
                    "manifest_stored_bytes": m_remote_bytes,
                    "extras": extras_info,
                })
        finally:
            for s in sources:
                s.close()

        # 3. Assemble & upload top-level manifest.json.zst and verify remotely.
        top_manifest_path = tmp / "manifest.json.zst"
        top_manifest = assemble_archive_manifest(
            archive_id,
            plan_payload["window_start_tw"],
            plan_payload["window_end_tw"],
            batches_info,
            shard_summaries,
            top_manifest_path,
        )
        m_sha, m_bytes = upload_and_verify_bucket_file(api, bucket_id, top_manifest_path, f"archives/{archive_id}/manifest.json.zst")

        # 4. Update and remotely verify ledger BEFORE deleting any staging zips.
        ledger = read_bucket_ledger(api, bucket_id)
        ledger.setdefault("archives", {})[archive_id] = {
            "prefix": f"archives/{archive_id}/",
            "window_start_tw": plan_payload["window_start_tw"],
            "window_end_tw": plan_payload["window_end_tw"],
            "batches": plan_payload["batches"],
            "num_shards": num_shards,
            "total_pack_bytes": top_manifest["total_pack_bytes"],
            "total_raw_bytes": top_manifest["total_raw_bytes"],
            "manifest_sha256": m_sha,
            "manifest_bytes": m_bytes,
            "verified": True,
            "archived_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        # Mark superseded staging entries as removed from ledger if compacting from staging.
        to_delete: list[str] = [f"archives/{archive_id}/_plan.json"] + [
            f"archives/{archive_id}/_shard-{sid:02d}.summary.json" for sid in range(num_shards)
        ]
        if plan_payload["source_kind"] == "staging":
            for bid in plan_payload["batches"]:
                st = (ledger.get("staging") or {}).pop(bid, None)
                if st and st.get("remote_path"):
                    to_delete.append(st["remote_path"])

        write_bucket_ledger_verified(api, bucket_id, ledger)
        if to_delete:
            api.batch_bucket_files(bucket_id, delete=to_delete)

        print("FRT_ARCHIVE_FINALIZED=" + json.dumps({
            "archive_id": archive_id,
            "batches": len(plan_payload["batches"]),
            "total_pack_bytes": top_manifest["total_pack_bytes"],
            "deleted_temp_and_staging": len(to_delete),
        }, ensure_ascii=False), flush=True)


def _batch_delete_bucket_paths(api, bucket_id: str, paths: list[str], chunk_size: int = 500) -> None:
    """Delete Bucket paths in bounded chunks to avoid oversized batch API payloads."""
    unique_paths = list(dict.fromkeys(paths))
    for i in range(0, len(unique_paths), chunk_size):
        chunk = unique_paths[i : i + chunk_size]
        if chunk:
            api.batch_bucket_files(bucket_id, delete=chunk)


def _emit_tiered_plan_output(
    out_path: str,
    *,
    active: bool,
    archive_id: str = "",
    prefix: str = "",
    tier: str = "",
    num_workers: int = 0,
    num_shards: int = 0,
) -> None:
    if not active:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(json.dumps({"active": False}), encoding="utf-8")
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with Path(gh_out).open("a", encoding="utf-8") as fp:
            fp.write(f"active={'true' if active else 'false'}\n")
            fp.write(f"archive_id={archive_id}\n")
            fp.write(f"prefix={prefix}\n")
            fp.write(f"tier={tier}\n")
            fp.write(f"matrix={json.dumps({'worker_id': list(range(num_workers))})}\n")
    print(
        "FRT_ARCHIVE_TIERED_PLAN="
        + json.dumps(
            {
                "active": active,
                "archive_id": archive_id,
                "prefix": prefix,
                "tier": tier,
                "num_workers": num_workers,
                "num_shards": num_shards,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )


def cmd_plan_tiered(args) -> None:
    """Plan one due tiered one-shot cascading compaction window (L1/L2/L3/L4) with fixed deterministic sharding."""
    cfg = load_config()
    api = _hf_api()
    repo_id = cfg["hf_repo_id"]
    bucket_id = args.bucket_id or cfg["hf_archive_bucket_id"]
    api.create_bucket(bucket_id, private=bool(args.private), exist_ok=True)
    rev, state, paths = read_dataset_state(api, repo_id)
    ledger = read_bucket_ledger(api, bucket_id)

    now_tw = datetime.now(TW)
    result = compute_due_tiered_compaction(ledger, paths, state, now_tw, force=bool(args.force))
    if result["held"]:
        print("FRT_ARCHIVE_TIERED_HELD=" + json.dumps(result["held"], ensure_ascii=False), flush=True)
    if not result["due"]:
        _emit_tiered_plan_output(args.out, active=False)
        return

    win = result["due"][0]
    archive_id = win["archive_id"]
    prefix = win["prefix"]
    tier = win["tier"]
    num_shards = int(args.shards or cfg.get("hf_archive_tiered_shards", DEFAULT_TIERED_SHARDS))
    num_workers = int(args.workers or cfg.get("hf_archive_tiered_workers", DEFAULT_TIERED_WORKERS))
    num_workers = max(1, min(num_workers, num_shards))

    # Snapshot exact metadata of source archives so workers know which are deterministic vs legacy LPT.
    source_archives_info: list[dict[str, Any]] = []
    for aid in win["source_archives"]:
        entry = ledger["archives"][aid]
        src_prefix = entry.get("prefix") or f"archives/{aid}/"
        source_archives_info.append({
            "archive_id": aid,
            "tier": _archive_tier(aid, entry),
            "prefix": src_prefix,
            "shard_scheme": entry.get("shard_scheme") or "legacy-lpt",
            "num_shards": int(entry.get("num_shards") or 0),
            "manifest_sha256": entry.get("manifest_sha256"),
            "batches": sorted(entry.get("batches") or []),
        })

    plan_payload = {
        "active": True,
        "mode": "tiered",
        "tier": tier,
        "archive_id": archive_id,
        "prefix": prefix,
        "shard_scheme": DETERMINISTIC_SHARD_SCHEME,
        "num_shards": num_shards,
        "num_workers": num_workers,
        "window_start_tw": win["window_start_tw"],
        "window_end_tw": win["window_end_tw"],
        "actual_start_tw": win["actual_start_tw"],
        "actual_end_tw": win["actual_end_tw"],
        "repo_id": repo_id,
        "dataset_rev": rev,
        "bucket_id": bucket_id,
        "watermark": state["batch_id"],
        "batches": win["batches"],
        "source_archives": source_archives_info,
        "staging_batches": win["staging_batches"],
        "staging_remotes": {
            bid: ledger["staging"][bid]["remote_path"]
            for bid in win["staging_batches"]
        },
        "live_raw_batches": win["live_raw_batches"],
        "live_raw_files": win["live_raw_files"],
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(plan_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    _bucket_upload_encrypted(api, bucket_id, Path(args.out), f"{prefix}_plan.json")
    _emit_tiered_plan_output(
        args.out,
        active=True,
        archive_id=archive_id,
        prefix=prefix,
        tier=tier,
        num_workers=num_workers,
        num_shards=num_shards,
    )


def _download_verified_bucket_file(
    api, bucket_id: str, remote_path: str, local_path: Path, expected_sha: str | None, *, progress=None,
) -> Path:
    local_path = Path(local_path)
    local_path.parent.mkdir(parents=True, exist_ok=True)
    _bucket_download_decrypted(api, bucket_id, remote_path, local_path, progress=progress)
    if expected_sha:
        with progress.phase("checksum", Path(remote_path).name, local_path) if progress else nullcontext():
            if sha256_file(local_path) != expected_sha:
                raise ValueError(f"Remote SHA-256 mismatch on download for {remote_path}")
    return local_path


def _load_remote_archive_manifest(
    api, bucket_id: str, prefix: str, expected_sha: str | None, tmp_dir: Path, *, progress=None,
) -> dict[str, Any]:
    mpath = tmp_dir / f"src_manifest_{abs(hash(prefix))}.json.zst"
    _download_verified_bucket_file(api, bucket_id, f"{prefix}manifest.json.zst", mpath, expected_sha, progress=progress)
    data = json.loads(zstd_decompress_bytes(mpath.read_bytes()))
    mpath.unlink(missing_ok=True)
    return data


def _build_raw_and_staging_sources(plan_payload: dict[str, Any], token: str | None, api=None) -> list[BatchSource]:
    bucket_id = plan_payload["bucket_id"]
    hf_api = api or _hf_api(token)
    sources: list[BatchSource] = []
    for bid in plan_payload.get("staging_batches") or []:
        rp = plan_payload["staging_remotes"][bid]
        sources.append(
            StagingZipBatchSource(
                bid,
                lambda r=rp: HttpRangeReader(bucket_resolve_url(bucket_id, r), token=token),
                bucket_download=(hf_api, bucket_id, rp),
            )
        )
    required = {"manifest.json", "capture.index.json.zst", "capture.frames.zst"}
    live_files = plan_payload.get("live_raw_files") or {}
    for bid in plan_payload.get("live_raw_batches") or []:
        extras = sorted(set(live_files.get(bid) or []) - required)
        sources.append(
            DatasetHttpBatchSource(
                bid,
                plan_payload["repo_id"],
                plan_payload["dataset_rev"],
                token=token,
                extra_paths=extras,
            )
        )
    return sources


def cmd_build_worker(args) -> None:
    """Build all deterministic shards assigned to worker_id, one shard at a time (bounded disk < 9 GiB)."""
    api = _hf_api()
    bucket_id = args.bucket_id or load_config()["hf_archive_bucket_id"]
    prefix = args.prefix.rstrip("/") + "/"
    worker_id = int(args.worker_id)

    with tempfile.TemporaryDirectory(prefix=f"frt-worker-{worker_id:02d}-") as tmpdir:
        tmp = Path(tmpdir)
        plan_file = tmp / "_plan.json"
        _bucket_download_decrypted(api, bucket_id, f"{prefix}_plan.json", plan_file)
        plan_payload = json.loads(plan_file.read_text(encoding="utf-8"))

        num_shards = int(plan_payload["num_shards"])
        num_workers = int(plan_payload["num_workers"])
        my_shards = worker_shard_ids(worker_id, num_workers, num_shards)

        # Idempotent resume: skip shards whose verified summary already exists in Bucket.
        existing_paths = {
            getattr(item, "path", "")
            for item in api.list_bucket_tree(bucket_id, prefix=prefix, recursive=False)
            if getattr(item, "type", None) == "file"
        }
        pending_shards: list[int] = []
        for sid in my_shards:
            summary_remote = f"{prefix}_shard-{sid:02d}.summary.json"
            pack_remote = f"{prefix}pack-{sid:02d}.frtarc.zst"
            meta_remote = f"{prefix}shard-{sid:02d}.meta.json.zst"
            if summary_remote in existing_paths and pack_remote in existing_paths and meta_remote in existing_paths:
                print(f"[worker {worker_id}] shard {sid:02d} already uploaded; skipping.", flush=True)
                continue
            pending_shards.append(sid)

        if not pending_shards:
            print(f"FRT_ARCHIVE_WORKER_DONE worker_id={worker_id} built=0 skipped={len(my_shards)}", flush=True)
            return

        # Load top-level manifests of all source archives (tiny metadata only).
        det_sources: list[tuple[dict[str, Any], dict[str, Any]]] = []
        legacy_sources: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for src_arch in plan_payload.get("source_archives") or []:
            src_manifest = _load_remote_archive_manifest(
                api, bucket_id, src_arch["prefix"], src_arch.get("manifest_sha256"), tmp
            )
            is_det = (
                src_manifest.get("shard_scheme") == DETERMINISTIC_SHARD_SCHEME
                and len(src_manifest.get("shards") or []) == num_shards
            )
            if is_det:
                det_sources.append((src_arch, src_manifest))
            else:
                legacy_sources.append((src_arch, src_manifest))

        # If any legacy (LPT) archive exists, fan out ONLY pending_shards in one pass (1 legacy shard on disk at a time).
        legacy_temp_by_shard: dict[int, list[tuple[Path, Path]]] = {sid: [] for sid in pending_shards}
        for l_idx, (src_arch, src_manifest) in enumerate(legacy_sources):
            src_prefix = src_arch["prefix"]
            leg_out_dir = tmp / f"legacy_{l_idx}"

            def _iter_legacy_shards(sp=src_prefix, sm=src_manifest, ld=tmp / f"leg_dl_{l_idx}"):
                for sh_info in sm.get("shards") or []:
                    ld.mkdir(parents=True, exist_ok=True)
                    lp = _download_verified_bucket_file(
                        api, bucket_id, f"{sp}{sh_info['pack_filename']}", ld / sh_info["pack_filename"], sh_info.get("pack_sha256")
                    )
                    lm = _download_verified_bucket_file(
                        api, bucket_id, f"{sp}{sh_info['meta_filename']}", ld / sh_info["meta_filename"], sh_info.get("meta_sha256")
                    )
                    try:
                        yield lp, lm
                    finally:
                        lp.unlink(missing_ok=True)
                        lm.unlink(missing_ok=True)

            extracted = extract_legacy_archive_for_shards(_iter_legacy_shards(), pending_shards, num_shards, leg_out_dir)
            for sid, pair in extracted.items():
                legacy_temp_by_shard[sid].append(pair)

        raw_sources = _build_raw_and_staging_sources(plan_payload, api.token, api=api)
        try:
            for sid in pending_shards:
                with tempfile.TemporaryDirectory(prefix=f"s{sid:02d}-", dir=tmp) as stmp_str:
                    stmp = Path(stmp_str)
                    merge_inputs: list[tuple[Path, Path]] = []

                    # Stage 1: Compact raw/staging batches for this shard first (so raw download peak never overlaps archive downloads).
                    if raw_sources:
                        raw_pack = stmp / f"raw-s{sid:02d}.frtarc.zst"
                        raw_meta = stmp / f"raw-s{sid:02d}.meta.json.zst"
                        build_deterministic_raw_shard(sid, num_shards, raw_sources, raw_pack, raw_meta, work_dir=stmp)
                        merge_inputs.append((raw_pack, raw_meta))

                    # Add any legacy extracted temp packs for this shard.
                    for lp, lm in legacy_temp_by_shard.get(sid) or []:
                        merge_inputs.append((lp, lm))

                    # Stage 2: Download ONLY shard #sid from each deterministic source archive (verified SHA-256).
                    for d_idx, (src_arch, src_manifest) in enumerate(det_sources):
                        sh_info = next((s for s in (src_manifest.get("shards") or []) if int(s["shard_id"]) == sid), None)
                        if sh_info is None:
                            continue
                        sp = src_arch["prefix"]
                        dp = _download_verified_bucket_file(
                            api, bucket_id, f"{sp}{sh_info['pack_filename']}", stmp / f"det{d_idx}-pack.zst", sh_info.get("pack_sha256")
                        )
                        dm = _download_verified_bucket_file(
                            api, bucket_id, f"{sp}{sh_info['meta_filename']}", stmp / f"det{d_idx}-meta.zst", sh_info.get("meta_sha256")
                        )
                        merge_inputs.append((dp, dm))

                    pack_name = f"pack-{sid:02d}.frtarc.zst"
                    meta_name = f"shard-{sid:02d}.meta.json.zst"
                    summary_name = f"_shard-{sid:02d}.summary.json"
                    out_pack = stmp / pack_name
                    out_meta = stmp / meta_name

                    summary = merge_sorted_shard_packs(sid, merge_inputs, out_pack, out_meta, num_shards=num_shards)

                    # Delete legacy temp packs for this shard as soon as merged & verified locally.
                    for lp, lm in legacy_temp_by_shard.pop(sid, []):
                        lp.unlink(missing_ok=True)
                        lm.unlink(missing_ok=True)

                    # Stage 3: Upload & remote-SHA-verify pack, meta, and summary.
                    pack_sha, pack_bytes = upload_and_verify_bucket_file(api, bucket_id, out_pack, f"{prefix}{pack_name}")
                    meta_sha, meta_bytes = upload_and_verify_bucket_file(api, bucket_id, out_meta, f"{prefix}{meta_name}")
                    summary["pack_sha256"] = pack_sha
                    summary["pack_bytes"] = pack_bytes
                    summary["meta_sha256"] = meta_sha
                    summary["meta_bytes"] = meta_bytes
                    summary_path = stmp / summary_name
                    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
                    upload_and_verify_bucket_file(api, bucket_id, summary_path, f"{prefix}{summary_name}")
                    print("FRT_ARCHIVE_SHARD_DONE=" + json.dumps(summary, ensure_ascii=False), flush=True)
        finally:
            for s in raw_sources:
                s.close()

    print(f"FRT_ARCHIVE_WORKER_DONE worker_id={worker_id} built={len(pending_shards)}", flush=True)


def cmd_finalize_tiered(args) -> None:
    """Fail-Closed finalize: verify all shards & response counts, pack solid manifest bundle, commit ledger, THEN delete sources."""
    cfg = load_config()
    api = _hf_api()
    bucket_id = args.bucket_id or cfg["hf_archive_bucket_id"]
    prefix = args.prefix.rstrip("/") + "/"

    with tempfile.TemporaryDirectory(prefix="frt-finalize-tiered-") as tmpdir:
        tmp = Path(tmpdir)
        plan_file = tmp / "_plan.json"
        _bucket_download_decrypted(api, bucket_id, f"{prefix}_plan.json", plan_file)
        plan_payload = json.loads(plan_file.read_text(encoding="utf-8"))

        archive_id = plan_payload["archive_id"]
        tier = plan_payload["tier"]
        num_shards = int(plan_payload["num_shards"])
        planned_batches = sorted(plan_payload["batches"])
        planned_set = set(planned_batches)

        # 1. Verify ALL shard summaries exist and tally per-batch response counts across all shards.
        shard_summaries: list[dict[str, Any]] = []
        shard_batch_counts: dict[str, int] = {bid: 0 for bid in planned_batches}
        for sid in range(num_shards):
            sf = tmp / f"_shard-{sid:02d}.summary.json"
            _bucket_download_decrypted(api, bucket_id, f"{prefix}_shard-{sid:02d}.summary.json", sf)
            s_obj = json.loads(sf.read_text(encoding="utf-8"))
            if not s_obj.get("pack_sha256") or not s_obj.get("meta_sha256"):
                raise ValueError(f"Shard {sid:02d} missing verified SHA-256")
            shard_summaries.append(s_obj)

            # Read back shard meta to count exact covered responses per batch.
            mf = _download_verified_bucket_file(
                api, bucket_id, f"{prefix}{s_obj['meta_filename']}", tmp / f"meta-{sid:02d}.zst", s_obj["meta_sha256"]
            )
            meta_obj = json.loads(zstd_decompress_bytes(mf.read_bytes()))
            mf.unlink(missing_ok=True)
            for bid, b_map in (meta_obj.get("batch_mappings") or {}).items():
                shard_batch_counts[bid] = shard_batch_counts.get(bid, 0) + len(b_map)

        # 2. Collect every planned batch's exact manifest.json and extras from source archives, staging, and live/Raw.
        #    Stream manifests into solid manifests-bundle.zst and verify per-batch response count matches!
        source_manifest_maps: dict[str, tuple[str, dict[str, Any], dict[str, Any]]] = {}
        loaded_src_archives: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for src_arch in plan_payload.get("source_archives") or []:
            sm = _load_remote_archive_manifest(api, bucket_id, src_arch["prefix"], src_arch.get("manifest_sha256"), tmp)
            loaded_src_archives.append((src_arch, sm))
            for b_rec in sm.get("batches") or []:
                source_manifest_maps[b_rec["batch_id"]] = (src_arch["prefix"], sm, b_rec)

        raw_sources = {s.batch_id: s for s in _build_raw_and_staging_sources(plan_payload, api.token, api=api)}
        batches_info: list[dict[str, Any]] = []
        manifest_bundle_path = tmp / "manifests-bundle.zst"
        manifest_index_path = tmp / "manifests-bundle.index.json.zst"

        # Cache downloaded source archive manifest bundles temporarily (deleted right after reading).
        bundle_cache: dict[str, tuple[Path, Path]] = {}

        def _iter_planned_manifests():
            for bid in planned_batches:
                extras_info: list[dict[str, Any]] = []
                if bid in source_manifest_maps:
                    sp, sm, b_rec = source_manifest_maps[bid]
                    b_info = sm.get("manifest_bundle")
                    if b_info and not b_rec.get("manifest_member"):
                        if sp not in bundle_cache:
                            bp = _download_verified_bucket_file(
                                api, bucket_id, f"{sp}{b_info['bundle_filename']}", tmp / f"sb_{abs(hash(sp))}.zst", b_info.get("bundle_sha256")
                            )
                            ip = _download_verified_bucket_file(
                                api, bucket_id, f"{sp}{b_info['index_filename']}", tmp / f"si_{abs(hash(sp))}.zst", b_info.get("index_sha256")
                            )
                            bundle_cache[sp] = (bp, ip)
                        bp, ip = bundle_cache[sp]
                        plain = read_manifest_from_bundle(bp, ip, bid)
                    else:
                        mp = _download_verified_bucket_file(
                            api, bucket_id, f"{sp}{b_rec['manifest_member']}", tmp / f"m_{bid}.zst", b_rec.get("manifest_stored_sha256")
                        )
                        plain = zstd_decompress_bytes(mp.read_bytes())
                        mp.unlink(missing_ok=True)
                    msha = sha256_bytes(plain)
                    mbytes = len(plain)
                    if msha != b_rec["manifest_sha256"]:
                        raise ValueError(f"Source archive manifest SHA-256 mismatch for {bid}")
                    for ex in b_rec.get("extras") or []:
                        ep = _download_verified_bucket_file(
                            api, bucket_id, f"{sp}{ex['archive_member']}", tmp / f"ex_{bid}_{abs(hash(ex['original_path']))}.zst", ex.get("stored_sha256")
                        )
                        ex_plain = zstd_decompress_bytes(ep.read_bytes())
                        if sha256_bytes(ex_plain) != ex["original_sha256"]:
                            raise ValueError(f"Source extra SHA-256 mismatch: {bid}/{ex['original_path']}")
                        erel = f"extras/{bid}/{ex['original_path']}.zst"
                        e_sha, e_bytes = upload_and_verify_bucket_file(api, bucket_id, ep, f"{prefix}{erel}")
                        ep.unlink(missing_ok=True)
                        extras_info.append({
                            "original_path": ex["original_path"],
                            "archive_member": erel,
                            "original_sha256": ex["original_sha256"],
                            "original_bytes": ex["original_bytes"],
                            "stored_sha256": e_sha,
                            "stored_bytes": e_bytes,
                        })
                elif bid in raw_sources:
                    src = raw_sources[bid]
                    mzst, msha, mbytes = src.read_manifest_zst()
                    plain = zstd_decompress_bytes(mzst)
                    del mzst
                    for ex in src.list_extras():
                        erel = f"extras/{bid}/{ex['original_path']}.zst"
                        elocal = tmp / f"ex_{bid}_{abs(hash(ex['original_path']))}.zst"
                        elocal.write_bytes(ex["data_zst"])
                        e_sha, e_bytes = upload_and_verify_bucket_file(api, bucket_id, elocal, f"{prefix}{erel}")
                        elocal.unlink(missing_ok=True)
                        extras_info.append({
                            "original_path": ex["original_path"],
                            "archive_member": erel,
                            "original_sha256": ex["original_sha256"],
                            "original_bytes": ex["original_bytes"],
                            "stored_sha256": e_sha,
                            "stored_bytes": e_bytes,
                        })
                else:
                    raise KeyError(f"Planned batch {bid} not found in any source during finalize")

                # Hard Fail-Closed invariant: verify shard responses cover 100% of manifest['responses'].
                m_obj = json.loads(plain.decode("utf-8"))
                expected_resp_count = len(m_obj.get("responses") or {})
                actual_resp_count = shard_batch_counts.get(bid, 0)
                if expected_resp_count and actual_resp_count != expected_resp_count:
                    raise ValueError(
                        f"Fail-Closed abort: batch {bid} response count mismatch ({actual_resp_count} != {expected_resp_count})"
                    )

                batches_info.append({
                    "batch_id": bid,
                    "manifest_sha256": msha,
                    "manifest_bytes": mbytes,
                    "extras": extras_info,
                })
                yield bid, plain, msha, mbytes

        try:
            bundle_meta = pack_manifest_bundle(_iter_planned_manifests(), manifest_bundle_path, manifest_index_path)
        finally:
            for s in raw_sources.values():
                s.close()
            for bp, ip in bundle_cache.values():
                bp.unlink(missing_ok=True)
                ip.unlink(missing_ok=True)

        if {b["batch_id"] for b in batches_info} != planned_set:
            raise ValueError("Fail-Closed abort: finalized batches do not match planned_batches")

        # 3. Upload & remote-SHA-verify solid manifest bundle, index, and top-level manifest.json.zst.
        b_sha, b_bytes = upload_and_verify_bucket_file(api, bucket_id, manifest_bundle_path, f"{prefix}{bundle_meta['bundle_filename']}")
        i_sha, i_bytes = upload_and_verify_bucket_file(api, bucket_id, manifest_index_path, f"{prefix}{bundle_meta['index_filename']}")
        bundle_meta["bundle_sha256"] = b_sha
        bundle_meta["bundle_bytes"] = b_bytes
        bundle_meta["index_sha256"] = i_sha
        bundle_meta["index_bytes"] = i_bytes

        top_manifest_path = tmp / "manifest.json.zst"
        top_manifest = assemble_archive_manifest(
            archive_id,
            plan_payload["window_start_tw"],
            plan_payload["window_end_tw"],
            batches_info,
            shard_summaries,
            top_manifest_path,
            tier=tier,
            shard_scheme=DETERMINISTIC_SHARD_SCHEME,
            actual_start_tw=plan_payload["actual_start_tw"],
            actual_end_tw=plan_payload["actual_end_tw"],
            manifest_bundle=bundle_meta,
        )
        m_sha, m_bytes = upload_and_verify_bucket_file(api, bucket_id, top_manifest_path, f"{prefix}manifest.json.zst")

        # 4. Commit & remote-SHA-verify ledger BEFORE deleting a single source object!
        ledger = read_bucket_ledger(api, bucket_id)
        ledger.setdefault("archives", {})[archive_id] = {
            "prefix": prefix,
            "tier": tier,
            "shard_scheme": DETERMINISTIC_SHARD_SCHEME,
            "window_start_tw": plan_payload["window_start_tw"],
            "window_end_tw": plan_payload["window_end_tw"],
            "actual_start_tw": plan_payload["actual_start_tw"],
            "actual_end_tw": plan_payload["actual_end_tw"],
            "batches": planned_batches,
            "num_shards": num_shards,
            "total_pack_bytes": top_manifest["total_pack_bytes"],
            "total_raw_bytes": top_manifest["total_raw_bytes"],
            "manifest_sha256": m_sha,
            "manifest_bytes": m_bytes,
            "verified": True,
            "archived_at_utc": datetime.now(timezone.utc).isoformat(),
        }

        to_delete: list[str] = [f"{prefix}_plan.json"] + [
            f"{prefix}_shard-{sid:02d}.summary.json" for sid in range(num_shards)
        ]

        # Only delete source archives whose batches are 100% a subset of newly verified planned_batches.
        for src_arch in plan_payload.get("source_archives") or []:
            src_aid = src_arch["archive_id"]
            if src_aid == archive_id:
                continue
            existing_src = (ledger.get("archives") or {}).get(src_aid)
            if not existing_src:
                continue
            src_batches = set(existing_src.get("batches") or [])
            if not src_batches.issubset(planned_set):
                raise ValueError(f"Fail-Closed abort: source archive {src_aid} has batches outside new {archive_id}")
            ledger["archives"].pop(src_aid)
            src_pref = existing_src.get("prefix") or f"archives/{src_aid}/"
            for item in api.list_bucket_tree(bucket_id, prefix=src_pref, recursive=True):
                if getattr(item, "type", None) == "file":
                    to_delete.append(getattr(item, "path"))

        # Only delete staging zips whose batch_id is in planned_batches.
        for bid in plan_payload.get("staging_batches") or []:
            if bid not in planned_set:
                raise ValueError(f"Fail-Closed abort: staging batch {bid} not in planned_batches")
            st = (ledger.get("staging") or {}).pop(bid, None)
            if st and st.get("remote_path"):
                to_delete.append(st["remote_path"])

        # Write & read-back verify ledger FIRST (point of commit!).
        write_bucket_ledger_verified(api, bucket_id, ledger)

        # Only delete exact live/Raw/<bid>/<file> paths when running on Bucket backend and <= current watermark.
        import hf_storage
        live_to_delete: list[str] = []
        if hf_storage.is_bucket_backend(cfg) and (plan_payload.get("live_raw_batches") or []):
            _, cur_state, _ = read_dataset_state(api, cfg["hf_repo_id"])
            cur_watermark = str(cur_state.get("batch_id") or "")
            live_files = plan_payload.get("live_raw_files") or {}
            for bid in plan_payload.get("live_raw_batches") or []:
                if bid not in planned_set or bid > cur_watermark:
                    raise ValueError(f"Fail-Closed abort: refusing to delete live/Raw/{bid} (watermark={cur_watermark})")
                for rel in live_files.get(bid) or []:
                    live_to_delete.append(hf_storage.bucket_key(f"Raw/{bid}/{rel}", cfg))

        if to_delete:
            _batch_delete_bucket_paths(api, bucket_id, to_delete)
        if live_to_delete:
            live_bid = hf_storage.live_bucket_id(cfg)
            _batch_delete_bucket_paths(api, live_bid, live_to_delete)

        print(
            "FRT_ARCHIVE_TIERED_FINALIZED="
            + json.dumps(
                {
                    "archive_id": archive_id,
                    "tier": tier,
                    "batches": len(planned_batches),
                    "total_pack_bytes": top_manifest["total_pack_bytes"],
                    "manifest_bundle_bytes": b_bytes,
                    "deleted_source_files": len(to_delete),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )


def cmd_expire(args) -> None:
    cfg = load_config()
    api = _hf_api()
    bucket_id = args.bucket_id or cfg["hf_archive_bucket_id"]
    _, state, _ = read_dataset_state(api, cfg["hf_repo_id"])
    ledger = read_bucket_ledger(api, bucket_id)
    expired = select_expired_bucket_entries(
        ledger,
        state["batch_id"],
        datetime.now(TW),
        retention_days=int(cfg.get("hf_raw_archive_retention_days", 0)),
    )
    if not expired["archives"] and not expired["staging"]:
        print("FRT_ARCHIVE_EXPIRE_NONE", flush=True)
        return
    if args.dry_run:
        print("FRT_ARCHIVE_EXPIRE_DRY_RUN=" + json.dumps(expired, ensure_ascii=False), flush=True)
        return

    delete_paths: list[str] = []
    for arch_id in expired["archives"]:
        arch = ledger["archives"].pop(arch_id)
        prefix = arch.get("prefix") or f"archives/{arch_id}/"
        for item in api.list_bucket_tree(bucket_id, prefix=prefix, recursive=True):
            if getattr(item, "type", None) == "file":
                delete_paths.append(getattr(item, "path"))
    for bid in expired["staging"]:
        st = ledger["staging"].pop(bid)
        if st.get("remote_path"):
            delete_paths.append(st["remote_path"])

    write_bucket_ledger_verified(api, bucket_id, ledger)
    if delete_paths:
        _batch_delete_bucket_paths(api, bucket_id, delete_paths)
    print("FRT_ARCHIVE_EXPIRED=" + json.dumps({"expired": expired, "deleted_files": len(delete_paths)}, ensure_ascii=False), flush=True)


class RestoreProgress:
    """Print the active restore phase even when it takes minutes to finish."""

    def __init__(self, batch: str, temp_root: Path):
        self.batch = batch
        self.temp_root = temp_root

    @contextmanager
    def phase(self, name: str, filename: str = "", path: Path | None = None):
        started = time.monotonic()
        stop = Event()

        def report(event):
            fields = [f"batch={self.batch}", f"phase={name}", f"event={event}",
                      f"elapsed_s={time.monotonic() - started:.1f}"]
            if filename:
                fields.append(f"file={filename}")
            try:
                for line in Path("/proc/self/status").read_text().splitlines():
                    key, _, value = line.partition(":")
                    if key in {"VmRSS", "VmHWM"}:
                        label = "rss" if key == "VmRSS" else "peak_rss"
                        fields.append(f"{label}_mib={int(value.split()[0]) / 1024:.1f}")
            except OSError:
                pass
            try:
                fields.append(f"disk_free_mib={shutil.disk_usage(self.temp_root).free // (1024 * 1024)}")
                if path is not None:
                    fields.append(f"local_bytes={path.stat().st_size}")
            except OSError:
                pass
            print("FRT_ARCHIVE_RESTORE " + " ".join(fields), flush=True)

        def heartbeat():
            while not stop.wait(RESTORE_HEARTBEAT_SECONDS):
                report("heartbeat")

        report("start")
        thread = Thread(target=heartbeat, daemon=True)
        thread.start()
        try:
            yield
        except BaseException:
            stop.set()
            thread.join()
            report("failed")
            raise
        else:
            stop.set()
            thread.join()
            report("done")


def _restore_remote_shard(pack_path, shard_meta, batch_id, expected_responses, restored_hashes, out_dir, writer, progress):
    needed_by_sha: dict[str, list[str]] = {}
    for name, sha in shard_meta["batch_mappings"][batch_id].items():
        needed_by_sha.setdefault(sha, []).append(name)
    store_mappings = (shard_meta.get("store_mappings") or {}).get(batch_id) or {}
    store_by_name = {name: store for store, names in store_mappings.items() for name in names}

    # Keep references per store and spool each needed body once, even when shared by many stores.
    stores: dict[str, list[tuple[str, int, int, str]]] = {}
    with tempfile.SpooledTemporaryFile(max_size=RESTORE_SPOOL_MEMORY_BYTES, dir=pack_path.parent) as bodies:
        with progress.phase("unpack-shard", pack_path.name, pack_path):
            with pack_path.open("rb") as raw, zstd.ZstdDecompressor().stream_reader(raw) as reader:
                for sha, expected_len in shard_meta["unique_bodies"]:
                    (body_len,) = struct.unpack("<I", _read_exact(reader, 4))
                    if body_len != expected_len:
                        raise ValueError("Corrupt shard stream length")
                    names = needed_by_sha.get(sha)
                    if not names:
                        remaining = body_len
                        while remaining:
                            chunk = reader.read(min(remaining, 1024 * 1024))
                            if not chunk:
                                raise IOError("Truncated shard stream")
                            remaining -= len(chunk)
                        continue
                    body = _read_exact(reader, body_len)
                    if sha256_bytes(body) != sha:
                        raise ValueError(f"Restored body SHA-256 mismatch: {sha}")
                    if writer is not None:
                        offset = bodies.tell()
                        if offset <= RESTORE_SPOOL_MEMORY_BYTES < offset + body_len:
                            bodies.rollover()
                        bodies.write(body)
                    for name in names:
                        if name in expected_responses and expected_responses[name] != sha:
                            raise ValueError(f"Manifest mismatch for {name}")
                        restored_hashes[name] = sha
                        if writer is not None:
                            store = store_by_name.get(name, NON_DB_STORE_KEY)
                            stores.setdefault(store, []).append((name, offset, body_len, sha))
                        else:
                            dst = out_dir / "bodies" / name
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            dst.write_bytes(body)
        if writer is not None:
            def read_members(entries):
                for name, offset, size, sha in entries:
                    bodies.seek(offset)
                    yield name, _read_exact(bodies, size), sha

            with progress.phase("rebuild-shard", pack_path.name, pack_path):
                for store, entries in stores.items():
                    members = read_members(entries)
                    if store == NON_DB_STORE_KEY:
                        for name, body, sha in members:
                            writer.add_non_db(name, body, sha)
                    else:
                        writer.add_store_group(store, members)


def cmd_restore(args) -> None:
    api = _hf_api()
    bucket_id = args.bucket_id or load_config()["hf_archive_bucket_id"]
    out_dir = Path(args.out)
    if args.local_archive_dir:
        res = restore_batch_from_archive_dir(Path(args.local_archive_dir), args.batch, out_dir, rebuild_raw=bool(args.rebuild_raw))
        print("FRT_ARCHIVE_RESTORED=" + json.dumps(res, ensure_ascii=False), flush=True)
        return

    progress = RestoreProgress(args.batch, Path(tempfile.gettempdir()))
    with progress.phase("read-ledger"):
        ledger = read_bucket_ledger(api, bucket_id)
    if args.batch in (ledger.get("staging") or {}):
        st = ledger["staging"][args.batch]
        with tempfile.TemporaryDirectory(prefix="frt-restore-st-") as tmpdir:
            zp = Path(tmpdir) / f"{args.batch}.frtraw.zip"
            _bucket_download_decrypted(api, bucket_id, st["remote_path"], zp, progress=progress)
            with progress.phase("checksum", zp.name, zp):
                if sha256_file(zp) != st["zip_sha256"]:
                    raise ValueError("Downloaded staging zip SHA-256 mismatch")
            with progress.phase("unpack-staging", zp.name, zp):
                unpack_staging_zip(zp, out_dir)
        print("FRT_ARCHIVE_RESTORED=" + json.dumps({"batch_id": args.batch, "source": "staging"}), flush=True)
        return

    arch_entry = next(
        (arch for arch in (ledger.get("archives") or {}).values() if args.batch in (arch.get("batches") or [])),
        None,
    )
    if arch_entry is None:
        raise KeyError(f"Batch {args.batch} not found in Bucket ledger")

    # Streaming remote restore: downloads 1 shard at a time and deletes it immediately so 250 GiB yearly archives never fill local disk.
    prefix = arch_entry["prefix"]
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="frt-restore-arch-") as tmpdir:
        tmp = Path(tmpdir)
        def download(name, dest, sha):
            return _download_verified_bucket_file(api, bucket_id, f"{prefix}{name}", dest, sha, progress=progress)

        top_manifest = _load_remote_archive_manifest(api, bucket_id, prefix, arch_entry.get("manifest_sha256"), tmp,
                                                     progress=progress)
        batch_rec = next((b for b in top_manifest["batches"] if b["batch_id"] == args.batch), None)
        if batch_rec is None:
            raise KeyError(f"Batch {args.batch} not found in remote archive {prefix}")

        bundle_info = top_manifest.get("manifest_bundle")
        if bundle_info and not batch_rec.get("manifest_member"):
            bp = download(bundle_info["bundle_filename"], tmp / bundle_info["bundle_filename"], bundle_info.get("bundle_sha256"))
            ip = download(bundle_info["index_filename"], tmp / bundle_info["index_filename"], bundle_info.get("index_sha256"))
            with progress.phase("unpack-manifest-bundle", bp.name, bp):
                manifest_plain = read_manifest_from_bundle(bp, ip, args.batch)
            bp.unlink(missing_ok=True)
            ip.unlink(missing_ok=True)
        else:
            mp = download(batch_rec["manifest_member"], tmp / "m.zst", batch_rec.get("manifest_stored_sha256"))
            manifest_plain = zstd_decompress_bytes(mp.read_bytes())
            mp.unlink(missing_ok=True)
        if sha256_bytes(manifest_plain) != batch_rec["manifest_sha256"]:
            raise ValueError(f"Restored manifest.json SHA-256 mismatch for {args.batch}")
        (out_dir / "manifest.json").write_bytes(manifest_plain)
        expected_responses: dict[str, str] = json.loads(manifest_plain.decode("utf-8")).get("responses") or {}

        for extra in batch_rec.get("extras") or []:
            ep = download(extra["archive_member"], tmp / "ex.zst", extra.get("stored_sha256"))
            extra_plain = zstd_decompress_bytes(ep.read_bytes())
            ep.unlink(missing_ok=True)
            if sha256_bytes(extra_plain) != extra["original_sha256"]:
                raise ValueError(f"Extra file SHA-256 mismatch: {extra['original_path']}")
            dst = out_dir / extra["original_path"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(extra_plain)

        restored_hashes: dict[str, str] = {}
        writer = FramedRawWriter(out_dir / "capture.frames.zst", out_dir / "capture.index.json.zst") if args.rebuild_raw else None
        try:
            for shard_info in top_manifest["shards"]:
                meta_name = shard_info["meta_filename"]
                meta_path = download(meta_name, tmp / meta_name, shard_info.get("meta_sha256"))
                with progress.phase("unpack-shard-metadata", meta_name, meta_path):
                    shard_meta = json.loads(zstd_decompress_bytes(meta_path.read_bytes()))
                meta_path.unlink(missing_ok=True)
                if not (shard_meta.get("batch_mappings") or {}).get(args.batch):
                    continue
                pack_name = shard_info["pack_filename"]
                pack_path = download(pack_name, tmp / pack_name, shard_info.get("pack_sha256"))
                try:
                    _restore_remote_shard(pack_path, shard_meta, args.batch, expected_responses,
                                          restored_hashes, out_dir, writer, progress)
                finally:
                    pack_path.unlink(missing_ok=True)

            with progress.phase("finalize-raw" if writer is not None else "verify-responses"):
                if expected_responses and set(restored_hashes) != set(expected_responses):
                    missing = sorted(set(expected_responses) - set(restored_hashes))
                    raise ValueError(f"Incomplete restore for {args.batch}: missing {len(missing)} responses")
                rebuilt_info = writer.finalize(batch_id=args.batch) if writer is not None else None
        except Exception:
            if writer is not None and not writer._closed:
                writer._fp.close()
            raise
        res = {
            "batch_id": args.batch,
            "restored_responses": len(restored_hashes),
            "rebuild_raw": bool(args.rebuild_raw),
            "rebuilt_frames_sha256": rebuilt_info["frames_sha256"] if rebuilt_info else None,
            "rebuilt_index_sha256": rebuilt_info["index_sha256"] if rebuilt_info else None,
        }
    print("FRT_ARCHIVE_RESTORED=" + json.dumps(res, ensure_ascii=False), flush=True)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="FRT HF Storage Bucket archive CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    w0 = sub.add_parser("wave0-verify")
    w0.add_argument("--bucket-id", default=None)
    w0.add_argument("--private", action="store_true")
    w0.set_defaults(func=cmd_wave0_verify)

    dr = sub.add_parser("dry-run")
    dr.add_argument("--bucket-id", default=None)
    dr.add_argument("--force", action="store_true")
    dr.set_defaults(func=cmd_dry_run)

    st = sub.add_parser("stage")
    st.add_argument("--bucket-id", default=None)
    st.add_argument("--private", action="store_true")
    st.add_argument("--max-batches", type=int, default=0)
    st.set_defaults(func=cmd_stage)

    pt = sub.add_parser("plan-tiered")
    pt.add_argument("--out", required=True)
    pt.add_argument("--bucket-id", default=None)
    pt.add_argument("--private", action="store_true")
    pt.add_argument("--shards", type=int, default=0)
    pt.add_argument("--workers", type=int, default=0)
    pt.add_argument("--force", action="store_true")
    pt.set_defaults(func=cmd_plan_tiered)

    bw = sub.add_parser("build-worker")
    bw.add_argument("--prefix", required=True)
    bw.add_argument("--worker-id", type=int, required=True)
    bw.add_argument("--bucket-id", default=None)
    bw.set_defaults(func=cmd_build_worker)

    ft = sub.add_parser("finalize-tiered")
    ft.add_argument("--prefix", required=True)
    ft.add_argument("--bucket-id", default=None)
    ft.set_defaults(func=cmd_finalize_tiered)

    pw = sub.add_parser("plan-window")
    pw.add_argument("--mode", choices=("compact", "backfill-history"), required=True)
    pw.add_argument("--out", required=True)
    pw.add_argument("--bucket-id", default=None)
    pw.add_argument("--private", action="store_true")
    pw.add_argument("--shards", type=int, default=0)
    pw.add_argument("--force", action="store_true")
    pw.add_argument("--include-pre-state", action="store_true")
    pw.set_defaults(func=cmd_plan_window)

    bs = sub.add_parser("build-shard")
    bs.add_argument("--archive-id", required=True)
    bs.add_argument("--shard-id", type=int, required=True)
    bs.add_argument("--bucket-id", default=None)
    bs.set_defaults(func=cmd_build_shard)

    fw = sub.add_parser("finalize-window")
    fw.add_argument("--archive-id", required=True)
    fw.add_argument("--bucket-id", default=None)
    fw.set_defaults(func=cmd_finalize_window)

    ex = sub.add_parser("expire")
    ex.add_argument("--bucket-id", default=None)
    ex.add_argument("--dry-run", action="store_true")
    ex.set_defaults(func=cmd_expire)

    rs = sub.add_parser("restore")
    rs.add_argument("--batch", required=True)
    rs.add_argument("--out", required=True)
    rs.add_argument("--bucket-id", default=None)
    rs.add_argument("--local-archive-dir", default=None)
    rs.add_argument("--rebuild-raw", action="store_true")
    rs.set_defaults(func=cmd_restore)
    return p


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
