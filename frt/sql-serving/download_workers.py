"""Download only DB results committed in the verified durable task pool."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"src"), str(ROOT/"src/fr_db")]
import requests
from db_task_pool import DBTaskPool
from pool_identity import identity
from db_failure_policy import terminal_counts
from fr_db.download_db_artifacts import Gate, list_artifacts, download_one


def committed_sources(proof, origin, latest, expected):
    if not isinstance(proof, dict) or proof.get("mode") != "artifact_digest_v1":
        raise ValueError("Missing committed DB artifact registry")
    groups = proof.get("groups")
    if not isinstance(groups, list) or not groups:
        raise ValueError("Empty committed DB artifact registry")
    by_run, seen, count = defaultdict(set), set(), 0
    for group in groups:
        name = group.get("artifact")
        if not isinstance(name, str):
            raise ValueError("Invalid DB artifact name")
        match = re.fullmatch(r"frt-db-output-(\d+)-(\d+)(?:-r(\d+)-a\d+-w\d+(?:-g\d+)?-b\d+|-w\d+)?", name)
        if (not match or match[1] != origin or name in seen
                or not re.fullmatch(r"[a-f0-9]{64}", group.get("sha256") or "")
                or type(group.get("count")) is not int or group["count"] < 1):
            raise ValueError("Invalid committed DB artifact: "+name)
        physical = match[3] or origin
        if not int(origin) <= int(physical) <= int(latest):
            raise ValueError("Artifact run outside recovery bounds: "+name)
        by_run[physical].add(name)
        seen.add(name)
        count += group["count"]
    if count != expected:
        raise ValueError(f"Committed DB roster incomplete: {count}/{expected}")
    return by_run


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--run-id", required=True, help="Latest physical run containing committed results")
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    if not a.run_id.isdecimal():
        raise ValueError("Invalid run ID")
    plan = json.loads((ROOT/"data/frt-db-plan.json").read_text())
    origin, _ = identity(plan)
    expected = plan["stores"]
    if plan["source_run_id"] != origin or type(expected) is not int or expected < 1:
        raise ValueError("Invalid DB plan identity")
    pool = DBTaskPool(plan=plan)
    status = pool.status()
    completed, _ = terminal_counts(status, expected)
    sources = committed_sources(pool.artifact_digests(), origin, a.run_id, completed)
    repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"]
    a.output.mkdir(parents=True, exist_ok=True)
    gate, artifacts = Gate(), []
    with requests.Session() as session:
        for run, names in sorted(sources.items(), key=lambda item: int(item[0])):
            available = {row["name"]: row for row in list_artifacts(session, repo, run, gate, token)}
            missing = names - available.keys()
            if missing:
                raise RuntimeError(f"Run {run} missing committed DB artifacts: {sorted(missing)}")
            artifacts.extend(available[name] for name in sorted(names))
            print(f"DB16 來源 Run {run}：{len(names)} 份已提交成果", flush=True)
    print(f"DB16 下載：{len(artifacts):,} 份成果，15 路並行，共 {sum(int(x['size_in_bytes']) for x in artifacts)/1048576:,.2f} MiB", flush=True)
    executor = ThreadPoolExecutor(max_workers=15)
    try:
        futures = [executor.submit(download_one, repo, artifact, a.output, gate, token) for artifact in artifacts]
        for i, future in enumerate(as_completed(futures), 1):
            future.result()
            if i % 20 == 0 or i == len(futures):
                print(f"DB16 下載完成 {i:,}/{len(futures):,}", flush=True)
    except BaseException:
        executor.shutdown(wait=False, cancel_futures=True)
        raise
    else:
        executor.shutdown(wait=True)


if __name__ == "__main__":
    main()
