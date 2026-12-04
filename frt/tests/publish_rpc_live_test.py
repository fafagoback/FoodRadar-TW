"""Real read-only RPC authentication and capacity test; no production writes."""
import os, json, time, urllib.request, urllib.parse, urllib.error
BASE="https://fanffwnhkxpfhttylntw.supabase.co/rest/v1/rpc/frt_catalog_publish_rpc"
KEY="sb_publishable_fsrieSLUXlq-_WDpPY9K_w_eO-dN_jT"
G="20990101000000_0000000000000000"
def token(aud):
    base=os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    url=base+("&" if "?" in base else "?")+urllib.parse.urlencode({"audience":aud})
    with urllib.request.urlopen(urllib.request.Request(url,headers={"Authorization":"Bearer "+os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]}),timeout=20) as r:
        return json.load(r)["value"]
def call(op,t,payload=None):
    headers={"apikey":KEY,"Content-Type":"application/json","X-FRT-Capacity-Measured":"v1"}
    if t:headers["X-FR-Workflow-Token"]=t
    start=time.perf_counter()
    req=urllib.request.Request(BASE,data=json.dumps({"op":op,"generation":G,"payload":payload or {}}).encode(),headers=headers)
    try:
        with urllib.request.urlopen(req,timeout=45) as r: status,data=r.status,json.load(r)
    except urllib.error.HTTPError as e:status,data=e.code,json.load(e)
    print("FRT_PUBLISH_RPC",op,status,round((time.perf_counter()-start)*1000,1),flush=True)
    return status,data
t=token("foodradar-tw:catalog-publish-test")
assert call("capacity",None)[0]==401
assert call("capacity","a.b.c")[0]==401
s,c=call("capacity",t);assert s==200 and int(c["project_database_bytes"])>0
s,v=call("version",t);assert s==200 and v["generation"]==c["active_generation"]
h,p,s=t.split(".");bad=("A" if s[0]!="A" else "B")+s[1:]
assert call("capacity",".".join((h,p,bad)))[0]==401
assert call("capacity",token("foodradar-tw:catalog-publish"))[0]==401
assert call("begin",t)[0]==401
assert call("finish",t)[0]==401
print("FRT_PUBLISH_RPC_READONLY=passed",flush=True)
print("FRT_PUBLISH_RPC_CAPACITY="+json.dumps(c),flush=True)
