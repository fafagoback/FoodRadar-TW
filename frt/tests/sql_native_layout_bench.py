"""Exact full import of deduplicated native-indexed format on PostgreSQL 17 only."""
import sys,json,tempfile
from pathlib import Path
from psycopg.types.json import Jsonb
ROOT=Path(__file__).resolve().parents[1]/'sql-serving'
sys.path.insert(0,str(ROOT))
from publish import prepare,publish
from measure_capacity import disposable_postgres,RELATIONS_SQL
from sql_native_layout import transform
settings={"version_num":"170006","block_size":"8192","toast":"pglz","encoding":"UTF8","locale":"en-US","provider":"i"}
with tempfile.TemporaryDirectory(prefix='frt-native-layout-') as tmp:
    tmp=Path(tmp);src=tmp/'native';spool=tmp/'spool';spool.mkdir()
    transform(Path('sizing-input/catalog.db'),src)
    g,m=prepare(src,Path('sizing-output'),spool)
    with disposable_postgres(settings) as (pg,actual):
        # Native TOAST LZ4 only on bytea payloads; all typed projections unchanged.
        for t in ('dictionary','relational_frontend_index','uuid_chunks','shop_chunks','history_chunks'):
            pg.execute(f'ALTER TABLE frt_catalog."FRT_{t}" ALTER COLUMN payload SET COMPRESSION lz4')
        baseline=pg.execute('SELECT pg_database_size(current_database()) n').fetchone()['n'];peak=baseline
        class Local:
            def call(self,op,g,p):
                global peak
                p=dict(p)
                if op=='chunk':
                    raw=p.pop('rows_json')
                    import hashlib
                    assert hashlib.sha256(raw.encode()).hexdigest()==p['sha256']
                    p['rows']=json.loads(raw)
                r=pg.execute('SELECT frt_catalog.ingest(%s,%s,%s,%s,%s) v',(op,g,'1',1,Jsonb(p))).fetchone()['v']
                peak=max(peak,pg.execute('SELECT pg_database_size(current_database()) n').fetchone()['n'])
                return r
        result=publish(Local(),g,m,spool)
        assert result['status']=='active'
        rows=pg.execute(RELATIONS_SQL).fetchall()
        catalog=sum(r['bytes'] for r in rows)
        final=pg.execute('SELECT pg_database_size(current_database()) n').fetchone()['n']
        output={'stores':m['stores'],'products':m['products'],'validated':True,'catalog_bytes':catalog,'added_bytes':final-baseline,'peak_added_bytes':peak-baseline,'peak_against_live':211012755+peak-baseline,'within_450MB':211012755+peak-baseline<=450000000,'tables':{r['relname']:r['bytes'] for r in rows}}
        print('FRT_NATIVE_FULL_LAYOUT_RESULT='+json.dumps(output),flush=True)

        pg.execute((ROOT/'sql-native-codec.sql').read_text())
        pg.execute((ROOT/'sql-native-reader.sql').read_text())
        import math,time,statistics
        from collections import Counter
        failures=Counter();checks=Counter();examples=[]
        def normalize(v):
            if isinstance(v,dict):
                return {k:normalize(json.loads(x) if k=='new_state' and isinstance(x,str) else x) for k,x in v.items()}
            if isinstance(v,list):return [normalize(x) for x in v]
            return v
        def same(a,b):
            if isinstance(a,bool) or isinstance(b,bool):return type(a)==type(b) and a==b
            if isinstance(a,(int,float)) and isinstance(b,(int,float)):return math.isclose(a,b,rel_tol=1e-13,abs_tol=1e-12)
            if isinstance(a,dict) and isinstance(b,dict):return a.keys()==b.keys() and all(same(a[k],b[k]) for k in a)
            if isinstance(a,list) and isinstance(b,list):return len(a)==len(b) and all(same(x,y) for x,y in zip(a,b))
            return a==b
        def compare(kind,actual,expected):
            checks[kind]+=1
            a,b=normalize(actual),normalize(expected)
            if same(a,b):return
            fields=sorted(k for k in set(a)|set(b) if k not in a or k not in b or not same(a[k],b[k])) if isinstance(a,dict) and isinstance(b,dict) else ['array_or_scalar']
            for field in fields:failures[kind+':'+field]+=1
            if len(examples)<12:examples.append({'kind':kind,'fields':fields})
        def query(q,args):
            try:return pg.execute(q,args).fetchone()['v']
            except Exception as e:
                failures['SQL_ERROR:'+str(getattr(e,'sqlstate',None))]+=1
                if len(examples)<12:examples.append({'kind':'sql_error','message':str(e)[:400]})
                return None
        for line in Path('sizing-output/exact-shop-sample.jsonl').open():
            s=json.loads(line);sid=s['id'];cards=s['cards']
            store=query("SELECT frt_catalog.native_store(%s,%s,frt_catalog.native_dict(%s,'__tokens')) v",(g,sid,g))
            compare('store',store,s['store'])
            # First/middle/last plus one actual price-history and discount case per store.
            ords=set([0,len(cards)//2,len(cards)-1]) if cards else set()
            if any(s['history']):ords.add(next(i for i,x in enumerate(s['history']) if x))
            if any(s['discounts']):ords.add(next(i for i,x in enumerate(s['discounts']) if x))
            for ord0 in sorted(ords):
                item=query("SELECT frt_catalog.native_item(%s,%s,%s,frt_catalog.native_dict(%s,'__tokens'),frt_catalog.native_latest(%s)) v",(g,sid,ord0,g,g))
                if item is None:continue
                compare('card',item['card'],cards[ord0])
                hist=query('SELECT frt_catalog.native_history(%s,%s,%s,%s) v',(g,sid,ord0,item['price_cents']))
                compare('history',hist,s['events'][ord0])
                if s['discounts'][ord0]:
                    d=query("SELECT frt_catalog.native_deal(%s,%s,%s,frt_catalog.native_dict(%s,'__tokens'),frt_catalog.native_latest(%s)) v",(g,sid,ord0,g,g))
                    compare('deal',d,{k:v for k,v in s['discounts'][ord0].items() if k not in ('distance_km','delivery_observed_outside_radius','delivery_observation_batch')})
        for case in json.loads(Path('sizing-output/expected-native-pages.json').read_text()):
            o=case['opts'];l=o['location'];o={**o,'a':l['latitude'],'b':l['longitude'],'r':l['radiusKm'],'words':o.get('keyword','').split(),'city':'','category':'','promoType':'','minDiscount':30,'minSavings':0,'priceLo':None,'priceHi':None}
            start=time.perf_counter();got=query('SELECT frt_catalog.native_products(%s,%s) v',(g,Jsonb(o)));ms=round((time.perf_counter()-start)*1000,1)
            before=dict(failures);compare('page',got,case['expected'])
            print('FRT_NATIVE_PAGE='+json.dumps({'kind':o['kind'],'sort':o['sort'],'keyword':o.get('keyword',''),'ms':ms,'expected_total':case['expected']['total'],'actual_total':got.get('total') if got else None,'passed':dict(failures)==before}),flush=True)
        print('FRT_NATIVE_PARITY='+json.dumps({'checks':dict(checks),'failures':dict(failures),'examples':examples},ensure_ascii=False),flush=True)
        assert not failures, 'Native reader parity must pass before production cutover'
