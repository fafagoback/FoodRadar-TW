"""01/DB16: native serving rows -> SB; persist only incremental State on HF."""
import argparse,io,json,os,shutil,sys,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"src/fr_db"),str(ROOT/"scripts")]
from compact_direct import open_collection
from state_pack import read_index
from hf_index import digest,upload_verified
from price_retention import retention_cutoff
from datetime import datetime
from huggingface_hub import HfApi,CommitOperationAdd,hf_hub_download
from native import build_native
from fr_db.serving_delivery import delivery_for_plan
from urllib.request import Request,urlopen
CFG=json.loads((ROOT/"config.json").read_text())
REPO=CFG["hf_repo_id"]
STATE="State/current/receipt.json"
def read_pointer(api,rev):
    if not api.file_exists(REPO,STATE,repo_type="dataset",revision=rev):return None
    return json.loads(Path(hf_hub_download(REPO,STATE,repo_type="dataset",revision=rev,token=api.token)).read_text())
def sb_version():
    from publish import RemoteTransport,PUBLISH_RPC_ENDPOINT
    return RemoteTransport(PUBLISH_RPC_ENDPOINT).call('version','20990101000000_0000000000000000',{})
def release(working,plan,directory):
    if not working.is_file():raise FileNotFoundError(working)
    if directory.exists() and any(directory.iterdir()):raise ValueError("Release directory already used")
    directory.mkdir(parents=True,exist_ok=True)
    sd=directory/"state";sd.mkdir()
    for n in ("stores.pack.zst","stores.index.json.zst"):
        shutil.copyfile(working.parent/"state"/n,sd/n)
    index=read_index((sd/"stores.index.json.zst").read_bytes())
    worker_report=json.loads((working.parent/"report.json").read_text())
    state=open_collection([working])
    try:
        if state.meta.get("latest_batch")!=plan["batch_id"] or state.meta.get("price_history_cutoff")!=retention_cutoff(datetime.fromisoformat(plan["retention_at"])):
            raise ValueError("Worker retention/provenance mismatch")
        if set(index)!=set(state.ids()):raise ValueError("State roster mismatch")
        packed={"metadata":state.metadata(),"batches":state.batch_rows(),"stores":len(index)}
        # Build the SQL serving representation once, directly from the worker collection.
        with tempfile.TemporaryDirectory(prefix="frt-native-") as tmp:
            native=Path(tmp)/"rows"
            report=build_native(state,native,delivery_for_plan(plan))
            if report["batch"]!=plan["batch_id"] or report["counts"]["stores"]!=packed["stores"]:raise ValueError("Native inventory mismatch")
            state.close();state=None
            batch=report["batch"];sha=report["sha256"];gen=batch+"_"+sha[:16]
            api=HfApi(token=os.environ["HF_TOKEN"])
            rev=api.repo_info(repo_id=REPO,repo_type="dataset",revision="main").sha
            prior=read_pointer(api,rev)
            if prior and prior["batch_id"]>batch:raise ValueError("State rollback")
            prefix=f"State/versions/{batch}/{plan['source_run_id']}"
            entries={}
            for key,name in (("pack","stores.pack.zst"),("index","stores.index.json.zst")):
                f=sd/name;entries[key]={"path":prefix+"/"+name,"sha256":digest(f),"bytes":f.stat().st_size}
                upload_verified(api,REPO,entries[key]["path"],f)
            # Upload and verify SB before activating the new State receipt.
            import subprocess
            draft={"format":"frt-incremental-state-v1","batch_id":batch,"source_run_id":plan["source_run_id"],
                   "metadata":packed["metadata"],"batches":packed["batches"],"state":entries,
                   "retention_days":60,"retired_price_observations":worker_report.get("retired_observations",0),
                   "retired_entities":{k:v for k,v in worker_report.items() if k.startswith("removed_")},
                   "source_batches":plan["selected_batches"]}
            draft_path=Path(tmp)/"state-draft.json"
            draft_path.write_text(json.dumps({"prior":prior,"receipt":draft,"counts":report["counts"]},ensure_ascii=False))
            subprocess.run([sys.executable,str(ROOT/"frt/sql-serving/build_publish.py"),str(native)],check=True,
                           env={**os.environ,"FRT_PENDING_STATE_DRAFT":str(draft_path)})
            publication=json.loads((ROOT/"data/frt-release/sql-publish-report.json").read_text())
            gen,sha=publication["generation"],publication["sha256"]
            actual=sb_version()
            if (actual["generation"],actual["batch"],actual["sha256"])!=(gen,batch,sha):
                raise ValueError("SB active generation mismatch")
            meta={"format":"foodradar-supabase-sql-v2","backend":"supabase","batch":batch,"sha256":sha,
                  "generation":gen,"size":publication["source_bytes"],"counts":report["counts"]}
            receipt={"format":"frt-incremental-state-v1","batch_id":batch,"source_run_id":plan["source_run_id"],
                     "metadata":packed["metadata"],"batches":packed["batches"],"state":entries,
                     "db":meta,"retention_days":60,"retired_price_observations":worker_report.get("retired_observations",0),
                     "retired_entities":{k:v for k,v in worker_report.items() if k.startswith("removed_")},
                     "source_batches":plan["selected_batches"]}
            from state_recovery import recover
            if recover(api,REPO,actual)!=receipt:raise ValueError("State pointer verification failed")
            body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,indent=2).encode()
            (sd/"receipt.json").write_bytes(body)
            (directory/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2))
            (directory/"published.json").write_text(json.dumps({"db":meta,"state":entries},ensure_ascii=False,indent=2))
            print("FRT_NATIVE_SQL_ACTIVATED="+json.dumps(meta,ensure_ascii=False),flush=True)
    finally:
        if state is not None:state.close()
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--working-db",type=Path,required=True);p.add_argument("--plan",type=Path,required=True);p.add_argument("--output",type=Path,required=True)
    a=p.parse_args();release(a.working_db,json.loads(a.plan.read_text()),a.output)
