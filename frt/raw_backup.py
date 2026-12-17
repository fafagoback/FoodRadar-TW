"""Pack original HTTP bodies unused by FRT's DB and Feed readers."""
from collections import defaultdict
from contextlib import ExitStack
import hashlib
import io
import json
import tarfile

import zstandard as zstd

from fr_db.raw_store_input import evidence_paths
from raw_io import digest_file, safe_name


def response_digest(checks):
    return hashlib.sha256(json.dumps(
        checks, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()


def verify_backup(api, repo, batch, receipt):
    path = f"Raw/{batch}/backup.tar.zst"
    if receipt["path"] != path:
        raise ValueError("Unexpected Raw backup path")
    entries = api.get_paths_info(repo, [path], repo_type="dataset", expand=True)
    if len(entries) != 1 or entries[0].size != receipt["bytes"]:
        raise ValueError("Missing Raw backup or incorrect HF size")
    lfs = entries[0].lfs
    remote_sha = lfs.get("sha256") if isinstance(lfs, dict) else getattr(lfs, "sha256", None)
    if remote_sha is None:
        local = api.hf_hub_download(repo, path, repo_type="dataset")
        remote_sha = digest_file(local)
    if remote_sha != receipt["sha256"]:
        raise ValueError("HF Raw backup SHA256 mismatch")


def split_capture(frames_path, index_path, stores, checks, batch, existing=None):
    """Keep indexed DB/Feed frames and put the remaining bodies in one lossless TAR."""
    required = {name for name in checks if name.startswith("feed/")}
    for store in stores:
        if store.get("success") is True:
            required.update(evidence_paths(store))
    if not required.issubset(checks):
        raise ValueError("Missing operational Raw responses")
    backup_count = len(checks) - len(required)
    if not backup_count:
        if existing is not None:
            raise ValueError("Previously archived Raw responses are missing")
        return None

    active = {name: sha for name, sha in checks.items() if name in required}
    descriptor = {
        "path": f"Raw/{batch}/backup.tar.zst",
        "responses": backup_count,
        "source_response_sha256": response_digest(checks),
    }
    if existing is not None and any(existing.get(k) != v for k, v in descriptor.items()):
        raise ValueError("Original Raw backup inventory changed")

    original_bytes = frames_path.stat().st_size
    original_index_bytes = index_path.stat().st_size
    backup_path = frames_path.with_name("backup.tar.zst")
    active_path = frames_path.with_suffix(".active")
    next_index = index_path.with_suffix(".active")
    dec = zstd.ZstdDecompressor()
    index = json.loads(dec.decompress(index_path.read_bytes()))
    by_frame = defaultdict(list)
    for entries in [*index["stores"].values(), index["non_db_responses"]]:
        for name, entry in entries.items():
            by_frame[tuple(entry[:2])].append((entries, name, entry))

    encoder = zstd.ZstdCompressor(level=15, write_checksum=True)
    try:
        with ExitStack() as stack:
            source = stack.enter_context(frames_path.open("rb"))
            out = stack.enter_context(active_path.open("xb"))
            archive = None
            if existing is None:
                backup_file = stack.enter_context(backup_path.open("xb"))
                params = zstd.ZstdCompressionParameters.from_level(
                    22, window_log=26, enable_ldm=True, write_checksum=True
                )
                stream = stack.enter_context(
                    zstd.ZstdCompressor(compression_params=params).stream_writer(backup_file)
                )
                archive = stack.enter_context(tarfile.open(fileobj=stream, mode="w|"))

            seen = set()
            for (offset, size), members in sorted(by_frame.items()):
                if offset != source.tell() or size <= 0:
                    raise ValueError("Missing, overlapping or out-of-order Raw frame")
                frame = source.read(size)
                if len(frame) != size:
                    raise ValueError("Truncated Original Raw frame")
                for _, name, entry in members:
                    if name in seen or checks.get(name) != entry[4]:
                        raise ValueError("Raw response index differs from original checksums")
                    seen.add(name)

                if all(name in required for _, name, _ in members):
                    for _, _, entry in members:
                        entry[0] = out.tell()
                    out.write(frame)
                    continue

                payload = dec.decompress(frame) if archive is not None or any(
                    name in required for _, name, _ in members
                ) else b""
                kept = bytearray()
                live_entries = []
                for group, name, entry in sorted(members, key=lambda item: (item[2][2], item[2][3])):
                    _, _, start, length, sha = entry
                    if archive is not None or name in required:
                        body = payload[start:start + length]
                        if len(body) != length or hashlib.sha256(body).hexdigest() != sha:
                            raise ValueError("Raw backup member checksum mismatch: " + name)
                    if name in required:
                        entry[2] = len(kept)
                        kept.extend(body)
                        live_entries.append(entry)
                    else:
                        del group[name]
                        if archive is not None:
                            member = tarfile.TarInfo(safe_name(name))
                            member.size = length
                            archive.addfile(member, io.BytesIO(body))
                if live_entries:
                    encoded = encoder.compress(kept)
                    for entry in live_entries:
                        entry[:2] = [out.tell(), len(encoded)]
                    out.write(encoded)

            if seen != checks.keys() or source.read(1):
                raise ValueError("Raw backup did not account for the entire source")

        if existing is None:
            descriptor.update(bytes=backup_path.stat().st_size, sha256=digest_file(backup_path))
        else:
            descriptor = existing
        data = json.dumps(index, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        next_index.write_bytes(zstd.ZstdCompressor(level=12).compress(data))
        active_bytes = active_path.stat().st_size
        saved = (original_bytes + original_index_bytes - active_bytes
                 - next_index.stat().st_size - descriptor["bytes"])
        if existing is None and saved <= 0:
            backup_path.unlink()
            print(f"FRT_RAW_BACKUP expected_savings_bytes={saved} using_original_layout=true", flush=True)
            return None
        active_path.replace(frames_path)
        next_index.replace(index_path)
    except BaseException:
        backup_path.unlink(missing_ok=True)
        raise
    finally:
        active_path.unlink(missing_ok=True)
        next_index.unlink(missing_ok=True)

    print(f"FRT_RAW_BACKUP responses={backup_count} original_frames_bytes={original_bytes} "
          f"active_bytes={active_bytes} backup_bytes={descriptor['bytes']} saved_bytes={saved}",
          flush=True)
    return backup_path, descriptor, active
