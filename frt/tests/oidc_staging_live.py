import os, json, time, urllib.request, urllib.parse, urllib.error, statistics, base64
URL="https://unapiwajmgqqtdkixaab.supabase.co/rest/v1/rpc/frt_pool_oidc_staging"
KEY="sb_publishable_L09XC4Tekm6cZaPTTczm3g_Aap-SOSy"
def token(aud):
    base=os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    url=base+("&" if "?" in base else "?")+urllib.parse.urlencode({"audience":aud})
    with urllib.request.urlopen(urllib.request.Request(url,headers={"Authorization":"Bearer "+os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]}),timeout=20) as r:
        return json.load(r)["value"]
def call(t=None):
    headers={"apikey":KEY,"Content-Type":"application/json"}
    if t is not None: headers["X-FR-Workflow-Token"]=t
    start=time.perf_counter()
    req=urllib.request.Request(URL,data=b"{}",headers=headers)
    try:
        with urllib.request.urlopen(req,timeout=30) as r:
            return r.status,json.load(r),round((time.perf_counter()-start)*1000,1)
    except urllib.error.HTTPError as e:
        try: data=json.load(e)
        except Exception: data={}
        return e.code,data,round((time.perf_counter()-start)*1000,1)
def expect(name,t,status):
    got,body,ms=call(t)
    print(f"FRT_OIDC_TEST {name} HTTP={got} ms={ms} verified={body.get('verified') is True}",flush=True)
    assert got==status,f"{name}: expected {status}, got {got}, error={body.get('code') or body.get('error')} diagnostic={body.get('diagnostic')}"
    if status==200:
        assert body.get("verified") is True and body.get("run_id")==os.environ["GITHUB_RUN_ID"]
    return ms
t=token("foodradar-tw:pool-rpc-test")
def decode_public(part): return json.loads(base64.urlsafe_b64decode(part+"="*((-len(part))%4)))
hh,cc=map(decode_public,t.split(".")[:2])
print("FRT_SAFE_CLAIMS="+json.dumps({k:cc.get(k) for k in ("iss","aud","repository_id","repository","ref","workflow_ref","sub","event_name","run_id","run_attempt","iat","exp","nbf")})+" header="+json.dumps({k:hh.get(k) for k in ("alg","kid")}),flush=True)
expect("missing",None,401)
expect("malformed","a.b.c",401)
expect("real_signed_token",t,200)
h,p,s=t.split(".")
s2=("A" if s[0]!="A" else "B")+s[1:]
expect("forged_signature",".".join((h,p,s2)),401)
payload=json.loads(base64.urlsafe_b64decode(p+"="*((-len(p))%4)))
payload["run_id"]="99999999"
p2=base64.urlsafe_b64encode(json.dumps(payload,separators=(",",":")).encode()).decode().rstrip("=")
expect("tampered_claim",".".join((h,p2,s)),401)
expect("wrong_audience",token("foodradar-tw:task-pool"),401)
times=[expect("repeat_"+str(i),t,200) for i in range(5)]
print("FRT_OIDC_BENCHMARK="+json.dumps({"n":len(times),"median_ms":statistics.median(times),"max_ms":max(times)}),flush=True)
