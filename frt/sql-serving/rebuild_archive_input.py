"""One-pass compact-archive routing for the isolated four-job State rebuild.

Only the producer reads HF. Verified compacted bodies are independently framed
once and routed by the canonical manifest task, not by legacy archive shard.
"""
from __future__ import annotations

import bisect
from contextlib import ExitStack, contextmanager
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import struct
import tempfile
import time

import zstandard as zstd
import hf_bucket_archive as archive
from raw_store_input import manifest_tasks, evidence_paths
from pipeline import raw_manifest_should_replay


def write_json_zst(path, value):
    with Path(path).open("wb") as raw, zstd.ZstdCompressor(level=3).stream_writer(raw) as stream:
        with io.TextIOWrapper(stream, encoding="utf-8") as text:
            json.dump(value, text, ensure_ascii=False, separators=(",", ":"))


def read_json_zst(path):
    with Path(path).open("rb") as raw, zstd.ZstdDecompressor().stream_reader(raw) as stream:
        with io.TextIOWrapper(stream, encoding="utf-8") as text:
            return json.load(text)


def source_groups(batches, ledger):
    """Merge overlapping source intervals; each compact archive is opened once."""
    selected = set(batches)
    by_batch = {}
    entries = {}
    for key, entry in sorted((ledger.get("archives") or {}).items()):
        if entry.get("verified") is not True or not entry.get("manifest_sha256"):
            continue
        for batch in selected.intersection(entry.get("batches") or []):
            if batch in by_batch:
                raise ValueError(f"RAW batch has multiple verified compact archives: {batch}")
            by_batch[batch] = key
            entries[key] = {"prefix": entry["prefix"], "manifest_sha256": entry["manifest_sha256"]}
    last = {key: max(i for i, b in enumerate(batches) if by_batch.get(b) == key) for key in entries}
    groups = []
    i = 0
    while i < len(batches):
        end = i
        cursor = i
        while cursor <= end:
            key = by_batch.get(batches[cursor])
            if key is not None:
                end = max(end, last[key])
            cursor += 1
        current = batches[i:end + 1]
        archives = {}
        for batch in current:
            if batch in by_batch:
                key = by_batch[batch]
                archives.setdefault(key, {**entries[key], "batches": []})["batches"].append(batch)
        groups.append({"batches": current, "archives": list(archives.values()),
                       "raw": [b for b in current if b not in by_batch]})
        i = end + 1
    return groups


def archive_manifests(top, batches, download, root):
    """Read a verified manifest bundle once, or each legacy manifest once."""
    records = {row["batch_id"]: row for row in top["batches"]}
    wanted = set(batches)
    if not wanted <= records.keys():
        raise ValueError("Archive manifest lacks a planned RAW batch")
    bundle = top.get("manifest_bundle")
    bundled = {b for b in wanted if bundle and not records[b].get("manifest_member")}
    if bundled:
        bp = download(bundle["bundle_filename"], root / "manifests.zst", bundle["bundle_sha256"])
        ip = download(bundle["index_filename"], root / "manifest-index.zst", bundle["index_sha256"])
        index = read_json_zst(ip)
        if index["format"] != archive.MANIFEST_BUNDLE_FORMAT or index["bundle_sha256"] != bundle["bundle_sha256"]:
            raise ValueError("Wrong manifest bundle identity")
        seen = set()
        with bp.open("rb") as raw, zstd.ZstdDecompressor().stream_reader(raw) as reader:
            for record in index["records"]:
                batch = record["batch_id"]
                size, = struct.unpack("<I", archive._read_exact(reader, 4))
                if size != record["manifest_bytes"]:
                    raise ValueError("Manifest bundle length mismatch")
                if batch in bundled:
                    plain = archive._read_exact(reader, size)
                    if (hashlib.sha256(plain).hexdigest() != record["manifest_sha256"]
                            or record["manifest_sha256"] != records[batch]["manifest_sha256"]
                            or batch in seen):
                        raise ValueError("Manifest bundle checksum or duplicate batch")
                    seen.add(batch)
                    yield batch, json.loads(plain), record["manifest_sha256"]
                else:
                    while size:
                        block = archive._read_exact(reader, min(size, 1024 * 1024))
                        size -= len(block)
            if reader.read(1) or seen != bundled:
                raise ValueError("Incomplete manifest bundle")
        bp.unlink()
        ip.unlink()
    for batch in sorted(wanted - bundled):
        rec = records[batch]
        mp = download(rec["manifest_member"], root / "manifest.zst", rec["manifest_stored_sha256"])
        plain = archive.zstd_decompress_bytes(mp.read_bytes())
        mp.unlink()
        if hashlib.sha256(plain).hexdigest() != rec["manifest_sha256"]:
            raise ValueError("Manifest checksum mismatch")
        yield batch, json.loads(plain), rec["manifest_sha256"]


def route_archive(api, bucket, source, root, worker_dirs, owner, plan, group_number, source_number, deliver, *, fetch=None):
    """One download and one decompression per physical compacted shard.

    SQLite tracks the complete manifest inventory on disk; a shared evidence
    path is routed to every canonical store worker that actually references it.
    """
    prefix = source["prefix"]
    if fetch is None:
        top = archive._load_remote_archive_manifest(api, bucket, prefix, source["manifest_sha256"], root)
    else:
        top_path = fetch("manifest.json.zst", root / "top.json.zst", source["manifest_sha256"])
        top = read_json_zst(top_path)
        top_path.unlink()
    batches = source["batches"]
    parts = {w: [] for w in worker_dirs}
    def download(name, dest, sha):
        if fetch is not None:
            return fetch(name, dest, sha)
        return archive._download_verified_bucket_file(api, bucket, prefix + name, dest, sha)

    with sqlite3.connect(root / "inventory.sqlite") as db:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        db.execute("CREATE TABLE expected(batch TEXT, name TEXT, sha TEXT, mask INTEGER, seen INTEGER DEFAULT 0, PRIMARY KEY(batch,name)) WITHOUT ROWID")
        db.execute("CREATE TEMP TABLE shard(batch TEXT, name TEXT, sha TEXT, PRIMARY KEY(batch,name)) WITHOUT ROWID")
        for batch, manifest, checksum in archive_manifests(top, batches, download, root):
            if manifest.get("batch_id") != batch:
                raise ValueError("Archive manifest batch mismatch")
            summary = {"manifest_sha256": checksum}
            masks = {}
            partitions = {w: {} for w in worker_dirs}
            if raw_manifest_should_replay(manifest, f"Raw/{batch}/manifest.json", "Raw"):
                if manifest["format"] != "foodradar-immutable-http-body-v2":
                    raise ValueError("Unsupported historical RAW format")
                tasks, _ = manifest_tasks(manifest)
                summary.update(scoped=bool(manifest.get("crawl_scope")), global_roster=len(tasks),
                               discovery_started_at=manifest.get("discovery_started_at"))
                for sid, task in tasks.items():
                    w = owner(sid)
                    names = sorted({name for row in task["captures"] for name in evidence_paths(row)})
                    for name in names:
                        masks[name] = masks.get(name, 0) | (1 << w)
                    task["batch_id"] = batch
                    task["responses"] = names
                    if w in partitions:
                        partitions[w][sid] = task
            else:
                if batch in plan["expected"] or batch == plan["through"]:
                    raise ValueError("Published/target batch is not replayable")
                summary["skipped"] = True
            responses = manifest["responses"]
            if not masks.keys() <= responses.keys():
                raise ValueError("Required evidence absent from original manifest")
            db.executemany("INSERT INTO expected(batch,name,sha,mask) VALUES (?,?,?,?)",
                           ((batch, name, sha, masks.get(name, 0)) for name, sha in responses.items()))
            db.commit()
            for w, folder in worker_dirs.items():
                write_json_zst(folder / f"{batch}.json.zst", {**summary, "tasks": partitions[w]})
            print(f"archive group={group_number} manifest={batch} responses={len(responses)}", flush=True)
            del manifest, masks, partitions, responses

        target_mask = sum(1 << w for w in worker_dirs)
        for shard in top["shards"]:
            started = time.monotonic()
            shard_id = int(shard["shard_id"])
            meta_path = download(shard["meta_filename"], root / "shard-meta.zst", shard["meta_sha256"])
            meta = read_json_zst(meta_path)
            meta_path.unlink()
            if meta["shard_id"] != shard_id:
                raise ValueError("Wrong archive shard identity")
            mapping = meta["batch_mappings"]
            db.execute("DELETE FROM shard")
            db.executemany("INSERT INTO shard VALUES (?,?,?)",
                           ((b, n, h) for b in batches for n, h in mapping.get(b, {}).items()))
            bad = db.execute("""SELECT s.batch,s.name FROM shard s LEFT JOIN expected e
                ON e.batch=s.batch AND e.name=s.name WHERE e.name IS NULL OR e.sha!=s.sha OR e.seen!=0 LIMIT 1""").fetchone()
            if bad:
                raise ValueError(f"Archive inventory mismatch or duplicate: {bad}")
            requested = {w: {} for w in worker_dirs}
            masks_by_sha = {}
            for batch, name, sha, mask in db.execute("""SELECT s.batch,s.name,s.sha,e.mask FROM shard s
                JOIN expected e ON e.batch=s.batch AND e.name=s.name"""):
                if fetch is None or mask & target_mask:
                    masks_by_sha[sha] = masks_by_sha.get(sha, 0) | (mask & target_mask)
                for w in worker_dirs:
                    if mask & (1 << w):
                        requested[w].setdefault(batch, {})[name] = sha
            db.execute("UPDATE expected SET seen=1 WHERE (batch,name) IN (SELECT batch,name FROM shard)")
            db.commit()
            if not masks_by_sha:
                continue
            part = f"{source_number}-{shard_id}"
            pack_path = download(shard["pack_filename"], root / "archive-pack.zst", shard["pack_sha256"])
            actual = {w: {} for w in worker_dirs}
            part_dirs = {}
            compressor = zstd.ZstdCompressor(level=1)
            with ExitStack() as stack:
                packs = {}
                for w, batch_maps in requested.items():
                    if not batch_maps:
                        continue
                    folder = worker_dirs[w] / "parts" / part
                    folder.mkdir(parents=True)
                    part_dirs[w] = folder
                    packs[w] = stack.enter_context((folder / "frames.zst").open("wb"))
                reader = stack.enter_context(zstd.ZstdDecompressor().stream_reader(stack.enter_context(pack_path.open("rb"))))
                seen = set()
                for sha, expected_len in meta["unique_bodies"]:
                    size, = struct.unpack("<I", archive._read_exact(reader, 4))
                    if size != expected_len:
                        raise ValueError("Corrupt compact archive body length")
                    if sha not in masks_by_sha:
                        while size:
                            n = min(size, 1024 * 1024)
                            archive._read_exact(reader, n)
                            size -= n
                        continue
                    if sha in seen:
                        raise ValueError("Duplicate unique archive body")
                    body = archive._read_exact(reader, size)
                    if hashlib.sha256(body).hexdigest() != sha:
                        raise ValueError("Archive body SHA-256 mismatch")
                    seen.add(sha)
                    mask = masks_by_sha[sha]
                    if mask:
                        frame = compressor.compress(body)
                        for w, out in packs.items():
                            if mask & (1 << w):
                                actual[w][sha] = [out.tell(), len(frame), 0, size, sha]
                                out.write(frame)
                if reader.read(1) or seen != masks_by_sha.keys():
                    raise ValueError("Archive response body coverage mismatch")
            pack_path.unlink()
            for w, folder in part_dirs.items():
                index = {b: {name: actual[w][sha] for name, sha in names.items()}
                         for b, names in requested[w].items()}
                write_json_zst(folder / "index.json.zst", index)
                parts[w].append(part)
                deliver(group_number, w, part, folder)
            print(f"archive group={group_number} source={source_number} shard={shard_id} routed once elapsed={time.monotonic()-started:.2f}s", flush=True)
            del meta, mapping, requested, actual, masks_by_sha
        missing = db.execute("SELECT batch,name FROM expected WHERE seen=0 LIMIT 1").fetchone()
        if missing:
            raise ValueError(f"Archive incomplete: {missing}")
    db.close()
    (root / "inventory.sqlite").unlink()
    return parts


class VirtualPack:
    """Read a logical offsets space without concatenating multi-GB part files."""
    def __init__(self):
        self.parts = []
        self.starts = []
        self.size = 0

    def append(self, path):
        size = path.stat().st_size
        if not size:
            raise ValueError("Unexpected empty evidence part")
        base = self.size
        self.starts.append(base)
        self.parts.append((path, size))
        self.size += size
        return base

    @contextmanager
    def ranges(self):
        with ExitStack() as stack:
            handles = [stack.enter_context(path.open("rb")) for path, _ in self.parts]
            def read(offset, size):
                i = bisect.bisect_right(self.starts, offset) - 1
                if i < 0 or size <= 0 or offset - self.starts[i] + size > self.parts[i][1]:
                    raise ValueError("Invalid virtual evidence range")
                handles[i].seek(offset - self.starts[i])
                return handles[i].read(size)
            yield read


def load_group(folder, parts):
    pack = VirtualPack()
    maps = {}
    for part in parts:
        directory = folder / "parts" / part
        base = pack.append(directory / "frames.zst")
        for batch, frames in read_json_zst(directory / "index.json.zst").items():
            batch_map = maps.setdefault(batch, {})
            for name, frame in frames.items():
                if name in batch_map:
                    raise ValueError("Duplicate routed evidence path")
                batch_map[name] = [base + frame[0], *frame[1:]]
    return pack, maps


def archive_batch(folder, batch, maps):
    summary = read_json_zst(folder / f"{batch}.json.zst")
    lookup = maps.pop(batch, {})
    for task in summary["tasks"].values():
        task["responses"] = {name: lookup[name] for name in task["responses"]}
    return summary

