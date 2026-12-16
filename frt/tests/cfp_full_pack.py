"""Full offline CFP packing benchmark from the immutable SQL staging Artifact."""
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
# The fixed nearest-point selection uses projected x/y, also recorded in geo.
# 5.35 km in this projection is a conservative superset of SQL's 5 km
# for Taiwan; exact radius and triangle eligibility are applied in frontend.
def xy(lat,lon):return (lon*100.0,lat*111.0)
pp=[Point(*xy(p['lat'],p['lon'])) for p in points]
active={sid:coord(st) for sid,st in stores.items() if sid in search and coord(st)[2] and coord(st)[0] is not None and coord(st)[1] is not None}
sids=sorted(active); sp=[Point(*xy(*active[s][:2])) for s in sids]
bounds=MultiPoint(pp+sp).bounds
domain=box(bounds[0]-15,bounds[1]-15,bounds[2]+15,bounds[3]+15)
cells=list(sh.voronoi_polygons(MultiPoint(pp),extend_to=domain,ordered=True).geoms)
cells=[c.intersection(domain) for c in cells]
stree=STRtree(sp)
tpoly=[Polygon([xy(t[i],t[i+1]) for i in (3,5,7)]) for t in tri]
ttree=STRtree(tpoly)
point_sets={p['id']:set(p['store_ids']) for p in points}
active_ids=set(active)
common=[set.intersection(*(point_sets[i] for i in t[:3])) & active_ids for t in tri]
candidates=[]; triangles=[]
for cell in cells:
    ids=set(sids[i] for i in stree.query(cell,predicate='dwithin',distance=5.35))
    ts=sorted(int(i) for i in ttree.query(cell,predicate='intersects'))
    for i in ts:ids.update(common[i])
    candidates.append(ids);triangles.append(ts)
assert set().union(*candidates)==set(active)
# Local independent dictionary and column encoding. Numeric column values are
# exact; no price or coordinate rounding, no filter omissions.
def pack(v): return msgpack.packb(v,use_bin_type=True)
def col(a):
    if len(a)==0:return ['e',0,b'']
    if np.all(a==a[0]):return ['c',len(a),a[0].item()]
    if a.dtype.kind=='f': b=np.asarray(a,dtype='<f8')
    else:
        lo,hi=int(a.min()),int(a.max())
        typ=next(t for t in (['u1','<u2','<u4','<u8'] if lo>=0 else ['i1','<i2','<i4','<i8']) if np.iinfo(t).min<=lo and hi<=np.iinfo(t).max)
        b=a.astype(typ)
    # Byte-plane shuffle improves compression while preserving every byte.
    raw=b.view(np.uint8).reshape(len(b),b.dtype.itemsize).T.copy().tobytes()
    back=np.frombuffer(raw,dtype=np.uint8).reshape(b.dtype.itemsize,len(b)).T.copy().view(b.dtype).reshape(-1)
    assert np.array_equal(back,a)
    return [b.dtype.str,len(b),raw]
def payload(ids,ts=()):
    ids=sorted(ids); ds=[]
    # First three columns and time IDs use local dictionaries.
    for j in (0,1,2,7,8):
        u=np.unique(np.concatenate([search[s][j] for s in ids])) if ids else np.array([],dtype='<i8')
        ds.append(u)
    nd,cd,pd,td1,td2=ds
    ds[3]=ds[4]=np.union1d(td1,td2)
    dictionaries=[
        [[int(i),names[int(i)],*texts[(0,int(i))][:2]] for i in nd],
        [[int(i),*texts[(1,int(i))]] for i in cd],
        [prices[int(i)] for i in pd],
        [[int(i),times[int(i)]] for i in np.union1d(td1,td2)]
    ]
    raw=[]; compact=[]
    for sid in ids:
        st=stores[sid]; aa=search[sid]; local=list(aa)
        for j,u in zip((0,1,2,7,8),ds):
            local[j]=np.searchsorted(u,aa[j])
            assert np.array_equal(u[local[j]],aa[j])
        raw.append([st,[v.tolist() for v in local]])
        compact.append([st,[col(v) for v in local]])
    # Store IDs in triangle intersections are independent of the package.
    return pack([dictionaries,raw,list(ts)]),pack([dictionaries,compact,list(ts)])
def encode(ids,ts=(),compare=False):
    raw,compact=payload(ids,ts)
    a=zstd.ZstdCompressor(level=3).compress(raw) if compare else b''
    b=zstd.ZstdCompressor(level=3).compress(compact)
    c=zstd.ZstdCompressor(level=9).compress(compact)
    best=min((b,c),key=len)
    assert zstd.ZstdDecompressor().decompress(best)==compact
    return a,b,c,best,len(raw),len(compact)
base_dir=out/'independent'; base_dir.mkdir()
stats=[]; start=time.monotonic()
for i,(ids,ts) in enumerate(zip(candidates,triangles)):
    a,b,c,best,r1,r2=encode(ids,ts,True)
    (base_dir/f'{points[i]["id"]}.zst').write_bytes(best)
    stats.append(dict(point=points[i]['id'],stores=len(ids),products=sum(len(search[s][0]) for s in ids),raw_msgpack=r1,raw_columnar=r2,baseline_z3=len(a),column_z3=len(b),column_z9=len(c),independent=len(best),final=len(best),files=1))
    if (i+1)%50==0:print('Independent',i+1,'/',len(points),'seconds',round(time.monotonic()-start),flush=True)
# Pair neighboring regions only. No combinatorial packs. Shared core must reduce
# total storage AND each region's cold transfer bytes; otherwise reject.
edges=[]
ctree=STRtree(cells)
for i,cell in enumerate(cells):
    for j0 in ctree.query(cell,predicate='intersects'):
        j=int(j0)
        if j<=i:continue
        overlap=candidates[i]&candidates[j]
        weight=sum(len(search[s][0]) for s in overlap)
        if weight:edges.append((weight,i,j))
edges.sort(reverse=True); used=set(); checked=accepted=0
shared_dir=out/'shared';shared_dir.mkdir()
for _,i,j in edges:
    if i in used or j in used:continue
    used.update((i,j));checked+=1
    core=candidates[i]&candidates[j]
    left=candidates[i]-core;right=candidates[j]-core
    assert left|core==candidates[i] and right|core==candidates[j] and not left&core and not right&core
    _,_,_,cc,_,_=encode(core)
    _,_,_,ll,_,_=encode(left,triangles[i])
    _,_,_,rr,_,_=encode(right,triangles[j])
    x,y=len(cc)+len(ll),len(cc)+len(rr)
    if x<=stats[i]['independent'] and y<=stats[j]['independent'] and len(cc)+len(ll)+len(rr)<stats[i]['independent']+stats[j]['independent']:
        accepted+=1
        for name,data in ((f'core-{points[i]["id"]}-{points[j]["id"]}',cc),(str(points[i]['id']),ll),(str(points[j]['id']),rr)):
            (shared_dir/(name+'.zst')).write_bytes(data)
        for k,sz in ((i,x),(j,y)):
            stats[k]['final']=sz;stats[k]['files']=2
            stats[k]['core']=f'core-{points[i]["id"]}-{points[j]["id"]}'
            (base_dir/f'{points[k]["id"]}.zst').unlink()
    if checked%50==0:print('Pairs',checked,'accepted',accepted,flush=True)
# Geography and triangle membership are global fixed immutable index.
geo=pack({'projection':[100,111],'bounds':list(domain.bounds),'points':[[p['id'],p['lat'],p['lon']] for p in points],'triangles':tri,'triangle_store_ids':[sorted(x) for x in common],'shared':{str(s['point']):s['core'] for s in stats if 'core' in s}})
geo_bytes=zstd.ZstdCompressor(level=9).compress(geo);(out/'geo.zst').write_bytes(geo_bytes)
hist=0; hist_max=0; hist_n=0
# Existing history containers, not duplicated across region packs.
for r in rows('history_chunks'):
    b=zstd.ZstdCompressor(level=3).compress(bytes.fromhex(r['payload'][2:]))
    hist+=len(b);hist_max=max(hist_max,len(b));hist_n+=1
def summary(field):
    a=sorted(s[field] for s in stats)
    return dict(total=sum(a),p50=a[math.ceil(len(a)*.5)-1],p95=a[math.ceil(len(a)*.95)-1],p99=a[math.ceil(len(a)*.99)-1],max=a[-1])
report={'artifact_id':16303489566,'batch':man['batch'],'manifest_sha256':man['sha256'],'source_stores':man['stores'],'source_products':man['products'],'points':len(points),'triangles':len(tri),'active_search_stores':len(active),'candidate_product_records':sum(s['products'] for s in stats),'pairs_checked':checked,'pairs_accepted':accepted,'formats':{k:summary(k) for k in ('baseline_z3','column_z3','column_z9','independent','final')},'final_search_storage_bytes':sum(p.stat().st_size for d in (base_dir,shared_dir) for p in d.glob('*.zst')),'geo_bytes':len(geo_bytes),'history_bytes':hist,'history_files':hist_n,'history_max_file':hist_max,'search_files':sum(1 for d in (base_dir,shared_dir) for p in d.glob('*.zst')),'max_requests':max(s['files'] for s in stats),'scope':'Search projection capacity benchmark; product details/UUID/history frontend reader and full query parity not yet implemented.'}
report['total_measured_bytes']=report['final_search_storage_bytes']+report['geo_bytes']+hist
(out/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
with (out/'regions.csv').open('w') as f:
    w=csv.DictWriter(f,fieldnames=list(stats[0])+(['core'] if 'core' not in stats[0] else []));w.writeheader();w.writerows(stats)
print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
