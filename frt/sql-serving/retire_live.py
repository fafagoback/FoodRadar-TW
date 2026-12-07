"""Retire only the prior catalog after both website origins succeeded."""
import json,os,re
from urllib.request import Request,urlopen
from urllib.parse import urlencode
from publish import PUBLISHABLE_KEY
gen=os.environ['EXPECTED_GENERATION'];sha=os.environ['EXPECTED_SHA256']
if not re.fullmatch(r'\d{14}_[a-f0-9]{16}',gen) or not re.fullmatch(r'[a-f0-9]{64}',sha):raise ValueError('Invalid verified release')
url=os.environ['ACTIONS_ID_TOKEN_REQUEST_URL']
url+=('&' if '?' in url else '?')+urlencode({'audience':'foodradar-tw:catalog-retire'})
with urlopen(Request(url,headers={'Authorization':'Bearer '+os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']}),timeout=20) as r: token=json.load(r)['value']
from rotation import enabled,config,active_version,require_origins,choose_target,read_replica,retirement_plan
if enabled():
    if os.environ.get("PRODUCTION_VERIFIED")!="true":raise RuntimeError("Production browser verification required")
    settings=config()
    require_origins(settings)
    route=active_version(settings)
    if (route["generation"],route["sha256"])!=(gen,sha):raise RuntimeError("Route changed after website verification")
    ref=choose_target(route,settings)
    plan=retirement_plan(route,settings,read_replica(ref,settings))
    if plan is None:
        print("FRT_INACTIVE_DB_ALREADY_EMPTY",ref,flush=True)
        raise SystemExit(0)
    # Only the authenticated, provisioned server-side retirement interface is
    # allowed. Do not substitute an administrative SQL operation when absent.
    target=settings["projects"][ref]
    endpoint=target["read_endpoint"].replace("frt_catalog_read_rpc","frt_catalog_retire_inactive_rpc")
    body=json.dumps({k:v for k,v in plan.items() if k!="project_ref"}).encode()
    with urlopen(Request(endpoint,data=body,headers={"apikey":target["publishable_key"],"Content-Type":"application/json","X-FR-Workflow-Token":token}),timeout=90) as r:result=json.load(r)
    if result.get("active_generation")!=gen:raise RuntimeError("Inactive retirement not confirmed")
    if read_replica(ref,settings).get("error")!="catalog_not_ready":raise RuntimeError("Inactive replica still readable")
    if active_version(settings)!=route:raise RuntimeError("Active route changed during retirement")
    print("FRT_INACTIVE_DB_RETIRED="+json.dumps(result),flush=True)
    raise SystemExit(0)
body=json.dumps({'generation':gen,'sha256':sha}).encode()
endpoint='https://fanffwnhkxpfhttylntw.supabase.co/rest/v1/rpc/frt_catalog_retire_rpc'
with urlopen(Request(endpoint,data=body,headers={'apikey':PUBLISHABLE_KEY,'Content-Type':'application/json','X-FR-Workflow-Token':token}),timeout=90) as r:result=json.load(r)
if result.get('active_generation')!=gen:raise RuntimeError('Retirement did not confirm active generation')
print('FRT_OLD_DB_RETIRED='+json.dumps(result),flush=True)
