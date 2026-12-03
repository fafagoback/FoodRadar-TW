"""03: protect active State and SQL generation; remove obsolete HF serving files after cutover."""
import argparse,json,os,re,sys,time
from datetime import datetime,timedelta,timezone
from pathlib import Path
from urllib.request import Request,urlopen
from huggingface_hub import HfApi,CommitOperationDelete,hf_hub_download
ROOT=Path(__file__).resolve().parents[2]
CFG=json.loads((ROOT/"config.json").read_text())
REPO=CFG["hf_repo_id"];STATE="State/current/receipt.json"
def get(url,data=None):
    with urlopen(Request(url,data=data,headers={"Cache-Control":"no-cache","Content-Type":"application/json"}),timeout=30) as r:return json.load(r)
def require_reader(meta):
    version=get(CFG["sql_serving"]["endpoint"],b'{"method":"version","args":[]}')["data"]
    if any(version[k]!=meta[k] for k in ("generation","batch","sha256")):raise ValueError("Active SB and HF State differ")
    for base in ("https://fafagoback.github.io/FoodRadar-TW/","https://discount.monsterport.com/"):
        v=get(base+"version.json?cleanup="+str(time.time_ns()))
        if v.get("storage")!="supabase-sql" or v.get("data_revision")!="supabase-sql-v1" or not v.get("batch") or v["batch"]>meta["batch"]:
            raise ValueError("Website not yet switched to SQL: "+base)
def selection(paths,state,now=None):
    if state.get("format")!="frt-incremental-state-v1" or state.get("retention_days")!=60 or state.get("db",{}).get("backend")!="supabase":raise ValueError("SQL State not ready")
    protected={v["path"] for v in state["state"].values()}
    if not protected.issubset(paths):raise ValueError("Active State missing")
    batch=state["batch_id"];cutoff=(now or datetime.now(timezone(timedelta(hours=8))))-timedelta(days=60)
    targets=set()
    for p in paths:
        if p.startswith("DB/"):targets.add(p);continue
        if p.startswith("State/versions/") and p not in protected:targets.add(p);continue
        if p.startswith("State/current/") and p!=STATE:targets.add(p);continue
        m=re.fullmatch(r"Raw/(\d{14})/.+",p)
        if m and m[1]<=batch and datetime.strptime(m[1],"%Y%m%d%H%M%S").replace(tzinfo=timezone(timedelta(hours=8)))<cutoff:targets.add(p)
        m=re.fullmatch(r"Stage/db/\d+/(\d{14})/.+",p)
        if m and m[1]<=batch:targets.add(p)
    if targets & (protected|{STATE}):raise ValueError("Protected data selected")
    return sorted(targets)
def cleanup(apply=False):
    api=HfApi(token=os.environ["HF_TOKEN"])
    def read(rev):
        return json.loads(Path(hf_hub_download(REPO,STATE,repo_type="dataset",revision=rev,token=api.token)).read_text())
    rev=api.repo_info(repo_id=REPO,repo_type="dataset",revision="main").sha
    state=read(rev);paths=set(api.list_repo_files(REPO,repo_type="dataset",revision=rev))
    if state.get("db",{}).get("backend")!="supabase" or state["db"].get("legacy_source_sha256"):
        print("FRT_SQL_CLEANUP_DEFERRED: keep HF serving files until a fresh native SB batch is live",flush=True)
        return
    targets=selection(paths,state);require_reader(state["db"])
    print("FRT_SQL_HF_CLEANUP",json.dumps({"apply":apply,"targets":len(targets),"obsolete_hf_db_files":sum(p.startswith("DB/") for p in targets)}),flush=True)
    if not apply:return
    sys.path.insert(0,str(ROOT/"scripts"))
    from cleanup_artifacts import active_crawl,active_deploy
    for offset in range(0,len(targets),100):
        rev=api.repo_info(repo_id=REPO,repo_type="dataset",revision="main").sha
        if read(rev)!=state or active_crawl() or active_deploy():raise ValueError("Concurrent release; retain files")
        require_reader(state["db"])
        api.create_commit(REPO,repo_type="dataset",revision="main",parent_commit=rev,
            operations=[CommitOperationDelete(path_in_repo=p) for p in targets[offset:offset+100]],
            commit_message="FRT verified SQL cutover: retire old HF website DB and expired data")
    rev=api.repo_info(repo_id=REPO,repo_type="dataset",revision="main").sha
    remaining=set(api.list_repo_files(REPO,repo_type="dataset",revision=rev))
    if read(rev)!=state or remaining!=paths-set(targets):raise ValueError("Cleanup inventory mismatch")
    print("FRT_SQL_HF_DB_REMOVED",not any(p.startswith("DB/") for p in remaining),flush=True)
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--apply",action="store_true");a=p.parse_args();cleanup(a.apply)
