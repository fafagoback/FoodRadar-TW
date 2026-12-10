"""01/DB16: native serving rows -> SB; persist only incremental State on HF."""
import argparse,io,json,os,shutil,sys,tempfile
from pathlib import Path
from contextlib import nullcontext
from native_checkpoint import mark_ready,verify as verify_checkpoint
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"src/fr_db"),str(ROOT/"scripts")]
from direct_state import StateCollection
from state_pack import read_index
from hf_index import digest,upload_verified
from price_retention import retention_cutoff
from datetime import datetime
from huggingface_hub import HfApi,CommitOperationAdd,hf_hub_download
from native import build_native
from validate_delivery import verified_delivery
from urllib.request import Request,urlopen
CFG=json.loads((ROOT/"config.json").read_text())
REPO=CFG["hf_repo_id"]
STATE="State/current/receipt.json"
def read_pointer(api,rev):
    if not api.file_exists(REPO,STATE,repo_type="dataset",revision=rev):return None
    return json.loads(Path(hf_hub_download(REPO,STATE,repo_type="dataset",revision=rev,token=api.token)).read_text())
def sb_version():
    from state_recovery import active_version
    return active_version()
def release(verified,plan,directory,prepare_only=False,checkpoint=None):
    if not verified.is_dir():raise FileNotFoundError(verified)
    if directory.exists() and any(directory.iterdir()):raise ValueError("Release directory already used")
    directory.mkdir(parents=True,exist_ok=True)
    sd=directory/"state";sd.mkdir()
    for n in ("stores.pack.zst","stores.index.json.zst"):
        os.link(verified/"state"/n,sd/n)
    index=read_index((sd/"stores.index.json.zst").read_bytes())
    worker_report=json.loads((verified/"report.json").read_text())
    state=StateCollection(verified/"state",plan)
    try:
        if state.meta.get("latest_batch")!=plan["batch_id"] or state.meta.get("price_history_cutoff")!=retention_cutoff(datetime.fromisoformat(plan["retention_at"])):
            raise ValueError("Worker retention/provenance mismatch")
        if set(index)!=set(state.ids()):raise ValueError("State roster mismatch")
        packed={"metadata":state.metadata(),"batches":state.batch_rows(),"stores":len(index)}
        # Commit historical State immediately after DB16 verification, before any serving work.
        batch=plan["batch_id"]
        api=HfApi(token=os.environ["HF_TOKEN"])
        rev=api.repo_info(repo_id=REPO,repo_type="dataset",revision="main").sha
        prior=read_pointer(api,rev)  # serving journal's prior, not the historical baseline
        prefix=f"State/versions/{batch}/{plan['source_run_id']}"
        entries={}
        for key,name in (("pack","stores.pack.zst"),("index","stores.index.json.zst")):
            f=sd/name;entries[key]={"path":prefix+"/"+name,"sha256":digest(f),"bytes":f.stat().st_size}
            upload_verified(api,REPO,entries[key]["path"],f)
        draft={"format":"frt-incremental-state-v1","batch_id":batch,"source_run_id":plan["source_run_id"],
               "metadata":packed["metadata"],"batches":packed["batches"],"state":entries,
               "retention_days":60,"retired_price_observations":worker_report.get("retired_observations",0),
               "retired_entities":{k:v for k,v in worker_report.items() if k.startswith("removed_")},
               "source_batches":plan["selected_batches"]}
        from state_recovery import commit_computed
        commit_computed(api,REPO,draft,plan.get("previous"))
        print("FRT_HISTORY_READY="+batch,flush=True)
        roster=verified_delivery(plan)
        # Build the SQL serving representation once, directly from the worker collection.
        if checkpoint is not None:
            if not prepare_only:raise ValueError('Native checkpoint requires prepare-only')
            checkpoint.mkdir(parents=True,exist_ok=False)
        with (nullcontext(checkpoint) if checkpoint is not None else tempfile.TemporaryDirectory(prefix="frt-native-")) as tmp:
            native=Path(tmp)/"rows"
            report=build_native(state,native,roster)
            del roster
            print('FRT_NATIVE_BUILD_COMPLETE',report['counts']['stores'],report['counts']['searchable_links'],flush=True)
            if report["batch"]!=plan["batch_id"] or report["counts"]["stores"]!=packed["stores"]:raise ValueError("Native inventory mismatch")
            state.close();state=None
            import subprocess
            draft_path=Path(tmp)/"state-draft.json"
            draft_path.write_text(json.dumps({"prior":prior,"receipt":draft,"counts":report["counts"]},ensure_ascii=False))
            if checkpoint is not None:
                (checkpoint/'native-report.json').write_text(json.dumps(report,ensure_ascii=False))
                shutil.copyfile(verified/'report.json',checkpoint/'db16-report.json')
                mark_ready(checkpoint)
            env={**os.environ,"FRT_PENDING_STATE_DRAFT":str(draft_path)}
            if prepare_only:env["FRT_SQL_PREPARE_ONLY"]="1"
            subprocess.run([sys.executable,str(ROOT/"frt/sql-serving/build_publish.py"),str(native)],check=True,env=env)
            if prepare_only:
                staging=Path(os.environ["FRT_SQL_STAGING_DIR"])
                shutil.copyfile(draft_path,staging/"state-draft.json")
                (staging/"native-report.json").write_text(json.dumps(report,ensure_ascii=False))
                shutil.copyfile(verified/"report.json",staging/"db16-report.json")
                print("FRT_SQL_ARTIFACT_READY="+str(staging),flush=True)
                return
            finish_release(api,directory,draft,report)
    finally:
        if state is not None:state.close()
def prepare_from_native(checkpoint):
    import subprocess
    report,saved=verify_checkpoint(checkpoint)
    api=HfApi(token=os.environ['HF_TOKEN'])
    from state_recovery import commit_computed
    commit_computed(api,REPO,saved["receipt"],saved.get("prior"),allow_older=True)
    rev=api.repo_info(repo_id=REPO,repo_type='dataset',revision='main').sha
    for item in saved['receipt']['state'].values():
        if not api.file_exists(REPO,item['path'],repo_type='dataset',revision=rev):raise ValueError('Native checkpoint State missing')
    staging=Path(os.environ['FRT_SQL_STAGING_DIR'])
    draft=checkpoint/'state-draft.json'
    subprocess.run([sys.executable,str(ROOT/'frt/sql-serving/build_publish.py'),str(checkpoint/'rows')],check=True,
        env={**os.environ,'FRT_SQL_PREPARE_ONLY':'1','FRT_PENDING_STATE_DRAFT':str(draft)})
    for name in ('state-draft.json','native-report.json','db16-report.json'):shutil.copyfile(checkpoint/name,staging/name)
    print('FRT_SQL_ARTIFACT_READY='+str(staging),flush=True)

def finish_release(api,directory,draft,report):
    batch=draft["batch_id"];entries=draft["state"]
    sd=directory/"state";sd.mkdir(parents=True,exist_ok=True)
    publication=json.loads((directory/"sql-publish-report.json").read_text())
    gen,sha=publication["generation"],publication["sha256"]
    actual=sb_version()
    if (actual["generation"],actual["batch"],actual["sha256"])!=(gen,batch,sha):
        raise ValueError("SB active generation mismatch")
    meta={"format":"foodradar-supabase-sql-v2","backend":"supabase","batch":batch,"sha256":sha,
          "generation":gen,"size":publication["source_bytes"],"counts":report["counts"]}
    from state_recovery import canonical_receipt,recover
    # batch_rows() yields tuples while the HF JSON receipt contains arrays.
    receipt=canonical_receipt({**draft,"db":meta})
    if recover(api,REPO,actual)!=receipt:raise ValueError("State pointer verification failed")
    body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,indent=2).encode()
    (sd/"receipt.json").write_bytes(body)
    (directory/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2))
    (directory/"published.json").write_text(json.dumps({"db":meta,"state":entries},ensure_ascii=False,indent=2))
    print("FRT_NATIVE_SQL_ACTIVATED="+json.dumps(meta,ensure_ascii=False),flush=True)
    print(f"【資料庫發布成果】批次 {batch}；正式 SQL 已切換，State 已核對。來源資料 {meta['size']/1048576:,.2f} MiB。",flush=True)

def publish_staging(staging,directory):
    """Publish the saved Artifact without building SQL or merging worker data again."""
    import subprocess
    from publish import load_prepared
    _,manifest=load_prepared(staging/"spool")
    draft_path=staging/"state-draft.json"
    saved=json.loads(draft_path.read_text())
    report=json.loads((staging/"native-report.json").read_text())
    if (saved["receipt"]["batch_id"]!=manifest["batch"] or report["batch"]!=manifest["batch"] or saved["counts"]!=report["counts"]
        or report['counts']['stores']!=manifest['stores'] or report['counts']['searchable_links']!=manifest['products']):
        raise ValueError("Prepared release batch/count mismatch")
    directory.mkdir(parents=True,exist_ok=True)
    api=HfApi(token=os.environ["HF_TOKEN"])
    from state_recovery import commit_computed
    # Also recover the historical State of pre-change saved SQL artifacts (e.g. #372).
    commit_computed(api,REPO,saved["receipt"],saved.get("prior"),allow_older=True)
    if os.environ.get("FRT_PUBLICATION_PREFLIGHT") not in (None,"success"):
        raise ValueError("Serving preflight failed; historical State and SQL artifact remain saved")
    actual=sb_version()
    if actual["batch"]>manifest["batch"]:raise ValueError("Prepared release would roll back active SB batch")
    subprocess.run([sys.executable,str(ROOT/"frt/sql-serving/publish.py"),str(staging/"spool"),str(directory),
                    "--prepared-spool",str(staging/"spool"),"--capacity-report",str(directory/"sql-capacity-report.json")],
                   check=True,env={**os.environ,"FRT_PENDING_STATE_DRAFT":str(draft_path)})
    shutil.copyfile(staging/"db16-report.json",directory/"db16-report.json")
    finish_release(api,directory,saved["receipt"],report)

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--verified-dir",type=Path);p.add_argument("--plan",type=Path);p.add_argument("--output",type=Path,required=True)
    p.add_argument('--native-checkpoint',type=Path)
    modes=p.add_mutually_exclusive_group();modes.add_argument("--prepare-only",action="store_true");modes.add_argument("--publish-staging",type=Path);modes.add_argument('--resume-native',type=Path)
    a=p.parse_args()
    if a.resume_native:prepare_from_native(a.resume_native)
    elif a.publish_staging:publish_staging(a.publish_staging,a.output)
    else:
        if not a.verified_dir or not a.plan:p.error("--verified-dir and --plan required")
        release(a.verified_dir,json.loads(a.plan.read_text()),a.output,a.prepare_only,a.native_checkpoint)
