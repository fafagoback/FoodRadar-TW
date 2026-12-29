"""Isolated, manual-only historical State replay. No task pool or website release."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import shutil
import subprocess
import time
import sys
import tempfile
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "src/fr_db"), str(ROOT / "scripts")]
import zstandard as zstd
from huggingface_hub import HfApi
import hf_storage
import hf_bucket_archive as archive
import frt_crypto
from artifact_vault import download_and_unpack, pack_paths
import rebuild_archive_input as archive_input
import rebuild_shared_input as shared_input
from hf_index import digest, read_index as read_raw_index
from raw_store_input import manifest_tasks, evidence_paths, decode_store_task
from pipeline import raw_manifest_should_replay
from db_store_result import compute_store
from frt_entity_retention import retain_shop
from state_pack import FORMAT, encode_shop, read_index, load_shop
from price_retention import TW, retention_cutoff
from price_observation import price_observation_valid, menu_catalog_valid
from release_policy import require_failure_budget

WORKERS = 4
BATCH = re.compile(r"\d{14}")
FILES = ("manifest.json", "capture.index.json.zst", "capture.frames.zst")
PLAN = Path("rebuild-plan.json")


def dump(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def owner(sid):
    return archive.deterministic_shard_id(sid, WORKERS)


def target_bucket(cfg, *, attempt=None):
    target = os.environ.get("REBUILD_BUCKET", "").strip()
    if not target or target.lower() == "auto":
        owner = hf_storage.live_bucket_id(cfg).split("/", 1)[0]
        run = os.environ["GITHUB_RUN_ID"]
        attempt = attempt or os.environ["GITHUB_RUN_ATTEMPT"]
        if not run.isdecimal() or not attempt.isdecimal():
            raise ValueError("Invalid rebuild run identity")
        target = f"{owner}/frt-state-rebuild-{run}-{attempt}"
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", target):
        raise ValueError("Provide a new public HF Bucket ID (owner/name)")
    if target.lower() in {hf_storage.live_bucket_id(cfg).lower(),
                          hf_storage.archive_bucket_id(cfg).lower()}:
        raise ValueError("Refusing to write to the production or archive Bucket")
    return target


def make_plan():
    cfg = hf_storage.load_storage_config()
    api = HfApi(token=os.environ["HF_TOKEN"])
    target = target_bucket(cfg)
    receipt = hf_storage.read_json(api, "State/current/receipt.json", cfg=cfg) or {}
    through = os.environ.get("REBUILD_THROUGH", "").strip() or receipt.get("batch_id", "")
    start = os.environ.get("REBUILD_FROM", "").strip()
    if not BATCH.fullmatch(through) or (start and (not BATCH.fullmatch(start) or start > through)):
        raise ValueError("Invalid batch range; provide a 14-digit Taiwan-time cutoff")
    datetime.strptime(through, "%Y%m%d%H%M%S")
    if start:
        datetime.strptime(start, "%Y%m%d%H%M%S")
    live = hf_storage.live_bucket_id(cfg)
    prefix = hf_storage.bucket_key("Raw/", cfg)
    # Use the API directly: list_tree_sizes silently returns an empty dict on some failures.
    paths = {hf_storage.strip_bucket_key(x.path, cfg)
             for x in api.list_bucket_tree(live, prefix=prefix, recursive=True)
             if getattr(x, "type", None) == "file"}
    live_batches = {p.split("/")[1] for p in paths if p and re.fullmatch(r"Raw/\d{14}/manifest\.json", p)}
    live_batches = {b for b in live_batches if all(f"Raw/{b}/{f}" in paths for f in FILES)}
    ledger = archive.read_bucket_ledger(api, hf_storage.archive_bucket_id(cfg))
    archived = archive.verified_archived_batches(ledger)
    selected = sorted(b for b in live_batches | archived if (not start or b >= start) and b <= through)
    expected = {b for b in archive.extract_proven_batches(receipt) if (not start or b >= start) and b <= through}
    missing = expected - set(selected)
    if missing:
        raise ValueError("Published State lists RAW batches absent from both sources: " + ",".join(sorted(missing)))
    if not selected or selected[-1] != through:
        raise ValueError("Requested cutoff is not available as RAW")
    # A full replay uses every available batch, not an arbitrary last N batches.
    plan = {"format": "frt-isolated-rebuild-v1", "batches": selected, "expected": sorted(expected),
            "live": sorted(live_batches), "archived": sorted(archived), "from": start,
            "through": through, "target": target, "workers": WORKERS,
            "reference_batch": receipt.get("batch_id"), "run_id": os.environ["GITHUB_RUN_ID"],
            "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"], "source_commit": os.environ["GITHUB_SHA"]}
    plan["worker_assignment"] = {"algorithm": archive.DETERMINISTIC_SHARD_SCHEME, "workers": WORKERS}
    plan["groups"] = archive_input.source_groups(selected, ledger)
    dump(PLAN, plan)
    print(f"RAW: {len(selected)} batches, {selected[0]} through {through}; production receipt only used as inventory")


def restore_batch(api, cfg, plan, batch, path):
    """Restore a batch locally. Only reads the source Buckets."""
    source = "live"
    if batch in plan["live"]:
        try:
            print(f"batch={batch} downloading live RAW", flush=True)
            for name in FILES:
                hf_storage.download_file(api, f"Raw/{batch}/{name}", dest=path / name, cfg=cfg, force_refresh=True)
        except Exception:
            if batch not in plan["archived"]:
                raise
            source = "archive"
            for name in FILES:
                (path / name).unlink(missing_ok=True)
    else:
        source = "archive"
    if source == "archive":
        print(f"batch={batch} restoring archive", flush=True)
        archive.cmd_restore(SimpleNamespace(bucket_id=hf_storage.archive_bucket_id(cfg), out=str(path),
                                           local_archive_dir=None, batch=batch, rebuild_raw=True))
    return read_restored_batch(plan, batch, path, source=source)


def read_restored_batch(plan, batch, path, *, source="live"):
    """Validate the original RAW index and resolve evidence without repartitioning."""
    manifest = read(path / "manifest.json")
    if manifest.get("batch_id") != batch:
        raise ValueError("Wrong restored RAW batch")
    if not raw_manifest_should_replay(manifest, f"Raw/{batch}/manifest.json", "Raw"):
        return manifest, None
    if manifest["format"] != "foodradar-immutable-http-body-v2":
        raise ValueError("This rebuild requires framed v2 RAW; cannot silently skip older evidence")
    if source == "live":
        if digest(path / FILES[1]) != manifest["index_sha256"] or digest(path / FILES[2]) != manifest["frames_sha256"]:
            raise ValueError("Live RAW checksum mismatch")
    with (path / FILES[1]).open("rb") as stream:
        index = read_raw_index(stream)
    if index["batch_id"] != batch:
        raise ValueError("Restored RAW index identifies another batch")
    tasks, _ = manifest_tasks(manifest)
    if set(tasks) != set(index["stores"]):
        raise ValueError("Restored store roster differs from original manifest")
    indexed = {}
    for group in [*index["stores"].values(), index["non_db_responses"]]:
        for name, frame in group.items():
            if name in indexed or len(frame) != 5:
                raise ValueError("Invalid restored RAW member")
            indexed[name] = frame
    if {name: frame[4] for name, frame in indexed.items()} != manifest["responses"]:
        raise ValueError("Restored RAW member hashes differ from original manifest")
    for sid, task in tasks.items():
        names = {name for capture in task["captures"] for name in evidence_paths(capture)}
        task["batch_id"] = batch
        # Evidence paths may be indexed under another canonical store or in
        # non_db_responses (e.g. archived aliases). The global inventory above
        # has already proved uniqueness and matched every manifest SHA.
        task["responses"] = {name: indexed[name] for name in sorted(names)}
    return manifest, tasks


def read_frame(sid, row):
    if row is None:
        return None
    _, sha, frame = row
    return load_shop(sid, {sid: [0, len(frame), sha]}, lambda a, n: frame[a:a+n])


def apply_one(sid, batch, doc, excluded, old_row, last_full):
    """Same per-store calculator as daily DB workers, without production State or Supabase."""
    old = read_frame(sid, old_row)
    # Only the prior batch timestamp and whether a prior batch exists affect this
    # calculator. Price observations themselves are preserved in the shop frame.
    previous = old_row[0] if old_row else last_full
    return compute_store(sid, [(batch, doc, excluded)], prior_shop=old,
                         prior_metadata={"latest_batch": previous} if previous else None,
                         prior_batches=[(previous, datetime.strptime(previous, "%Y%m%d%H%M%S").replace(tzinfo=TW).isoformat(), 0, 0, 0, 0)] if previous else ())


def send_artifact(name, folder):
    """Encrypt the existing compressed members; wait for the upload receipt."""
    upload_root = Path(os.environ["FRT_ARTIFACT_UPLOAD_ROOT"])
    with tempfile.TemporaryDirectory(prefix="frt-upload-", dir=upload_root) as tmp:
        started = time.monotonic()
        payload = pack_paths([str(folder)], Path(tmp))
        shared_input.log("打包及加密", started, artifact=name, bytes=payload.stat().st_size)
        print("FRT_ARTIFACT_READY " + json.dumps({"name": name, "path": str(payload)}), flush=True)
        started = time.monotonic()
        if sys.stdin.readline().strip() != "OK":
            raise RuntimeError("Artifact upload was not acknowledged")
        shared_input.log("Artifact上傳", started, artifact=name, bytes=payload.stat().st_size)


def publish_shared():
    plan = read(PLAN)
    cfg = hf_storage.load_storage_config()
    api = HfApi(token=os.environ["HF_TOKEN"])
    bucket = hf_storage.archive_bucket_id(cfg)

    def fetch_archive(path, dest, sha):
        # Original compacted archive, already content-deduplicated and compressed.
        return archive._bucket_download_decrypted(api, bucket, path, dest)

    def fetch_live(batch, name, dest):
        return hf_storage.download_file(api, f"Raw/{batch}/{name}", dest=dest,
                                        cfg=cfg, force_refresh=True)

    shared_input.publish_inputs(plan, digest(PLAN), fetch_archive, fetch_live, send_artifact)


def worker_batches(plan, worker):
    # All four workers use the same input volumes; no worker accesses HF.
    with tempfile.TemporaryDirectory(prefix="state-shared-cache-") as cache:
        reader = shared_input.SharedReader(cache, plan, digest(PLAN), download_and_unpack)
        for number, group in enumerate(plan["groups"]):
            started = time.monotonic()
            with tempfile.TemporaryDirectory(prefix="state-replay-") as td:
                root = Path(td)
                folder = root / "owned"
                folder.mkdir()
                parts = []
                for i, source in enumerate(group["archives"]):
                    source_root = root / f"archive-{i}"
                    source_root.mkdir()
                    def fetch(name, dest, sha):
                        return reader.get(shared_input.archive_key(number, i, name), dest, sha)
                    received = archive_input.route_archive(
                        None, None, source, source_root, {worker: folder}, owner, plan, number, i,
                        lambda *args: None, fetch=fetch)
                    parts.extend(received[worker])
                    shutil.rmtree(source_root)
                if group["archives"]:
                    pack, maps = archive_input.load_group(folder, parts)
                shared_input.log("店家資料準備", started, worker=worker, group=number+1,
                                 total_groups=len(plan["groups"]), owned_parts=len(parts))
                for batch in group["batches"]:
                    if batch in group["raw"]:
                        with tempfile.TemporaryDirectory(prefix="state-live-") as raw:
                            path = Path(raw)
                            for name in FILES:
                                reader.get(shared_input.raw_key(batch, name), path / name)
                            manifest, tasks = read_restored_batch(plan, batch, path)
                            summary = {"manifest_sha256": digest(path / FILES[0])}
                            if tasks is None:
                                if batch in plan["expected"] or batch == plan["through"]:
                                    raise ValueError("Published/target batch is not replayable")
                                yield batch, {**summary, "skipped": True}, None
                                continue
                            summary.update(scoped=bool(manifest.get("crawl_scope")),
                                           global_roster=len(tasks),
                                           discovery_started_at=manifest.get("discovery_started_at"),
                                           tasks={sid: task for sid, task in tasks.items() if owner(sid) == worker})
                            yield batch, summary, path / FILES[2]
                    else:
                        yield batch, archive_input.archive_batch(folder, batch, maps), pack
                if group["archives"] and maps:
                    raise ValueError("Unexpected archive batches remained after replay")


@contextmanager
def evidence_ranges(source):
    if isinstance(source, archive_input.VirtualPack):
        with source.ranges() as ranges:
            yield ranges
    else:
        with source.open("rb") as pack:
            def ranges(offset, size):
                pack.seek(offset)
                return pack.read(size)
            yield ranges


def work(worker):
    plan = read(PLAN)
    if worker not in range(WORKERS) or plan["run_id"] != os.environ["GITHUB_RUN_ID"]:
        raise ValueError("Wrong rebuild worker or run")
    output = Path(f"rebuild-worker-{worker}")
    output.mkdir(exist_ok=False)
    database = output / "working.sqlite"
    db = sqlite3.connect(database)
    db.execute("CREATE TABLE shops (sid TEXT PRIMARY KEY, last_batch TEXT, sha TEXT, frame BLOB)")
    last_full = None
    summaries = {}
    # Intermediate frames are not published; final frames retain the original level 9.
    compressor = zstd.ZstdCompressor(level=1)
    batches = worker_batches(plan, worker)
    for batch, summary, pack_path in batches:
        started = time.monotonic()
        if summary.get("skipped"):
            summaries[batch] = summary
            continue
        owned = summary.pop("tasks")
        if any(owner(sid) != worker for sid in owned):
            raise ValueError("RAW shard contains a store assigned to another worker")
        scoped = summary["scoped"]
        print(f"worker={worker} batch={batch} replaying {len(owned)} of {summary['global_roster']} stores",
              flush=True)
        ids = set(owned)
        if not scoped:
            ids.update(sid for sid, in db.execute("SELECT sid FROM shops"))
        counts = Counter()
        with evidence_ranges(pack_path) as ranges:
            for sid in sorted(ids):
                task = owned.get(sid)
                doc, excluded = (decode_store_task(task, ranges) if task else (None, False))
                if task is not None:
                    if doc is None and not excluded:
                        raise ValueError("RAW store is neither observed nor quarantined")
                    counts.update({"_task": 1, "_observed": int(doc is not None), "_excluded": int(excluded),
                                   "_valid": int(bool(doc and price_observation_valid(doc,batch))),
                                   "_menu": int(bool(doc and menu_catalog_valid(doc,batch))),
                                   "_banner": int(bool(doc and str(doc.get("closedMessage") or "").strip()))})
                if scoped and excluded:
                    continue
                old_row = db.execute("SELECT last_batch,sha,frame FROM shops WHERE sid=?", (sid,)).fetchone()
                result = apply_one(sid, batch, doc, excluded, old_row, last_full)
                counts.update(result["counts"][batch])
                shop = result["shop"]
                if shop is not None:
                    raw, frame = encode_shop(sid, shop, compressor)
                    db.execute("INSERT OR REPLACE INTO shops VALUES (?,?,?,?)",
                               (sid, batch, hashlib.sha256(raw).hexdigest(), frame))
                elif old_row is not None:
                    db.execute("DELETE FROM shops WHERE sid=?", (sid,))
        db.commit()
        if not scoped:
            last_full = batch
        summaries[batch] = {**summary, "roster": len(owned), "counts": dict(counts)}
        shared_input.log("State重建", started, worker=worker, batch=batch, observed=counts["_observed"], excluded=counts["_excluded"])
    if list(summaries) != plan["batches"]:
        raise ValueError("Incomplete or out-of-order worker replay")
    started = time.monotonic()
    compressor = zstd.ZstdCompressor(level=9)
    pack_path = output / "stores.pack.zst"
    index = {}
    stats = Counter()
    # Retain the same 60 days relative to replay cutoff, not wall time of a historical experiment.
    now = datetime.strptime(plan["through"], "%Y%m%d%H%M%S").replace(tzinfo=TW)
    with pack_path.open("wb") as out:
        for sid, last, sha, frame in db.execute("SELECT sid,last_batch,sha,frame FROM shops ORDER BY sid"):
            shop, report = retain_shop(read_frame(sid, (last, sha, frame)), now)
            stats["retired_observations"] += report["removed_observations"]
            if shop is None:
                continue
            raw, compressed = encode_shop(sid, shop, compressor)
            index[sid] = [out.tell(), len(compressed), hashlib.sha256(raw).hexdigest()]
            out.write(compressed)
            stats.update(stores=1, products=len(shop[1]), observations=len(shop[2]))
    db.close()
    (output / "working.sqlite").unlink()
    (output / "stores.index.json.zst").write_bytes(zstd.ZstdCompressor(level=12).compress(
        json.dumps({"format": FORMAT, "stores": index}, separators=(",", ":")).encode()))
    dump(output / "report.json", {"plan_sha256": digest(PLAN), "worker": worker, "batches": summaries,
                                  "stats": dict(stats), "pack_sha256": digest(pack_path),
                                  "index_sha256": digest(output / "stores.index.json.zst")})
    shared_input.log("State輸出壓縮", started, worker=worker, stores=len(index), bytes=pack_path.stat().st_size)


def publish_verified(api, bucket, path, local):
    """Never use hf_storage's production env-driven destination for rebuild writes."""
    with tempfile.TemporaryDirectory(prefix="state-publish-") as td:
        temp = Path(td)
        cipher, check, plain = temp / "upload.frte", temp / "check.frte", temp / "check"
        frt_crypto.encrypt_file(local, cipher, context=frt_crypto.CONTEXT_HF_LIVE)
        api.batch_bucket_files(bucket, add=[(cipher, path)])
        api.download_bucket_files(bucket, files=[(path, check)], raise_on_missing_files=True)
        if digest(cipher) != digest(check):
            raise ValueError("Rebuild upload ciphertext checksum differs")
        frt_crypto.decrypt_file(check, plain, context=frt_crypto.CONTEXT_HF_LIVE)
        if digest(local) != digest(plain):
            raise ValueError("Rebuild upload plaintext checksum differs")
    return {"path": path, "sha256": digest(local), "bytes": local.stat().st_size}


def merge():
    plan = read(PLAN)
    cfg = hf_storage.load_storage_config()
    target = target_bucket(cfg, attempt=plan["run_attempt"])
    if target != plan["target"]:
        raise ValueError("Wrong target in merge")
    reports = []
    output = Path("rebuild-result")
    output.mkdir(exist_ok=False)
    all_index = {}
    stats = Counter()
    pack_path = output / "stores.pack.zst"
    with pack_path.open("wb") as out:
        for worker in range(WORKERS):
            folder = Path(f"rebuild-worker-{worker}")
            report = read(folder / "report.json")
            idx, pack = folder / "stores.index.json.zst", folder / "stores.pack.zst"
            if (report["worker"] != worker or report["plan_sha256"] != digest(PLAN)
                    or digest(pack) != report["pack_sha256"] or digest(idx) != report["index_sha256"]):
                raise ValueError("Rebuild worker provenance or checksum mismatch")
            index = read_index(idx.read_bytes())
            cursor = 0
            with pack.open("rb") as src:
                for sid, (offset, size, sha) in sorted(index.items(), key=lambda item: item[1][0]):
                    if owner(sid) != worker or sid in all_index or offset != cursor or size <= 0:
                        raise ValueError("Wrong or duplicate shop shard, or noncontiguous frame")
                    frame = src.read(size)
                    if len(frame) != size:
                        raise ValueError("Truncated worker state")
                    shop = load_shop(sid, {sid: [0, size, sha]}, lambda a, n: frame[a:a+n])
                    products = {p["product_uuid"] for p in shop[1]}
                    if len(products) != len(shop[1]) or any(p["store_uuid"] != sid for p in shop[1]):
                        raise ValueError("Invalid rebuilt product identities")
                    if any(q[1] != sid or q[2] not in products for q in shop[2]):
                        raise ValueError("Invalid rebuilt historical price identities")
                    all_index[sid] = [out.tell(), size, sha]
                    out.write(frame)
                    cursor += size
                    stats.update(stores=1, products=len(shop[1]), observations=len(shop[2]))
                if src.read(1):
                    raise ValueError("Unexpected extra worker state")
            reports.append(report)
    if not all_index:
        raise ValueError("Refusing an empty rebuilt State")
    batches, skipped = [], []
    last_meta = {}
    for batch in plan["batches"]:
        rows = [r["batches"][batch] for r in reports]
        if len({r["manifest_sha256"] for r in rows}) != 1 or len({bool(r.get("skipped")) for r in rows}) != 1:
            raise ValueError("Workers replayed different RAW manifests")
        if rows[0].get("skipped"):
            skipped.append(batch)
            continue
        counts = Counter()
        for row in rows:
            counts.update(row["counts"])
        total = sum(row["roster"] for row in rows)
        if ({row["global_roster"] for row in rows} != {total}
                or counts["_task"] != total or counts["_observed"] + counts["_excluded"] != total):
            raise ValueError("Incomplete rebuild roster")
        require_failure_budget(counts["_excluded"], total)
        if not counts["_observed"] or (counts["_observed"] >= 50 and counts["_menu"] == 0):
            raise ValueError("Unusable verified menu batch")
        if (counts["_observed"] >= 100 and 9 <= int(batch[8:10]) <= 22
                and counts["_valid"] * 20 < counts["_observed"] and counts["_banner"] * 10 >= counts["_observed"] * 9
                and counts["_menu"] * 10 < counts["_observed"]):
            raise ValueError("Suspected broken delivery-location capture")
        when = datetime.strptime(batch, "%Y%m%d%H%M%S").replace(tzinfo=TW).isoformat()
        batches.append([batch, when, counts["stores"], counts["products"], counts["fallback_stores"], counts["fallback_products"]])
        last_meta = rows[0]
    if not batches or batches[-1][0] != plan["through"]:
        raise ValueError("Replay did not reach requested cutoff")
    idx = output / "stores.index.json.zst"
    idx.write_bytes(zstd.ZstdCompressor(level=12).compress(
        json.dumps({"format": FORMAT, "stores": all_index}, separators=(",", ":")).encode()))
    report_path = output / "report.json"
    dump(report_path, {"plan": plan, "stats": dict(stats), "skipped_unreplayable": skipped,
                       "workers": reports})
    api = HfApi(token=os.environ["HF_TOKEN"])
    # Require a new Bucket to keep each rebuild isolated.
    api.create_bucket(target, private=False, exist_ok=False)
    prefix = f"live/State/versions/{plan['through']}/{plan['run_id']}"
    entries = {key: publish_verified(api, target, prefix + "/" + path.name, path)
               for key, path in (("pack", pack_path), ("index", idx))}
    # State receipt paths follow the standard live-prefix-relative convention.
    for entry in entries.values():
        entry["path"] = entry["path"].removeprefix("live/")
    publish_verified(api, target, "rebuild/report.json", report_path)
    cutoff = datetime.strptime(plan["through"], "%Y%m%d%H%M%S").replace(tzinfo=TW)
    metadata = {"latest_batch": plan["through"], "raw_source": "Raw/", "raw_snapshot_count": str(len(batches)),
                "history_retention_days": "60", "price_history_retention_days": "60",
                "price_history_cutoff": retention_cutoff(cutoff)}
    if last_meta.get("scoped"):
        metadata["scoped"] = "1"
    if last_meta.get("discovery_started_at"):
        metadata["discovery_started_at"] = last_meta["discovery_started_at"]
    receipt = output / "receipt.json"
    dump(receipt, {"format": "frt-incremental-state-v1", "batch_id": plan["through"],
                   "source_run_id": plan["run_id"], "metadata": metadata, "batches": batches,
                   "source_batches": [b[0] for b in batches], "state": entries, "retention_days": 60})
    # Only after all immutable files are read-back verified is the isolated computed pointer written.
    publish_verified(api, target, "live/State/computed/receipt.json", receipt)
    print(f"Isolated State rebuilt: {stats}; no production State or website changed")


def wait_for_workers():
    plan = read(PLAN)
    run_id = plan["run_id"]
    repo = os.environ["GITHUB_REPOSITORY"]
    pending = {1, 2}
    deadline = time.monotonic() + 90 * 60
    while pending:
        for worker in sorted(pending):
            name = f"rebuild-worker-{worker}"
            result = subprocess.run(["gh", "api", f"repos/{repo}/actions/runs/{run_id}/artifacts?name={name}"],
                                    check=True, capture_output=True, text=True, timeout=60)
            artifacts = json.loads(result.stdout)["artifacts"]
            if any(a["name"] == name and not a["expired"] for a in artifacts):
                download_and_unpack(run_id, name, Path(name), timeout=1800)
                pending.remove(worker)
        if pending:
            job_result = subprocess.run(["gh", "api", f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100"],
                                        check=True, capture_output=True, text=True, timeout=60)
            jobs = json.loads(job_result.stdout)["jobs"]
            for worker in pending:
                if any(j["name"].startswith(f"工作機 {worker}｜") and j["status"] == "completed"
                       and j["conclusion"] != "success" for j in jobs):
                    raise RuntimeError(f"Replay worker {worker} failed")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Workers did not upload final artifacts: {sorted(pending)}")
            print(f"Waiting for final State artifacts: {sorted(pending)}", flush=True)
            time.sleep(30)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["plan", "produce", "worker", "merge", "wait-for-workers"])
    parser.add_argument("--worker", type=int)
    args = parser.parse_args()
    if args.action == "plan":
        make_plan()
    elif args.action == "produce":
        publish_shared()
    elif args.action == "worker":
        work(args.worker)
    elif args.action == "wait-for-workers":
        wait_for_workers()
    else:
        merge()


