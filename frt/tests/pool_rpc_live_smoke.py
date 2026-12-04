"""Read-only verification of the actual main-workflow OIDC path."""
import os,sys,json,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pool_rpc import ENDPOINT, PUBLISHABLE_KEY
import urllib.request, urllib.parse, urllib.error
def tok(aud):
    base=os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    url=base+("&" if "?" in base else "?")+urllib.parse.urlencode({"audience":aud})
    with urllib.request.urlopen(urllib.request.Request(url,headers={"Authorization":"Bearer "+os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]}),timeout=20) as r:
        return json.load(r)["value"]
def call(phase,op,args,token):
    start=time.perf_counter()
    req=urllib.request.Request(ENDPOINT,data=json.dumps({"phase":phase,"op":op,"args":args}).encode(),
        headers={"apikey":PUBLISHABLE_KEY,"Content-Type":"application/json","X-FR-Workflow-Token":token})
    with urllib.request.urlopen(req,timeout=30) as r:
        data=json.load(r)
    print("FRT_POOL_RPC_LIVE="+json.dumps({"phase":phase,"op":op,"ms":round((time.perf_counter()-start)*1000,1),"result":data}),flush=True)
    assert isinstance(data,dict)
    return data
for phase,aud,op,args in [
    ("crawl","foodradar-tw:task-pool","control",{"action":"status"}),
    ("db","foodradar:db-pool","status",{}),
]:
    t=tok(aud)
    assert call(phase,op,args,t)=={}
    # A historical pool status query is read-only and must preserve resume identity.
    if os.environ['GITHUB_EVENT_NAME']=='workflow_dispatch':
        old=call(phase,op,{**args,"pool_run_id":"47209829097","pool_attempt":1},t)
        assert all(isinstance(x,int) for x in old.values())
    try: call(phase,op,args,"invalid.token.value")
    except urllib.error.HTTPError as ex: assert ex.code==401
    else: raise AssertionError("invalid token was accepted")
# Verify the real bootstrapped crawler and DB clients, not just hand-written HTTP.
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"src"))
from sb_task_pool import SupabaseQueue
from db_task_pool import DBTaskPool
q=SupabaseQueue(None,os.environ["GITHUB_RUN_ID"],int(os.environ["GITHUB_RUN_ATTEMPT"]))
d=DBTaskPool()
assert q._rpc_client.endpoint==ENDPOINT and d._rpc_client.endpoint==ENDPOINT
assert q.control("status")=={} and d.status()=={}
assert q.metrics()["rpc_calls"]==1
print("FRT_POOL_RPC_ACTUAL_CLIENTS=passed",flush=True)
print("FRT_POOL_RPC_MAIN_SMOKE=passed",flush=True)
