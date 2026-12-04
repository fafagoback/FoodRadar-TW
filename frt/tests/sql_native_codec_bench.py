"""Measure all 1,421 real packed blocks, verify byte-exact values and SQL child access."""
import sys,sqlite3,random,base64,json,time,statistics
from pathlib import Path
import msgpack,zstandard
from psycopg.types.json import Jsonb
ROOT=Path(__file__).resolve().parents[1]/'sql-serving'
sys.path.insert(0,str(ROOT))
from measure_capacity import disposable_postgres
from sql_native_codec import encode,decode,at,count
SETTINGS={"version_num":"170006","block_size":"8192","toast":"pglz","encoding":"UTF8","locale":"en-US","provider":"i"}
TABLES=("dictionary","relational_frontend_index","uuid_chunks","shop_chunks","history_chunks")
rng=random.Random(20261204)
def js(v):
    if isinstance(v,bytes):return {"$b":base64.b64encode(v).decode()}
    if isinstance(v,list):return [js(x) for x in v]
    if isinstance(v,dict):return {str(k):js(x) for k,x in v.items()}
    return v
def equivalent(a,b):
    if type(a) is float or type(b) is float:
        return isinstance(a,(int,float)) and isinstance(b,(int,float)) and abs(a-b)<=max(1e-12,abs(a)*1e-14)
    if isinstance(a,list) and isinstance(b,list):return len(a)==len(b) and all(equivalent(x,y) for x,y in zip(a,b))
    if isinstance(a,dict) and isinstance(b,dict):return a.keys()==b.keys() and all(equivalent(a[k],b[k]) for k in a)
    return a==b
with disposable_postgres(SETTINGS) as (pg,actual):
    pg.execute((ROOT/'sql-native-codec.sql').read_text())
    pg.execute('CREATE SCHEMA frt_native_bench')
    d=zstandard.ZstdDecompressor();report={};samples=[];shopcases=[];n=0
    with sqlite3.connect('sizing-input/catalog.db') as db:
        for tab in TABLES:
            for variant,compression in (('orig','pglz'),('indexed_pglz','pglz'),('indexed_lz4','lz4')):
                pg.execute(f'CREATE TABLE frt_native_bench.{tab}_{variant}(id int PRIMARY KEY,payload bytea COMPRESSION {compression})')
            packed_bytes=0;indexed_bytes=0;count_rows=0
            with pg.transaction():
                for i,(payload,) in enumerate(db.execute(f'SELECT payload FROM {tab}'),1):
                    v=msgpack.unpackb(d.decompress(payload),raw=False,strict_map_key=False)
                    b=encode(v)
                    assert decode(b)==v,('roundtrip',tab,i)
                    n+=1;count_rows+=1;packed_bytes+=len(payload);indexed_bytes+=len(b)
                    pg.execute(f'INSERT INTO frt_native_bench.{tab}_orig VALUES(%s,%s)',(i,payload))
                    for variant in ('indexed_pglz','indexed_lz4'):
                        pg.execute(f'INSERT INTO frt_native_bench.{tab}_{variant} VALUES(%s,%s)',(i,b))
                    # Select random real descendants; SQL must reproduce their values.
                    for _ in range(3):
                        target=b;path=[]
                        for _ in range(10):
                            try:k=count(target)
                            except TypeError:break
                            if not k or len(target)<160:break
                            pos=rng.randrange(k);path.append(pos);target=at(target,pos)
                        if len(target)<=8192:samples.append((tab,i,path,js(decode(target))))
                    if tab=='shop_chunks':
                        recs=at(b,3);nr=count(recs)
                        if nr:
                            pos=rng.randrange(nr)
                            shopcases.append((i,[3,pos,1,2,0],js(decode(at(at(at(at(at(b,3),pos),1),2),0)))))
            report[tab]={"rows":count_rows,"packed_bytes":packed_bytes,"indexed_bytes":indexed_bytes}
            for variant in ('orig','indexed_pglz','indexed_lz4'):
                report[tab][variant]=pg.execute("SELECT pg_total_relation_size(%s::regclass) n",(f'frt_native_bench.{tab}_{variant}',)).fetchone()['n']
            print("FRT_NATIVE_CODEC_TABLE="+json.dumps({"table":tab,**report[tab]}),flush=True)
    for tab,i,path,expected in samples:
        row=pg.execute(f'SELECT frt_native_codec.j(frt_native_codec.path(payload,%s)) v FROM frt_native_bench.{tab}_indexed_lz4 WHERE id=%s',(path,i)).fetchone()
        assert equivalent(expected,row['v']),('sql roundtrip',tab,i,path)
    assert len(shopcases)>=50
    cases=shopcases[:50]
    for i,path,expected in cases:
        got=pg.execute('SELECT frt_native_codec.j(frt_native_codec.path(payload,%s)) v FROM frt_native_bench.shop_chunks_indexed_lz4 WHERE id=%s',(path,i)).fetchone()['v']
        assert equivalent(got,expected)
    times=[]
    ids=[x[0] for x in cases];paths=json.dumps([x[1] for x in cases])
    for _ in range(5):
        start=time.perf_counter()
        rows=pg.execute("""SELECT frt_native_codec.j(frt_native_codec.path(t.payload,ARRAY(SELECT value::int FROM jsonb_array_elements_text(p.v))))
         FROM unnest(%s::int[]) WITH ORDINALITY x(id,i)
         JOIN frt_native_bench.shop_chunks_indexed_lz4 t ON t.id=x.id
         JOIN jsonb_array_elements(%s::jsonb) WITH ORDINALITY p(v,i) ON p.i=x.i""",(ids,paths)).fetchall()
        assert len(rows)==50;times.append(round((time.perf_counter()-start)*1000,2))
    totals={k:sum(r[k] for r in report.values()) for k in ('orig','indexed_pglz','indexed_lz4')}
    print("FRT_NATIVE_CODEC_RESULT="+json.dumps({"blocks":n,"sql_verified_nodes":len(samples)+len(cases),"physical_bytes":totals,"50_random_shop_column_tags_median_ms":statistics.median(times),"tables":report}),flush=True)
