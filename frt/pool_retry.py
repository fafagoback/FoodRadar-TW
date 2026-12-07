"""Event-driven, bounded retry of an unfinished original 01 workflow.

No new crawling run is dispatched. Only a verified unfinished pool marker can
authorize rerunning its producer and dependent jobs. Explicit cancellations,
completed publications, policy failures and newer production runs are excluded.
"""
import argparse,json,os,subprocess
from pathlib import Path

REPO="fafagoback/FoodRadar-TW"
MAX_ATTEMPTS=4
ROOT_JOB={"crawl":"全台店家去重，建立 15 台共用任務池","db":"唯一店家任務池｜歷史及產品不跨工作機拆分"}
def mark(phase,path):
    from runner_pool.service import file_identity
    from runner_pool.storage import Pool
    from pool_identity import identity
    run,attempt,actual_phase=file_identity(path)
    if actual_phase!=phase or identity({"pool_run_id":run,"pool_attempt":attempt})!=(run,attempt):
        raise ValueError("Unexpected retry pool identity")
    pool=Pool(path,run,attempt,phase)
    try:status=pool.status()
    finally:pool.db.close()
    current=int(os.environ["GITHUB_RUN_ATTEMPT"])
    pending=sum(status.get(k,0) for k in ("pending","retry","running","local_done"))
    # Terminal API/store failures never trigger a pool retry.
    retry=bool(pending and current<MAX_ATTEMPTS)
    if retry:
        Path("data/pool-retry.json").write_text(json.dumps({"phase":phase,"run_id":os.environ["GITHUB_RUN_ID"],"attempt":current,"pool_run_id":run,"pending":pending,"status":status}))
    with open(os.environ["GITHUB_OUTPUT"],"a") as f:f.write("retry="+str(retry).lower()+"\n")
    print("FRT_POOL_RETRY="+json.dumps({"phase":phase,"pending":pending,"attempt":current,"retry":retry}),flush=True)

def api(path,*args):
    return json.loads(subprocess.check_output(["gh","api",path,*args],text=True))
def pages(path,key):
    out=subprocess.check_output(["gh","api",path,"--paginate","--jq","."+key+"[]"],text=True)
    return [json.loads(line) for line in out.splitlines() if line]
def eligible(run,attempt):
    return (run.get("status")=="completed" and run.get("conclusion") in ("failure","timed_out")
            and run.get("head_branch")=="main" and run.get("event")=="workflow_dispatch"
            and run.get("path")==".github/workflows/crawl.yml" and run.get("run_attempt")==attempt
            and 1<=attempt<MAX_ATTEMPTS)
def choose_phase(artifacts,attempt):
    names={a["name"] for a in artifacts if not a.get("expired")}
    if "frt-publish-report" in names or "fr-published-batch" in names:return None
    found=[p for p in ROOT_JOB if f"frt-pool-retry-{attempt}-{p}" in names]
    return found[0] if len(found)==1 else None
def retry_run(run_id,attempt):
    if os.environ.get("GITHUB_REPOSITORY")!=REPO or not str(run_id).isdecimal():raise ValueError("Invalid recovery repository")
    base=f"repos/{REPO}/actions"
    path=f"{base}/runs/{run_id}"
    run=api(path)
    if not eligible(run,attempt):return
    artifacts=pages(path+"/artifacts?per_page=100","artifacts")
    phase=choose_phase(artifacts,attempt)
    if not phase:return
    # Never revive stale work after a newer manually started production run.
    recent=pages(base+"/workflows/crawl.yml/runs?branch=main&event=workflow_dispatch&per_page=100","workflow_runs")
    if any(int(r["id"])>int(run_id) and "離線驗證" not in r.get("display_title","") for r in recent):
        print("FRT_POOL_RETRY_SKIPPED_NEWER_RUN",flush=True);return
    if any(str(r["id"])!=str(run_id) and r.get("status")!="completed" and "離線驗證" not in r.get("display_title","") for r in recent):
        print("FRT_POOL_RETRY_SKIPPED_BUSY",flush=True);return
    # The root job may be from an earlier attempt in GitHub's latest job view.
    jobs=pages(path+"/jobs?filter=latest&per_page=100","jobs")
    roots=[j for j in jobs if j["name"]==ROOT_JOB[phase] and j.get("conclusion")=="success"]
    if len(roots)!=1:raise ValueError("Recovery producer is missing or ambiguous")
    if not eligible(api(path),attempt):return
    subprocess.run(["gh","api","-X","POST",base+"/jobs/"+str(roots[0]["id"])+"/rerun"],check=True,timeout=60)
    print("FRT_POOL_RETRY_REQUESTED="+json.dumps({"run_id":run_id,"attempt":attempt,"phase":phase}),flush=True)
if __name__=="__main__":
    p=argparse.ArgumentParser();sub=p.add_subparsers(dest="command",required=True)
    m=sub.add_parser("mark");m.add_argument("--phase",choices=ROOT_JOB,required=True);m.add_argument("--pool",type=Path,required=True)
    r=sub.add_parser("resume");r.add_argument("--run",required=True);r.add_argument("--attempt",type=int,required=True)
    a=p.parse_args()
    if a.command=="mark":mark(a.phase,a.pool)
    else:retry_run(a.run,a.attempt)
