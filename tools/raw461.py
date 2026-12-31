import csv,gzip,hashlib,json,tempfile,tarfile,orjson
from pathlib import Path
from collections import Counter
from artifact_vault import download_and_unpack
from raw_store_input import StoreEvidence,manifest_tasks,evidence_paths
from hf_index import read_index
from catalog_complete import _catalog_entries
out=Path('results')
out.mkdir()
def items(task,index,read):
 data={}
 ev=StoreEvidence(index,read)
 def body(path):
  raw=ev.extractfile(tarfile.TarInfo(path)).read()
  assert hashlib.sha256(raw).hexdigest()==index[path][4]
  return orjson.loads(raw)
 name=''
 for s in task['captures']:
  if s.get('inactive') or not s.get('response_path'):continue
  store=body(s['response_path']).get('data') or {}
  name=store.get('title') or store.get('name') or ''
  def sections():
   for group in (store.get('catalogSectionsMap') or {}).values():
    if isinstance(group,list):yield from group
   for page in s.get('catalog_responses') or []:
    yield from _catalog_entries(body(page['path']))[1]
  for section in sections():
   if not isinstance(section,dict):continue
   for p in (((section.get('payload') or {}).get('standardItemsPayload') or {}).get('catalogItems') or []):
    if not isinstance(p,dict):continue
    pid=p.get('uuid') or p.get('itemUuid') or p.get('id')
    if pid:data[str(pid)]=str(p.get('title') or p.get('name') or '')
 return name,data
with tempfile.TemporaryDirectory() as d:
 tables=[]
 for n,r in [(455,52486791374),(459,52675876485)]:
  root=Path(d)/str(n)
  for label in ['fr-current-raw-metadata','fr-current-raw']:
   download_and_unpack(str(r),label,root,timeout=1200)
  m=orjson.loads(next(root.rglob('manifest.json')).read_bytes())
  with next(root.rglob('capture.index.json.zst')).open('rb') as f:idx=read_index(f)
  tasks,_=manifest_tasks(m)
  frames={k:v for group in [*idx['stores'].values(),idx['non_db_responses']] for k,v in group.items()}
  assert {k:v[4] for k,v in frames.items()}==m['responses']
  fp=next(root.rglob('capture.frames.zst')).open('rb')
  def read(a,b,f=fp):f.seek(a);return f.read(b)
  tables.append((tasks,frames,read))
  del idx,m
  print(n,len(tasks),flush=True)
 with gzip.open(out/'delta.csv.gz','wt') as f,open(out/'counts.csv','w') as g:
  w=csv.writer(f)
  c=csv.writer(g)
  for j,sid in enumerate(sorted(tables[0][0].keys()&tables[1][0].keys())):
   (x,a),(y,b)=[items(t[sid],i,r) for t,i,r in tables]
   names=set(a.values())
   plus=b.keys()-a.keys()
   c.writerow([sid,y or x,len(a),len(b),len(plus),len(a.keys()-b.keys()),sum(b[i] in names for i in plus)])
   for i in sorted(plus):w.writerow([sid,i,b[i],int(b[i] in names)])
   if j%500==0: print(j,flush=True)
