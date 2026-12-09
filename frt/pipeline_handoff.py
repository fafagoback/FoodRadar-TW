"""Wait for exact cross-workflow handoffs, never the latest unrelated run."""
import argparse,json,os,re,subprocess,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
REPO=os.environ.get("GITHUB_REPOSITORY","")
def gh(*args):
    return subprocess.check_output(["gh",*args,"--repo",REPO],text=True,timeout=60)
def runs(workflow,key):
    rows=json.loads(gh("run","list","--workflow",workflow,"--branch","main","--event","workflow_dispatch","--limit","100","--json","databaseId,displayTitle,status,conclusion"))
    matches=[r for r in rows if r["displayTitle"].endswith("｜交接 "+key)]
    if len(matches)>1:raise ValueError("Ambiguous handoff: "+key)
    return matches
def dispatch(workflow,key,fields,timeout,steps):
    if REPO!="fafagoback/FoodRadar-TW" or os.environ.get("GITHUB_REF_NAME")!="main" or not re.fullmatch(r"[0-9]+\.[0-9]+-[a-z0-9]+",key):
        raise ValueError("Invalid production handoff")
    if not runs(workflow,key):
        args=["workflow","run",workflow,"--ref","main","-f","handoff_id="+key]
        for k,v in fields.items():args.extend(["-f",k+"="+str(v)])
        gh(*args)
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        matches=runs(workflow,key)
        if matches:
            run=matches[0]
            if run["status"]=="completed":
                if run["conclusion"]!="success":raise RuntimeError(workflow+" failed: "+str(run["databaseId"])+" "+str(run["conclusion"]))
                jobs=json.loads(gh("run","view",str(run["databaseId"]),"--json","jobs"))["jobs"]
                for required in steps:
                    if not any(s.get("name")==required and s.get("conclusion")=="success" for j in jobs for s in j.get("steps",[])):
                        raise RuntimeError(workflow+" skipped mandatory step: "+required)
                print("FRT_HANDOFF_COMPLETE="+json.dumps({"workflow":workflow,"run_id":run["databaseId"],"key":key}),flush=True)
                return str(run["databaseId"])
        time.sleep(20)
    raise TimeoutError("Handoff did not complete: "+workflow+" "+key)
def key():
    return os.environ["GITHUB_RUN_ID"]+"."+os.environ.get("GITHUB_RUN_ATTEMPT","1")
def page_steps():
    cfg=json.loads((ROOT/"config.json").read_text())
    result=["驗收測試網站確實向 SB 查詢商品與走勢","刪除已退役的 FRT 商品分區"]
    if cfg["sql_serving"]["rotation"]["enabled"]:result.append("驗收正式網站確實向 SB 查詢商品與走勢")
    return result
def prepare():
    sys.path.insert(0,str(ROOT/"frt/sql-serving"))
    from rotation import enabled,config,read_route,choose_target,read_replica,retirement_plan,require_ready
    if not enabled():return
    from state_recovery import recover_ready_candidate,CFG,HfApi
    settings=config();require_ready(settings)
    recover_ready_candidate(HfApi(token=os.environ["HF_TOKEN"]),CFG["hf_repo_id"])
    route=read_route(settings);target=choose_target(route,settings)
    if retirement_plan(route,settings,read_replica(target,settings)) is None:return
    # Reuse the existing fenced retirement entrypoint. It checks the active
    # route and exact expected identities before touching the inactive replica.
    subprocess.run([sys.executable,str(ROOT/"frt/sql-serving/retire_live.py")],
                   check=True,timeout=150,
                   env={**os.environ,"EXPECTED_GENERATION":route["generation"],
                        "EXPECTED_SHA256":route["sha256"]})
    if read_route(settings)!=route or retirement_plan(route,settings,read_replica(target,settings)) is not None:
        raise ValueError("Prior catalog retirement not confirmed")
def complete():
    parent=os.environ["GITHUB_RUN_ID"]
    pages=dispatch("pages.yml",key()+"-02",{"source_run_id":parent},3000,page_steps())
    dispatch("fr-retention.yml",key()+"-03",{"source_run_id":pages,"parent_crawl_run_id":parent,"dry_run":"false"},4200,["確認本次清理確實完成"])
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("mode",choices=["prepare","complete"]);a=p.parse_args()
    (prepare if a.mode=="prepare" else complete)()
