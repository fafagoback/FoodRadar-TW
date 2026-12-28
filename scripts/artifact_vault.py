"""Encrypt/decrypt GitHub Actions artifact directories into a single FRTE1 bundle."""
from __future__ import annotations

import argparse
import io
import os
from pathlib import Path
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

import frt_crypto

BUNDLE_FILENAME = "payload.frte"


def pack_paths(inputs: list[str], output_dir: Path, *, master_key: str | bytes | None = None) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    out_file = output_dir / BUNDLE_FILENAME
    existing: list[Path] = []
    for raw in inputs:
        for line in raw.splitlines():
            item = line.strip()
            if not item:
                continue
            p = Path(item)
            if p.exists():
                existing.append(p.resolve())

    resolved_items: list[tuple[Path, str]] = []
    if len(existing) == 1:
        only = existing[0]
        if only.is_dir():
            for child in sorted(only.rglob("*")):
                if child.is_symlink():
                    raise ValueError(f"Blocked symlink in artifact: {child}")
                if child.is_file():
                    resolved_items.append((child, child.relative_to(only).as_posix()))
        else:
            resolved_items.append((only, only.name))
    elif len(existing) > 1:
        parents = [p if p.is_dir() else p.parent for p in existing]
        common = Path(os.path.commonpath([str(x) for x in parents]))
        for p in existing:
            if p.is_dir():
                for child in sorted(p.rglob("*")):
                    if child.is_symlink():
                        raise ValueError(f"Blocked symlink in artifact: {child}")
                    if child.is_file():
                        resolved_items.append((child, child.relative_to(common).as_posix()))
            else:
                resolved_items.append((p, p.relative_to(common).as_posix()))

    with tempfile.NamedTemporaryFile(prefix="frt-vault-", suffix=".tar", delete=False) as tf:
        tmp_tar = Path(tf.name)
    try:
        with tarfile.open(tmp_tar, "w") as tar:
            for src, arcname in resolved_items:
                tar.add(src, arcname=arcname, recursive=False)
        frt_crypto.encrypt_file(
            tmp_tar,
            out_file,
            context=frt_crypto.CONTEXT_ARTIFACT,
            master_key=master_key,
        )
    finally:
        tmp_tar.unlink(missing_ok=True)
    return out_file


def _safe_extract_tar(tar: tarfile.TarFile, dest: Path) -> None:
    dest_resolved = dest.resolve()
    for member in tar.getmembers():
        target = (dest_resolved / member.name).resolve()
        if target != dest_resolved and dest_resolved not in target.parents:
            raise ValueError(f"Blocked unsafe archive path: {member.name}")
        if member.issym() or member.islnk():
            raise ValueError(f"Blocked symlink in artifact archive: {member.name}")
    tar.extractall(dest_resolved, filter="data")


def _unpack_one_bundle(
    src: Path,
    dest_dir: Path,
    *,
    master_key: str | bytes | None = None,
    strip_single_prefix: bool = False,
) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix="frt-unvault-", suffix=".tar", delete=False) as tf:
        tmp_tar = Path(tf.name)
    try:
        frt_crypto.decrypt_file(
            src,
            tmp_tar,
            context=frt_crypto.CONTEXT_ARTIFACT,
            master_key=master_key,
        )
        with tarfile.open(tmp_tar, "r") as tar:
            if strip_single_prefix:
                members = tar.getmembers()
                top_dirs = {m.name.split("/", 1)[0] for m in members if m.name}
                if len(top_dirs) == 1:
                    prefix = next(iter(top_dirs)) + "/"
                    for m in members:
                        if m.name == prefix[:-1]:
                            continue
                        if m.name.startswith(prefix):
                            m.name = m.name[len(prefix) :]
                            if m.name:
                                _extract_one(tar, m, dest_dir)
                    return dest_dir
            _safe_extract_tar(tar, dest_dir)
    finally:
        tmp_tar.unlink(missing_ok=True)
    return dest_dir


def unpack_bundle(
    bundle_or_dir: Path,
    dest_dir: Path,
    *,
    master_key: str | bytes | None = None,
    strip_single_prefix: bool = False,
    merge_multiple: bool = False,
) -> Path:
    p = Path(bundle_or_dir)
    if p.is_file():
        return _unpack_one_bundle(p, dest_dir, master_key=master_key, strip_single_prefix=strip_single_prefix)
    direct = p / BUNDLE_FILENAME
    if direct.is_file():
        return _unpack_one_bundle(direct, dest_dir, master_key=master_key, strip_single_prefix=strip_single_prefix)
    nested = sorted(child / BUNDLE_FILENAME for child in p.iterdir() if child.is_dir() and (child / BUNDLE_FILENAME).is_file())
    if nested:
        for bundle in nested:
            sub_dest = dest_dir if merge_multiple else (dest_dir / bundle.parent.name)
            _unpack_one_bundle(bundle, sub_dest, master_key=master_key, strip_single_prefix=strip_single_prefix)
        return dest_dir
    files = [child for child in p.rglob("*") if child.is_file() or child.is_symlink()]
    if files:
        decrypt_dir(p, dest_dir, master_key=master_key)
        return dest_dir
    raise FileNotFoundError(f"Encrypted artifact bundle not found: {direct}")


def _extract_one(tar: tarfile.TarFile, member: tarfile.TarInfo, dest: Path) -> None:
    dest_resolved = dest.resolve()
    target = (dest_resolved / member.name).resolve()
    if target != dest_resolved and dest_resolved not in target.parents:
        raise ValueError(f"Blocked unsafe archive path: {member.name}")
    if member.issym() or member.islnk():
        raise ValueError(f"Blocked symlink in artifact archive: {member.name}")
    tar.extract(member, dest_resolved)


def encrypt_dir(src_dir: Path, dst_dir: Path, *, master_key: str | bytes | None = None) -> int:
    src_root = src_dir.resolve()
    dst_root = dst_dir.resolve()
    dst_root.mkdir(parents=True, exist_ok=True)
    count = 0
    for p in sorted(src_root.rglob("*")):
        if p.is_symlink():
            raise ValueError(f"Symlink not allowed in artifact: {p}")
        if not p.is_file():
            continue
        rel = p.relative_to(src_root)
        out = dst_root / rel
        frt_crypto.encrypt_file(p, out, context=frt_crypto.CONTEXT_ARTIFACT, master_key=master_key)
        count += 1
    return count


def decrypt_dir(src_dir: Path, dst_dir: Path, *, master_key: str | bytes | None = None) -> int:
    src_root = src_dir.resolve()
    dst_root = dst_dir.resolve()
    dst_root.mkdir(parents=True, exist_ok=True)
    direct = src_root / BUNDLE_FILENAME
    top_entries = [p for p in src_root.iterdir()]
    if direct.is_file() and len(top_entries) == 1:
        _unpack_one_bundle(direct, dst_root, master_key=master_key)
        return sum(1 for p in dst_root.rglob("*") if p.is_file())
    count = 0
    for p in sorted(src_root.rglob("*")):
        if p.is_symlink():
            raise ValueError(f"Symlink not allowed in artifact: {p}")
        if not p.is_file():
            continue
        rel = p.relative_to(src_root)
        out = dst_root / rel
        frt_crypto.decrypt_file(p, out, context=frt_crypto.CONTEXT_ARTIFACT, master_key=master_key)
        count += 1
    return count


def download_and_unpack(
    run_id: str,
    name_or_pattern: str,
    dest_dir: Path,
    *,
    repo: str | None = None,
    pattern: bool = False,
    merge_multiple: bool = False,
    strip_single_prefix: bool = False,
    timeout: int = 180,
    master_key: str | bytes | None = None,
) -> Path:
    import subprocess

    repo_name = repo or os.environ["GITHUB_REPOSITORY"]
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="frt-gh-dl-") as tmp:
        cmd = [
            "gh",
            "run",
            "download",
            str(run_id),
            "--repo",
            repo_name,
            "--pattern" if pattern else "--name",
            name_or_pattern,
            "--dir",
            tmp,
        ]
        subprocess.run(cmd, check=True, timeout=timeout)
        return unpack_bundle(
            Path(tmp),
            dest,
            master_key=master_key,
            strip_single_prefix=strip_single_prefix,
            merge_multiple=merge_multiple,
        )


def main() -> None:
    p = argparse.ArgumentParser(description="Pack/unpack encrypted GitHub Actions artifacts")
    sub = p.add_subparsers(dest="cmd", required=True)

    s_pack = sub.add_parser("pack")
    s_pack.add_argument("--out-dir", type=Path, required=True)
    s_pack.add_argument("--path", action="append", default=[], dest="paths")

    s_unpack = sub.add_parser("unpack")
    s_unpack.add_argument("--in", dest="src", type=Path, required=True)
    s_unpack.add_argument("--dest", type=Path, required=True)
    s_unpack.add_argument("--strip-single-prefix", action="store_true")
    s_unpack.add_argument("--merge-multiple", action="store_true")

    s_enc = sub.add_parser("encrypt-dir")
    s_enc.add_argument("--src", type=Path, required=True)
    s_enc.add_argument("--dst", type=Path, required=True)

    s_dec = sub.add_parser("decrypt-dir")
    s_dec.add_argument("--src", type=Path, required=True)
    s_dec.add_argument("--dst", type=Path, required=True)

    args = p.parse_args()
    if args.cmd == "pack":
        out = pack_paths(args.paths, args.out_dir)
        print(f"ARTIFACT_VAULT_PACKED={out} ({out.stat().st_size} bytes)", flush=True)
    elif args.cmd == "unpack":
        unpack_bundle(
            args.src,
            args.dest,
            strip_single_prefix=args.strip_single_prefix,
            merge_multiple=args.merge_multiple,
        )
        print(f"ARTIFACT_VAULT_UNPACKED={args.dest}", flush=True)
    elif args.cmd == "encrypt-dir":
        n = encrypt_dir(args.src, args.dst)
        print(f"ARTIFACT_VAULT_ENCRYPTED_DIR={args.dst} ({n} files)", flush=True)
    elif args.cmd == "decrypt-dir":
        n = decrypt_dir(args.src, args.dst)
        print(f"ARTIFACT_VAULT_DECRYPTED_DIR={args.dst} ({n} files)", flush=True)


if __name__ == "__main__":
    main()
