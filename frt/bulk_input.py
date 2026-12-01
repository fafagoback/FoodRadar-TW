"""Plan and stage one complete verified input package per DB worker.

Every Raw archive is downloaded once per batch and routed to fifteen
temporary worker partitions. Workers read only their local, verified files.
"""
from __future__ import annotations
import argparse
import contextlib
import hashlib
import heapq
import io
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "frt")]
import zstandard as zstd
from huggingface_hub import hf_hub_download
from hf_index import digest, read_index
from raw_store_input import route_archive
from state_pack import read_index as read_state_index

WORKERS = tuple(range(1, 16))


def roster_digest(ids):
    values = sorted(ids)
    return {"stores": len(values), "sha256": hashlib.sha256(
        json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()}


def balance(weights):
    """Largest first, deterministic least-loaded worker; never split a store."""
    queue = [(0, i) for i in WORKERS]
    heapq.heapify(queue)
    assignments = {}
    for sid, cost in sorted(weights.items(), key=lambda row: (-row[1], row[0])):
        load, worker = heapq.heappop(queue)
        assignments[sid] = worker
        heapq.heappush(queue, (load + max(1, int(cost)), worker))
    return assignments, {str(i): load for load, i in queue}


class LocalRange:
    """Thread-safe local positional read; never makes an HTTP request."""
    def __init__(self, path):
        self.fd = os.open(path, os.O_RDONLY)
        self.size = os.fstat(self.fd).st_size

    def __call__(self, offset, size):
        if not isinstance(offset, int) or not isinstance(size, int) or offset < 0 or size <= 0 or offset+size > self.size:
            raise ValueError("Invalid local evidence range")
        body = os.pread(self.fd, size, offset)
        if len(body) != size:
            raise ValueError("Truncated local evidence")
        return body

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __del__(self):
        if getattr(self, "fd", None) is not None:
            self.close()


def write_index(path, value):
    if value.get("format") == "frt-store-state-pack-v1":
        # State reader expects a zstd frame with a known uncompressed content size.
        path.write_bytes(zstd.ZstdCompressor(level=6).compress(
            json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
        return
    with path.open("wb") as output:
        with zstd.ZstdCompressor(level=6).stream_writer(output, closefd=False) as compressed:
            with io.TextIOWrapper(compressed, encoding="utf-8", write_through=True) as stream:
                json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
                stream.flush()


def file_info(path):
    return {"bytes": path.stat().st_size, "sha256": digest(path)}


def check_file(path, info):
    if path.stat().st_size != info["bytes"] or digest(path) != info["sha256"]:
        raise ValueError("Local package checksum mismatch: "+str(path))


def partition(plan, source, target):
    repo, token = plan["repo"], os.environ.get("HF_TOKEN")
    run = plan["source_run_id"]
    if run != os.environ.get("GITHUB_RUN_ID") or source not in plan["source_rosters"]:
        raise ValueError("Partition source/run mismatch")
    assignments = plan["assignments"]
    folders = {i: target / f"{i:02d}" for i in WORKERS}
    for folder in folders.values():
        folder.mkdir(parents=True, exist_ok=False)
    per_worker = {i:{} for i in WORKERS}
    if source == "prior":
        prior = plan["previous"]
        index_file = Path(hf_hub_download(repo, prior["state"]["index"]["path"], repo_type="dataset", token=token))
        pack_file = Path(hf_hub_download(repo, prior["state"]["pack"]["path"], repo_type="dataset", token=token))
        check_file(index_file, prior["state"]["index"])
        check_file(pack_file, prior["state"]["pack"])
        records = read_state_index(index_file.read_bytes())
        with contextlib.ExitStack() as stack:
            readers = stack.enter_context(pack_file.open("rb"))
            outputs = {i:stack.enter_context((folders[i]/"frames.zst").open("wb")) for i in WORKERS}
            for sid, frame in sorted(records.items(), key=lambda row:row[1][0]):
                offset, size, checksum = frame
                worker = assignments[sid]
                readers.seek(offset)
                payload = readers.read(size)
                if offset < 0 or size <= 0 or len(payload) != size:
                    raise ValueError("Truncated prior state")
                out = outputs[worker]
                per_worker[worker][sid] = [out.tell(), size, checksum]
                out.write(payload)
        archive_hash = prior["state"]["pack"]["sha256"]
        for i in WORKERS:
            write_index(folders[i]/"index.zst", {"format":"frt-store-state-pack-v1","stores":per_worker[i]})
    else:
        mf = hf_hub_download(repo, f"Raw/{source}/manifest.json", repo_type="dataset", token=token)
        manifest = json.loads(Path(mf).read_text(encoding="utf-8"))
        archive = f"Raw/{source}/capture.tar.gz"
        if manifest["batch_id"] != source or manifest["archive_path"] != archive:
            raise ValueError("Raw archive identity mismatch")
        raw_file = Path(hf_hub_download(repo, archive, repo_type="dataset", token=token))
        with contextlib.ExitStack() as stack:
            raw = stack.enter_context(raw_file.open("rb"))
            outputs = {i:stack.enter_context((folders[i]/"frames.zst").open("wb")) for i in WORKERS}
            tasks = route_archive(raw, manifest, outputs, assignments)
        for sid, task in tasks.items():
            per_worker[assignments[sid]][sid] = task
        archive_hash = manifest["archive_sha256"]
        for i in WORKERS:
            write_index(folders[i]/"index.zst", {
                "format":"frt-store-evidence-index-v1","batch_id":source,
                "archive_sha256":archive_hash,"stores":per_worker[i]})
    rosters = {}
    for i in WORKERS:
        roster = roster_digest(per_worker[i])
        rosters[str(i)] = roster
        if roster != plan["source_rosters"][source][str(i)]:
            raise ValueError("Partition lost or duplicated source stores")
        folder = folders[i]
        receipt = {"format":"frt-bulk-input-v1","source":source,"source_run":run,
                   "worker":i,"roster":roster,"archive_sha256":archive_hash,
                   "frames":file_info(folder/"frames.zst"),"index":file_info(folder/"index.zst")}
        (folder/"receipt.json").write_text(json.dumps(receipt),encoding="utf-8")
    (target/"receipt.json").write_text(json.dumps({"format":"frt-bulk-partition-v1",
        "source":source,"source_run":run,"rosters":rosters}),encoding="utf-8")
    print("FRT_BULK_PARTITION_COMPLETE="+json.dumps({"source":source,"rosters":rosters}),flush=True)


def package_paths(plan, worker, directory):
    prefix = f"frt-input-part-{worker:02d}-"
    expected = {prefix + source for source in plan["source_rosters"]}
    actual = {p.name for p in directory.iterdir() if p.is_dir()}
    if actual != expected:
        raise ValueError(f"Incomplete worker package: missing={expected-actual}, extra={actual-expected}")
    return {source:directory/(prefix+source) for source in plan["source_rosters"]}


def load_local_inputs(plan, worker, directory):
    paths = package_paths(plan, worker, directory)
    indices, readers = {}, {}
    history_index = history_reader = None
    input_bytes = 0
    for source, folder in paths.items():
        receipt = json.loads((folder/"receipt.json").read_text(encoding="utf-8"))
        if (receipt.get("format") != "frt-bulk-input-v1" or receipt.get("worker") != worker
                or receipt.get("source") != source or receipt.get("source_run") != plan["source_run_id"]
                or receipt.get("roster") != plan["source_rosters"][source][str(worker)]):
            raise ValueError("Local worker input identity mismatch")
        check_file(folder/"index.zst", receipt["index"])
        check_file(folder/"frames.zst", receipt["frames"])
        input_bytes += receipt["frames"]["bytes"] + receipt["index"]["bytes"]
        if source == "prior":
            if receipt["archive_sha256"] != plan["previous"]["state"]["pack"]["sha256"]:
                raise ValueError("Prior state source mismatch")
            history_index = read_state_index((folder/"index.zst").read_bytes())
            history_reader = LocalRange(folder/"frames.zst")
            rows = history_index
        else:
            with (folder/"index.zst").open("rb") as stream:
                raw_index = read_index(stream)
            if raw_index["batch_id"] != source or raw_index["archive_sha256"] != receipt["archive_sha256"]:
                raise ValueError("Raw partition index identity mismatch")
            rows = indices[source] = raw_index["stores"]
            readers[source] = LocalRange(folder/"frames.zst")
        if (roster_digest(rows) != receipt["roster"]
                or any(plan["assignments"].get(sid) != worker for sid in rows)):
            raise ValueError("Worker package contains missing or cross-assigned stores")
    print("FRT_DB_LOCAL_INPUT_READY="+json.dumps({"worker":worker,"sources":len(paths),
          "download_mode":"one_artifact","input_bytes":input_bytes,"remote_reads_during_compute":0}),flush=True)
    return indices, readers, plan.get("previous"), history_index, history_reader


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["partition","check"])
    p.add_argument("--plan", type=Path, default=ROOT/"data/frt-db-plan.json")
    p.add_argument("--batch")
    p.add_argument("--worker", type=int)
    p.add_argument("--directory", type=Path, required=True)
    a = p.parse_args()
    plan = json.loads(a.plan.read_text(encoding="utf-8"))
    if a.action == "partition":
        partition(plan, a.batch, a.directory)
    else:
        package_paths(plan, a.worker, a.directory)
