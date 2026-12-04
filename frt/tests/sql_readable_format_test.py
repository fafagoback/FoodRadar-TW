"""Full compressed-block storage tests + exact-card sample, all in disposable PG."""
import sys,sqlite3,json,base64,time,hashlib,statistics
from pathlib import Path
import zstandard as zstd,msgpack
from psycopg.types.json import Jsonb
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"sql-serving"))
from measure_capacity import disposable_postgres
settings={"version_num":"170006","block_size":"8192","toast":"pglz","encoding":"UTF8","locale":"en-US","provider":"i"}
TABLES=("dictionary","relational_frontend_index","uuid_chunks","shop_chunks","history_chunks")
def encode_json(v):
    if isinstance(v,bytes):return {"$b":base64.b64encode(v).decode()}
    if isinstance(v,list):return [encode_json(x) for x in v]
    if isinstance(v,dict):
        if any(not isinstance(k,str) for k in v):return {"$map":[[encode_json(k),encode_json(x)] for k,x in v.items()]}
        return {k:encode_json(x) for k,x in v.items()}
    return v
def size(pg,t):
    return pg.execute("SELECT pg_total_relation_size(%s::regclass) bytes",("frt_bench."+t,)).fetchone()["bytes"]
with disposable_postgres(settings) as (pg,actual):
    pg.execute("CREATE SCHEMA frt_bench")
    if '--sample-only' not in sys.argv:
        for table,typ,codec in (("packed","bytea","pglz"),("msgpack_pglz","bytea","pglz"),("msgpack_lz4","bytea","lz4"),("json_pglz","jsonb","pglz"),("json_lz4","jsonb","lz4")):
            pg.execute(f"CREATE TABLE frt_bench.{table}(id integer PRIMARY KEY,v {typ} COMPRESSION {codec})")
        d=zstd.ZstdDecompressor();n=0;orig=0;raw_bytes=0
        with sqlite3.connect("sizing-input/catalog.db") as db:
            for tab in TABLES:
                with pg.transaction():
                    for (payload,) in db.execute(f"SELECT payload FROM {tab}"):
                        n+=1;orig+=len(payload)
                        raw=d.decompress(payload);raw_bytes+=len(raw)
                        value=encode_json(msgpack.unpackb(raw,raw=False,strict_map_key=False))
                        pg.execute("INSERT INTO frt_bench.packed VALUES(%s,%s)",(n,payload))
                        for t in ("msgpack_pglz","msgpack_lz4"):pg.execute(f"INSERT INTO frt_bench.{t} VALUES(%s,%s)",(n,raw))
                        for t in ("json_pglz","json_lz4"):pg.execute(f"INSERT INTO frt_bench.{t} VALUES(%s,%s)",(n,Jsonb(value)))
                print("FRT_FORMAT_BLOCKS_DONE",tab,n,flush=True)
        result={t:size(pg,t) for t in ("packed","msgpack_pglz","msgpack_lz4","json_pglz","json_lz4")}
        print("FRT_FULL_FORMAT_BYTES="+json.dumps({"rows":n,"original_payload_bytes":orig,"raw_messagepack_bytes":raw_bytes,"physical":result}),flush=True)
    # Exact sample cards including descriptions, UUIDs, absent/null values, all price fields, and history masks.
    for t,typ,codec in (("card_rows","jsonb","pglz"),("card_cols","jsonb","pglz"),("card_cols_lz4","jsonb","lz4"),("card_binary","bytea","pglz")):
        if t=="card_binary":pg.execute("CREATE TABLE frt_bench.card_binary(id integer PRIMARY KEY,store jsonb,layout jsonb,stream bytea COMPRESSION pglz,history jsonb,discounts jsonb)")
        else:pg.execute(f"CREATE TABLE frt_bench.{t}(id integer PRIMARY KEY,v {typ} COMPRESSION {codec})")
    pg.execute("CREATE TABLE frt_bench.card_dict(field text,segment integer,v jsonb COMPRESSION pglz,PRIMARY KEY(field,segment))")
    dicts={};maps={};sample=[]
    # [] encodes missing property; [null] encodes explicit null.
    def value(row,k):return [row[k]] if k in row else []
    def compact(cards):
        keys=sorted(set().union(*(x.keys() for x in cards))) if cards else []
        common={};cols={}
        for k in keys:
            vs=[value(r,k) for r in cards]
            if all(x==vs[0] for x in vs):
                if vs[0]:common[k]=vs[0][0]
                continue
            vals=[];ix=[];lookup={}
            for v in vs:
                s=json.dumps(v,ensure_ascii=False,separators=(",",":"),sort_keys=True)
                if s not in lookup:lookup[s]=len(vals);vals.append(v)
                ix.append(lookup[s])
            # Use the shorter representation; both are SQL-readable.
            packed=[vals,ix]
            cols[k]=[1,packed] if len(json.dumps(packed,ensure_ascii=False))<len(json.dumps(vs,ensure_ascii=False)) else [0,vs]
        return common,cols
    with pg.transaction():
        for line in Path("sizing-output/exact-shop-sample.jsonl").open():
            s=json.loads(line);sample.append(s);cards=s["cards"]
            pg.execute("INSERT INTO frt_bench.card_rows VALUES(%s,%s)",(s["id"],Jsonb(s)))
            common,cols=compact(cards)
            v={"store":s["store"],"common":common,"cols":cols,"history":s["history"],"discounts":s["discounts"]}
            for t in ("card_cols","card_cols_lz4"):pg.execute(f"INSERT INTO frt_bench.{t} VALUES(%s,%s)",(s["id"],Jsonb(v)))
            stream=bytearray();layout=[]
            for k in sorted(cols):
                vals=dicts.setdefault(k,[]);lookup=maps.setdefault(k,{})
                ids=[]
                for card in cards:
                    v0=value(card,k);sv=json.dumps(v0,ensure_ascii=False,separators=(",",":"),sort_keys=True)
                    if sv not in lookup:lookup[sv]=len(vals);vals.append(v0)
                    ids.append(lookup[sv])
                width=max(1,(max(ids).bit_length()+7)//8)
                layout.append([k,len(stream),width])
                for ix in ids:stream.extend(ix.to_bytes(width,"big"))
            pg.execute("INSERT INTO frt_bench.card_binary VALUES(%s,%s,%s,%s,%s,%s)",(s["id"],Jsonb(common),Jsonb(layout),bytes(stream),Jsonb(s["history"]),Jsonb({"store":s["store"],"rows":s["discounts"]})))
        for field,vals in dicts.items():
            for i in range(0,len(vals),2048):pg.execute("INSERT INTO frt_bench.card_dict VALUES(%s,%s,%s)",(field,i//2048,Jsonb(vals[i:i+2048])))
    pg.execute("""CREATE FUNCTION frt_bench.card_at(v jsonb,ord int) RETURNS jsonb LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
      SELECT v->'common'||coalesce((SELECT jsonb_object_agg(key,val->0) FROM (
       SELECT key,CASE WHEN (value->>0)::int=0 THEN value->1->ord ELSE value->1->0->((value->1->1->>ord)::int) END val
       FROM jsonb_each(v->'cols')) x WHERE jsonb_array_length(val)>0),'{}'::jsonb)
    $$""")
    pg.execute("""CREATE FUNCTION frt_bench.bin_at(id0 int,ord int) RETURNS jsonb LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
      SELECT b.store||coalesce((SELECT jsonb_object_agg(l->>0,val->0) FROM jsonb_array_elements(b.layout) l
      CROSS JOIN LATERAL (SELECT sum(get_byte(b.stream,(l->>1)::int+ord*(l->>2)::int+i)::bigint*(1::bigint<<((l->>2)::int-1-i)*8)) ix FROM generate_series(0,(l->>2)::int-1) i) x
      JOIN frt_bench.card_dict d ON d.field=l->>0 AND d.segment=(x.ix::bigint/2048)::int
      CROSS JOIN LATERAL (SELECT d.v->((x.ix%2048)::int) val) y WHERE jsonb_array_length(val)>0),'{}'::jsonb)
      FROM frt_bench.card_binary b WHERE b.id=id0
    $$""")
    # Exact comparisons at first/middle/last product, plus 50-card SQL timing.
    checks=[(s["id"],ord,s["cards"][ord]) for s in sample if s["cards"] for ord in sorted({0,len(s["cards"])//2,len(s["cards"])-1})]
    for id0,ord,card in checks:
        x=pg.execute("SELECT frt_bench.card_at(v,%s) a,frt_bench.bin_at(id,%s) b FROM frt_bench.card_cols WHERE id=%s",(ord,ord,id0)).fetchone()
        assert x["a"]==card and x["b"]==card,("card mismatch",id0,ord,"columns",sorted(k for k in set(card)|set(x["a"] or {}) if card.get(k,object())!=(x["a"] or {}).get(k,object())),"binary",sorted(k for k in set(card)|set(x["b"] or {}) if card.get(k,object())!=(x["b"] or {}).get(k,object())))
    target=checks[:50];ids=[x[0] for x in target];ords=[x[1] for x in target]
    timings={}
    queries={"rows":"SELECT r.v->'cards'->p.ord FROM unnest(%s::int[],%s::int[]) p(id,ord) JOIN frt_bench.card_rows r ON r.id=p.id","columns":"SELECT frt_bench.card_at(r.v,p.ord) FROM unnest(%s::int[],%s::int[]) p(id,ord) JOIN frt_bench.card_cols r ON r.id=p.id","binary":"SELECT frt_bench.bin_at(p.id,p.ord) FROM unnest(%s::int[],%s::int[]) p(id,ord)"}
    for k,q in queries.items():
        times=[]
        for _ in range(3):
            start=time.perf_counter();rows=pg.execute(q,(ids,ords)).fetchall();times.append(round((time.perf_counter()-start)*1000,2));assert len(rows)==len(target)
        timings[k]=statistics.median(times)
    sizes={t:size(pg,t) for t in ("card_rows","card_cols","card_cols_lz4","card_binary","card_dict")}
    print("FRT_CARD_SAMPLE_EXPERIMENT="+json.dumps({"stores":len(sample),"products":sum(len(s["cards"]) for s in sample),"verified_card_ordinals":len(checks),"physical":sizes,"50_card_hydration_median_ms":timings}),flush=True)
