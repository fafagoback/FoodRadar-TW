"""Unified Hugging Face storage adapter supporting HF Storage Bucket (live/) and legacy HF Dataset.

When config.json sets ``"hf_storage_backend": "bucket"``, all operational paths
(``State/``, ``Workload/``, ``Raw/``, ``Stage/``) are stored under
``<hf_live_prefix>/`` (default ``live/``) inside ``hf_live_bucket_id`` (falling
back to ``hf_archive_bucket_id``).  Because HF Storage Buckets have no Git
commit history, overwriting or deleting operational files immediately reclaims
storage instead of accumulating historical LFS/Xet objects.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
from urllib.parse import quote

import frt_crypto

ROOT = Path(__file__).resolve().parents[1]
_CACHE_DIR = Path(tempfile.gettempdir()) / "frt-hf-bucket-cache"
_IMMUTABLE_RE = re.compile(r"^(State/versions/|Raw/\d{14}/|Stage/db/)")


def load_storage_config(root: Path = ROOT) -> dict[str, Any]:
    cfg = json.loads((root / "config.json").read_text(encoding="utf-8"))
    for env_name, key in (
        ("HF_REPO_ID", "hf_repo_id"),
        ("HF_LIVE_BUCKET_ID", "hf_live_bucket_id"),
        ("HF_ARCHIVE_BUCKET_ID", "hf_archive_bucket_id"),
        ("HF_LIVE_PREFIX", "hf_live_prefix"),
    ):
        val = str(os.environ.get(env_name) or "").strip()
        if val:
            cfg[key] = val
    return cfg


def is_bucket_backend(cfg: dict[str, Any] | None = None) -> bool:
    c = cfg or load_storage_config()
    return str(c.get("hf_storage_backend") or "dataset").strip().lower() == "bucket"


def live_bucket_id(cfg: dict[str, Any] | None = None) -> str:
    c = cfg or load_storage_config()
    bid = str(
        os.environ.get("HF_LIVE_BUCKET_ID")
        or c.get("hf_live_bucket_id")
        or os.environ.get("HF_ARCHIVE_BUCKET_ID")
        or c.get("hf_archive_bucket_id")
        or ""
    ).strip()
    if not bid:
        raise ValueError("Missing HF_LIVE_BUCKET_ID / HF_ARCHIVE_BUCKET_ID secret")
    return bid


def archive_bucket_id(cfg: dict[str, Any] | None = None) -> str:
    c = cfg or load_storage_config()
    bid = str(
        os.environ.get("HF_ARCHIVE_BUCKET_ID")
        or c.get("hf_archive_bucket_id")
        or os.environ.get("HF_LIVE_BUCKET_ID")
        or c.get("hf_live_bucket_id")
        or ""
    ).strip()
    if not bid:
        raise ValueError("Missing HF_ARCHIVE_BUCKET_ID secret")
    return bid


def hf_repo_id(cfg: dict[str, Any] | None = None, *, repo_override: str | None = None) -> str:
    c = cfg or load_storage_config()
    repo = str(repo_override or os.environ.get("HF_REPO_ID") or c.get("hf_repo_id") or "").strip()
    if not repo:
        raise ValueError("Missing HF_REPO_ID secret")
    return repo


def live_prefix(cfg: dict[str, Any] | None = None) -> str:
    c = cfg or load_storage_config()
    return str(os.environ.get("HF_LIVE_PREFIX") or c.get("hf_live_prefix") or "live").strip("/")


def live_target_label(cfg: dict[str, Any] | None = None) -> str:
    c = cfg or load_storage_config()
    if is_bucket_backend(c):
        pref = live_prefix(c)
        return f"bucket:{live_bucket_id(c)}/{pref}" if pref else f"bucket:{live_bucket_id(c)}"
    return hf_repo_id(c)


def bucket_key(rel_path: str, cfg: dict[str, Any] | None = None) -> str:
    clean = str(rel_path).lstrip("/")
    pref = live_prefix(cfg)
    if not pref:
        return clean
    if not clean:
        return pref + "/"
    if clean == pref or clean.startswith(pref + "/"):
        return clean
    return f"{pref}/{clean}"


def strip_bucket_key(remote_path: str, cfg: dict[str, Any] | None = None) -> str | None:
    clean = str(remote_path).lstrip("/")
    pref = live_prefix(cfg)
    if not pref:
        return clean
    prefix_slash = pref + "/"
    if clean.startswith(prefix_slash):
        return clean[len(prefix_slash):]
    return None


def resolve_url(path: str, cfg: dict[str, Any] | None = None, *, repo_override: str | None = None) -> str:
    c = cfg or load_storage_config()
    if is_bucket_backend(c):
        bid = live_bucket_id(c)
        key = bucket_key(path, c)
        return f"https://huggingface.co/buckets/{bid}/resolve/{quote(key, safe='/')}"
    repo = hf_repo_id(c, repo_override=repo_override)
    return f"https://huggingface.co/datasets/{quote(repo, safe='/')}/resolve/main/{quote(str(path).lstrip('/'), safe='/')}"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fp:
        while True:
            chunk = fp.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def verify_target(api, cfg: dict[str, Any] | None = None) -> str:
    c = cfg or load_storage_config()
    if is_bucket_backend(c):
        bid = live_bucket_id(c)
        api.create_bucket(bid, exist_ok=True)
        return live_target_label(c)
    repo = hf_repo_id(c)
    api.repo_info(repo_id=repo, repo_type="dataset")
    return f"{repo}/{c['hf_folder']}"


def head_rev(api, cfg: dict[str, Any] | None = None, *, repo_override: str | None = None) -> str:
    c = cfg or load_storage_config()
    if is_bucket_backend(c):
        return "bucket-live"
    repo = hf_repo_id(c, repo_override=repo_override)
    return api.repo_info(repo_id=repo, repo_type="dataset", revision="main").sha


def get_file_info(api, path: str, *, rev: str | None = None, cfg: dict[str, Any] | None = None, repo_override: str | None = None) -> dict[str, Any] | None:
    c = cfg or load_storage_config()
    clean = str(path).lstrip("/")
    if is_bucket_backend(c):
        bid = live_bucket_id(c)
        key = bucket_key(clean, c)
        parent = key.rsplit("/", 1)[0] + "/" if "/" in key else ""
        try:
            items = list(api.list_bucket_tree(bid, prefix=parent or key, recursive=False))
        except Exception:
            return None
        for item in items:
            if getattr(item, "type", None) == "file" and getattr(item, "path", "") == key:
                return {
                    "path": clean,
                    "size": int(getattr(item, "size", 0) or 0),
                    "sha256": None,
                }
        return None
    repo = hf_repo_id(c, repo_override=repo_override)
    entries = list(api.get_paths_info(repo, [clean], repo_type="dataset", revision=rev, expand=True))
    if len(entries) != 1:
        return None
    entry = entries[0]
    lfs = getattr(entry, "lfs", None)
    sha256 = lfs.get("sha256") if isinstance(lfs, dict) else getattr(lfs, "sha256", None)
    return {
        "path": clean,
        "size": int(getattr(entry, "size", 0) or 0),
        "sha256": sha256,
    }


def file_exists(api, path: str, *, rev: str | None = None, cfg: dict[str, Any] | None = None, repo_override: str | None = None) -> bool:
    c = cfg or load_storage_config()
    clean = str(path).lstrip("/")
    if is_bucket_backend(c):
        return get_file_info(api, clean, cfg=c) is not None
    repo = hf_repo_id(c, repo_override=repo_override)
    return bool(api.file_exists(repo, clean, repo_type="dataset", revision=rev))


def list_tree_sizes(api, prefix: str = "", *, rev: str | None = None, cfg: dict[str, Any] | None = None, repo_override: str | None = None) -> dict[str, int]:
    c = cfg or load_storage_config()
    clean_prefix = str(prefix).lstrip("/")
    if is_bucket_backend(c):
        bid = live_bucket_id(c)
        key_prefix = bucket_key(clean_prefix, c)
        out: dict[str, int] = {}
        try:
            items = list(api.list_bucket_tree(bid, prefix=key_prefix, recursive=True))
        except Exception:
            return out
        for item in items:
            if getattr(item, "type", None) != "file":
                continue
            rel = strip_bucket_key(getattr(item, "path", ""), c)
            if rel is None:
                continue
            if clean_prefix and not rel.startswith(clean_prefix):
                continue
            out[rel] = int(getattr(item, "size", 0) or 0)
        return out
    from huggingface_hub.hf_api import RepoFile
    repo = hf_repo_id(c, repo_override=repo_override)
    tree = api.list_repo_tree(repo, path_in_repo=clean_prefix.rstrip("/") or None, repo_type="dataset", revision=rev, recursive=True)
    out = {}
    for item in tree:
        if isinstance(item, RepoFile) and getattr(item, "path", ""):
            out[item.path] = int(getattr(item, "size", 0) or 0)
    return out


def list_files(api, prefix: str = "", *, rev: str | None = None, cfg: dict[str, Any] | None = None, repo_override: str | None = None) -> list[str]:
    c = cfg or load_storage_config()
    if is_bucket_backend(c):
        return sorted(list_tree_sizes(api, prefix=prefix, cfg=c).keys())
    repo = hf_repo_id(c, repo_override=repo_override)
    files = list(api.list_repo_files(repo, repo_type="dataset", revision=rev))
    clean_prefix = str(prefix).lstrip("/")
    if clean_prefix:
        files = [f for f in files if f.startswith(clean_prefix)]
    return files


def download_file(
    api,
    path: str,
    *,
    dest: Path | None = None,
    rev: str | None = None,
    cfg: dict[str, Any] | None = None,
    repo_override: str | None = None,
    force_refresh: bool = False,
) -> Path:
    c = cfg or load_storage_config()
    clean = str(path).lstrip("/")
    if is_bucket_backend(c):
        bid = live_bucket_id(c)
        key = bucket_key(clean, c)
        immutable = bool(_IMMUTABLE_RE.match(clean))
        if dest is not None:
            target = Path(dest)
            target.parent.mkdir(parents=True, exist_ok=True)
        else:
            digest_key = hashlib.sha256(f"{bid}:{key}".encode("utf-8")).hexdigest()[:24]
            base = Path(clean).name or "blob"
            target = _CACHE_DIR / digest_key / base
            target.parent.mkdir(parents=True, exist_ok=True)
            if immutable and not force_refresh and target.is_file() and target.stat().st_size > 0:
                return target
        # Download ciphertext to temp path, decrypt to a second temp path, then atomically replace target.
        tmp_enc = target.with_name(f".{target.name}.{os.getpid()}.enc.tmp")
        tmp_dec = target.with_name(f".{target.name}.{os.getpid()}.dec.tmp")
        tmp_enc.unlink(missing_ok=True)
        tmp_dec.unlink(missing_ok=True)
        try:
            api.download_bucket_files(bid, files=[(key, tmp_enc)], raise_on_missing_files=True)
            frt_crypto.decrypt_file(tmp_enc, tmp_dec, context=frt_crypto.CONTEXT_HF_LIVE)
            tmp_dec.replace(target)
        except Exception:
            tmp_dec.unlink(missing_ok=True)
            raise
        finally:
            tmp_enc.unlink(missing_ok=True)
        return target
    from huggingface_hub import hf_hub_download
    repo = hf_repo_id(c, repo_override=repo_override)
    enc_path = Path(hf_hub_download(repo, clean, repo_type="dataset", revision=rev, token=getattr(api, "token", None) or os.environ.get("HF_TOKEN")))
    if dest is not None:
        target = Path(dest)
    else:
        digest_key = hashlib.sha256(f"{repo}:{rev or 'main'}:{clean}".encode("utf-8")).hexdigest()[:24]
        target = _CACHE_DIR / "dataset" / digest_key / (Path(clean).name or "blob")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_dec = target.with_name(f".{target.name}.{os.getpid()}.dec.tmp")
    tmp_dec.unlink(missing_ok=True)
    try:
        frt_crypto.decrypt_file(enc_path, tmp_dec, context=frt_crypto.CONTEXT_HF_LIVE)
        tmp_dec.replace(target)
    except Exception:
        tmp_dec.unlink(missing_ok=True)
        raise
    return target


def read_bytes(api, path: str, *, rev: str | None = None, cfg: dict[str, Any] | None = None, repo_override: str | None = None) -> bytes | None:
    c = cfg or load_storage_config()
    if not file_exists(api, path, rev=rev, cfg=c, repo_override=repo_override):
        return None
    p = download_file(api, path, rev=rev, cfg=c, repo_override=repo_override, force_refresh=True)
    return p.read_bytes()


def read_json(api, path: str, *, rev: str | None = None, cfg: dict[str, Any] | None = None, repo_override: str | None = None) -> Any | None:
    raw = read_bytes(api, path, rev=rev, cfg=cfg, repo_override=repo_override)
    if raw is None:
        return None
    return json.loads(raw.decode("utf-8"))


def upload_files(
    api,
    items: list[tuple[Path | str | bytes | io.BytesIO, str]],
    *,
    delete_paths: list[str] | None = None,
    commit_message: str = "FRT storage update",
    parent_commit: str | None = None,
    cfg: dict[str, Any] | None = None,
    repo_override: str | None = None,
) -> None:
    c = cfg or load_storage_config()
    if is_bucket_backend(c):
        bid = live_bucket_id(c)
        deletes = [bucket_key(p, c) for p in (delete_paths or [])]
        with tempfile.TemporaryDirectory(prefix="frt-bucket-up-") as tmpdir:
            tmp = Path(tmpdir)
            adds: list[tuple[Path, str]] = []
            for idx, (src, rel_path) in enumerate(items):
                key = bucket_key(rel_path, c)
                enc_local = tmp / f"blob-{idx}.frte"
                if isinstance(src, (bytes, bytearray)):
                    enc_local.write_bytes(frt_crypto.encrypt_bytes(bytes(src), context=frt_crypto.CONTEXT_HF_LIVE))
                elif isinstance(src, io.BytesIO):
                    enc_local.write_bytes(frt_crypto.encrypt_bytes(src.getvalue(), context=frt_crypto.CONTEXT_HF_LIVE))
                else:
                    frt_crypto.encrypt_file(Path(src), enc_local, context=frt_crypto.CONTEXT_HF_LIVE)
                adds.append((enc_local, key))
            if adds or deletes:
                api.batch_bucket_files(bid, add=adds or None, delete=deletes or None)
        return
    from huggingface_hub import CommitOperationAdd, CommitOperationDelete
    repo = hf_repo_id(c, repo_override=repo_override)
    with tempfile.TemporaryDirectory(prefix="frt-ds-up-") as tmpdir:
        tmp = Path(tmpdir)
        ops = []
        for idx, (src, rel_path) in enumerate(items):
            clean = str(rel_path).lstrip("/")
            enc_local = tmp / f"blob-{idx}.frte"
            if isinstance(src, (bytes, bytearray)):
                enc_local.write_bytes(frt_crypto.encrypt_bytes(bytes(src), context=frt_crypto.CONTEXT_HF_LIVE))
            elif isinstance(src, io.BytesIO):
                enc_local.write_bytes(frt_crypto.encrypt_bytes(src.getvalue(), context=frt_crypto.CONTEXT_HF_LIVE))
            else:
                frt_crypto.encrypt_file(Path(src), enc_local, context=frt_crypto.CONTEXT_HF_LIVE)
            ops.append(CommitOperationAdd(path_in_repo=clean, path_or_fileobj=str(enc_local)))
        for p in (delete_paths or []):
            ops.append(CommitOperationDelete(path_in_repo=str(p).lstrip("/")))
        if ops:
            api.create_commit(
                repo_id=repo,
                repo_type="dataset",
                revision="main",
                parent_commit=parent_commit,
                operations=ops,
                commit_message=commit_message,
            )


def delete_files(
    api,
    paths: list[str],
    *,
    commit_message: str = "FRT storage delete",
    parent_commit: str | None = None,
    cfg: dict[str, Any] | None = None,
    repo_override: str | None = None,
) -> None:
    if not paths:
        return
    c = cfg or load_storage_config()
    if is_bucket_backend(c):
        bid = live_bucket_id(c)
        keys = [bucket_key(p, c) for p in paths]
        for offset in range(0, len(keys), 500):
            api.batch_bucket_files(bid, delete=keys[offset : offset + 500])
        return
    upload_files(
        api,
        [],
        delete_paths=paths,
        commit_message=commit_message,
        parent_commit=parent_commit,
        cfg=c,
        repo_override=repo_override,
    )


def sync_live_from_dataset(
    api,
    *,
    cfg: dict[str, Any] | None = None,
    prefixes: tuple[str, ...] = ("State/", "Workload/", "Raw/"),
    verify_remote_sha: bool = True,
) -> dict[str, Any]:
    """Copy all current live operational files from HF Dataset -> Bucket live/ with SHA-256 verification."""
    from huggingface_hub import hf_hub_download
    from huggingface_hub.hf_api import RepoFile

    c = cfg or load_storage_config()
    repo = hf_repo_id(c)
    bid = live_bucket_id(c)
    api.create_bucket(bid, exist_ok=True)

    rev = api.repo_info(repo_id=repo, repo_type="dataset", revision="main").sha
    tree = [
        item for item in api.list_repo_tree(repo, repo_type="dataset", revision=rev, recursive=True)
        if isinstance(item, RepoFile) and getattr(item, "path", "")
    ]
    selected = sorted(
        (item.path, int(getattr(item, "size", 0) or 0))
        for item in tree
        if any(item.path.startswith(p) for p in prefixes)
    )
    # Copy State/current/receipt.json and State/computed/receipt.json LAST (commit-last semantics).
    pointers = [x for x in selected if x[0] in ("State/current/receipt.json", "State/computed/receipt.json")]
    non_pointers = [x for x in selected if x[0] not in ("State/current/receipt.json", "State/computed/receipt.json")]
    ordered = non_pointers + pointers

    existing_sizes = list_tree_sizes(api, cfg={**c, "hf_storage_backend": "bucket"})
    copied = 0
    skipped = 0
    total_bytes = 0
    with tempfile.TemporaryDirectory(prefix="frt-live-sync-") as tmpdir:
        tmp = Path(tmpdir)
        for rel, size in ordered:
            key = bucket_key(rel, c)
            is_pointer = rel in ("State/current/receipt.json", "State/computed/receipt.json")
            dl = Path(hf_hub_download(repo, rel, repo_type="dataset", revision=rev, token=api.token))
            enc_file = tmp / "upload.frte"
            enc_file.unlink(missing_ok=True)
            if frt_crypto.is_encrypted_file(dl):
                shutil.copyfile(dl, enc_file)
                dec_check = tmp / "plain.bin"
                frt_crypto.decrypt_file(enc_file, dec_check, context=frt_crypto.CONTEXT_HF_LIVE)
                local_sha = _sha256_file(dec_check)
                dec_check.unlink(missing_ok=True)
            else:
                local_sha = _sha256_file(dl)
                frt_crypto.encrypt_file(dl, enc_file, context=frt_crypto.CONTEXT_HF_LIVE)
            enc_size = enc_file.stat().st_size
            if not is_pointer and existing_sizes.get(rel) == enc_size and enc_size > 0:
                skipped += 1
                total_bytes += enc_size
                print(f"[sync] skip existing immutable {rel} ({enc_size:,} B)", flush=True)
                continue
            api.batch_bucket_files(bid, add=[(enc_file, key)])
            if verify_remote_sha:
                check_enc = tmp / "verify.frte"
                check_dec = tmp / "verify.dec"
                check_enc.unlink(missing_ok=True)
                check_dec.unlink(missing_ok=True)
                api.download_bucket_files(bid, files=[(key, check_enc)], raise_on_missing_files=True)
                frt_crypto.decrypt_file(check_enc, check_dec, context=frt_crypto.CONTEXT_HF_LIVE)
                remote_sha = _sha256_file(check_dec)
                check_enc.unlink(missing_ok=True)
                check_dec.unlink(missing_ok=True)
                if remote_sha != local_sha:
                    raise RuntimeError(f"Bucket sync SHA-256 mismatch for {rel}: {remote_sha} != {local_sha}")
            copied += 1
            total_bytes += enc_size
            print(f"[sync] verified encrypted {rel} -> {key} ({enc_size:,} B, sha256={local_sha[:12]}...)", flush=True)

    summary = {
        "dataset_repo": repo,
        "dataset_rev": rev,
        "bucket_id": bid,
        "live_prefix": live_prefix(c),
        "total_files": len(ordered),
        "copied": copied,
        "skipped": skipped,
        "total_bytes": total_bytes,
    }
    print("FRT_LIVE_BUCKET_SYNC=" + json.dumps(summary, ensure_ascii=False), flush=True)
    return summary


def main() -> None:
    p = argparse.ArgumentParser(description="FRT unified HF storage helper")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("verify", help="Verify active storage target")
    s_sync = sub.add_parser("sync-from-dataset", help="Copy Dataset State/Workload/Raw to Bucket live/ with SHA-256 verification")
    s_sync.add_argument("--no-verify-sha", action="store_true")
    args = p.parse_args()

    from huggingface_hub import HfApi
    api = HfApi(token=os.environ.get("HF_TOKEN"))
    if args.cmd == "verify":
        target = verify_target(api)
        print("FRT_HF_TARGET_VERIFIED=" + target, flush=True)
    elif args.cmd == "sync-from-dataset":
        sync_live_from_dataset(api, verify_remote_sha=not args.no_verify_sha)


if __name__ == "__main__":
    main()
