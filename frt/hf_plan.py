"""Plan HF Raw bootstrap/incremental batches and seed one store per DB task.

The Supabase pool holds only store UUIDs and immutable input provenance.
Each of 15 workers gets one preassigned input package; no remote reads during compute.
"""
from __future__ import annotations
import argparse
import json
import os
import re
import sys
from pathlib import Path
from huggingface_hub import HfApi, hf_hub_download
from hf_index import digest
from raw_store_input import manifest_tasks, evidence_paths
from bulk_input import balance, roster_digest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from db_task_pool import DBTaskPool

BATCH = re.compile(r"\d{14}$")
RECEIPT = "State/current/receipt.json"


def read_current(api, repo, token):
    if not api.file_exists(repo, RECEIPT, repo_type="dataset"):
        return None
    file = hf_hub_download(repo, RECEIPT, repo_type="dataset", token=token)
    current = json.loads(Path(file).read_text(encoding="utf-8"))
    if (current.get("format") != "frt-incremental-state-v1"
            or not BATCH.fullmatch(str(current.get("batch_id", "")))
            or not isinstance(current.get("batches"), list)):
        raise ValueError("Invalid remote incremental provenance; refusing history loss")
    return current


def select_batches(manifest_paths, previous=None, through_batch=None):
    batches = sorted({
        path.split("/")[1] for path in manifest_paths
        if re.fullmatch(r"Raw/\d{14}/manifest\.json", path)
    })
    if not batches:
        raise RuntimeError("HF Raw has no immutable manifests")
    if through_batch and not BATCH.fullmatch(through_batch):
        raise ValueError("Invalid historical bootstrap cutoff")
    if previous:
        last = previous["batch_id"]
        if through_batch and through_batch < last:
            raise ValueError("Requested cutoff predates active HF state")
        batches = [batch for batch in batches if batch > last]
    if through_batch:
        batches = [batch for batch in batches if batch <= through_batch]
    return batches


def plan(mode, through_batch, target):
    config = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    repo, token = config["hf_repo_id"], os.environ.get("HF_TOKEN")
    api = HfApi(token=token)
    previous = read_current(api, repo, token)
    if mode == "bootstrap" and previous:
        raise RuntimeError("Cannot discard existing incrementally published state")
    if mode == "incremental" and not previous:
        raise RuntimeError("No active prior store state; bootstrap from HF Raw is required")
    selected = select_batches(api.list_repo_files(repo, repo_type="dataset"), previous, through_batch)
    run_id = os.environ["GITHUB_RUN_ID"]
    if not run_id.isdecimal():
        raise ValueError("Invalid workflow identity")
    output = {"format":"frt-db-plan-v1", "source_run_id":run_id,
              "selected_batches":selected, "previous":previous,
              "batch_id":selected[-1] if selected else (previous or {}).get("batch_id"),
              "repo":repo}
    if selected:
        weights, rosters = {}, {}
        for batch in selected:
            mf = hf_hub_download(repo, f"Raw/{batch}/manifest.json", repo_type="dataset", token=token)
            manifest = json.loads(Path(mf).read_text(encoding="utf-8"))
            if manifest.get("batch_id") != batch or not manifest.get("archive_sha256"):
                raise ValueError("Invalid HF Raw manifest identity")
            tasks, _ = manifest_tasks(manifest)
            rosters[batch] = set(tasks)
            for sid, task in tasks.items():
                # A large catalogue requires more decode and pricing work.
                weight = sum(max(1, int(row.get("catalog_item_occurrences") or 0))
                             + 8 * len(evidence_paths(row)) for row in task["captures"])
                weights[sid] = weights.get(sid, 0) + max(1, weight)
            del tasks, manifest, _
        if previous:
            from state_pack import read_index as read_state_index
            item = previous["state"]["index"]
            local = hf_hub_download(repo, item["path"], repo_type="dataset", token=token)
            if digest(local) != item["sha256"]:
                raise ValueError("Prior state index checksum mismatch")
            old = read_state_index(Path(local).read_bytes())
            rosters["prior"] = set(old)
            for sid, frame in old.items():
                weights[sid] = weights.get(sid, 0) + max(1, int(frame[1]) // 1024)
        assignments, loads = balance(weights)
        output.update({"assignments": assignments, "stores": len(assignments),
                       "loads": loads, "source_rosters": {
                           source: {str(i): roster_digest(sid for sid in ids if assignments[sid] == i)
                                    for i in range(1, 16)}
                           for source, ids in rosters.items()
                       }})
        print("FRT_BULK_ASSIGNMENTS="+json.dumps({"stores":len(assignments),"loads":loads}),flush=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    if location := os.environ.get("GITHUB_OUTPUT"):
        with Path(location).open("a", encoding="utf-8") as stream:
            stream.write("active=" + ("true" if selected else "false") + "\n")
            stream.write("matrix=" + json.dumps({"include":[{"batch":batch} for batch in (selected + (["prior"] if selected and previous else []))]}) + "\n")
            stream.write("batch_id=" + str(output["batch_id"]) + "\n")
    print("FRT_DB_HF_RAW_PLAN="+json.dumps({"selected_batches":selected,
             "prior_state":bool(previous),"source_run":run_id},ensure_ascii=False),flush=True)
    return output


def seed(target, receipts_dir):
    planned = json.loads(Path(target).read_text(encoding="utf-8"))
    batches = planned["selected_batches"]
    repo = planned["repo"]
    token = os.environ.get("HF_TOKEN")
    run_id = planned["source_run_id"]
    if run_id != os.environ.get("GITHUB_RUN_ID") or not batches:
        raise ValueError("DB seeding source mismatch")
    assignments = planned["assignments"]
    if len(assignments) != planned["stores"] or not assignments:
        raise ValueError("Invalid assigned store roster")
    for source, expected in planned["source_rosters"].items():
        file = Path(receipts_dir)/("frt-hf-index-"+source)/"receipt.json"
        receipt = json.loads(file.read_text(encoding="utf-8"))
        if (receipt.get("format") != "frt-bulk-partition-v1"
                or receipt.get("source_run") != run_id or receipt.get("source") != source
                or receipt.get("rosters") != expected):
            raise ValueError("Missing or incorrect verified input partition: "+source)
    pool = DBTaskPool()
    pool.purge()
    ordered = sorted(assignments)
    counter = 0
    for start in range(0, len(ordered), 1000):
        group = ordered[start:start+1000]
        rows = [{"store_uuid":sid,
                 "source":{"artifact":f"frt-package-{run_id}-{assignments[sid]:02d}",
                           "source_run_id":run_id,"batch_id":planned["batch_id"]},
                 "priority":0} for sid in group]
        result = pool.command("seed", rows=rows)
        added = int(result["inserted"])
        if added != len(rows):
            raise RuntimeError("Duplicate/missing seeded DB shop")
        counter += added
    status = pool.status()
    if counter != len(assignments) or int(status.get("pending",0)) != counter:
        raise RuntimeError("Supabase task pool did not retain complete assigned roster")
    print("FRT_VERIFIED_STORE_TASK_POOL="+json.dumps({
        "stores":counter,"batches":batches,"prior_state":bool(planned.get("previous"))}),flush=True)
    return planned


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["plan","seed"])
    p.add_argument("--mode", choices=["auto","bootstrap","incremental"], default="auto")
    p.add_argument("--through-batch")
    p.add_argument("--plan", type=Path, default=ROOT/"data/frt-db-plan.json")
    p.add_argument("--receipts", type=Path, default=ROOT/"data/frt-index-receipts")
    a = p.parse_args()
    if a.action == "plan":
        plan(a.mode, a.through_batch, a.plan)
    else:
        seed(a.plan, a.receipts)
