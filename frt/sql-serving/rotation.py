"""Authoritative dual-catalog routing and repeatable publication preflight.

The route is not inferred from the newest replica. Never change it before
candidate validation, or enable rotation before both readers and retirement
RPCs have been provisioned and verified.
"""
import json,re,subprocess,time
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.error import HTTPError
ROOT=Path(__file__).resolve().parents[2]
DB_LIMIT=500_000_000
def config():
    return json.loads((ROOT/"config.json").read_text())["sql_serving"]["rotation"]

def validate_route(route,settings):
    if not isinstance(route,dict) or route.get("mode") not in ("legacy","dual-v1"):
        raise ValueError("Invalid route mode")
    project=route.get("project_ref")
    if project not in settings["projects"] or len(settings["projects"])!=2:
        raise ValueError("Invalid route project")
    for ref,target in settings["projects"].items():
        if not re.fullmatch(r"[a-z0-9]+",ref) or target["read_endpoint"]!=f"https://{ref}.supabase.co/rest/v1/rpc/frt_catalog_read_rpc" or target["publish_endpoint"]!=f"https://{ref}.supabase.co/rest/v1/rpc/frt_catalog_publish_rpc":
            raise ValueError("Unexpected replica endpoint")
    batch=route.get("batch","");sha=route.get("sha256","")
    if not re.fullmatch(r"\d{14}",batch) or not re.fullmatch(r"[a-f0-9]{64}",sha) or route.get("generation")!=batch+"_"+sha[:16] or route.get("reader_format")!="native-indexed-v2":
        raise ValueError("Invalid route identity")
    return route

def read_route(settings=None):
    settings=settings or config()
    endpoint=settings["route_endpoint"]
    anchors=[v for ref,v in settings["projects"].items() if endpoint==f"https://{ref}.supabase.co/rest/v1/rpc/frt_catalog_route_rpc"]
    if len(anchors)!=1:raise ValueError("Unknown route authority")
    req=Request(endpoint,data=b"{}",headers={"Content-Type":"application/json","apikey":anchors[0]["publishable_key"],"Cache-Control":"no-store"})
    with urlopen(req,timeout=30) as r:route=json.load(r)
    return validate_route(route,settings)

def choose_target(route,settings):
    validate_route(route,settings)
    return next(ref for ref in settings["projects"] if ref!=route["project_ref"])

def capacity_preflight(route,settings,replica_capacity,measured_peak):
    target=choose_target(route,settings)
    local=replica_capacity[target]
    # No reclaim credit for active data or unrelated projects.
    if local.get("active_generation") is not None:
        raise ValueError("Inactive replica still has an unretired catalog")
    used=int(local["project_database_bytes"])
    reclaimed=int(local.get("replaceable_partition_bytes",0))
    peak=int(measured_peak)
    if not 0<=reclaimed<=used or peak<=0:
        raise ValueError("Invalid capacity measurements")
    projected=used-reclaimed+peak
    if projected>DB_LIMIT:
        raise ValueError(f"Inactive replica capacity exceeded: {projected}/{DB_LIMIT}")
    return {"target_project":target,"project_database_peak_bytes":projected}

ORIGINS=("https://fafagoback.github.io/FoodRadar-TW/","https://discount.monsterport.com/")

def enabled():
    return config().get("enabled") is True

def read_json(url,body=None,key=None,token=None):
    headers={"Cache-Control":"no-store"}
    if body is not None:headers["Content-Type"]="application/json"
    if key:headers["apikey"]=key
    if token:headers["X-FR-Workflow-Token"]=token
    req=Request(url,data=None if body is None else json.dumps(body).encode(),headers=headers)
    with urlopen(req,timeout=30) as response:return json.load(response)

def read_website_version(origin):
    if origin not in ORIGINS:
        raise ValueError("Unknown website origin")
    # Use the same HTTP transport as the existing live acceptance and cleanup.
    js="""(async()=>{const r=await fetch(process.argv[1]+'version.json?check='+Date.now(),
      {headers:{'Cache-Control':'no-cache'},signal:AbortSignal.timeout(15000)});
      if(!r.ok)throw Error('HTTP '+r.status);
      console.log(JSON.stringify(await r.json()));
    })().catch(e=>{console.error(e.message);process.exitCode=1})"""
    for attempt in range(3):
        result=subprocess.run(["node","-e",js,origin],capture_output=True,text=True,timeout=25)
        if result.returncode==0:
            return json.loads(result.stdout)
        print("FRT_WEBSITE_VERSION_RETRY",origin,result.stderr.strip()[:200],flush=True)
        if attempt<2:time.sleep(2)
    raise RuntimeError("Cannot verify website version: "+origin)

def require_origins(settings=None):
    # Static deployment and data publication are separate. No automatic release
    # branch promotion: both origins must already have the compatible reader.
    for origin in ORIGINS:
        version=read_website_version(origin)
        if version.get("storage")!="supabase-sql" or version.get("rotation_reader")!="dual-v1":
            raise ValueError("Rotation reader not deployed: "+origin)

def read_replica(ref,settings):
    target=settings["projects"][ref]
    return read_json(target["read_endpoint"],{"method":"version","args":[]},target["publishable_key"])

def verify_replica(ref,generation,batch,sha,settings):
    data=read_replica(ref,settings).get("data") or {}
    if (data.get("generation"),data.get("batch"),data.get("sha256"),data.get("reader_format"))!=(generation,batch,sha,"native-indexed-v2"):
        raise ValueError("Candidate replica has no verified release")
    return data

def active_version(settings=None):
    settings=settings or config()
    return read_route(settings)

def publication_target(route,settings,generation,sha):
    validate_route(route,settings)
    batch=generation[:14]
    if not re.fullmatch(r"\d{14}_[a-f0-9]{16}",generation) or not re.fullmatch(r"[a-f0-9]{64}",sha) or generation!=batch+"_"+sha[:16]:
        raise ValueError("Invalid source release identity")
    if route["generation"]==generation and route["sha256"]==sha:return route["project_ref"]
    if batch<route["batch"] or generation==route["generation"]:raise ValueError("Refusing older or conflicting publication")
    return choose_target(route,settings)

def require_candidate(route,settings,gen,sha,capacity):
    ref=publication_target(route,settings,gen,sha)
    if capacity.get("active_generation") not in (None,gen):
        raise ValueError("Inactive replica still contains an unretired generation; retry authenticated retirement before publication")
    return ref

def switch_after_upload(route,settings,ref,gen,sha,token):
    """One authenticated switch RPC immediately after the upload finish receipt."""
    if publication_target(route,settings,gen,sha)!=ref:
        raise ValueError("Incorrect publication target")
    anchor=settings["route_endpoint"].split("/rest/v1/rpc/")[0]
    key=next(v["publishable_key"] for k,v in settings["projects"].items() if anchor=="https://"+k+".supabase.co")
    body={"expected_generation":route["generation"],"target_project":ref,"target_generation":gen,"target_sha":sha}
    result=read_json(anchor+"/rest/v1/rpc/frt_catalog_switch_rpc",body,key,token)
    if (result.get("project_ref"),result.get("generation"),result.get("sha256"))!=(ref,gen,sha):
        raise ValueError("Route switch not acknowledged")
    return result

switch_verified=switch_after_upload

def retirement_plan(route,settings,old_version):
    """Read-only plan for a previously verified catalog on the inactive replica."""
    validate_route(route,settings)
    if route["mode"]!="dual-v1":raise ValueError("Rotation route is not active")
    if old_version.get("error")=="catalog_not_ready":return None
    old=old_version.get("data") or {}
    generation=old.get("generation","");sha=old.get("sha256","");batch=old.get("batch","")
    if (not re.fullmatch(r"[0-9]{14}",batch) or not re.fullmatch(r"[a-f0-9]{64}",sha)
        or generation!=batch+"_"+sha[:16] or batch>route["batch"] or generation==route["generation"] or old.get("reader_format")!="native-indexed-v2"):
        raise ValueError("Inactive replica is not an older verified generation")
    return {"project_ref":choose_target(route,settings),"old_generation":generation,"old_sha":sha,
            "new_generation":route["generation"],"new_sha":route["sha256"]}


def require_retirement_rpcs(settings=None):
    """Check the provisioned RPCs without authentication or any valid identity.

    The expected result is rejection by the existing authorization gate. A
    missing RPC or unexpected success is a hard configuration error. This
    never sends a workflow token or a valid retirement identity.
    """
    settings=settings or config()
    invalid={"old_generation":None,"old_sha":None,"new_generation":None,"new_sha":None}
    for ref,entry in settings["projects"].items():
        endpoint=entry["read_endpoint"].replace("frt_catalog_read_rpc","frt_catalog_retire_inactive_rpc")
        try:
            read_json(endpoint,invalid,entry["publishable_key"])
        except HTTPError as error:
            if error.code==401:
                try:body=json.loads(error.read())
                except (ValueError,OSError):body={}
                if body.get("error")=="invalid_workflow_token":continue
            raise ValueError("Retirement interface not ready: "+ref) from error
        raise ValueError("Retirement authorization gate did not reject invalid request: "+ref)

def require_ready(settings=None):
    settings=settings or config()
    if not settings.get("enabled"):return None
    return read_route(settings)

if __name__=="__main__":
    route=require_ready()
    print("FRT_ROTATION_PREFLIGHT="+json.dumps(route if route else {"enabled":False}),flush=True)
