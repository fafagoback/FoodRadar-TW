"""03: protect active State and SQL generation; remove obsolete HF serving files after cutover."""
import argparse,json,os,re,sys,time,subprocess
from datetime import datetime,timedelta,timezone
from pathlib import Path
from urllib.request import Request,urlopen
from huggingface_hub import HfApi,CommitOperationDelete,hf_hub_download
ROOT=Path(__file__).resolve().parents[2]
CFG=json.loads((ROOT/"config.json").read_text())
REPO=CFG["hf_repo_id"];STATE="State/current/receipt.json";PENDING="State/pending/sql-receipt.json";COMPUTED="State/computed/receipt.json"
def get(url,data=None):
    # Use the same HTTP client as the successful live browser acceptance.
    # Always verify response status and body; no bypass of the version gate.
    js="""const [url,body]=process.argv.slice(1);
    (async()=>{const r=await fetch(url,{method:body?'POST':'GET',body:body||undefined,
      headers:{'Cache-Control':'no-cache',...(body?{'Content-Type':'application/json','apikey':'sb_publishable_fsrieSLUXlq-_WDpPY9K_w_eO-dN_jT'}:{})},
      signal:AbortSignal.timeout(30000)});
      if(!r.ok)throw Error(url+' HTTP '+r.status);
      console.log(JSON.stringify(await r.json()));
    })().catch(e=>{console.error(e.message);process.exitCode=1})"""
    for attempt in range(3):
        result=subprocess.run(["node","-e",js,url,data.decode() if data else ""],capture_output=True,text=True,timeout=40)
        if result.returncode==0:
            value=json.loads(result.stdout)
            print("FRT_CLEANUP_READER_OK",url.split("?")[0],flush=True)
            return value
        print("FRT_CLEANUP_READER_RETRY",result.stderr.strip()[:250],flush=True)
        if attempt<2:time.sleep(2)
    raise RuntimeError("Cannot verify live reader: "+url.split("?")[0])
def require_reader(meta):
    if CFG["sql_serving"].get("rotation",{}).get("enabled") is True:
        from rotation import active_version,require_origins
        require_origins()
        version=active_version()
    else:
        version=get(CFG["sql_serving"]["endpoint"],b'{"method":"version","args":[]}')["data"]
    if any(version[k]!=meta[k] for k in ("generation","batch","sha256")):raise ValueError("Active SB and HF State differ")
    for base in ("https://fafagoback.github.io/FoodRadar-TW/","https://discount.monsterport.com/"):
        v=get(base+"version.json?cleanup="+str(time.time_ns()))
        if v.get("storage")!="supabase-sql" or v.get("data_revision")!="supabase-sql-v2" or not v.get("batch") or v["batch"]>meta["batch"]:
            raise ValueError("Website not yet switched to SQL: "+base)
def protected_state_paths(paths,state,pending=None,computed=None):
    if state.get("format")!="frt-incremental-state-v1" or state.get("retention_days")!=60 or state.get("db",{}).get("backend")!="supabase":raise ValueError("SQL State not ready")
    protected={STATE,*[v["path"] for v in state["state"].values()]}
    if pending is not None:
        receipt=pending.get("receipt") or {}
        if pending.get("prior")!=state or receipt.get("format")!="frt-incremental-state-v1" or receipt.get("retention_days")!=60 or receipt.get("db",{}).get("backend")!="supabase" or receipt.get("batch_id","")<=state["batch_id"]:
            raise ValueError("Pending publication journal inconsistent; retain State")
        if receipt.get("batch_id")!=receipt["db"].get("batch") or set(receipt.get("state",{}))!={"pack","index"}:
            raise ValueError("Invalid pending publication journal")
        for entry in receipt["state"].values():
            path=entry.get("path","")
            if not path.startswith("State/versions/"+receipt["batch_id"]+"/"):
                raise ValueError("Invalid pending State path")
            protected.add(path)
        protected.add(PENDING)
    elif PENDING in paths:
        raise ValueError("Pending State journal must be inspected before cleanup")
    if computed is not None:
        if (computed.get("format")!="frt-incremental-state-v1" or computed.get("retention_days")!=60
            or set(computed.get("state",{}))!={"pack","index"}):
            raise ValueError("Invalid computed State; retain files")
        protected.add(COMPUTED)
        for entry in computed["state"].values():
            path=entry.get("path","")
            if not path.startswith("State/versions/"+computed["batch_id"]+"/"):
                raise ValueError("Invalid computed State path")
            protected.add(path)
    elif COMPUTED in paths:
        raise ValueError("Computed State must be inspected before cleanup")
    if not protected.issubset(paths):raise ValueError("Active or pending State missing")
    return protected

def selection(paths,state,now=None,pending=None,computed=None):
    protected=protected_state_paths(paths,state,pending,computed)
    batch=state["batch_id"];cutoff=(now or datetime.now(timezone(timedelta(hours=8))))-timedelta(days=CFG["hf_raw_archive_retention_days"])
    targets=set()
    for p in paths:
        if p.startswith("DB/"):targets.add(p);continue
        if p.startswith("State/versions/") and p not in protected:
            # Keep unpublished checkpoints while their SQL artifacts are within
            # the seven-day recovery window. Do not grow indefinitely.
            m=re.fullmatch(r"State/versions/(\d{14})/.+",p)
            recovery_cutoff=(now or datetime.now(timezone(timedelta(hours=8))))-timedelta(days=7)
            if m and m[1]>batch and datetime.strptime(m[1],"%Y%m%d%H%M%S").replace(tzinfo=timezone(timedelta(hours=8)))>=recovery_cutoff:continue
            targets.add(p);continue
        if p.startswith("State/current/") and p!=STATE:targets.add(p);continue
        m=re.fullmatch(r"Raw/(\d{14})/.+",p)
        if m and m[1]<=batch and datetime.strptime(m[1],"%Y%m%d%H%M%S").replace(tzinfo=timezone(timedelta(hours=8)))<cutoff:targets.add(p)
        m=re.fullmatch(r"Stage/db/\d+/(\d{14})/.+",p)
        if m and m[1]<=batch:targets.add(p)
    if targets & (protected|{STATE}):raise ValueError("Protected data selected")
    return sorted(targets)
def cleanup(apply=False,db_only=False):
    api=HfApi(token=os.environ["HF_TOKEN"])
    def read(rev,path=STATE):
        if path in (PENDING,COMPUTED) and not api.file_exists(REPO,path,repo_type="dataset",revision=rev):return None
        return json.loads(Path(hf_hub_download(REPO,path,repo_type="dataset",revision=rev,token=api.token)).read_text())
    rev=api.repo_info(repo_id=REPO,repo_type="dataset",revision="main").sha
    state=read(rev);pending=read(rev,PENDING);computed=read(rev,COMPUTED);paths=set(api.list_repo_files(REPO,repo_type="dataset",revision=rev))
    if state.get("db",{}).get("backend")!="supabase":
        raise ValueError("SQL State not ready; do not delete the HF serving DB")
    # An explicit db_only invocation limits cleanup; a historical migration
    # receipt must not permanently disable the configured Raw archive retention policy.
    # The active/pending State and live reader checks below remain mandatory.
    protected=protected_state_paths(paths,state,pending,computed)
    targets=selection(paths,state,pending=pending,computed=computed)
    if db_only:targets=[p for p in targets if p.startswith("DB/")]
    require_reader(state["db"])
    retired_bytes=sum(int(getattr(x,"size",0) or 0) for x in api.list_repo_tree(REPO,repo_type="dataset",revision=rev,recursive=True) if getattr(x,"path","") in targets)
    print("FRT_HF_RETIRED_BYTES",retired_bytes,flush=True)
    print("FRT_SQL_HF_CLEANUP",json.dumps({"apply":apply,"targets":len(targets),"obsolete_hf_db_files":sum(p.startswith("DB/") for p in targets)}),flush=True)
    print(f"【HF 清理盤點】預計清理 {len(targets):,} 個檔案，約 {retired_bytes/1048576:,.2f} MiB；保護現行資料與歷史保留範圍。",flush=True)
    if not apply:
        print("僅預覽，沒有刪除任何資料。",flush=True)
        return
    sys.path.insert(0,str(ROOT/"scripts"))
    from cleanup_artifacts import active_crawl,active_deploy
    for offset in range(0,len(targets),100):
        rev=api.repo_info(repo_id=REPO,repo_type="dataset",revision="main").sha
        if read(rev)!=state or read(rev,PENDING)!=pending or read(rev,COMPUTED)!=computed or active_deploy() or (not db_only and active_crawl()):raise ValueError("Concurrent release; retain files")
        require_reader(state["db"])
        api.create_commit(REPO,repo_type="dataset",revision="main",parent_commit=rev,
            operations=[CommitOperationDelete(path_in_repo=p) for p in targets[offset:offset+100]],
            commit_message="FRT verified SQL cutover: retire old HF website DB and expired data")
    rev=api.repo_info(repo_id=REPO,repo_type="dataset",revision="main").sha
    remaining=set(api.list_repo_files(REPO,repo_type="dataset",revision=rev))
    if read(rev)!=state or read(rev,PENDING)!=pending or read(rev,COMPUTED)!=computed or any(p in remaining for p in targets) or not protected.issubset(remaining):raise ValueError("Cleanup inventory mismatch")
    if not db_only and remaining!=paths-set(targets):raise ValueError("Concurrent inventory change")
    if db_only and any(not p.startswith("DB/") for p in targets):raise ValueError("Unexpected deletion target")
    require_reader(state["db"])
    if any(p.startswith("DB/") for p in remaining):raise ValueError("Obsolete HF DB still exists")
    print("FRT_SQL_HF_DB_REMOVED",True,flush=True)
    print(f"【HF 清理成果】已確認移除 {len(targets):,} 個檔案，原檔大小約 {retired_bytes/1048576:,.2f} MiB；現行資料仍受保護。",flush=True)
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--apply",action="store_true");p.add_argument("--db-only",action="store_true");a=p.parse_args();cleanup(a.apply,a.db_only)
