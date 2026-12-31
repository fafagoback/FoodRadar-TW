import sys,io,json,tempfile,gzip,csv
from pathlib import Path
from collections import Counter,defaultdict
import zstandard as zstd
from state_pack import load_shop
from artifact_vault import download_and_unpack
out=Path('results')
out.mkdir()
part=int(sys.argv[1])
with gzip.open(out/f'{part}.csv.gz','wt',encoding='utf8') as output:
 w=csv.writer(output)
 for name in Path('tools/names461.txt').read_text().splitlines()[part::5]:
  with tempfile.TemporaryDirectory() as d:
   download_and_unpack('52849495102',name,Path(d),timeout=900)
   p=next(Path(d).rglob('stores.jsonl.zst'))
   with (p.parent/'state.frames.zst').open('rb') as f,p.open('rb') as raw,zstd.ZstdDecompressor().stream_reader(raw) as stream:
    for line in io.TextIOWrapper(stream):
     r=json.loads(line)
     if not r['frame']: continue
     sid=r['store_uuid']
     off,size,sha,_=r['frame']
     f.seek(off)
     frame=f.read(size)
     store,products,quotes=load_shop(sid,{sid:[0,size,sha]},lambda a,b:frame[a:a+b])
     batches=defaultdict(set)
     for b,_,pid,*rest in quotes: batches[str(b)].add(pid)
     byid={p['product_uuid']:p for p in products}
     for b,ids in batches.items():
      if not b.startswith(('20261229','20261230','20261231')):continue
      prev=max((k for k in batches if k<b),default='')
      old=batches.get(prev,set())
      new=ids-old
      names={byid[i]['product_name'] for i in old}
      fresh=[i for i in sorted(new) if byid[i]['product_name'] not in names]
      w.writerow([sid,store['name'],b,prev,len(old),len(ids),len(new),len(fresh),len(old-ids),sum(byid[i]['first_seen']==b[:4]+'-'+b[4:6]+'-'+b[6:8]+'T'+b[8:10]+':'+b[10:12]+':'+b[12:14]+'+08:00' for i in ids),json.dumps([[byid[i]['product_name'],i] for i in fresh[:8]],ensure_ascii=False)])
   print('finished',name,flush=True)
