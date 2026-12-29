"""Isolated, manual-only historical State replay. No task pool or website release."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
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
from artifact_vault import download_and_unpack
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
REPLAY_CHUNKS_PER_JOB = 4
MAX_REPLAY_STAGES = 48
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
    # Each producer job restores exactly one batch. Serial matrix scheduling keeps
    # the HF download concurrency at one while avoiding a single six-hour job.
    plan["chunks"] = [[batch] for batch in selected]
    stages = replay_stage_count(plan)
    if stages > MAX_REPLAY_STAGES:
        raise ValueError("Replay exceeds supported stage count; specify a smaller date range")
    dump(PLAN, plan)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print("chunks=" + json.dumps(list(range(len(plan["chunks"]))), separators=(",", ":")), file=output)
            print(f"stages={stages}", file=output)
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


def prepare_chunk(chunk, root=Path(".")):
    plan = read(PLAN)
    if chunk not in range(len(plan["chunks"])):
        raise ValueError("Wrong RAW chunk")
    cfg = hf_storage.load_storage_config()
    api = HfApi(token=os.environ["HF_TOKEN"])
    outputs = {}
    for worker in range(WORKERS):
        outputs[worker] = root / f"rebuild-raw-{worker}"
        outputs[worker].mkdir()
        dump(outputs[worker] / "identity.json",
             {"plan_sha256": digest(PLAN), "chunk": chunk, "worker": worker})

    for batch in plan["chunks"][chunk]:
        print(f"chunk={chunk} batch={batch} restoring RAW", flush=True)
        with tempfile.TemporaryDirectory(prefix="state-restore-") as td:
            directory = Path(td)
            manifest, tasks = restore_batch(api, cfg, plan, batch, directory)
            summary = {"manifest_sha256": digest(directory / FILES[0])}
            if tasks is None:
                if batch in plan["expected"] or batch == plan["through"]:
                    raise ValueError("Published/target batch is not replayable")
                for output in outputs.values():
                    dump(output / f"{batch}.json", {**summary, "skipped": True})
                continue

            summary.update(scoped=bool(manifest.get("crawl_scope")), global_roster=len(tasks),
                           discovery_started_at=manifest.get("discovery_started_at"))
            partitions = {worker: {} for worker in outputs}
            worker_offsets = {worker: {} for worker in outputs}
            with ExitStack() as stack:
                source = stack.enter_context((directory / FILES[2]).open("rb"))
                packs = {worker: stack.enter_context((output / f"{batch}.zst").open("wb"))
                         for worker, output in outputs.items()}
                for sid, task in tasks.items():
                    worker = owner(sid)
                    pack = packs[worker]
                    offsets = worker_offsets[worker]
                    for name, frame in task["responses"].items():
                        offset, size, inner_offset, inner_size, sha = frame
                        key = (offset, size)
                        if key not in offsets:
                            source.seek(offset)
                            compressed = source.read(size)
                            if len(compressed) != size:
                                raise ValueError("Truncated RAW frame")
                            offsets[key] = pack.tell()
                            pack.write(compressed)
                        task["responses"][name] = [offsets[key], size, inner_offset, inner_size, sha]
                    partitions[worker][sid] = task
            for worker, output in outputs.items():
                dump(output / f"{batch}.json", {**summary, "tasks": partitions[worker]})
            print(f"chunk={chunk} batch={batch} partitioned {len(tasks)} stores", flush=True)


def replay_stage_count(plan):
    return (len(plan["chunks"]) + REPLAY_CHUNKS_PER_JOB - 1) // REPLAY_CHUNKS_PER_JOB


def stage_chunks(plan, stage):
    if stage not in range(replay_stage_count(plan)):
        raise ValueError("Wrong replay stage")
    start = stage * REPLAY_CHUNKS_PER_JOB
    return range(start, min(start + REPLAY_CHUNKS_PER_JOB, len(plan["chunks"])))


def raw_artifact_name(chunk, worker):
    return f"rebuild-raw-{chunk}-{worker}"


def shard_batches(plan, worker, chunk, directory):
    if read(directory / "identity.json") != {"plan_sha256": digest(PLAN), "chunk": chunk, "worker": worker}:
        raise ValueError("Wrong RAW shard provenance")
    for batch in plan["chunks"][chunk]:
        yield batch, read(directory / f"{batch}.json"), directory / f"{batch}.zst"


def worker_batches(plan, worker, stage):
    # Only the producer contacts HF RAW. Download/decrypt one assigned artifact
    # at a time to keep disk usage bounded even for months of history.
    for chunk in stage_chunks(plan, stage):
        with tempfile.TemporaryDirectory(prefix="state-replay-") as td:
            directory = Path(td)
            print(f"worker={worker} downloading RAW Artifact {chunk + 1}/{len(plan['chunks'])}", flush=True)
            download_and_unpack(plan["run_id"], raw_artifact_name(chunk, worker), directory, timeout=900)
            yield from shard_batches(plan, worker, chunk, directory)


def work(worker, stage=0):
    plan = read(PLAN)
    if worker not in range(WORKERS) or plan["run_id"] != os.environ["GITHUB_RUN_ID"]:
        raise ValueError("Wrong rebuild worker or run")
    output = Path(f"rebuild-worker-{worker}")
    chunks = stage_chunks(plan, stage)
    checkpoint = output / "checkpoint.json"
    database = output / "working.sqlite"
    if stage == 0:
        output.mkdir(exist_ok=False)
        db = sqlite3.connect(database)
        db.execute("CREATE TABLE shops (sid TEXT PRIMARY KEY, last_batch TEXT, sha TEXT, frame BLOB)")
        last_full = None
        summaries = {}
    else:
        state = read(checkpoint)
        if (state["worker"] != worker or state["stage"] != stage - 1
                or state["plan_sha256"] != digest(PLAN)
                or state["database_sha256"] != digest(database)):
            raise ValueError("Wrong replay checkpoint provenance or checksum")
        expected = {batch for chunk in range(chunks.start) for batch in plan["chunks"][chunk]}
        if set(state["batches"]) != expected:
            raise ValueError("Replay checkpoint batch coverage mismatch")
        last_full = state["last_full"]
        summaries = state["batches"]
        db = sqlite3.connect(database)
    compressor = zstd.ZstdCompressor(level=9)
    batches = worker_batches(plan, worker, stage)
    for batch, summary, pack_path in batches:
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
        with pack_path.open("rb") as pack:
            def ranges(offset, size):
                pack.seek(offset)
                return pack.read(size)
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
        print(f"worker={worker} batch={batch} observed={counts['_observed']} excluded={counts['_excluded']}", flush=True)
    if stage + 1 < replay_stage_count(plan):
        db.close()
        dump(checkpoint, {"worker": worker, "stage": stage, "plan_sha256": digest(PLAN),
                          "database_sha256": digest(database), "last_full": last_full,
                          "batches": summaries})
        print(f"worker={worker} checkpoint stage={stage} batches={len(summaries)}", flush=True)
        return
    checkpoint.unlink(missing_ok=True)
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["plan", "prepare", "worker", "merge"])
    parser.add_argument("--worker", type=int)
    parser.add_argument("--chunk", type=int)
    parser.add_argument("--stage", type=int, default=0)
    args = parser.parse_args()
    if args.action == "plan":
        make_plan()
    elif args.action == "prepare":
        prepare_chunk(args.chunk)
    elif args.action == "worker":
        work(args.worker, stage=args.stage)
    else:
        merge()

