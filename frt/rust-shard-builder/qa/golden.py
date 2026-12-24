#!/usr/bin/env python3
"""Run only the unchanged, offline DB16 CPU path. Never import release() or contact HF."""
import argparse, contextlib, gzip, hashlib, json, os, resource, subprocess, sys, time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(ROOT/p) for p in ("frt/sql-serving","frt/cf-static","src","src/fr_db","scripts")]
from direct_state import StateCollection
from native import build_native
from build_shards import build_from_native, MAX_FILE_BYTES
CORE=ROOT/"frt/sql-serving/reader-core"
def usage():
    a,b=(resource.getrusage(i) for i in (resource.RUSAGE_SELF,resource.RUSAGE_CHILDREN))
    return [a.ru_utime+b.ru_utime,a.ru_stime+b.ru_stime,a.ru_maxrss,b.ru_maxrss]
def load(p):return json.loads(p.read_text())
def bytes_on_disk(p):return sum(f.stat().st_size for f in p.rglob('*') if f.is_file())
def verify_business(fixture, out):
    """Independent compact-shard -> original typed State checks, not a Python-vs-itself equality test.
    SKU names are unique within these deliberately synthetic stores; never use this join for production data.
    """
    from collections import defaultdict
    from uuid import UUID
    g=out/'data'/load(out/'data/latest.json')['generation']
    m=json.loads(gzip.decompress((g/'manifest.json.gz').read_bytes()))
    case=load(fixture/'expect.json'); ids=m['store_uuid_to_id']
    assert set(ids)==set(case['expect_in'])
    cells=defaultdict(dict); histories=defaultdict(dict); links={}
    deals=0
    for path in (g/'cells').glob('*.gz'):
        d=json.loads(gzip.decompress(path.read_bytes()))
        for sid,products in d['items'].items():
            for r in products:
                assert r[0] not in cells[sid]
                cells[sid][r[0]]=(d['names'][r[1]],m['categories'][r[2]],d['descs'][r[10]] if r[10]>=0 else None if r[10]==-1 else '')
                deals+=int(len(r)==37)
    for path in (g/'hist').glob('*.gz'):
        for sid,ords in json.loads(gzip.decompress(path.read_bytes())).items():
            for oi,variants in ords.items():
                ord0=int(oi); assert ord0 not in histories[sid]
                observed={}
                for mask,*fields in variants:
                    bits=int.from_bytes(bytes.fromhex(mask),'little')
                    while bits:
                        n=(bits & -bits).bit_length()-1; bits &= bits-1
                        key=tuple(m['batch_keys'][n]); assert key not in observed
                        observed[key]=fields
                histories[sid][ord0]=observed
    for path in (g/'links').glob('*.gz'):
        b=memoryview(gzip.decompress(path.read_bytes())); assert b[:5]==b'FRTL\x01'
        cursor=5
        def v():
            nonlocal cursor
            val=0
            for i in range(10):
                byte=b[cursor];cursor+=1;val|=(byte&127)<<(7*i)
                if byte<128:return val
            raise ValueError("Invalid link varint")
        def read_uuid():
            nonlocal cursor
            u=str(UUID(bytes=bytes(b[cursor:cursor+16])));cursor+=16;return u
        us=[read_uuid() for _ in range(v())]
        for _ in range(v()):
            sid=str(v());oi=0
            for _ in range(v()):
                oi+=v(); sec=us[v()];sub=us[v()];sku=read_uuid()
                assert (sid,oi) not in links
                links[sid,oi]=(sku,sec,sub)
        assert cursor==len(b)
    count=observations=withlinks=0
    st=StateCollection(fixture/'state',load(fixture/'plan.json'))
    try:
        for uuid,sid0 in ids.items():
            sid=str(sid0); store,ps,qs=st.shop(uuid)
            valid={p['product_name']:p for p in ps if p['status']=='active' and p['is_open']==1 and p['last_seen']==store['last_seen']}
            assert len(cells[sid])==len(valid)==case['expect_in'][uuid]
            assert set(histories[sid])==set(cells[sid]); assert {r[0] for r in cells[sid].values()}==set(valid)
            qq=defaultdict(dict)
            for batch,_,pid,at,menu,kind,buy,free,received,orig,payable,_ in qs:
                qq[pid][batch,at]=[menu,('NONE','SAME_SKU_BXGY','DIRECT_DISCOUNT').index(kind),buy,free,received,payable]
            for oi,(name,cat,desc) in cells[sid].items():
                p=valid[name];pid=p['product_uuid']; assert (p['category'],p['description'])==(cat,desc)
                assert qq[pid]==histories[sid][oi], (sid,oi,name,'history masks/fields')
                cw=json.loads(p.get('catalog_web') or '{}')
                secs,subs=cw.get('section_uuids',[]),cw.get('subsection_uuids',[])
                if secs and subs:
                    sec=secs[0];sub=next((a for a in subs if a!=sec),subs[0]) if len(secs)==1 else subs[0]
                    assert links[sid,oi]==(pid,sec,sub); withlinks+=1
                else:assert (sid,oi) not in links
                observations+=len(qq[pid]);count+=1
    finally:st.close()
    assert deals>0 and withlinks==len(links) and withlinks<count
    assert case.get('removed_product_uuid') not in [row[0] for row in links.values()]
    return dict(visible_stores=len(ids),product_identity_category_description=count,individual_history_fields_and_batch_time=observations,
                compact_links_with_item_section_subsection=withlinks,expected_missing_link=count-withlinks,promotion_cards=deals)
def run(fixture,run_root,cap,mode):
    run_root.mkdir(parents=True,exist_ok=False); native=run_root/'work/native'; proj=run_root/'work/projection'; out=run_root/'out'
    proj.mkdir(parents=True); out.mkdir()
    plan,roster,expected=(load(fixture/(s+'.json')) for s in ('plan','roster','expect'))
    if not (CORE/'node_modules/fzstd').is_dir(): raise SystemExit('Install the two lockfile dependencies first: cd frt/sql-serving/reader-core && npm ci --ignore-scripts')
    # Preinstall is excluded in both benchmarks. The real project.mjs always consumes generated native inputs.
    u0=usage(); t0=time.perf_counter(); state=StateCollection(fixture/('state' if mode=='cold' else 'prepared-state'),plan)
    try:
        index_count=len(state.ids()); prepared_count=len(state.prepared_index); row_cache_count=len(state.row_cache_index)
        with (run_root/'native.log').open('w') as f, contextlib.redirect_stdout(f):
            report=build_native(state,native,roster,static=True,direct_static=True)
        decodes=state.frame_decodes
    finally:state.close()
    t1=time.perf_counter()
    if report['batch']!=plan['batch_id'] or report['counts']['stores']!=index_count:raise ValueError('Native inventory mismatch')
    with (run_root/'project.log').open('w') as f:
        subprocess.run(['node','--max-old-space-size=4096',ROOT/'frt/sql-serving/project.mjs',native,CORE,proj,'--static-only'],cwd=ROOT,stdout=f,stderr=subprocess.STDOUT,check=True)
    t2=time.perf_counter()
    with (run_root/'shards.log').open('w') as f,contextlib.redirect_stdout(f):
        summary=build_from_native(native,proj,out,max_file_bytes=cap)
    end=time.perf_counter(); u1=usage()
    stage_times=next(json.loads(s.split('=',1)[1]) for s in (run_root/'native.log').read_text().splitlines() if s.startswith('FRT_NATIVE_STAGE_SECONDS='))
    latest=load(out/'data/latest.json'); manifest=json.loads(gzip.decompress((out/latest['manifest']).read_bytes()))
    gz=[p for p in out.rglob('*.gz')]; assert all(p.read_bytes()[:10][4:8]==b'\0'*4 and p.stat().st_size<cap for p in gz)
    checks={'searchable_store_set_exact':set(expected['expect_in'])==set(manifest['store_uuid_to_id']),
            'store_count':summary['stores']==len(expected['expect_in']),'product_count':summary['products']==sum(expected['expect_in'].values()),
            'disallowed_stores_excluded':not(set(expected['expect_out']) & set(manifest['store_uuid_to_id']))}
    fps={str(p.relative_to(out)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(out.rglob('*')) if p.is_file()}
    detail={'fixture':fixture.name,'mode':mode,'scope':'only native + unchanged node projection + Python shards; offline synthetic, no HF/CI/site',
            'inputs':{'stores_in_state':index_count,'products_in_state':expected['state_products'],'observations_in_state':expected['state_observations'],
                      'three_state_files_bytes':bytes_on_disk(fixture/'state'),'prepared_stores':prepared_count,'row_cached_stores':row_cache_count,'raw_frame_decodes':decodes},
            'time_s':{'total':end-t0,'native':t1-t0,'projection':t2-t1,'shards':end-t2,'native_substages':stage_times},
            'cpu_user_seconds':u1[0]-u0[0],'cpu_sys_seconds':u1[1]-u0[1],'avg_cores':(u1[0]-u0[0]+u1[1]-u0[1])/(end-t0),
            'linux_peak_rss_kib':{'python':u1[2],'largest_finished_child':u1[3]}, # not a sum of simultaneous peaks
            'retained_intermediates_bytes':bytes_on_disk(run_root/'work'), # excludes unlinked Working temp/memory; external monitor can measure those.
            'outputs':{k:v for k,v in summary.items() if k not in ('files',)},'published_tree_total_bytes':bytes_on_disk(out),
            'published_file_count':len(fps),'expected_checks':checks,'strict_compressed_limit_bytes':cap}
    (run_root/'golden.json').write_text(json.dumps(detail,indent=2,ensure_ascii=False)+'\n')
    (run_root/'sha256.json').write_text(json.dumps(fps,indent=2,sort_keys=True)+'\n')
    detail['independent_business_oracle']=verify_business(fixture,out)
    (run_root/'golden.json').write_text(json.dumps(detail,indent=2,ensure_ascii=False)+'\n')
    print(json.dumps(detail,ensure_ascii=False))
    if not all(checks.values()):raise SystemExit('Baseline violated independent fixture expectation: see golden.json')
if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('fixture',type=Path);a.add_argument('run_root',type=Path);a.add_argument('--mode',choices=['cold','prepared'],default='cold');a.add_argument('--max-file-bytes',type=int,default=MAX_FILE_BYTES)
    x=a.parse_args();run(x.fixture.resolve(),x.run_root.resolve(),x.max_file_bytes,x.mode)
