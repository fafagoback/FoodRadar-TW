"""Read-only routing and capacity preflight for recurring FRT publications.

The live route is authoritative, not whichever replica has the newest rows.
Do not activate rotation until both origins support the route and both
replicas have their approved retirement mechanism.
"""
import json,re
from pathlib import Path
from urllib.request import Request,urlopen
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
