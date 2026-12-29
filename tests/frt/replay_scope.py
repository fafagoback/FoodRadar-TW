"""Offline replay against an existing seed, verified discovery artifact and Raw metadata."""
import json
import os
from pathlib import Path
import sqlite3
import sys

root = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root/"src"), str(root/"frt")]
from discovery_evidence import read_manifest, write_worker_roster, compact_bytes
from dynamic_crawl import shared_identity, runtime_queue, initial_state
from frt_workload import freeze, select, observe, seen, export, SLOTS
from fr_db.delivery_projection import project_verified_discovery

base = Path(sys.argv[1])
threshold = json.loads((root/"config.json").read_bytes())["large_store_weight_threshold"]
seed = dict(sqlite3.connect(base/"pool.sqlite").execute("SELECT sid,priority FROM tasks"))
rows = {sid:dict(workload_weight=w) for sid,w in seed.items()}
feed = read_manifest(base/"discovery/discovery.json")
os.environ.update(GITHUB_SHA=feed["source_sha"],GITHUB_RUN_ID=feed["run_id"])
found = {s["store_uuid"]:s for s in feed["stores"]}
assert set(found) == set(seed)
identity=json.loads((base/"metadata/delivery-identity.json").read_bytes())
project_verified_discovery(feed,found,identity)
day = sys.argv[2]
snap = freeze(rows,day,threshold)
sets = {}
for name in SLOTS:
    scope = select(found,snap,dict(day=day,slot=name))
    feed["crawl_scope"] = scope
    path = base/"seed.json"
    path.write_text(json.dumps(feed, ensure_ascii=False),encoding="utf8")
    worker = base/"worker.json.zst"
    write_worker_roster(path,worker)
    _,digest,ids = shared_identity(path)
    _,epoch,worker_ids = shared_identity(worker)
    assert digest[:16]==epoch and ids==worker_ids
    db = base / (name+".sqlite")
    assert not db.exists()
    os.environ.update(FR_QUEUE_BACKEND="runner",FR_RUNNER_POOL_FILE=str(db),FR_RUNNER_POOL_CREATE="1")
    queue = runtime_queue()
    queue.initialize(initial_state(feed["run_id"],epoch,feed["source_sha"],ids,weights=seed))
    actual = dict(sqlite3.connect(db).execute("SELECT sid,priority FROM tasks"))
    assert actual == {sid:seed[sid] for sid in ids}
    sets[name] = set(ids)
    print(name,len(ids),len(scope["excluded"]),flush=True)
    path.unlink()
assert sets["morning"]==sets["evening"]
assert not sets["morning"] & sets["noon"]
assert sets["morning"] | sets["noon"] == set(seed)
del feed
raw=json.loads((base/"metadata/manifest.json").read_bytes())
assert set(seed)=={s["store_uuid"] for s in raw["stores"]}
seen(rows,found.values(),raw["discovery_started_at"])
export(rows,base/"before",threshold)
print(observe(rows,raw["stores"],raw["batch_id"],threshold))
export(rows,base/"after",threshold)
print("Next day large stores",len(freeze(rows,day,threshold)["large"]))
