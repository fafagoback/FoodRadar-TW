"""FRT Workflow 01 / DB16: deterministic 60-day retention + one compact serving DB.

No per-run compression experiments or arbitrary capacity target.
"""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"frt"),str(ROOT/"scripts")]
from compact_direct import open_collection
from price_retention import prune_price_history
from storage_lifecycle import prune_expired_entities
from state_pack import write_pack
from hf_index import digest
from build_serving_db import build_serving_db
from publish_relational_overlay_v9 import validate


def prepare(working_db, plan, directory):
    working_db, directory = Path(working_db), Path(directory)
    if not working_db.is_file():
        raise FileNotFoundError(working_db)
    if directory.exists() and any(directory.iterdir()):
        raise FileExistsError("Refusing to overwrite a prior release candidate")
    directory.mkdir(parents=True, exist_ok=True)
    serving=directory/"relational-release.db"
    raw_bytes=working_db.stat().st_size
    state=open_collection([working_db])
    try:
        if state.meta.get("latest_batch") != plan["batch_id"]:
            raise ValueError("Input SQLite batch does not match verified store task pool")
        expire_count=prune_price_history(state)
        lifecycle=prune_expired_entities(state)
        state.flush()
    finally:
        state.close()
    state_dir=directory/"state"
    state_dir.mkdir(exist_ok=True)
    packed=write_pack(working_db,state_dir/"stores.pack.zst",
                      state_dir/"stores.index.json.zst")
    state=open_collection([working_db])
    try:
        compressed=build_serving_db(state,serving)
    finally:
        state.close()
    verified=validate(serving)
    if int(verified["counts"]["stores"])!=int(packed["stores"]):
        raise ValueError("Gemini output changed verified store identity count")
    batch=plan["batch_id"]
    prefix=f"State/versions/{batch}"
    receipt={
        "format":"frt-incremental-state-v1",
        "batch_id":batch,
        "source_run_id":plan["source_run_id"],
        "metadata":packed["metadata"],"batches":packed["batches"],
        "state":{
            "pack":{"path":prefix+"/stores.pack.zst",
                    "sha256":digest(state_dir/"stores.pack.zst"),
                    "bytes":(state_dir/"stores.pack.zst").stat().st_size},
            "index":{"path":prefix+"/stores.index.json.zst",
                     "sha256":digest(state_dir/"stores.index.json.zst"),
                     "bytes":(state_dir/"stores.index.json.zst").stat().st_size},
        },
        "db":{"batch":verified["batch"],"sha256":verified["sha256"],
              "path":verified["path"],"size":verified["size"]},
        "retention_days":60,
        "retired_price_observations":expire_count,
        "retired_entities":lifecycle,
        "source_batches":plan["selected_batches"],
    }
    (state_dir/"receipt.json").write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding="utf-8")
    report={
        "batch":batch,"source_run_id":plan["source_run_id"],
        "working_sqlite_before_retention_bytes":raw_bytes,
        "working_sqlite_after_retention_bytes":working_db.stat().st_size,
        "gemini_sqlite_bytes":serving.stat().st_size,
        "gemini_sha256":verified["sha256"],"gemini_report":compressed,
        "store_count":packed["stores"],
        "retired_observations":expire_count,"retired_entities":lifecycle,
        "state_pack_bytes":packed["pack_bytes"],"state_index_bytes":packed["index_bytes"],
    }
    (directory/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print("FRT_03_LOSSLESS_GEMINI_PREPARED="+json.dumps(report,ensure_ascii=False),flush=True)
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--working-db",type=Path,required=True)
    parser.add_argument("--plan",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    a=parser.parse_args()
    prepare(a.working_db,json.loads(a.plan.read_text(encoding="utf-8")),a.output)
