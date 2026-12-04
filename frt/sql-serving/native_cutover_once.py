"""One-shot actual publication of the previously measured exact native V2 dataset."""
import io,json,os,sys,subprocess,tempfile
from pathlib import Path
from huggingface_hub import HfApi,CommitOperationAdd,hf_hub_download
from publish import prepare,publish,RemoteTransport,PUBLISH_RPC_ENDPOINT
from sql_native_layout import transform
ROOT=Path(__file__).resolve().parents[2]
OLD="20261203013838_6b5ba0cced5aad47"
NEW="20261203013838_d1b772277e0c88f0"
BATCH="20261203013838"
MEASURED_PEAK=218693632
STATE="State/current/receipt.json"
cfg=json.loads((ROOT/"config.json").read_text());repo=cfg["hf_repo_id"]
os.chdir(ROOT)
t=RemoteTransport(PUBLISH_RPC_ENDPOINT)
ptr=t.call("version",NEW,{})
if ptr["generation"] not in (OLD,NEW):raise ValueError("Active source changed; do not overwrite")
api=HfApi(token=os.environ["HF_TOKEN"])
rev=api.repo_info(repo_id=repo,repo_type="dataset",revision="main").sha
def read_state(revision):
    return json.loads(Path(hf_hub_download(repo,STATE,repo_type="dataset",revision=revision,token=api.token)).read_text())
state=read_state(rev)
if state["batch_id"]!=BATCH or state["db"]["generation"] not in (OLD,NEW):raise ValueError("State source changed")
if ptr["generation"]==OLD:
    subprocess.run([sys.executable,"frt/tests/sql_rpc_experiment_source.py"],check=True)
    src=ROOT/"sizing-input/catalog.db"
    with tempfile.TemporaryDirectory(prefix="frt-cutover-") as temp:
        temp=Path(temp);core=temp/"core";out=temp/"projection";out.mkdir();spool=temp/"spool";spool.mkdir()
        subprocess.run(["git","init","-q",str(core)],check=True)
        subprocess.run(["git","-C",str(core),"fetch","-q","--depth=1","https://github.com/fafagoback/FoodRadar.git",cfg["fr_reader_sha"]],check=True)
        subprocess.run(["git","-C",str(core),"checkout","-q","--detach","FETCH_HEAD"],check=True)
        (core/"package.json").write_text('{"type":"module","private":true}')
        subprocess.run(["npm","install","--no-save","--ignore-scripts","fzstd@0.1.1","@msgpack/msgpack@3.1.3"],cwd=core,check=True)
        (core/"web/vendor").mkdir(exist_ok=True)
        (core/"web/vendor/catalog-codecs.mjs").write_text('export {decompress} from "fzstd"; export {decode} from "@msgpack/msgpack";\n')
        subprocess.run(["node","--max-old-space-size=4096","frt/sql-serving/project.mjs",str(src),str(core),str(out)],check=True)
        converted=temp/"native-sql";transform(src,converted)
        g,m=prepare(converted,out,spool)
        if g!=NEW or m["stores"]!=77144 or m["products"]!=5089452:raise ValueError("Source does not match measured full catalog")
        cap=t.call("capacity",g,{})
        if cap["version_num"]!="170006" or cap["block_size"]!="8192" or int(cap["project_database_bytes"])-int(cap["replaceable_partition_bytes"])+MEASURED_PEAK>500000000:raise ValueError("Previously measured exact data no longer fits")
        print("FRT_NATIVE_CUTOVER_START="+g,flush=True)
        t.capacity_measured=True
        result=publish(t,g,m,spool)
        assert result["status"]=="active"
        size=m["source_bytes"]
        print("FRT_NATIVE_CUTOVER_PUBLISHED="+json.dumps(result),flush=True)
    ptr=t.call("version",NEW,{})
else:
    size=218603520
    print("FRT_NATIVE_ALREADY_ACTIVE: skip all upload and conversion",flush=True)
if ptr["generation"]!=NEW or ptr["batch"]!=BATCH:raise ValueError("Native release not active")
current_rev=api.repo_info(repo_id=repo,repo_type="dataset",revision="main").sha
current=read_state(current_rev)
if current!=state:raise ValueError("Concurrent State update; do not overwrite")
meta={**state["db"],"format":"foodradar-supabase-sql-v2","generation":NEW,"sha256":ptr["sha256"],"batch":BATCH,"size":size,"reader_format":"native-indexed-v2"}
if current["db"]!=meta:
    current["db"]=meta
    api.create_commit(repo,repo_type="dataset",revision="main",parent_commit=current_rev,operations=[CommitOperationAdd(path_in_repo=STATE,path_or_fileobj=io.BytesIO(json.dumps(current,ensure_ascii=False,sort_keys=True,indent=2).encode()))],commit_message="Activate native SQL reader for identical verified FRT batch")
print("FRT_NATIVE_CUTOVER_STATE="+json.dumps(meta),flush=True)
