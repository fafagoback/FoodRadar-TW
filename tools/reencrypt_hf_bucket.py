"""Parallel, idempotent HF Bucket re-encryption tool (runs inside GitHub Actions).

Encrypts every unencrypted file in an HF Storage Bucket using FRTE1:
  - Files under `<live_prefix>/` use context `hf-live`
  - All other files (`archives/`, `ledger/`, etc.) use context `hf-archive`

Supports:
  - In-place re-encryption (src_bucket == dst_bucket) OR migration to a new random-named bucket.
  - Parallel sharding via --worker-id / --num-workers for GitHub Actions matrix runs.
  - Fast skip of files that already have the FRTE1 magic header.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

import frt_crypto
import hf_storage


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        while True:
            buf = fp.read(1024 * 1024)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def _probe_magic(bucket_id: str, remote_path: str, token: str | None) -> bytes:
    url = f"https://huggingface.co/buckets/{bucket_id}/resolve/{quote(remote_path, safe='/')}"
    headers = {"Range": "bytes=0-7", "Accept-Encoding": "identity"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = Request(url, headers=headers, method="GET")
    try:
        with urlopen(req, timeout=30) as resp:
            return resp.read(8)
    except Exception:
        return b""


def _context_for_path(remote_path: str, live_prefix: str) -> str:
    clean = remote_path.lstrip("/")
    if live_prefix and (clean == live_prefix or clean.startswith(live_prefix + "/")):
        return frt_crypto.CONTEXT_HF_LIVE
    return frt_crypto.CONTEXT_HF_ARCHIVE


def main() -> None:
    p = argparse.ArgumentParser(description="Encrypt all existing plaintext files in HF Bucket with FRTE1")
    p.add_argument("--src-bucket", default="", help="Source bucket ID (defaults to HF_ARCHIVE_BUCKET_ID / HF_LIVE_BUCKET_ID)")
    p.add_argument("--dst-bucket", default="", help="Destination bucket ID (defaults to --src-bucket for in-place)")
    p.add_argument("--prefix", default="", help="Optional path prefix filter")
    p.add_argument("--worker-id", type=int, default=0)
    p.add_argument("--num-workers", type=int, default=1)
    p.add_argument("--verify-readback", action="store_true", help="Download and decrypt after upload to verify SHA-256")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    if args.num_workers < 1 or not (0 <= args.worker_id < args.num_workers):
        raise ValueError("Invalid worker-id / num-workers")

    cfg = hf_storage.load_storage_config(ROOT)
    src_bucket = args.src_bucket.strip() or hf_storage.archive_bucket_id(cfg)
    dst_bucket = args.dst_bucket.strip() or src_bucket
    live_pref = hf_storage.live_prefix(cfg)
    token = os.environ.get("HF_TOKEN")
    if not token:
        raise ValueError("Missing HF_TOKEN")
    # Fail fast if FRT_DATA_KEY is missing or invalid before touching any remote object.
    frt_crypto.encrypt_bytes(b"key-check", context=frt_crypto.CONTEXT_HF_LIVE)

    from huggingface_hub import HfApi
    api = HfApi(token=token)
    if dst_bucket != src_bucket and not args.dry_run:
        api.create_bucket(dst_bucket, exist_ok=True)

    all_files = sorted(
        (getattr(item, "path", ""), int(getattr(item, "size", 0) or 0))
        for item in api.list_bucket_tree(src_bucket, prefix=args.prefix or None, recursive=True)
        if getattr(item, "type", None) == "file" and getattr(item, "path", "")
    )
    my_files = [
        item for idx, item in enumerate(all_files)
        if idx % args.num_workers == args.worker_id
    ]

    dst_existing: set[str] = set()
    if dst_bucket != src_bucket:
        dst_existing = {
            getattr(item, "path", "")
            for item in api.list_bucket_tree(dst_bucket, prefix=args.prefix or None, recursive=True)
            if getattr(item, "type", None) == "file"
        }

    encrypted_count = 0
    skipped_count = 0
    total_bytes = 0

    with tempfile.TemporaryDirectory(prefix=f"frt-reenc-w{args.worker_id}-") as tmpdir:
        tmp = Path(tmpdir)
        for remote_path, size in my_files:
            ctx = _context_for_path(remote_path, live_pref)
            # Fast check: already encrypted in destination?
            if dst_bucket == src_bucket:
                if frt_crypto.is_encrypted_header(_probe_magic(src_bucket, remote_path, token)):
                    skipped_count += 1
                    continue
            elif remote_path in dst_existing:
                if frt_crypto.is_encrypted_header(_probe_magic(dst_bucket, remote_path, token)):
                    skipped_count += 1
                    continue

            if args.dry_run:
                print(f"[dry-run] would encrypt ({ctx}) {remote_path} ({size:,} B)", flush=True)
                encrypted_count += 1
                total_bytes += size
                continue

            raw_local = tmp / "src.bin"
            enc_local = tmp / "dst.frte"
            raw_local.unlink(missing_ok=True)
            enc_local.unlink(missing_ok=True)

            api.download_bucket_files(src_bucket, files=[(remote_path, raw_local)], raise_on_missing_files=True)
            if frt_crypto.is_encrypted_file(raw_local):
                if dst_bucket == src_bucket:
                    skipped_count += 1
                    raw_local.unlink(missing_ok=True)
                    continue
                # Already encrypted in src; copy ciphertext straight to dst.
                api.batch_bucket_files(dst_bucket, add=[(raw_local, remote_path)])
                skipped_count += 1
                raw_local.unlink(missing_ok=True)
                continue

            plain_sha = _sha256_file(raw_local) if args.verify_readback else None
            frt_crypto.encrypt_file(raw_local, enc_local, context=ctx)
            raw_local.unlink(missing_ok=True)

            api.batch_bucket_files(dst_bucket, add=[(enc_local, remote_path)])
            enc_size = enc_local.stat().st_size
            enc_local.unlink(missing_ok=True)

            if args.verify_readback:
                chk_enc = tmp / "chk.frte"
                chk_dec = tmp / "chk.dec"
                chk_enc.unlink(missing_ok=True)
                chk_dec.unlink(missing_ok=True)
                api.download_bucket_files(dst_bucket, files=[(remote_path, chk_enc)], raise_on_missing_files=True)
                frt_crypto.decrypt_file(chk_enc, chk_dec, context=ctx)
                if _sha256_file(chk_dec) != plain_sha:
                    raise RuntimeError(f"Re-encryption readback mismatch for {remote_path}")
                chk_enc.unlink(missing_ok=True)
                chk_dec.unlink(missing_ok=True)

            encrypted_count += 1
            total_bytes += enc_size
            if encrypted_count % 25 == 0 or enc_size >= 50 * 1024 * 1024:
                print(
                    f"[w{args.worker_id}] encrypted {encrypted_count} files ({total_bytes / 1048576:,.1f} MiB), skipped {skipped_count}",
                    flush=True,
                )

    summary = {
        "worker_id": args.worker_id,
        "num_workers": args.num_workers,
        "assigned": len(my_files),
        "encrypted": encrypted_count,
        "skipped": skipped_count,
        "encrypted_bytes": total_bytes,
        "dry_run": args.dry_run,
    }
    print("FRT_REENCRYPT_SUMMARY=" + json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
