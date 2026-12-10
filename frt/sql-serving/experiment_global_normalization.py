"""Run 372: isolated PostgreSQL physical-size experiment. No remote writes."""
import argparse, collections, hashlib, json, math, pathlib, re, struct, time, zlib
from psycopg.types.json import Jsonb
from measure_capacity import disposable_postgres, RELATIONS_SQL
from publish import load_prepared, publish, raw_chunk_payload

SETTINGS=dict(version_num="170006",block_size="8192",toast="pglz",encoding="UTF8",locale="en-US",provider="i")
FIELDS="name_ids category_ids price_ids flags discount_pct savings verified_pct seen_ids first_ids".split()
TYPES=["integer","integer","integer","smallint","double precision","double precision","double precision","integer","integer"]
BASELINE_BYTES=455729152
REPORT=pathlib.Path("normalization-report.json")
report={"source_run":48329068098,"source_artifact":16303489566,"reference_catalog_bytes":BASELINE_BYTES,"status":"running"}
def save():
    REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str))
    print("EXPERIMENT "+json.dumps(report,ensure_ascii=False,default=str),flush=True)
def size(pg, schema):
    return {r["name"]:r["bytes"] for r in pg.execute("""SELECT c.relname name,pg_total_relation_size(c.oid) bytes
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=%s AND c.relkind='r' ORDER BY c.relname""",(schema,))}
def rows(spool, table):
    for p in sorted((spool/table).glob("*.json")):
        yield from json.loads(p.read_text())
def import_baseline(pg,gen,manifest,spool):
    for t in ("dictionary","relational_frontend_index","uuid_chunks","shop_chunks","history_chunks"):
        pg.execute(f'ALTER TABLE frt_catalog."FRT_{t}" ALTER COLUMN payload SET COMPRESSION lz4')
    class Transport:
        def call(self,op,g,payload):
            payload=dict(payload)
            if op=="chunk":
                raw=payload.pop("rows_json")
                assert hashlib.sha256(raw.encode()).hexdigest()==payload["sha256"]
                arg=Jsonb(raw_chunk_payload(payload,raw),dumps=lambda v:v)
            else:arg=Jsonb(payload)
            if op=="finish":
                checks=[{"check":"inventory"}]
                for i in range(len(manifest["cases"])):
                    checks.extend({"check":f"{i}:{k}","case":i,"kind":k} for k in ("geo","global","promos","discounts","newProducts"))
                for c in checks:
                    r=pg.execute("SELECT frt_catalog.ingest(%s,%s,%s,%s,%s) AS v",("validate",g,"1",1,Jsonb(c))).fetchone()["v"]
                    assert r["status"]=="validated",c
            return pg.execute("SELECT frt_catalog.ingest(%s,%s,%s,%s,%s) AS v",(op,g,"1",1,arg)).fetchone()["v"]
    assert publish(Transport(),gen,manifest,spool)["status"]=="active"
    pg.execute("ANALYZE")
def packed(x):
    return zlib.compress(json.dumps(x,separators=(",",":"),allow_nan=False).encode(),1)
def bits(x):
    return struct.pack(">d",float(x)) if x is not None else None
def signatures(xs):
    if not xs:return []
    return [min(((x*2654435761 + (x ^ (s*2246822519))*3266489917)&0xffffffff) for x in xs) for s in range(1,5)]
def align(base,names,basecats,cats):
    if base==names and basecats==cats:return None
    exact=collections.defaultdict(collections.deque)
    for i,(name,cat) in enumerate(zip(base,basecats),1):exact[(name,cat)].append(i)
    mp=[];used=set()
    for name,cat in zip(names,cats):
        q=exact[(name,cat)]
        i=q.popleft() if q else 0
        mp.append(i)
        if i:used.add(i)
    # A category change must not prevent name reuse. Preserve duplicate occurrence.
    byname=collections.defaultdict(collections.deque)
    for i,name in enumerate(base,1):
        if i not in used:byname[name].append(i)
    for j,name in enumerate(names):
        if not mp[j] and byname[name]:mp[j]=byname[name].popleft()
    if len(mp)==len(base) and all(i==j for j,i in enumerate(mp,1)):return None
    return mp
def delta(base,actual,mp):
    n=len(actual[0]); encoded=[]
    for b,a in zip(base,actual):
        if mp is None: predicted=b
        else:predicted=[b[i-1] if i else None for i in mp]
        pos=[];vals=[]
        for i,(x,y) in enumerate(zip(predicted,a),1):
            if x!=y:pos.append(i);vals.append(y)
        if len(pos)*2>=n or len(packed([pos,vals]))>=len(packed(a)):
            encoded.extend([None,a])
        else:encoded.extend([pos,vals])
    return encoded
def restore_py(base,mp,n,patch):
    out=[]
    for k,b in enumerate(base):
        pos,vals=patch[2*k:2*k+2]
        if pos is None:out.append(vals);continue
        v=list(b) if mp is None else [b[i-1] if i else None for i in mp]
        for i,x in zip(pos,vals):v[i-1]=x
        assert len(v)==n
        out.append(v)
    return out
def search_report(counts,n,mismatch,encoded_types,dv,physical_bytes):
    result=dict(counts)
    result.update(products=n,mismatched_stores=mismatch,encoded_types=dict(zip(FIELDS,encoded_types)),
      float_dictionary_sizes={FIELDS[j]:len(dv[j]) for j in (4,5,6)},physical_bytes=physical_bytes)
    return result

def search_experiment(pg,spool,gen):
    # Exact float bit keys; dictionary only if bounded. No rounding.
    ds=[{} for _ in range(9)];dv=[[] for _ in range(9)]
    minima=[0]*9;maxima=[0]*9
    total=0
    for r in rows(spool,"FRT_search_store"):
        total+=len(r["name_ids"])
        for j,f in enumerate(FIELDS):
            v=r[f]
            if j in (4,5,6):
                if ds[j] is None:continue
                for x in v:
                    if x is None:continue
                    k=bits(x)
                    if k not in ds[j]:
                        ds[j][k]=len(dv[j])+1;dv[j].append(float(x))
                        if len(dv[j])>32767:
                            ds[j]=None;dv[j]=[];break
            else:
                a=[x for x in v if x is not None]
                if a:minima[j]=min(minima[j],min(a));maxima[j]=max(maxima[j],max(a))
    assert total==report["products"]
    encoded_types=[("smallint" if ds[j] is not None else TYPES[j]) if j in (4,5,6) else ("smallint" if minima[j]>=-32768 and maxima[j]<=32767 else TYPES[j]) for j in range(9)]
    print("SEARCH_TYPES",encoded_types,"FLOAT_DICTIONARIES",[len(x) for x in dv],flush=True)
    def arrays(r):
        out=[]
        for j,f in enumerate(FIELDS):
            v=r[f]
            if j in (4,5,6) and ds[j] is not None:
                v=[0 if x is None else ds[j][bits(x)] for x in v]
            out.append(v)
        return out
    pg.execute("CREATE SCHEMA frt_exp")
    pg.execute("CREATE TABLE frt_exp.number_dictionary(field smallint PRIMARY KEY, vals double precision[] COMPRESSION pglz NOT NULL)")
    for j in (4,5,6):
        if ds[j] is not None:pg.execute("INSERT INTO frt_exp.number_dictionary VALUES(%s,%s)",(j,dv[j]))
    basecols=",".join(f"{f} {t}[] COMPRESSION pglz NOT NULL" for f,t in zip(FIELDS,encoded_types))
    patchcols=",".join(f"{f}_pos integer[] COMPRESSION pglz,{f}_val {t}[] COMPRESSION pglz NOT NULL" for f,t in zip(FIELDS,encoded_types))
    pg.execute(f"CREATE TABLE frt_exp.search_base(generation text NOT NULL,store_id integer NOT NULL,{basecols},PRIMARY KEY(generation,store_id)) WITH(toast_tuple_target=512)")
    pg.execute(f"CREATE TABLE frt_exp.search_delta(generation text NOT NULL,store_id integer NOT NULL,base_id integer NOT NULL,n integer NOT NULL,mapping integer[] COMPRESSION pglz,{patchcols},PRIMARY KEY(generation,store_id)) WITH(toast_tuple_target=512)")
    bases={}; buckets=collections.defaultdict(collections.deque); counts=collections.Counter()
    # Anchor menus are genuine store rows, never a second copy. Delta candidates
    # come from all stores (no chain/name restriction), with name/category alignment.
    # Use a bounded global minhash index for candidate discovery, and choose only
    # a smaller estimated encoded representation; physical SQL size is measured below.
    with pg.cursor() as cur,cur.copy("COPY frt_exp.search_base FROM STDIN") as cb:
        # A second connection is not needed: stage delta rows on local disk, then COPY.
        with open("search-deltas.jsonl","w") as df:
            for idx,r in enumerate(rows(spool,"FRT_search_store"),1):
                a=arrays(r);sid=r["store_id"];n=len(a[0]);assert n and all(len(x)==n for x in a)
                if idx%10000==0:print("SEARCH_PROGRESS",idx,dict(counts),flush=True)
                names=set(a[0]); sigs=signatures(names)
                candidates=collections.Counter(i for j,s in enumerate(sigs) for i in buckets[(j,s)])
                ranked=[]
                for i,_ in candidates.most_common(12):
                    b=json.loads(zlib.decompress(bases[i]))
                    bn=set(b[0]);overlap=len(bn&names)
                    if overlap and overlap/min(len(bn),len(names))>=.55:
                        ranked.append((overlap/max(len(bn),len(names)),i,b))
                original=packed(a);best=None;bestcost=len(original)
                for _,i,b in sorted(ranked,key=lambda x:x[0],reverse=True)[:3]:
                    mp=align(b[0],a[0],b[1],a[1])
                    if mp is None and len(b[0])!=n:continue
                    p=delta(b,a,mp)
                    cost=len(packed([mp,p]))+20
                    if cost<bestcost:
                        assert restore_py(b,mp,n,p)==a
                        best=(i,mp,p);bestcost=cost
                if best:
                    i,mp,p=best;df.write(json.dumps([gen,sid,i,n,mp,*p],separators=(",",":"))+"\n")
                    counts["delta_stores"]+=1;counts["delta_products"]+=n
                    counts["estimated_bytes_saved"]+=len(original)-bestcost
                    if mp is None:counts["aligned_identity"]+=1
                else:
                    cb.write_row([gen,sid,*a]);bases[sid]=original
                    for j,s in enumerate(sigs):
                        q=buckets[(j,s)];q.append(sid)
                        if len(q)>48:q.popleft()
                    counts["base_stores"]+=1;counts["base_products"]+=n
    with pg.cursor() as cur,cur.copy("COPY frt_exp.search_delta FROM STDIN") as cd:
        with open("search-deltas.jsonl") as df:
            for line in df:cd.write_row(json.loads(line))
    pathlib.Path("search-deltas.jsonl").unlink()
    pg.execute("""CREATE FUNCTION frt_exp.restore(b anyarray, mp integer[], n integer, pos integer[], v anyarray)
       RETURNS anyarray LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
       BEGIN
         IF pos IS NULL THEN RETURN v; END IF;
         IF mp IS NULL AND cardinality(pos)=0 THEN RETURN b; END IF;
         RETURN (SELECT array_agg(CASE WHEN p.i IS NOT NULL THEN p.val ELSE b[CASE WHEN mp IS NULL THEN q.i ELSE mp[q.i] END] END ORDER BY q.i)
             FROM generate_series(1,n) q(i) LEFT JOIN unnest(pos,v) p(i,val) ON p.i=q.i);
       END $$;""")
    pg.execute("""CREATE FUNCTION frt_exp.number_decode(a smallint[], d double precision[])
      RETURNS double precision[] LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
        SELECT coalesce(array_agg(d[v] ORDER BY ord),'{}'::double precision[]) FROM unnest(a) WITH ORDINALITY u(v,ord)
      $$""")
    def decode_expr(j,v):
        if j in (4,5,6) and ds[j] is not None:
            return f"frt_exp.number_decode({v},(SELECT vals FROM frt_exp.number_dictionary WHERE field={j}))"
        return f"({v})::{TYPES[j]}[]"
    ba=",".join(f"{decode_expr(j,'b.'+f)} AS {f}" for j,f in enumerate(FIELDS))
    da=",".join(f"{decode_expr(j,f'frt_exp.restore(b.{f},d.mapping,d.n,d.{f}_pos,d.{f}_val)')} AS {f}" for j,f in enumerate(FIELDS))
    pg.execute(f"""CREATE VIEW frt_exp.search_view AS
      SELECT b.generation,b.store_id,{ba} FROM frt_exp.search_base b
      UNION ALL SELECT d.generation,d.store_id,{da} FROM frt_exp.search_delta d
       JOIN frt_exp.search_base b ON b.generation=d.generation AND b.store_id=d.base_id""")
    pg.execute("ANALYZE frt_exp.search_base; ANALYZE frt_exp.search_delta; ANALYZE frt_exp.number_dictionary")
    # Full SQL round-trip, every store and all nine arrays, not a sample.
    condition=" OR ".join(f"a.{f} IS DISTINCT FROM b.{f}" for f in FIELDS)
    mismatch=pg.execute(f'''SELECT count(*) n FROM frt_catalog."FRT_search_store" a
      FULL JOIN frt_exp.search_view b USING(generation,store_id)
      WHERE a.store_id IS NULL OR b.store_id IS NULL OR {condition}''').fetchone()["n"]
    print("SEARCH_SQL_PARITY",mismatch,flush=True)
    assert mismatch==0,f"search SQL roundtrip mismatch {mismatch}"
    n=pg.execute("SELECT sum(cardinality(name_ids)) n FROM frt_exp.search_view").fetchone()["n"]
    assert n==total
    # Counter.update adds values rather than replacing them. Convert before
    # attaching structured metadata, including dictionaries and table sizes.
    return search_report(counts,n,mismatch,encoded_types,dv,size(pg,"frt_exp"))

# Physically locate native tree nodes; preserve exact bytes and all UUIDs.
# Adaptive templates store their unique children in one physical sub-tree.
def physical_children(b,s,e):
    t=b[s];ln=e-s
    if t in (192,193):
        n=int.from_bytes(b[s+1:s+5],"big");w=b[s+5];p=s+6+n*w
        if p<e:yield p,e
        return
    if t in (190,191):
        n=int.from_bytes(b[s+1:s+5],"big");l=int.from_bytes(b[s+5:s+9],"big")
        pos=s+9+((n+31)//32)*8;data=pos+l
        for _ in range(n):
            v=0;shift=0
            while True:
                z=b[pos];pos+=1;v|=(z&127)<<shift
                if z<128:break
                shift+=7
                if shift>35:raise ValueError("invalid native LEB")
            if v<=0 or data+v>e:raise ValueError("invalid native node span")
            yield data,data+v;data+=v
        assert data==e
        return
    if 201<=t<=215:n=t-200;w=1;h=s+1
    elif 172<=t<=177:
        w=(1,2,4)[(t-172)%3];n=int.from_bytes(b[s+1:s+1+w],"big");h=s+1+w
    else:return
    data=h+(n-1)*w;lo=data
    for i in range(n):
        hi=e if i==n-1 else data+int.from_bytes(b[h+i*w:h+(i+1)*w],"big")
        if hi<=lo or hi>e:raise ValueError("invalid native offset")
        yield lo,hi;lo=hi
    assert lo==e
def nodes(b,s,e,depth=0):
    if e-s<64:return
    if e-s<=16384:yield s,e
    if depth<10:
        for a,z in physical_children(b,s,e):
            if z-a>=64:yield from nodes(b,a,z,depth+1)
def groups(spool,table):
    out={}
    for r in rows(spool,table):
        i=r["id"];cid=i//1024
        out.setdefault(cid,[]).append((i,bytes.fromhex(r["payload"][2:])))
    for cid,parts in sorted(out.items()):yield cid,b"".join(v for _,v in sorted(parts))
def detail_experiment(pg,spool,gen):
    tables=["FRT_shop_chunks","FRT_history_chunks"]
    # Content-addressed physical subtrees across all stores and both payload types.
    # Include whole large nodes (up to 16 KiB), vector nodes and repeated subtrees.
    # No approximate equality: digest hits are checked by byte equality.
    counts=collections.Counter()
    for k,t in enumerate(tables):
        print("DETAIL_SCAN",t,flush=True)
        for cid,b in groups(spool,t):
            for s,e in nodes(b,0,len(b)):
                counts[hashlib.blake2b(memoryview(b)[s:e],digest_size=16).digest()]+=1
    eligible={k for k,n in counts.items() if n>=2}
    del counts
    pg.execute("CREATE TABLE frt_exp.blob_pool(id integer PRIMARY KEY,payload bytea COMPRESSION lz4 NOT NULL)")
    pg.execute("""CREATE TABLE frt_exp.blob_map(kind smallint NOT NULL,id integer NOT NULL,
       refs integer[] COMPRESSION pglz NOT NULL,literals bytea[] COMPRESSION lz4 NOT NULL,PRIMARY KEY(kind,id))""")
    pool={};used=collections.Counter();literal_bytes=0;raw_bytes=0;parts=0
    with pg.cursor() as cur,cur.copy("COPY frt_exp.blob_map FROM STDIN") as cm:
        for kind,t in enumerate(tables):
            print("DETAIL_ENCODE",t,flush=True)
            for cid,b in groups(spool,t):
                raw_bytes+=len(b);refs=[];lits=[];last=0
                def literal(v):
                    nonlocal literal_bytes
                    if v:lits.append(v);refs.append(-len(lits));literal_bytes+=len(v)
                # Preorder chooses largest eligible parent; skip its descendants.
                for s,e in nodes(b,0,len(b)):
                    if s<last:continue
                    v=b[s:e];h=hashlib.blake2b(v,digest_size=16).digest()
                    if h not in eligible:continue
                    old=pool.get(h)
                    if old is None:
                        old=(len(pool)+1,v);pool[h]=old
                    elif old[1]!=v:raise ValueError("digest collision")
                    literal(b[last:s]);refs.append(old[0]);used[old[0]]+=1;last=e
                literal(b[last:])
                cm.write_row([kind,cid,refs,lits]);parts+=1
    with pg.cursor() as cur,cur.copy("COPY frt_exp.blob_pool FROM STDIN") as cp:
        for i,v in pool.values():cp.write_row([i,v])
    pg.execute("""CREATE FUNCTION frt_exp.read_blob(k smallint,cid integer) RETURNS bytea
      LANGUAGE sql STABLE STRICT AS $$
      SELECT string_agg(CASE WHEN u.ref<0 THEN m.literals[-u.ref] ELSE p.payload END,''::bytea ORDER BY u.ord)
      FROM frt_exp.blob_map m CROSS JOIN LATERAL unnest(m.refs) WITH ORDINALITY u(ref,ord)
      LEFT JOIN frt_exp.blob_pool p ON p.id=u.ref WHERE m.kind=k AND m.id=cid $$""")
    pg.execute("ANALYZE frt_exp.blob_map; ANALYZE frt_exp.blob_pool")
    for kind,t in enumerate(tables):
        mismatch=pg.execute(f'''SELECT count(*) n FROM (
          SELECT id/1024 cid,string_agg(payload,''::bytea ORDER BY id) b
          FROM frt_catalog."{t}" WHERE generation=%s GROUP BY id/1024) q
          FULL JOIN (SELECT id FROM frt_exp.blob_map WHERE kind=%s) m ON m.id=q.cid
          WHERE q.cid IS NULL OR m.id IS NULL OR q.b IS DISTINCT FROM frt_exp.read_blob(%s::smallint,m.id)''',(gen,kind,kind)).fetchone()["n"]
        print("DETAIL_SQL_PARITY",t,mismatch,flush=True)
        assert mismatch==0,f"{t} byte roundtrip mismatch {mismatch}"
    return {"logical_input_bytes":raw_bytes,"literal_bytes":literal_bytes,"pool_bytes":sum(len(v) for _,v in pool.values()),
      "pool_entries":len(pool),"pool_entries_used_multiple_times":sum(x>1 for x in used.values()),"chunks":parts,"byte_roundtrip":True}

def rpc_cases(pg,gen,manifest):
    out=[];timings=collections.defaultdict(list)
    def rpc(method,args):
        start=time.perf_counter()
        v=pg.execute("SELECT public.frt_catalog_read_rpc(%s,%s,%s) v",(method,Jsonb(args),gen)).fetchone()["v"]
        assert "data" in v,(method,v)
        timings[method].append((time.perf_counter()-start)*1000)
        out.append((method,args,v["data"]))
        return v["data"]
    for c in manifest["cases"]:
        loc={"enabled":True,"latitude":c["latitude"],"longitude":c["longitude"],"radiusKm":c["radiusKm"]}
        rpc("overview",[loc])
        rpc("searchStoresPage",[{"location":loc,"sort":"rating_desc","newOnly":False,"page":1,"pageSize":50}])
        q={"location":loc,"kind":"global","sort":"price_asc","page":1,"pageSize":30}
        data=rpc("searchProductsPage",[q])
        assert data["total"]==c["products"]
        for patch in ({"keyword":"雞"},{"sort":"discount_desc"},{"kind":"promos"},{"kind":"discounts"},{"kind":"newProducts"},{"sort":"product_name_asc"},{"sort":"new_desc"}):
            rpc("searchProductsPage",[{**q,**patch}])
        for card in data["rows"][:1]:
            pair=[card["store_uuid"],card["product_uuid"]]
            rpc("packedCurrentProduct",pair);rpc("packedHistory",pair)
    return out,{k:{"n":len(v),"p50_ms":round(sorted(v)[len(v)//2],2),"p95_ms":round(sorted(v)[max(0,math.ceil(len(v)*.95)-1)],2)} for k,v in timings.items()}
def self_test():
    # Regression: report metadata must not be added as Counter increments.
    c=collections.Counter(base_stores=2,delta_stores=1)
    meta=search_report(c,3,0,TYPES,[[] for _ in FIELDS],{"search_base":8192})
    assert meta["base_stores"]==2 and meta["products"]==3
    assert meta["encoded_types"]["price_ids"]=="integer" and meta["physical_bytes"]["search_base"]==8192
    assert json.loads(json.dumps(meta))==meta
    # Shared menu, reordered/duplicate products, distinct prices and promo flags.
    base=[[10,20,10],[1,2,1],[4,5,6],[0,1,0],[0,2,0],[0,3,0],[0,4,0],[1,1,1],[2,2,2]]
    actual=[[10,10,30,20],[1,3,1,2],[9,6,8,5],[2,0,1,1],[7,0,0,2],[8,0,0,3],[9,0,0,4],[1,1,3,1],[2,2,4,2]]
    for target in (base,actual,[[*x] for x in base]):
        mp=align(base[0],target[0],base[1],target[1])
        assert restore_py(base,mp,len(target[0]),delta(base,target,mp))==target
    # Native container bounds: two physical children with an exact byte offset.
    child1=bytes([168])+b"x"*63;child2=bytes([169])+b"y"*70
    blob=bytes([202,len(child1)])+child1+child2
    spans=list(physical_children(blob,0,len(blob)))
    assert [blob[a:b] for a,b in spans]==[child1,child2]
    print("EXPERIMENT_SELF_TEST passed",flush=True)

def candidate_reader_sql():
    root=pathlib.Path(__file__).resolve().parent
    old='frt_catalog."FRT_search_store"'
    search=(root/"search.sql").read_text()
    reader=(root/"sql-native-reader.sql").read_text()
    assert old in search and old in reader,"missing search reader references"
    search=search.replace(old,'frt_exp.search_view')
    reader=reader.replace(old,'frt_exp.search_view')
    for t,k in (("FRT_shop_chunks",0),("FRT_history_chunks",1)):
        pattern=r'SELECT string_agg\(x\.payload,decode\(\x27\x27,\x27hex\x27\) ORDER BY x\.id\) FROM frt_catalog\."'+t+r'" x\s+WHERE x\.generation=g AND x\.id>=cid\*1024 AND x\.id<cid\*1024\+1024'
        reader,n=re.subn(pattern,f"SELECT frt_exp.read_blob({k}::smallint,cid)",reader);assert n==1,t
    return search,reader

def phase(name):
    report["phase"]=name;save()

def main(spool):
    phase("preflight")
    self_test()
    search,reader=candidate_reader_sql()
    gen,manifest=load_prepared(spool)
    report.update(generation=gen,stores=manifest["stores"],products=manifest["products"]);save()
    phase("baseline_import")
    with disposable_postgres(SETTINGS) as (pg,actual):
        report["postgres"]=actual
        import_baseline(pg,gen,manifest,spool)
        baseline=size(pg,"frt_catalog");report["baseline_tables"]=baseline
        report["baseline_bytes"]=sum(baseline.values())
        report["baseline_reference_delta_bytes"]=report["baseline_bytes"]-BASELINE_BYTES
        phase("baseline_rpc")
        base_rpc,report["baseline_rpc"]=rpc_cases(pg,gen,manifest);save()
        phase("search_normalization")
        report["search"]=search_experiment(pg,spool,gen);save()
        phase("detail_history_normalization")
        report["detail"]=detail_experiment(pg,spool,gen);save()
        phase("measure_candidate")
        candidate=size(pg,"frt_exp");report["candidate_tables"]=candidate
        repl_search=baseline["FRT_search_store_"+gen]
        repl_detail=baseline["FRT_shop_chunks_"+gen]+baseline["FRT_history_chunks_"+gen]
        search_bytes=sum(v for k,v in candidate.items() if k.startswith("search_") or k=="number_dictionary")
        detail_bytes=sum(v for k,v in candidate.items() if k.startswith("blob_"))
        report["variants"]={"search":{"old":repl_search,"new":search_bytes,"saved":repl_search-search_bytes},
           "detail_history":{"old":repl_detail,"new":detail_bytes,"saved":repl_detail-detail_bytes}}
        report["candidate_catalog_bytes_if_both_replaced"]=report["baseline_bytes"]-repl_search-repl_detail+search_bytes+detail_bytes
        # Candidate physical table sizes are measured. Unchanged tables are counted
        # from the same baseline, not from the compressed Artifact.
        report["best_size_only_catalog_bytes"]=report["baseline_bytes"]-max(0,repl_search-search_bytes)-max(0,repl_detail-detail_bytes)
        save()
        # Replace only readers inside disposable PG; preflight checked both rewrites.
        phase("candidate_reader_install")
        pg.execute("GRANT USAGE ON SCHEMA frt_exp TO frt_catalog_reader; GRANT SELECT ON ALL TABLES IN SCHEMA frt_exp TO frt_catalog_reader")
        pg.execute(search);pg.execute(reader)
        phase("candidate_rpc_parity")
        got,report["candidate_rpc"]=rpc_cases(pg,gen,manifest)
        if got!=base_rpc:
            for i,(a,b) in enumerate(zip(base_rpc,got)):
                if a!=b:raise ValueError(f"RPC parity failure case {i}: {a[0]} {a[1]}")
            raise ValueError("RPC count differs")
        report["rpc_exact_parity"]=True
        report["status"]="complete"
        phase("complete")
if __name__=="__main__":
    ap=argparse.ArgumentParser();ap.add_argument("spool",type=pathlib.Path);args=ap.parse_args()
    try:main(args.spool)
    except BaseException as e:
        report.update(status="failed",error=repr(e));save();raise
