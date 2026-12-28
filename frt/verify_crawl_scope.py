"""Fail closed: verify the real FRT SQLite task roster against the frozen daily list."""
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "frt")]
from frt_workload import Ledger, select, unpack, summary
from discovery_evidence import read_manifest


def audit(scope, discovered, snapshot, actual, threshold, requested="auto"):
    if not scope or scope.get("slot") not in ("morning", "noon", "evening"):
        raise ValueError("Missing FRT crawl scope")
    if requested != "auto" and requested != scope["slot"]:
        raise ValueError("Wrong FRT slot")
    if snapshot.get("threshold") != threshold:
        raise ValueError("Workload threshold mismatch")
    if len(discovered) != len(set(discovered)) or len(actual) != len(set(actual)):
        raise ValueError("Duplicate store UUID")
    plan = {k: scope[k] for k in ("day", "slot", "started_at")}
    expected_scope = select(discovered, snapshot, plan)
    if scope != expected_scope:
        raise ValueError("Scope differs from frozen daily large-store roster")
    found, large = set(discovered), set(snapshot["large"])
    expected = found & large if scope["slot"] == "noon" else found - large
    actual = set(actual)
    missing, unexpected = expected - actual, actual - expected
    if missing or unexpected:
        raise ValueError(f"Task roster mismatch: missing={len(missing)} unexpected={len(unexpected)}")
    return dict(day=scope["day"], slot=scope["slot"], threshold=threshold,
                discovered=len(found), frozen_large_total=len(large),
                discovered_large=len(found & large), discovered_regular=len(found - large),
                excluded=len(found - actual), scheduled=len(actual),
                scheduled_large=len(actual & large), scheduled_regular=len(actual - large),
                snapshot_sha256=scope["snapshot"],
                scheduled_uuid_sha256=hashlib.sha256(("\n".join(sorted(actual))+"\n").encode()).hexdigest())


def main():
    config = json.loads((ROOT / "config.json").read_bytes())
    # Pool initialization compacts discovery.json and removes the embedded roster.
    # Use the same canonical reader as dynamic_crawl.shared_identity to reconstruct
    # all discovered stores from immutable Feed evidence, including excluded stores.
    doc = read_manifest(ROOT / "data/discovery/discovery.json")
    scope = doc.get("crawl_scope")
    if not scope:
        raise ValueError("Missing FRT crawl scope; refuse to crawl the entire roster")
    ledger = Ledger(config)
    path = ledger.read("Workload/large_stores/" + scope["day"] + ".json.zst")
    if path is None:
        raise ValueError("Frozen daily large-store roster missing")
    snapshot = unpack(path.read_bytes())
    with sqlite3.connect(str(ROOT / "data/pool.sqlite")) as conn:
        actual = [row[0] for row in conn.execute("SELECT sid FROM tasks")]
    report = audit(scope, [s["store_uuid"] for s in doc["stores"]], snapshot,
                   actual, config["large_store_weight_threshold"], os.getenv("FRT_SLOT", "auto"))
    roster = ROOT / "data/worker-roster/worker-roster.json.zst"
    if roster.is_file():
        worker_ids = [s["store_uuid"] for s in unpack(roster.read_bytes())["stores"]]
        if len(worker_ids) != len(actual) or set(worker_ids) != set(actual):
            raise ValueError("Worker request roster differs from SQLite task pool")
    out = ROOT / "data/crawl-scope-audit.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("FRT_CRAWL_SCOPE_VERIFIED=" + json.dumps(report, ensure_ascii=False), flush=True)
    summary(f"### 爬蟲實際任務池核對：{report['day']} {report['slot']}\n"
            f"全台探索 {report['discovered']:,} 家｜排除 {report['excluded']:,} 家｜"
            f"實際任務 {report['scheduled']:,} 家（大型 {report['scheduled_large']:,}、"
            f"一般 {report['scheduled_regular']:,}）｜UUID 核對完全一致")


if __name__ == "__main__":
    main()
