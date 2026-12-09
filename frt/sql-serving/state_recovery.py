"""Durable HF State journal, written and verified before activating SB."""
import argparse,io,json,os
from pathlib import Path
from urllib.request import Request,urlopen
from huggingface_hub import HfApi,CommitOperationAdd,CommitOperationDelete,hf_hub_download

ROOT=Path(__file__).resolve().parents[2]
CFG=json.loads((ROOT/"config.json").read_text())
STATE="State/current/receipt.json"
PENDING="State/pending/sql-receipt.json"

def head(api,repo):
    return api.repo_info(repo_id=repo,repo_type="dataset",revision="main").sha

def read(api,repo,path,rev):
    if not api.file_exists(repo,path,repo_type="dataset",revision=rev):return None
    return json.loads(Path(hf_hub_download(repo,path,repo_type="dataset",revision=rev,token=api.token)).read_text())

def write(api,repo,path,value,rev,clear_pending=False):
    operations=[CommitOperationAdd(path_in_repo=path,path_or_fileobj=io.BytesIO(json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2).encode()))]
    if clear_pending:operations.append(CommitOperationDelete(path_in_repo=PENDING))
    api.create_commit(repo,repo_type="dataset",revision="main",parent_commit=rev,
      operations=operations,
      commit_message="FRT SQL publication journal: "+path)

def canonical_receipt(receipt):
    """Compare persisted JSON rather than Python tuple/list types."""
    return json.loads(json.dumps(receipt,ensure_ascii=False,allow_nan=False))

def matches(state,active):
    return bool(state and active and state.get("batch_id")==active.get("batch") and
        all(state.get("db",{}).get(k)==active.get(k) for k in ("batch","generation","sha256")))

def active_version():
    if CFG.get("sql_serving",{}).get("rotation",{}).get("enabled") is True:
        from rotation import active_version as active_route
        return active_route()
    from publish import PUBLISHABLE_KEY
    req=Request(CFG["sql_serving"]["endpoint"],data=b'{"method":"version","args":[]}',
      headers={"Content-Type":"application/json","apikey":PUBLISHABLE_KEY})
    with urlopen(req,timeout=30) as response:
        result=json.load(response)["data"]
    if not result.get("generation") or not result.get("sha256") or not result.get("batch"):
        raise ValueError("Invalid SB active version")
    return result

def recover(api,repo,active):
    rev=head(api,repo);current=read(api,repo,STATE,rev)
    if matches(current,active):return current
    pending=read(api,repo,PENDING,rev)
    if not pending or not matches(pending.get("receipt"),active) or pending.get("prior")!=current:
        raise ValueError("SB/HF State mismatch without matching durable receipt; refusing stale incremental plan")
    receipt=pending["receipt"]
    for item in receipt["state"].values():
        if not api.file_exists(repo,item["path"],repo_type="dataset",revision=rev):
            raise ValueError("Pending State file missing: "+item["path"])
    write(api,repo,STATE,receipt,rev,clear_pending=True)
    if read(api,repo,STATE,head(api,repo))!=receipt:raise ValueError("Recovered State verification failed")
    return receipt

def stage(draft_path,generation,manifest):
    draft=json.loads(draft_path.read_text())
    receipt=draft["receipt"]
    receipt["db"]={"format":"foodradar-supabase-sql-v2","backend":"supabase",
      "batch":manifest["batch"],"sha256":manifest["sha256"],"generation":generation,
      "size":manifest["source_bytes"],"counts":draft["counts"]}
    if receipt["batch_id"]!=manifest["batch"]:raise ValueError("Pending State batch mismatch")
    api=HfApi(token=os.environ["HF_TOKEN"]);repo=CFG["hf_repo_id"]
    active=active_version();current=recover(api,repo,active)
    if current==receipt:return
    if current!=draft["prior"]:raise ValueError("Concurrent State change before SB publication")
    if current is not None and receipt["batch_id"]==current["batch_id"]:
        for key in ("pack","index"):
            if receipt["state"][key]["sha256"]!=current["state"][key]["sha256"]:
                raise ValueError("Same-batch rebuild must use the exact retained State")
    rev=head(api,repo)
    if read(api,repo,STATE,rev)!=current:raise ValueError("Concurrent State change before journal")
    for item in receipt["state"].values():
        if not api.file_exists(repo,item["path"],repo_type="dataset",revision=rev):
            raise ValueError("Missing uploaded State file")
    pending={"prior":current,"receipt":receipt}
    previous_pending=read(api,repo,PENDING,rev)
    if previous_pending==pending:return
    if previous_pending is not None and CFG.get("sql_serving",{}).get("rotation",{}).get("enabled") is True:
        # Replace only abandoned STAGING data; never overwrite an activated candidate.
        from rotation import config,read_route,choose_target,read_replica
        settings=config();route=read_route(settings)
        old=previous_pending.get("receipt") or {}
        if (previous_pending.get("prior")!=current or not matches(current,route)
                or not current["batch_id"]<=old.get("batch_id","")<=receipt["batch_id"]
                or matches(old,current["db"]) or matches(old,receipt["db"])):
            raise ValueError("Unfinished journal cannot be safely superseded")
        other=read_replica(choose_target(route,settings),settings)
        if other.get("error")!="catalog_not_ready" or read_route(settings)!=route:
            raise ValueError("Candidate already active or route changed; recover exact pending publication")
        # begin RPC removes only non-active staging generations.
    write(api,repo,PENDING,pending,rev)
    if read(api,repo,PENDING,head(api,repo))!=pending:raise ValueError("Pending State receipt verification failed")

def recover_ready_candidate(api,repo):
    from rotation import config,read_route,choose_target,read_replica,verify_replica,switch_after_upload
    from publish import RemoteTransport
    settings=config();route=read_route(settings);current=recover(api,repo,route)
    rev=head(api,repo);pending=read(api,repo,PENDING,rev)
    if pending is None:return current
    receipt=pending.get("receipt") or {};meta=receipt.get("db") or {}
    if pending.get("prior")!=current or not matches(receipt,meta) or not matches(current,route) or receipt["batch_id"]<current["batch_id"] or matches(receipt,route):
        raise ValueError("Invalid pending publication identity")
    target=choose_target(route,settings)
    candidate=read_replica(target,settings)
    if candidate.get("error")=="catalog_not_ready":return current
    actual=candidate.get("data") or {}
    if not matches(receipt,actual):
        if actual.get("batch","")<=current["batch_id"] and actual.get("generation") and actual["generation"]!=route["generation"]:return current
        raise ValueError("Inactive candidate does not match pending State")
    for item in receipt["state"].values():
        if not api.file_exists(repo,item["path"],repo_type="dataset",revision=rev):
            raise ValueError("Pending State file missing: "+item["path"])
    verify_replica(target,meta["generation"],meta["batch"],meta["sha256"],settings)
    if head(api,repo)!=rev or read_route(settings)!=route:
        raise ValueError("Publication changed during pending recovery")
    transport=RemoteTransport(settings["projects"][target]["publish_endpoint"])
    switched=switch_after_upload(route,settings,target,meta["generation"],meta["sha256"],transport.get_token())
    return recover(api,repo,switched)

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--resume-ready",action="store_true");a=p.parse_args()
    api=HfApi(token=os.environ["HF_TOKEN"])
    result=recover_ready_candidate(api,CFG["hf_repo_id"]) if a.resume_ready and CFG.get("sql_serving",{}).get("rotation",{}).get("enabled") is True else recover(api,CFG["hf_repo_id"],active_version())
    print("FRT_STATE_CONSISTENT="+result["batch_id"],flush=True)
