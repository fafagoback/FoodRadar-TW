"""FRT DB working machines 01-15: verified per-store Raw -> FR prices/ABA.

All prices, offers, lifecycle, and historical state are computed here, never
inside DB 16. Supabase leases one store UUID (all its products) at a time.
"""
from __future__ import annotations
import argparse
import contextlib
import hashlib
import io
import json
import os
import resource
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "frt")]
import zstandard as zstd
from huggingface_hub import hf_hub_download
from db_task_pool import DBTaskPool
from db_store_result import compute_store
from hf_index import RemoteRange, read_index, digest
from state_pack import read_index as read_state_index, load_shop
from raw_store_input import decode_store_task


def load_verified_inputs(plan, token=None):
    repo = plan["repo"]
    indices, readers = {}, {}
    for receipt in plan["receipts"]:
        batch = receipt["batch_id"]
        source = receipt["index"]
        file = hf_hub_download(repo, source["path"], repo_type="dataset", token=token)
        if digest(file) != source["sha256"]:
            raise ValueError("Indexed Raw evidence checksum mismatch")
        with open(file, "rb") as fp:
            index = read_index(fp)
        if index["batch_id"] != batch or index["archive_sha256"] != receipt["raw_sha256"]:
            raise ValueError("Raw batch/source mismatch")
        indices[batch] = index["stores"]
        readers[batch] = RemoteRange(repo, receipt["frames"]["path"], token=token)
    prior, history_index, history_reader = plan.get("previous"), None, None
    if prior:
        index_file = hf_hub_download(repo, prior["state"]["index"]["path"],
                                     repo_type="dataset", token=token)
        if digest(index_file) != prior["state"]["index"]["sha256"]:
            raise ValueError("Prior state index mismatch")
        history_index = read_state_index(Path(index_file).read_bytes())
        history_reader = RemoteRange(repo, prior["state"]["pack"]["path"], token=token)
    return indices, readers, prior, history_index, history_reader


def compute_task(store_id, batches, indices, readers, prior=None,
                 history_index=None, history_reader=None):
    old = (load_shop(store_id, history_index, history_reader)
           if history_index is not None else None)
    snapshots = []
    for batch in batches:
        entry = indices[batch].get(store_id)
        if entry is None:
            snapshots.append((batch, None, False))
        else:
            document, excluded = decode_store_task(entry, readers[batch])
            snapshots.append((batch, document, excluded))
    # FR single-store operations can emit a timing line per batch; aggregate
    # outside to keep nationwide Actions logs bounded, never skip the logic.
    with contextlib.redirect_stdout(io.StringIO()):
        result = compute_store(store_id, snapshots,
                               prior_shop=old,
                               prior_metadata=prior.get("metadata") if prior else None,
                               prior_batches=prior.get("batches", ()) if prior else ())
    return result


def work(index, plan):
    run_id = str(os.environ["GITHUB_RUN_ID"])
    if run_id != plan["source_run_id"]:
        raise RuntimeError("Task plan refers to another GitHub run")
    threads = max(1, min(8, int(os.environ.get("FRT_DB_THREADS", "8"))))
    batches = plan["selected_batches"]
    indices, readers, prior, history_index, history_reader = load_verified_inputs(
        plan, os.environ.get("HF_TOKEN"))
    folder = ROOT / "data" / f"frt-db-worker-{index:02d}"
    folder.mkdir(parents=True, exist_ok=False)
    wave = int(os.environ.get("FR_DB_WAVE","0"))
    artifact = f"frt-db-output-{run_id}-{index:02d}" + (f"-w{wave:02d}" if wave else "")
    destination = folder / "stores.jsonl.zst"
    finished, failed = [], []
    total_products = total_quotes = 0
    started = time.monotonic()
    cpu_started = time.process_time()
    idle = 0.0
    pool = DBTaskPool()
    active = {}
    exhausted = False
    with destination.open("wb") as file, ThreadPoolExecutor(max_workers=threads) as executor:
        with zstd.ZstdCompressor(level=3).stream_writer(file, closefd=False) as stream:
            while True:
                while len(active) < threads:
                    response = pool.claim(index, f"frt-hf-{run_id}")
                    claim = response.get("claimed")
                    if claim is None:
                        if "ready" not in response:
                            raise RuntimeError("Supabase claim has no ready count")
                        exhausted = int(response["ready"]) == 0
                        break
                    if claim["source"].get("source_run_id") != run_id:
                        raise RuntimeError("Store task belongs to another verified Raw run")
                    sid = claim["store_uuid"]
                    active[executor.submit(compute_task, sid, batches, indices, readers,
                                           prior, history_index, history_reader)] = claim
                if not active:
                    if exhausted:
                        break
                    idle_start = time.monotonic()
                    time.sleep(1)
                    idle += time.monotonic() - idle_start
                    continue
                done, _ = wait(active, return_when=FIRST_COMPLETED)
                for future in done:
                    claim = active.pop(future)
                    sid = claim["store_uuid"]
                    try:
                        result = future.result()
                        if result["store_uuid"] != sid or (
                            result["shop"] and result["shop"][0]["store_uuid"] != sid
                        ):
                            raise ValueError("Cross-store task output")
                        payload = (json.dumps(result, ensure_ascii=False,
                                              separators=(",", ":")) + "\n").encode("utf-8")
                        stream.write(payload)
                        finished.append({"store_uuid":sid, "token":claim["lease_token"],
                                         "sha256":hashlib.sha256(payload).hexdigest()})
                        if result["shop"]:
                            total_products += len(result["shop"][1])
                            total_quotes += len(result["shop"][2])
                    except Exception as exc:
                        reason = type(exc).__name__ + ": " + str(exc)[:160]
                        pool.fail(index, sid, claim["lease_token"], reason)
                        failed.append({"store_uuid":sid, "reason":reason})
                        print("FRT_DB_STORE_FAILED="+json.dumps({
                            "worker":index,"store_uuid":sid,"reason":reason},ensure_ascii=False),flush=True)
                    if len(finished) and len(finished) % 250 == 0:
                        print("FRT_DB_WORKER_PROGRESS="+json.dumps({
                            "worker":index, "stores":len(finished),"products":total_products,
                            "history_prices":total_quotes,"failed":len(failed),
                            "elapsed_seconds":round(time.monotonic()-started,2)}),flush=True)
    metrics = {
        "worker":index,"stores":len(finished),"products":total_products,
        "history_prices":total_quotes,"failed_tasks":len(failed),"threads":threads,
        "run_seconds":round(time.monotonic()-started,3),"idle_seconds":round(idle,3),
        "cpu_seconds":round(time.process_time()-cpu_started,3),
        "peak_memory_mib":round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,1),
        "available_disk_gib":round(shutil.disk_usage(folder).free/(1024**3),2),
    }
    report = {"worker":index,"artifact":artifact,"source_run_id":run_id,
              "stores":finished,"failed":failed,"metrics":metrics}
    (folder / "finalize.json").write_text(json.dumps(report,ensure_ascii=False),encoding="utf-8")
    print("FRT_DB_WORKER_RESULT="+json.dumps(metrics,ensure_ascii=False),flush=True)


def finalize(index):
    folder = ROOT / "data" / f"frt-db-worker-{index:02d}"
    record = json.loads((folder/"finalize.json").read_text(encoding="utf-8"))
    if record["worker"] != index or record["source_run_id"] != os.environ["GITHUB_RUN_ID"]:
        raise ValueError("Invalid worker identity at artifact finalization")
    rows = record["stores"]
    completed = DBTaskPool().finalize_batch(index,record["artifact"],rows)
    if completed != len(rows):
        raise RuntimeError("Supabase did not confirm all uploaded per-store results")
    print("FRT_DB_STORE_ARTIFACT_FINALIZED="+json.dumps({
        "worker":index,"stores":completed,"failed_tasks":len(record["failed"])}),flush=True)


if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["worker","finalize"])
    p.add_argument("--index",type=int,required=True)
    p.add_argument("--plan",type=Path,default=ROOT/"data/frt-db-plan.json")
    a=p.parse_args()
    if not 1 <= a.index <= 15:
        raise ValueError("Only DB working machines 01 to 15 exist")
    if a.action == "finalize":
        finalize(a.index)
    else:
        work(a.index,json.loads(a.plan.read_text(encoding="utf-8")))
