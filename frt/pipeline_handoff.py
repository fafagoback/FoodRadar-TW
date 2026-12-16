"""Confirm exact cross-workflow dispatches without waiting for downstream execution."""
import argparse,json,os,re,subprocess,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
REPO=os.environ.get("GITHUB_REPOSITORY","")
def gh(*args):
    return subprocess.check_output(["gh",*args,"--repo",REPO],text=True,timeout=60)
def runs(workflow,key,label=''):
    rows=json.loads(gh("run","list","--workflow",workflow,"--branch","main","--event","workflow_dispatch","--limit","100","--json","databaseId,displayTitle,status,conclusion"))
    suffixes=["｜交接 "+key]
    if label:
        suffixes.extend(["｜承接 "+label,"｜原始 "+label])
    matches=[r for r in rows if r["displayTitle"].endswith(tuple(suffixes))]
    if len(matches)>1:raise ValueError("Ambiguous handoff: "+key)
    return matches
def dispatch(workflow,key,fields,timeout=90):
    if REPO!="fafagoback/FoodRadar-TW" or os.environ.get("GITHUB_REF_NAME")!="main" or not re.fullmatch(r"[0-9]+\.[0-9]+-[a-z0-9]+",key):
        raise ValueError("Invalid production handoff")
    label=fields.get('handoff_label','')
    matches=runs(workflow,key,label)
    if not matches:
        args=["workflow","run",workflow,"--ref","main","-f","handoff_id="+key]
        for k,v in fields.items():args.extend(["-f",k+"="+str(v)])
        gh(*args)
    deadline=time.monotonic()+timeout
    while True:
        if not matches:matches=runs(workflow,key,label)
        if matches:
            run=matches[0]
            print("FRT_HANDOFF_TRIGGERED="+json.dumps({"workflow":workflow,"run_id":run["databaseId"],"key":key,"status":run["status"]}),flush=True)
            return str(run["databaseId"])
        if time.monotonic()>=deadline:
            raise TimeoutError("Handoff dispatch not confirmed: "+workflow+" "+key)
        time.sleep(2)
def key():
    return os.environ["GITHUB_RUN_ID"]+"."+os.environ.get("GITHUB_RUN_ATTEMPT","1")
def readable_key(stage):
    number=os.environ.get("GITHUB_RUN_NUMBER","")
    attempt=os.environ.get("GITHUB_RUN_ATTEMPT","1")
    if not number.isdecimal() or not attempt.isdecimal():
        return ""
    return f"{stage} #{number}（第{attempt}次）"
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
    dispatch("pages.yml",key()+"-02",{"source_run_id":os.environ["GITHUB_RUN_ID"],"source_run_number":os.environ.get("GITHUB_RUN_NUMBER",""),"handoff_label":readable_key("01"),"chain_cleanup":"true","crawl_after_recovery":os.environ.get("CRAWL_AFTER_RECOVERY","false")})
def cleanup():
    parent=os.environ.get("SOURCE_RUN_ID","")
    handoff=os.environ.get("PAGE_HANDOFF_ID","")
    if handoff:
        if not re.fullmatch(r"[0-9]+\.[0-9]+-02",handoff) or handoff.split(".")[0]!=parent:
            raise ValueError("Invalid Pages source handoff")
        cleanup_key=handoff[:-2]+"03"
    else:
        cleanup_key=key()+"-03"
    label=os.environ.get("PAGE_HANDOFF_LABEL","") if handoff else readable_key("02")
    if handoff and not label:
        # A legacy 01 sender did not supply a readable batch label. Resolve
        # the actual origin from GitHub rather than guessing its run number.
        try:
            origin=json.loads(subprocess.check_output(["gh","api",f"repos/{REPO}/actions/runs/{parent}"],text=True,timeout=60))
            if origin.get("path")==".github/workflows/crawl.yml" and type(origin.get("run_number")) is int:
                label=f"01 #{origin['run_number']}（第{handoff.split('.')[1].split('-')[0]}次）"
        except (subprocess.SubprocessError,ValueError,KeyError):
            pass
    dispatch("fr-retention.yml",cleanup_key,{"source_run_id":os.environ["GITHUB_RUN_ID"],"source_run_number":os.environ.get("GITHUB_RUN_NUMBER",""),"handoff_label":label,"parent_crawl_run_id":parent,"dry_run":"false","crawl_after_recovery":os.environ.get("CRAWL_AFTER_RECOVERY","false")})
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("mode",choices=["prepare","complete","cleanup"]);a=p.parse_args()
    {"prepare":prepare,"complete":complete,"cleanup":cleanup}[a.mode]()
