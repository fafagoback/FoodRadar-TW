"""Bounded, shared transport of original HF files for historical State replay.

Each source file is transferred from HF once, without decoding/recompressing
the compact archive. A single inventory describes the common input; physical
Artifacts are bounded volumes so GitHub runners need not hold all history.
"""
from pathlib import Path, PurePosixPath
import hashlib
import json
import shutil
import tempfile
import time

import zstandard as zstd

INDEX = Path("rebuild-shared-index.json")
TARGET_BYTES = 1536 * 1024 * 1024


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def log(phase, start, **fields):
    detail = " ".join(f"{k}={v}" for k, v in fields.items())
    print(f"[{phase}] {detail} elapsed={time.monotonic()-start:.2f}s", flush=True)


def member_name(name):
    p = PurePosixPath(name)
    if not name or p.name != name or name in (".", "..") or "\\" in name:
        raise ValueError("Unsafe source filename")
    return name


def archive_key(group, source, name):
    return f"archive/{group}/{source}/{member_name(name)}"


def raw_key(batch, name):
    return f"raw/{batch}/{member_name(name)}"


def read_top(path):
    with Path(path).open("rb") as raw, zstd.ZstdDecompressor().stream_reader(raw) as f:
        return json.load(f)


def archive_members(top, selected):
    """Exactly the files consumed by archive_manifests and route_archive."""
    records = {rec["batch_id"]: rec for rec in top["batches"]}
    if not set(selected) <= records.keys():
        raise ValueError("Archive manifest lacks requested batch")
    files = {}
    def add(name, sha):
        name = member_name(name)
        if name in files and files[name] != sha:
            raise ValueError("Conflicting source file hashes")
        files[name] = sha
    bundle = top.get("manifest_bundle")
    if bundle and any(not records[b].get("manifest_member") for b in selected):
        add(bundle["bundle_filename"], bundle["bundle_sha256"])
        add(bundle["index_filename"], bundle["index_sha256"])
    for batch in selected:
        rec = records[batch]
        if rec.get("manifest_member") or not bundle:
            add(rec["manifest_member"], rec["manifest_stored_sha256"])
    # Keep metadata and packs in separate sequences, so workers can skip
    # packs with no owned evidence without pulling a pack merely for metadata.
    for shard in top["shards"]:
        add(shard["meta_filename"], shard["meta_sha256"])
    for shard in top["shards"]:
        add(shard["pack_filename"], shard["pack_sha256"])
    return files


class SharedWriter:
    def __init__(self, root, plan, plan_sha, upload, target_bytes=TARGET_BYTES):
        self.root = Path(root)
        self.plan = plan
        self.plan_sha = plan_sha
        self.upload = upload
        self.limit = target_bytes
        self.seq = 0
        self.pending = {}
        self.records = {}
        self.bytes = 0
        self.root.mkdir(parents=True, exist_ok=True)

    def append(self, key, fetch, expected_sha=None, role="meta"):
        if key in self.records or key in self.pending:
            raise ValueError(f"Duplicate input: {key}")
        name = f"member-{len(self.records)+len(self.pending)}"
        file = self.root / name
        start = time.monotonic()
        fetch(file)
        size = file.stat().st_size
        log("HF下載及解密", start, file=key, bytes=size)
        start = time.monotonic()
        sha = digest(file)
        if expected_sha and sha != expected_sha:
            raise ValueError(f"Input checksum mismatch: {key}")
        log("來源驗證", start, file=key, bytes=size)
        self.pending[key] = {"member": name, "sha256": sha, "bytes": size, "role": role}
        self.bytes += size
        return file

    def flush(self):
        if not self.pending:
            return
        name = f"rebuild-shared-{self.plan['run_attempt']}-{self.seq:04d}"
        self.upload(name, self.root)
        for key, rec in self.pending.items():
            self.records[key] = {**rec, "artifact": name}
            (self.root / rec["member"]).unlink()
        self.seq += 1
        self.pending.clear()
        self.bytes = 0

    def maybe_flush(self):
        if self.bytes >= self.limit:
            self.flush()

    def finish(self):
        self.flush()
        return {"format": "frt-shared-input-v1", "plan_sha256": self.plan_sha,
                "files": self.records, "volumes": self.seq}


def publish_inputs(plan, plan_sha, fetch_archive, fetch_live, upload, *, index=INDEX):
    """Fetch each original compressed source once. No per-worker RAW copies."""
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="frt-shared-input-") as tmp:
        writer = SharedWriter(Path(tmp), plan, plan_sha, upload)
        for g, group in enumerate(plan["groups"]):
            for s, source in enumerate(group["archives"]):
                prefix = source["prefix"]
                def add(name, sha, role="meta"):
                    key = archive_key(g, s, name)
                    return writer.append(key, lambda dest: fetch_archive(prefix+name, dest, sha), sha, role)
                top = read_top(add("manifest.json.zst", source["manifest_sha256"]))
                writer.maybe_flush()
                members = archive_members(top, source["batches"])
                packs = {shard["pack_filename"] for shard in top["shards"]}
                for name, sha in members.items():
                    # Don't mix large pack volumes with universally needed metadata.
                    if name in packs and writer.pending and not all(
                            key.rsplit("/", 1)[-1] in packs for key in writer.pending):
                        writer.flush()
                    add(name, sha, "data" if name in packs else "meta")
                    writer.maybe_flush()
                writer.flush()
            for batch in group["raw"]:
                for name in ("manifest.json", "capture.index.json.zst", "capture.frames.zst"):
                    writer.append(raw_key(batch, name),
                                  lambda dest, n=name: fetch_live(batch, n, dest), role="data")
                    writer.maybe_flush()
                writer.flush()
        inventory = writer.finish()
    Path(index).write_text(json.dumps(inventory, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    log("共用資料準備完成", start, volumes=inventory["volumes"],
        files=len(inventory["files"]), bytes=sum(x["bytes"] for x in inventory["files"].values()))
    return inventory


class SharedReader:
    """Download on demand; cache at most one metadata and one data volume."""
    def __init__(self, root, plan, plan_sha, download, *, index=INDEX):
        self.root = Path(root)
        self.plan = plan
        self.download = download
        inventory = json.loads(Path(index).read_text(encoding="utf-8"))
        if inventory["format"] != "frt-shared-input-v1" or inventory["plan_sha256"] != plan_sha:
            raise ValueError("Wrong shared input inventory")
        self.files = inventory["files"]
        self.current = {}
        self.root.mkdir(parents=True, exist_ok=True)

    def get(self, key, dest, expected_sha=None):
        item = self.files[key]
        name = item["artifact"]
        if not name.startswith(f"rebuild-shared-{self.plan['run_attempt']}-"):
            raise ValueError("Wrong source artifact attempt")
        role = item["role"]
        if role not in ("meta", "data"):
            raise ValueError("Invalid shared volume role")
        cache = self.root / role
        if name != self.current.get(role):
            shutil.rmtree(cache, ignore_errors=True)
            cache.mkdir()
            start = time.monotonic()
            self.download(self.plan["run_id"], name, cache, timeout=1800)
            log("Artifact下載及解密", start, artifact=name)
            self.current[role] = name
        src = cache / member_name(item["member"])
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src.stat().st_size != item["bytes"] or digest(src) != item["sha256"]:
            raise ValueError(f"Shared input corrupted: {key}")
        if expected_sha and expected_sha != item["sha256"]:
            raise ValueError(f"Shared source checksum mismatch: {key}")
        # The replay reads each source exactly once. Moving avoids a duplicate
        # multi-GB file on the same filesystem.
        shutil.move(str(src), str(dest))
        return dest
