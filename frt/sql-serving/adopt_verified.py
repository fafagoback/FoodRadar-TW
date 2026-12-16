"""One-time migration of the exact live HF V10 batch already verified in SB.

No rebuilding, no deleting HF, no altering underlying historical State frames.
The State pointer advances under a revision lease only after source and target
identities agree with the immutable 60/60 parity evidence.
"""
import io,json,os
from pathlib import Path
from urllib.request import Request,urlopen
from huggingface_hub import HfApi,CommitOperationAdd,hf_hub_download

BATCH="20261203013838"
OLD_SHA="67f25093647b90614df53e7bb3d14db1f0ba23c09ad7c8b6cf83e78bdfc66817"
SQL_SHA="6b5ba0cced5aad47cc7455a4fea51b96ed19e777482ec8a414cda53ae3814122"
GEN=BATCH+"_"+SQL_SHA[:16]
STATE="State/current/receipt.json"
cfg=json.loads(Path("config.json").read_text())
repo=cfg["hf_repo_id"]
api=HfApi(token=os.environ["HF_TOKEN"])
rev=api.repo_info(repo,repo_type="dataset",revision="main").sha
def read(path,revision=rev):
    return json.loads(Path(hf_hub_download(repo,path,repo_type="dataset",revision=revision,token=api.token)).read_text())
pointer=read("DB/current.json")
state=read(STATE)
if pointer.get("batch")!=BATCH or pointer.get("sha256")!=OLD_SHA or pointer.get("format")!="foodradar-relational-overlay-v10":
    raise ValueError("Live HF release no longer equals immutable validated source")
if state.get("batch_id")!=BATCH or state.get("retention_days")!=60 or state.get("format")!="frt-incremental-state-v1":
    raise ValueError("Incremental State no longer equals the validated source")
req=Request(cfg["sql_serving"]["endpoint"]+"?forceFunctionRegion=ap-southeast-2",data=b'{"method":"version","args":[]}',headers={"Content-Type":"application/json"})
with urlopen(req,timeout=30) as response:live=json.load(response)["data"]
if (live["batch"],live["sha256"],live["generation"])!=(BATCH,SQL_SHA,GEN):
    raise ValueError("SB generation does not equal verified target")
meta={"format":"foodradar-supabase-sql-v1","backend":"supabase","batch":BATCH,
      "generation":GEN,"sha256":SQL_SHA,"size":72622843,"counts":pointer["counts"],
      "legacy_source_sha256":OLD_SHA,"validation_run_id":"47156514563"}
if state.get("db")!=meta:
    if state.get("db",{}).get("sha256")!=OLD_SHA:
        raise ValueError("Refusing to overwrite another active State")
    state["db"]=meta
    data=json.dumps(state,ensure_ascii=False,indent=2,sort_keys=True).encode()
    api.create_commit(repo,repo_type="dataset",revision="main",parent_commit=rev,
      operations=[CommitOperationAdd(path_in_repo=STATE,path_or_fileobj=io.BytesIO(data))],
      commit_message="Adopt verified SB generation for the identical live V10 batch")
newrev=api.repo_info(repo,repo_type="dataset",revision="main").sha
if read(STATE,newrev)!=state:raise ValueError("Adoption verification failed")
print("FRT_IDENTICAL_SQL_CUTOVER="+json.dumps(meta,ensure_ascii=False),flush=True)
