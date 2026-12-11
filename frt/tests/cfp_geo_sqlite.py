"""Geographic SQLite shard benchmark. Immutable GitHub Artifact only."""
import csv, hashlib, json, math, sys, time
from pathlib import Path
from collections import Counter
import numpy as np
import msgpack, zstandard as zstd
import shapely as sh
from shapely.geometry import Point, Polygon, MultiPoint, box
from shapely.strtree import STRtree
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'sql-serving'))
from sql_native_codec import decode
root=Path(sys.argv[1]); out=Path(sys.argv[2]); out.mkdir(parents=True,exist_ok=True)
man=json.loads((root/'manifest.json').read_text()); spool=root/'spool'
def rows(table):
    name='FRT_'+table; spec=man['tables'][name]; n=0
    for i,h in enumerate(spec['sha256']):
        data=(spool/name/f'{i:05}.json').read_bytes()
        assert hashlib.sha256(data).hexdigest()==h,(name,i)
        for row in json.loads(data):
            n+=1
            assert row['generation']==man['batch']+'_'+man['sha256'][:16]
            row.pop('generation'); yield row
    assert n==spec['rows'],name
# Verify every file, including history and detail files not required for search.
for table,spec in man['tables'].items():
    folder=spool/table
    assert spec['chunks']==len(spec['sha256'])
    assert {p.name for p in folder.glob('*.json')}=={f'{i:05}.json' for i in range(spec['chunks'])}
    for i,h in enumerate(spec['sha256']):
        assert hashlib.sha256((folder/f'{i:05}.json').read_bytes()).hexdigest()==h
print('Source verified',man['batch'],man['stores'],man['products'],flush=True)
points=list(rows('delivery_scope')); pts={p['id']:p for p in points}
assert len(points)==1694
tri=next(json.loads(r['value']) for r in rows('relational_meta') if r['key']=='delivery_triangles')
# Same full source rows for each format. Keep exact prices, ranks, flags, timestamps.
stores={r['id']:r for r in rows('relational_stores')}
assert len(stores)==man['stores']
def coord(r):
    return (r['geo_lat'],r['geo_lon'],r['geo_active']) if r['geo_override'] else (r['lat'],r['lon'],bool(r['active']))
search={}; fields=['name_ids','category_ids','price_ids','flags','discount_pct','savings','verified_pct','seen_ids','first_ids']
for r in rows('search_store'):
    n=len(r['name_ids']); assert all(len(r[f])==n for f in fields)
    search[r['store_id']]=[np.asarray(r[f],dtype='<f8' if f in ('discount_pct','savings','verified_pct') else '<i8') for f in fields]
assert sum(len(v[0]) for v in search.values())==man['products']
prices={r['id']:r for r in rows('relational_prices')}
times={r['id']:r['epoch_ms'] for r in rows('search_time')}
texts={}
for r in rows('search_text'):
    for i,norm in enumerate(r['norms']):
        texts[(r['kind'],r['segment']*2048+i)]=(norm,r['ranks'][i] if r['ranks'] else 0,r['vals'][i] if r['vals'] else '')
names={}
for r in rows('dictionary'):
    if r['key'].startswith('product_name:'):
        offset=int(r['key'].split(':')[1])*2048
        for i,name in enumerate(decode(bytes.fromhex(r['payload'][2:]))): names[offset+i]=name

import sqlite3, apsw, shutil
from collections import defaultdict
from scipy.spatial import cKDTree
from concurrent.futures import ThreadPoolExecutor
PAGE=4096; FILE=20*1024*1024
def xy(lat,lon): return lon*100.,lat*111.
pcoords=np.array([xy(p['lat'],p['lon']) for p in points])
tree=cKDTree(pcoords)
def valid(r):
    lat,lon,_=coord(r)
    return lat is not None and lon is not None and math.isfinite(lat) and math.isfinite(lon) and -90<=lat<=90 and -180<=lon<=180
def realgeo(r):
    lat,lon,_=coord(r)
    return valid(r) and not (lat==0 and lon==0)
owners={}; groups=defaultdict(list)
for sid,st in sorted(stores.items()):
    region=int(points[int(tree.query(xy(*coord(st)[:2]))[1])]['id']) if realgeo(st) else 0
    owners[sid]=region;groups[region].append(sid)
assert len(owners)==len(stores)
assert sum(len(search[s][0]) for ids in groups.values() for s in ids if s in search)==man['products']
data=out/'db'; data.mkdir()
files={}; stat=[]
def rowpack(v):return msgpack.packb(v,use_bin_type=True)
schema="""
CREATE TABLE stores(sid INTEGER PRIMARY KEY, norm TEXT, rating REAL, name_rank INTEGER, info BLOB);
CREATE TABLE names(id INTEGER PRIMARY KEY, name TEXT, norm TEXT, rank INTEGER);
CREATE TABLE cats(id INTEGER PRIMARY KEY, name TEXT, norm TEXT);
CREATE TABLE prices(id INTEGER PRIMARY KEY, original INTEGER, effective INTEGER, quantity INTEGER, promotion TEXT);
CREATE TABLE times(id INTEGER PRIMARY KEY, epoch INTEGER);
CREATE TABLE products(sid INTEGER, ord INTEGER, nid INTEGER, cid INTEGER, pid INTEGER, flags INTEGER, discount REAL, savings REAL, verified REAL, seen INTEGER, first INTEGER, unit INTEGER, PRIMARY KEY(sid,ord)) WITHOUT ROWID;
"""
for idx,(region,ids) in enumerate(sorted(groups.items())):
    path=data/f'{region}.sqlite'; db=sqlite3.connect(path)
    db.execute(f'PRAGMA page_size={PAGE}');db.execute('PRAGMA journal_mode=OFF');db.execute('PRAGMA synchronous=OFF')
    db.executescript(schema)
    nset=set();cset=set();pset=set();tset=set(); n=0
    with db:
        db.executemany('INSERT INTO stores VALUES(?,?,?,?,?)',[(s,stores[s].get('search_norm') or '',stores[s].get('rating') or 0,stores[s].get('name_rank') or 0,rowpack(stores[s])) for s in ids])
        for s in ids:
            if s not in search:continue
            cols=search[s]
            n+=len(cols[0])
            nset.update(map(int,cols[0]));cset.update(map(int,cols[1]));pset.update(map(int,cols[2]));tset.update(map(int,cols[7]));tset.update(map(int,cols[8]))
            def prod():
                for i,(ni,ci,pi,fl,di,sa,ve,se,fi) in enumerate(zip(*(v.tolist() for v in cols))):
                    eff=prices[pi]['effective_cents']
                    unit=eff if fl&128 and eff is not None and eff>0 else None
                    yield s,i,ni,ci,pi,fl,di,sa,ve,se,fi,unit
            db.executemany('INSERT INTO products VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',prod())
        db.executemany('INSERT INTO names VALUES(?,?,?,?)',[(i,names[i],texts[0,i][0],texts[0,i][1]) for i in sorted(nset)])
        db.executemany('INSERT INTO cats VALUES(?,?,?)',[(i,texts[1,i][2],texts[1,i][0]) for i in sorted(cset)])
        db.executemany('INSERT INTO prices VALUES(?,?,?,?,?)',[(i,prices[i]['original_cents'],prices[i]['effective_cents'],prices[i]['quantity'],prices[i]['promotion']) for i in sorted(pset)])
        db.executemany('INSERT INTO times VALUES(?,?)',[(i,times[i]) for i in sorted(tset)])
        db.execute('CREATE INDEX discount_idx ON products(sid,discount DESC,savings,ord) WHERE (flags&1)<>0 AND (flags&2)<>0')
        db.execute('CREATE INDEX new_idx ON products(sid,unit,ord) WHERE (flags&1)<>0 AND (flags&16)<>0')
        db.execute('CREATE INDEX promo_idx ON products(sid,unit,ord) WHERE (flags&1)<>0 AND (flags&64)<>0')
    db.execute('ANALYZE'); db.commit()
    assert db.execute('SELECT count(*) FROM products').fetchone()[0]==n
    assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'
    db.close()
    size=path.stat().st_size; files[region]=size
    stat.append(dict(region=region,stores=len(ids),products=n,bytes=size,physical_files=math.ceil(size/FILE),names=len(nset),categories=len(cset),prices=len(pset)))
    if (idx+1)%50==0:print('DBs',idx+1,'/',len(groups),'products',sum(x['products'] for x in stat),flush=True)
assert sum(s['products'] for s in stat)==man['products']
print('SQLite total bytes',sum(files.values()),'regions',len(files),flush=True)
# Compact global delivery index; every store assigned once, including unknown coordinates.
geo={'points':[[p['id'],p['lat'],p['lon'],p['store_ids']] for p in points],'triangles':tri,
     'stores':[[s,owners[s],*coord(st)] for s,st in sorted(stores.items())],
     'file_sizes':files}
geob=zstd.ZstdCompressor(level=9).compress(rowpack(geo));(out/'geo.zst').write_bytes(geob)
# Exact existing radius and triangle union. Conservative candidate routing then exact filter.
active={s:coord(st) for s,st in stores.items() if s in search and coord(st)[2]}
geoids=[s for s in active if realgeo(stores[s])]
coords=np.array([active[s][:2] for s in geoids])
atree=cKDTree(np.array([xy(*v) for v in coords]))
sets={p['id']:set(p['store_ids']) for p in points}
tri=sorted(tri,key=lambda t:t[:3]); tr=np.array([t[3:] for t in tri])
common=[set.intersection(*(sets[i] for i in t[:3]))&active.keys() for t in tri]
def scope(a,b,r):
    # Exact source's latitude guard and spherical distance after broad lookup.
    candidates=np.array(atree.query_ball_point(xy(a,b),r*1.12),dtype=int)
    v=coords[candidates]
    dlat=np.radians(v[:,0]-a);dlon=np.radians(v[:,1]-b)
    h=np.sin(dlat/2)**2+np.cos(math.radians(a))*np.cos(np.radians(v[:,0]))*np.sin(dlon/2)**2
    d=6371.*2*np.arcsin(np.sqrt(np.clip(h,0,1)))
    near={geoids[i] for i,ok in zip(candidates,(np.abs(v[:,0]-a)<=r/110.)&(d<=r)) if ok}
    x,y,u,w0,w,z=tr.T
    c1=(w0-y)*(a-x)-(u-x)*(b-y);c2=(z-w0)*(a-u)-(w-u)*(b-w0);c3=(y-z)*(a-w)-(x-w)*(b-z)
    mask=(a>=np.minimum(np.minimum(x,u),w)-1e-10)&(a<=np.maximum(np.maximum(x,u),w)+1e-10)&(b>=np.minimum(np.minimum(y,w0),z)-1e-10)&(b<=np.maximum(np.maximum(y,w0),z)+1e-10)&(((c1>=-1e-10)&(c2>=-1e-10)&(c3>=-1e-10))|((c1<=1e-10)&(c2<=1e-10)&(c3<=1e-10)))
    m=np.flatnonzero(mask); remote=common[int(m[0])]-near if len(m) else set()
    by=defaultdict(list)
    for s in sorted(near|remote):by[owners[s]].append(s)
    return by,near,remote
def statements(ids,kind):
    wh='p.sid IN ('+','.join(map(str,ids))+') AND (p.flags&1)<>0'
    join=' JOIN stores s ON p.sid=s.sid '
    key='p.unit'
    if kind=='discounts':
        wh+=' AND (p.flags&2)<>0 AND p.discount>=30 AND p.savings>=0';key='-p.discount'
    elif kind=='new':wh+=' AND (p.flags&16)<>0'
    elif kind=='promos':wh+=' AND (p.flags&64)<>0'
    elif kind=='milk':
        join+=' JOIN names n ON n.id=p.nid JOIN cats c ON c.id=p.cid '
        wh+=" AND (instr(n.norm,'牛奶')>0 OR instr(c.norm,'牛奶')>0 OR instr(s.norm,'牛奶')>0)"
    frm=' FROM products p'+join+' WHERE '+wh
    return ['SELECT count(*)'+frm,'SELECT p.sid,p.ord,'+key+' AS k,s.rating'+frm+' ORDER BY k IS NULL,k,s.rating DESC,p.sid,p.ord LIMIT 50']
def merge(results):
    allrows=[r for _,rs in results for r in rs]
    allrows.sort(key=lambda r:(r[2] is None,r[2] if r[2] is not None else 0,-r[3],r[0],r[1]))
    return sum(n for n,_ in results),allrows[:50]
# Native SQLite VFS interception: accurately measure aligned cold range bytes,
# not a claim of actual HTTP latency. Range pages cached within each query.
class ReadFile(apsw.VFSFile):
    def __init__(self,name,flags,vfs):
        super().__init__('unix',name,flags); self.vfs=vfs;self.blocks={};self.size=self.xFileSize()
    def xRead(self,amount,offset):
        lo=offset//self.vfs.block;hi=(offset+amount-1)//self.vfs.block
        result=[]
        for i in range(lo,hi+1):
            if i not in self.blocks:
                start=i*self.vfs.block;n=min(self.vfs.block,self.size-start)
                if n<=0:return super().xRead(amount,offset)
                self.blocks[i]=super().xRead(n,start)
                self.vfs.bytes+=n;self.vfs.requests+=1;self.vfs.parts.add(start//FILE)
            result.append(self.blocks[i])
        return b''.join(result)[offset-lo*self.vfs.block:offset-lo*self.vfs.block+amount]
class RangeVFS(apsw.VFS):
    def __init__(self):
        super().__init__('cfp_range','unix');self.reset()
    def reset(self,block=PAGE):self.bytes=0;self.requests=0;self.parts=set();self.block=block
    def xOpen(self,name,flags):return ReadFile(name,flags,self)
vfs=RangeVFS()
def run_shard(region,sql,block=PAGE):
    vfs.reset(block); uri=(data/f'{region}.sqlite').resolve().as_uri()+'?immutable=1'
    db=apsw.Connection(uri,flags=apsw.SQLITE_OPEN_READONLY|apsw.SQLITE_OPEN_URI,vfs='cfp_range')
    try:
        n=next(db.execute(sql[0]))[0]; rs=list(db.execute(sql[1]))
    finally:db.close()
    return (n,rs),vfs.bytes,vfs.requests,len(vfs.parts)
def run_case(by,kind,block=PAGE,plan=False):
    t=time.perf_counter();rr=[];b=q=f=0;parts=[]
    for region,ids in sorted(by.items()):
        sql=statements(ids,kind)
        res,nb,nq,nf=run_shard(region,sql,block);rr.append(res);b+=nb;q+=nq;f+=nf
        if plan:parts.append({'region':region,'sql':sql,'expected':[res[0],res[1]],'size':files[region]})
    n,top=merge(rr)
    return dict(bytes=b,requests=q,physical_files=f,shards=len(by),matches=n,runner_sql_ms=round((time.perf_counter()-t)*1000,2),top=top,parts=parts)
scopes=[];results=[];browser=[]
for i,p in enumerate(points):
    for radius in (3,5):
        by,near,remote=scope(p['lat'],p['lon'],radius)
        scopes.append(dict(point=p['id'],lat=p['lat'],lon=p['lon'],radius=radius,near_stores=len(near),remote_stores=len(remote),shards=len(by),physical_files=sum(math.ceil(files[k]/FILE) for k in by),full_shard_bytes=sum(files[k] for k in by),candidate_products=sum(len(search[s][0]) for ids in by.values() for s in ids)))
        if radius!=5:continue
        for kind in ('discounts','new','promos','global','milk'):
            d=run_case(by,kind);d.pop('top');d.pop('parts')
            results.append(dict(point=p['id'],lat=p['lat'],lon=p['lon'],radius=radius,kind=kind,**d))
    if (i+1)%50==0:print('All-point SQL',i+1,'/',len(points),flush=True)
# Densest, typical inhabited and geographically specified cases: actual browser
# benchmark gets full shards, not sampled store/product data.
inh=sorted((x for x in scopes if x['radius']==5 and x['candidate_products']>0),key=lambda x:x['candidate_products'])
def nearest(lat,lon):return min(inh,key=lambda x:(x['lat']-lat)**2+(x['lon']-lon)**2)
cases=[('dense',inh[-1]),('median',inh[len(inh)//2]),('Taipei',nearest(25.0478,121.5170)),('Taichung',nearest(24.137,120.686)),('Kaohsiung',nearest(22.627,120.301)),('Hualien',nearest(23.992,121.601))]
for label,p in cases:
    by,_,_=scope(p['lat'],p['lon'],5)
    for kind in ('discounts','global','milk'):
        d=run_case(by,kind,plan=True)
        d64=run_case(by,kind,block=65536)
        assert d['matches']==d64['matches'] and d['top']==d64['top']
        browser.append(dict(label=label,point=p['point'],kind=kind,**d,block64_bytes=d64['bytes'],block64_requests=d64['requests']))
# Split raw SQLite bytes strictly below Pages 25 MiB cap. All files use same immutable generation.
for region,size in files.items():
    path=data/f'{region}.sqlite'; target=out/'static'/str(region);target.mkdir(parents=True)
    with path.open('rb') as fd:
        for i in range(math.ceil(size/FILE)):
            b=fd.read(FILE);(target/f'db.{i:03}').write_bytes(b)
        assert not fd.read(1)
    assert sum(p.stat().st_size for p in target.iterdir())==size
# Existing separate native history/detail bodies kept once; compressed size only,
# no browser card/detail reader yet. Include all native dictionary/index blobs as
# an upper-bound supplement (some text overlaps search shard dictionary).
supp={}
for table in ('history_chunks','shop_chunks','uuid_chunks','dictionary','relational_frontend_index','relational_meta'):
    total=0;cnt=0
    for r in rows(table):
        raw=bytes.fromhex(r['payload'][2:]) if 'payload' in r else rowpack(r)
        total+=len(zstd.ZstdCompressor(level=3).compress(raw));cnt+=1
    supp[table]={'bytes':total,'records':cnt}
def summarize(vals):
    s=sorted(vals);return {'n':len(s),'mean':round(sum(s)/len(s),2),'p50':s[math.ceil(len(s)*.5)-1],'p95':s[math.ceil(len(s)*.95)-1],'max':s[-1]} if s else {}
report={'artifact_id':16303489566,'batch':man['batch'],'source_stores':len(stores),'source_products':man['products'],'stored_products':sum(s['products'] for s in stat),'region_points':len(points),'nonempty_databases':len(files),'unknown_coordinate_stores':len(groups.get(0,[])),'sqlite_bytes':sum(files.values()),'geo_bytes':len(geob),'physical_db_files':sum(s['physical_files'] for s in stat),'max_region_db':max(files.values()),'native_supplement':supp,'total_with_native_supplement':sum(files.values())+len(geob)+sum(x['bytes'] for x in supp.values()),'scope_stats':{},'query_stats':{},'baseline_comparison_scope':'Search SQL only, native details not yet queried; simulated 4KiB cold VFS bytes exclude WASM and geo index. No live CDN latency. Counts + top 50, ungrouped. All source rows preserved.'}
for radius in (3,5):
    a=[x for x in scopes if x['radius']==radius]
    report['scope_stats'][str(radius)]={pop:{k:summarize([x[k] for x in a if pop=='all' or x['candidate_products']>0]) for k in ('near_stores','remote_stores','shards','physical_files','full_shard_bytes','candidate_products')} for pop in ('all','nonempty')}
for kind in ('discounts','new','promos','global','milk'):
    a=[x for x in results if x['kind']==kind]
    report['query_stats'][kind]={pop:{k:summarize([x[k] for x in a if pop=='all' or x['shards']>0]) for k in ('bytes','requests','physical_files','shards','runner_sql_ms','matches')} for pop in ('all','nonempty')}
for name,arr in [('shards',stat),('scopes',scopes),('queries',results)]:
    with (out/(name+'.csv')).open('w') as f:
        w=csv.DictWriter(f,fieldnames=list(arr[0]));w.writeheader();w.writerows(arr)
(out/'browser-cases.json').write_text(json.dumps(browser,ensure_ascii=False))
(out/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
print('CFP_SQLITE_REPORT='+json.dumps(report,ensure_ascii=False),flush=True)
