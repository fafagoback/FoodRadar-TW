"""Persist the DB16 historical checkpoint without loading SQL serving code."""
import argparse,json,os,sys,io
from pathlib import Path
from datetime import datetime
import zstandard as zstd
from huggingface_hub import HfApi
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"src/fr_db"),str(ROOT/"scripts")]
from state_pack import read_index
from hf_index import digest,upload_verified
from price_retention import retention_cutoff
from state_recovery import commit_computed,latest_history,history_identity,canonical_receipt
import hf_storage
REPO=hf_storage.load_storage_config(ROOT).get("hf_repo_id","")

def persist(verified,plan,api=None):
    """Use only DB16 verified State files. No Node, SQL, delivery or SB access."""
    api=api or HfApi(token=os.environ["HF_TOKEN"])
    sd=verified/"state";batch=plan["batch_id"]
    pack,index=sd/"stores.pack.zst",sd/"stores.index.json.zst"
    roster=read_index(index.read_bytes())
    with (sd/"verified.json.zst").open("rb") as f:
        with zstd.ZstdDecompressor().stream_reader(f) as stream:
            manifest=json.load(io.TextIOWrapper(stream,encoding="utf-8"))
    report=json.loads((verified/"report.json").read_text())
    if (manifest["format"]!="frt-db16-verified-state-v1" or manifest["source_run_id"]!=plan["source_run_id"]
        or manifest["metadata"]["latest_batch"]!=batch
        or manifest["metadata"]["price_history_cutoff"]!=retention_cutoff(datetime.fromisoformat(plan["retention_at"]))
        or len(roster)!=manifest["counts"]["stores"] or report["verified_tasks"]!=len(plan["weights"])
        or not set(roster).issubset(plan["weights"])):
        raise ValueError("Verified historical State identity mismatch")
    cursor=0
    for offset,size,sha in sorted(roster.values()):
        if offset!=cursor or size<=0 or len(sha)!=64:raise ValueError("Invalid State index")
        cursor+=size
    if cursor!=pack.stat().st_size or cursor!=report["state_pack_bytes"]:
        raise ValueError("Verified State pack size mismatch")
    prefix=f"State/versions/{batch}/{plan['source_run_id']}"
    entries={}
    for key,f in (("pack",pack),("index",index)):
        entries[key]={"path":prefix+"/"+f.name,"sha256":digest(f),"bytes":f.stat().st_size}
    draft=canonical_receipt({"format":"frt-incremental-state-v1","batch_id":batch,"source_run_id":plan["source_run_id"],
           "metadata":manifest["metadata"],"batches":manifest["batches"],"state":entries,
           "retention_days":60,"retired_price_observations":report.get("retired_observations",0),
           "retired_entities":{k:v for k,v in report.items() if k.startswith("removed_")},
           "source_batches":plan["selected_batches"]})
    current=latest_history(api,REPO)
    expected_previous=plan.get("previous")
    # An idempotent retry may reuse files already committed under a different immutable run path.
    # A rebuild_db run has no new raw batches and rebuilds serving outputs from the committed State.
    if history_identity(current)==history_identity(draft) or (
        not plan.get("selected_batches")
        and current is not None
        and current["batch_id"]==batch
        and history_identity(current)==history_identity(expected_previous)
    ):
        draft=canonical_receipt({k:v for k,v in current.items() if k!="db"})
    else:
        if current is not None:
            if current["batch_id"]>draft["batch_id"]:
                raise ValueError("Refusing historical State rollback before upload")
            if current["batch_id"]==draft["batch_id"] and history_identity(current)!=history_identity(draft):
                raise ValueError("Conflicting historical State for same batch before upload")
            if expected_previous is not None and history_identity(current)!=history_identity(expected_previous):
                raise ValueError("Historical State advanced concurrently before upload")
        for key,f in (("pack",pack),("index",index)):
            upload_verified(api,REPO,entries[key]["path"],f)
        commit_computed(api,REPO,draft,expected_previous)
    result=verified/"history-commit.json"
    result.write_text(json.dumps(draft,ensure_ascii=False,sort_keys=True))
    print("FRT_HISTORY_READY="+batch,flush=True)
    return draft

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--verified-dir",type=Path,required=True)
    p.add_argument("--plan",type=Path,required=True)
    a=p.parse_args();persist(a.verified_dir,json.loads(a.plan.read_text()))
