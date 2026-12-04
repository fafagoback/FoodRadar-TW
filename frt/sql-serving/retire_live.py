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
body=json.dumps({'generation':gen,'sha256':sha}).encode()
endpoint='https://fanffwnhkxpfhttylntw.supabase.co/rest/v1/rpc/frt_catalog_retire_rpc'
with urlopen(Request(endpoint,data=body,headers={'apikey':PUBLISHABLE_KEY,'Content-Type':'application/json','X-FR-Workflow-Token':token}),timeout=90) as r:result=json.load(r)
if result.get('active_generation')!=gen:raise RuntimeError('Retirement did not confirm active generation')
print('FRT_OLD_DB_RETIRED='+json.dumps(result),flush=True)
