"""Independent, lossless physical-layout experiments on immutable #372.
No remote writes. Search candidates never rebuild a cross-store menu.
"""
import argparse, collections, json, pathlib, math, struct, time
import experiment_global_normalization as exp
import experiment_field_normalization as field
from sql_native_codec import at,count,encode,decode
from sql_native_adaptive import plain,verify

ROOT=pathlib.Path(__file__).resolve().parent
MODES=("search_narrow","search_offer","detail_columns","history_columns")
F=exp.FIELDS
BLOCK=16

def copy(pg,table,rows):
    with pg.cursor() as cur,cur.copy("COPY frt_lab."+table+" FROM STDIN") as cp:
        for r in rows:cp.write_row(r)

def search_candidate(pg,spool,gen,mode,prepared=None,config=None):
    # No cross-store templates; identical ordinal layout, one packed row/store.
    offer=mode=="search_offer"
    cfg=config or {}
    compact=prepared is not None
    mins={k:0 for k in F};maxs={k:0 for k in F}
    for r in ([] if compact else exp.rows(spool,"FRT_search_store")):
        for k in ("category_ids","price_ids","seen_ids","first_ids"):
            a=[x for x in r[k] if x is not None]
            if a:mins[k]=min(mins[k],min(a));maxs[k]=max(maxs[k],max(a))
    narrow={k for k in ("category_ids","price_ids","seen_ids","first_ids") if -32768<=mins[k] and maxs[k]<=32767}
    if compact:narrow=set(prepared["meta"]["narrow_fields"])
    fields=[k for k in F if not offer or k not in ("price_ids","discount_pct","savings","verified_pct")]
    if offer:fields.append("offer_ids")
    types={k:("smallint" if k in narrow else t) for k,t in zip(F,exp.TYPES)}
    types["offer_ids"]="smallint" if compact else "integer"
    if compact:assert prepared["meta"]["offer_combinations"]<=32767
    algorithm=cfg.get("algorithm","pglz")
    algorithms={k:("lz4" if algorithm=="lz4" or (algorithm=="hybrid" and k=="name_ids") else "pglz") for k in fields}
    sparse_first=compact
    ddl=",".join(f"{k} {types[k]}[] COMPRESSION {algorithms[k]}"+("" if sparse_first and k=="first_ids" else " NOT NULL") for k in fields)
    pg.execute(f"""CREATE TABLE frt_lab.search_data(generation text NOT NULL,store_id integer NOT NULL,{ddl},
      PRIMARY KEY(generation,store_id)) WITH(toast_tuple_target={cfg.get("toast_target",512)})""")
    prices={r["id"]:(r["original_cents"],r["effective_cents"]) for r in exp.rows(spool,"FRT_relational_prices")}
    mapping={};values=[];stats=collections.Counter()
    def data():
        for r in exp.rows(spool,"FRT_search_store"):
            n=len(r["name_ids"]);assert all(len(r[k])==n for k in F)
            arr=dict(zip(F[1:],field.typed_search_arrays(r)));arr["name_ids"]=r["name_ids"]
            if offer:
                ids=[]
                for p,d,s,v in zip(arr["price_ids"],arr["discount_pct"],arr["savings"],arr["verified_pct"]):
                    # Derive ONLY when the original float representation matches
                    # exactly. Otherwise retain the original savings value.
                    q=prices.get(p);calc=(q[0]-q[1])/100 if q is not None else None
                    derived=s is not None and calc is not None and exp.bits(s)==exp.bits(calc)
                    if derived:stats["exact_formula_savings"]+=1
                    key=(p,exp.bits(d),None if derived else exp.bits(s),exp.bits(v),derived)
                    idx=mapping.get(key)
                    if idx is None:
                        idx=len(values)+1;mapping[key]=idx
                        values.append((idx,p,d,None if derived else s,v,derived))
                    ids.append(idx)
                arr["offer_ids"]=ids
            stats["stores"]+=1;stats["products"]+=n
            if stats["stores"]%10000==0:print("SEARCH_PROGRESS",dict(stats),flush=True)
            yield [gen,r["store_id"],*[arr[k] for k in fields]]
    if compact:
        import gzip
        values=prepared["offers"]
        frequencies=prepared["meta"]["offer_frequencies"]
        order=sorted(range(1,len(values)+1),key=lambda i:(-frequencies[i-1],i)) if cfg.get("frequency_order") else list(range(1,len(values)+1))
        remap={i:j for j,i in enumerate(order,1)}
        values=[(remap[i],*values[i-1][1:]) for i in order]
        def prepared_rows():
            with gzip.open(prepared["path"]/"stores.jsonl.gz","rt") as f:
                for line in f:
                    sid,arr=json.loads(line)
                    n=len(arr["name_ids"])
                    if cfg.get("frequency_order"):arr["offer_ids"]=[remap[i] for i in arr["offer_ids"]]
                    if arr["first_ids"]==arr["seen_ids"]:
                        arr["first_ids"]=None;stats["inherited_first_stores"]+=1;stats["inherited_first_products"]+=n
                    stats["stores"]+=1;stats["products"]+=n
                    yield [gen,sid,*[arr[k] for k in fields]]
        copy(pg,"search_data",prepared_rows())
        stats["exact_formula_savings"]=prepared["meta"]["exact_formula_savings"]
    else:copy(pg,"search_data",data())
    assert stats["products"]==exp.report["products"]
    if offer:
        pg.execute("""CREATE TABLE frt_lab.offer(id integer PRIMARY KEY,price_id integer NOT NULL,
          discount_pct double precision,savings_residual double precision,verified_pct double precision,derived boolean NOT NULL)""")
        copy(pg,"offer",values)
        pg.execute(f"""CREATE VIEW frt_lab.offer_values AS SELECT a.id,a.price_id,a.discount_pct,
           CASE WHEN a.derived THEN (p.original_cents-p.effective_cents)::double precision/100 ELSE a.savings_residual END savings,
           a.verified_pct,p.effective_cents,p.promotion FROM frt_lab.offer a
           JOIN frt_catalog."FRT_relational_prices" p ON p.generation='{gen}' AND p.id=a.price_id""")
        stats["offer_combinations"]=len(values)
    projections=[]
    for k,t in zip(F,exp.TYPES):
        if k in fields:
            col="coalesce(s.first_ids,s.seen_ids)" if sparse_first and k=="first_ids" else "s."+k
            projections.append(f"({col})::{t}[] AS {k}")
        else:
            c={"price_ids":"price_id","discount_pct":"discount_pct","savings":"savings","verified_pct":"verified_pct"}[k]
            projections.append(f"ARRAY(SELECT o.{c} FROM unnest(s.offer_ids) WITH ORDINALITY u(id,ord) JOIN frt_lab.offer_values o ON o.id=u.id ORDER BY ord) AS {k}")
    pg.execute("CREATE VIEW frt_lab.search_view AS SELECT s.generation,s.store_id,"+",".join(projections)+" FROM frt_lab.search_data s")
    pg.execute("ANALYZE")
    exp.phase("full_search_parity")
    cond=" OR ".join(f"a.{k} IS DISTINCT FROM b.{k}" for k in F)
    pg.execute("SET statement_timeout='8min'")
    try:
        bad=pg.execute(f"""SELECT count(*) n FROM frt_catalog."FRT_search_store" a
          FULL JOIN frt_lab.search_view b USING(generation,store_id)
          WHERE a.store_id IS NULL OR b.store_id IS NULL OR {cond}""").fetchone()["n"]
    finally:pg.execute("SET statement_timeout=0")
    assert bad==0,("full search parity",bad)
    stats["mismatched_stores"]=bad
    # Native item/card reads use a single ordinal, not a restored array.
    names=["name_id","category_id","price_id","flags","discount_pct","savings","verified_pct","seen_id","first_id"]
    expr=[]
    for k,t,n in zip(F,exp.TYPES,names):
        if k in fields:
            col="coalesce(s.first_ids,s.seen_ids)" if sparse_first and k=="first_ids" else "s."+k
            expr.append(f"({col})[j]::{t} AS {n}")
        else:expr.append("o."+n)
    sig=",".join(n+" "+t for n,t in zip(names,exp.TYPES))
    join=" JOIN frt_lab.offer_values o ON o.id=s.offer_ids[j]" if offer else ""
    pg.execute(f"""CREATE FUNCTION frt_lab.point(g text,sid integer,j integer) RETURNS TABLE({sig})
        LANGUAGE sql STABLE PARALLEL SAFE AS $$
        SELECT {','.join(expr)} FROM frt_lab.search_data s {join}
        WHERE s.generation=g AND s.store_id=sid AND j BETWEEN 1 AND cardinality(s.name_ids) $$""")
    search=(ROOT/"search.sql").read_text()
    search=search.replace('frt_catalog."FRT_search_store"',"frt_lab.search_data")
    if offer:
        old="SELECT s.store_id,s.outside_radius,s.city,s.search_norm,s.rating,s.name_rank,u.*"
        assert search.count(old)==1
        search=search.replace(old,"SELECT s.store_id,s.outside_radius,s.city,s.search_norm,s.rating,s.name_rank,u.name_id,u.category_id,o1.price_id,u.flags,o1.discount_pct,o1.savings,o1.verified_pct,u.seen_id,u.first_id,u.ord")
        old="""CROSS JOIN LATERAL unnest(s.name_ids,s.category_ids,s.price_ids,s.flags,s.discount_pct,s.savings,s.verified_pct,s.seen_ids,s.first_ids)
 WITH ORDINALITY u(name_id,category_id,price_id,flags,discount_pct,savings,verified_pct,seen_id,first_id,ord)"""
        assert search.count(old)==1
        search=search.replace(old,"""CROSS JOIN LATERAL unnest(s.name_ids,s.category_ids,s.flags,s.seen_ids,s.first_ids,s.offer_ids)
 WITH ORDINALITY u(name_id,category_id,flags,seen_id,first_id,offer_id,ord)
 JOIN frt_lab.offer_values o1 ON o1.id=u.offer_id""")
        start=search.index("), expanded AS MATERIALIZED (");end=search.index("), names AS MATERIALIZED",start)
        search=search[:start]+search[start:end].replace("u.discount_pct>=","o1.discount_pct>=").replace("u.savings>=","o1.savings>=")+search[end:]
    if sparse_first:
        search=search.replace("s.seen_ids,s.first_ids,s.offer_ids","s.seen_ids,coalesce(s.first_ids,s.seen_ids),s.offer_ids")
    if compact:
        old="o1.verified_pct,u.seen_id,u.first_id,u.ord"
        assert search.count(old)==1
        search=search.replace(old,"o1.verified_pct,u.seen_id,u.first_id,u.ord,o1.effective_cents,o1.promotion")
        old=' JOIN frt_catalog."FRT_relational_prices" q ON q.generation=g AND q.id=u.price_id'
        assert search.count(old)==1
        search=search.replace(old,"").replace("q.effective_cents","u.effective_cents").replace("q.promotion","u.promotion")
    reader=(ROOT/"sql-native-reader.sql").read_text()
    reader=reader.replace('frt_catalog."FRT_search_store"%ROWTYPE',"record")
    old='SELECT * INTO STRICT s FROM frt_catalog."FRT_search_store" x WHERE x.generation=g AND x.store_id=id0;'
    assert reader.count(old)==2
    reader=reader.replace(old,"SELECT * INTO STRICT s FROM frt_lab.point(g,id0,j);")
    reader=reader.replace("IF ord0<0 OR j>cardinality(s.name_ids) THEN","IF ord0<0 THEN")
    for k,n in zip(F,names):reader=reader.replace("s."+k+"[j]","s."+n)
    reader=reader.replace('FROM frt_catalog."FRT_search_store" x WHERE x.generation=g AND x.store_id=id0;','FROM frt_lab.search_data x WHERE x.generation=g AND x.store_id=id0;')
    assert 'frt_catalog."FRT_search_store"' not in reader
    return dict(stats,narrow_fields=sorted(narrow),offer_id_type=types["offer_ids"],column_algorithms=algorithms,frequency_order=bool(cfg.get("frequency_order")),sparse_first=sparse_first),["search_store"],search,reader

def children(b):return [at(b,i) for i in range(count(b))]

def pack(ch):
    # Native container format, using same adaptive encoder as source.
    return field.rebuild(ch)

def transpose(recs,shop):
    rr=[children(r) for r in recs]
    if not rr or len({len(r) for r in rr})!=1 or len(rr[0])==0:
        return pack([encode(0),pack(recs)]),False
    cols=[children(r[1]) for r in rr] if shop else []
    if shop and len({len(c) for c in cols})!=1:
        return pack([encode(0),pack(recs)]),False
    trans=pack([pack([r[k] if not shop or k!=1 else encode(None) for r in rr]) for k in range(len(rr[0]))])
    nested=pack([pack([c[k] for c in cols]) for k in range(len(cols[0]))]) if shop else encode(None)
    return pack([encode(1),trans,nested]),True

def recover(b,j,shop):
    if decode(at(b,0))==0:return at(at(b,1),j)
    out=[at(c,j) for c in children(at(b,1))]
    if shop:out[1]=pack([at(c,j) for c in children(at(b,2))])
    return pack(out)

def physical_candidate(pg,spool,gen,mode):
    shop=mode=="detail_columns"
    old="shop_chunks" if shop else "history_chunks"
    pg.execute("""CREATE TABLE frt_lab.blocks(generation text NOT NULL,cid integer NOT NULL,block integer NOT NULL,
          payload bytea COMPRESSION lz4 NOT NULL,PRIMARY KEY(generation,cid,block))""")
    if shop:pg.execute("""CREATE TABLE frt_lab.head(generation text NOT NULL,cid integer NOT NULL,
        payload bytea COMPRESSION lz4 NOT NULL,PRIMARY KEY(generation,cid))""")
    stats=collections.Counter()
    expected={};heads=[]
    def records():
        for cid,b in exp.groups(spool,"FRT_"+old):
            root=children(b)
            if shop:
                assert len(root)==4,("shop header",cid,len(root))
                head=pack(root[:3]);heads.append((gen,cid,head))
                recs=children(root[3])
                # Count existing cross-table references (0 = use search/price
                # source), don't remove real residuals or optional values.
                for r in recs:
                    cols=at(r,1)
                    # Exact constant-column references, counted by store.
                    for j in (3,4,5,7,9,12,13,21,22):
                        node=decode(at(cols,j+1))
                        if isinstance(node,list) and node==[1,0]:stats[f"already_derived_column_{j}_stores"]+=1
            else:recs=root
            for start in range(0,len(recs),BLOCK):
                rr=recs[start:start+BLOCK]
                # Compare actual encoded layouts locally; no assumed gain.
                candidate,transposed=transpose(rr,shop)
                raw=pack([encode(0),pack(rr)])
                if len(exp.zlib.compress(candidate,1))>=len(exp.zlib.compress(raw,1)):
                    candidate=raw;transposed=False
                for i,r in enumerate(rr):verify(r,recover(candidate,i,shop))
                block=start//BLOCK
                expected[(cid,block)]=exp.hashlib.sha256(candidate).digest()
                stats["blocks"]+=1;stats["records"]+=len(rr);stats["transposed_blocks"]+=int(transposed)
                yield gen,cid,block,candidate
            stats["chunks"]+=1
            if stats["chunks"]%100==0:print("COLUMN_PROGRESS",dict(stats),flush=True)
    copy(pg,"blocks",records())
    if shop:copy(pg,"head",heads)
    # Read back every stored SQL byte stream. Python verifies every original
    # semantic record against the transformed encoding above.
    observed=0
    with pg.transaction(),pg.cursor(name="verify_column_blocks") as cur:
        cur.itersize=64;cur.execute("SELECT cid,block,payload FROM frt_lab.blocks")
        for r in cur:
            assert expected[(r["cid"],r["block"])]==exp.hashlib.sha256(r["payload"]).digest()
            observed+=1
    assert observed==len(expected)
    if shop:
        actual={r["cid"]:r["payload"] for r in pg.execute("SELECT cid,payload FROM frt_lab.head")}
        assert actual=={cid:b for _,cid,b in heads}
    stats["stored_blocks_verified"]=observed
    pg.execute("""CREATE FUNCTION frt_lab.pack_nodes(a bytea[]) RETURNS bytea
      LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE AS $$
      DECLARE n int:=cardinality(a);i int;off int:=0;offsets bytea:=''::bytea;body bytea:=''::bytea;
      BEGIN
        IF n=0 THEN RETURN decode('aa','hex');END IF;
        FOR i IN 1..n LOOP
          body:=body||a[i];off:=off+length(a[i]);
          IF i<n THEN offsets:=offsets||int4send(off);END IF;
        END LOOP;
        RETURN decode('ae','hex')||int4send(n)||offsets||body;
      END $$""")
    nested="true" if shop else "false"
    pg.execute(f"""CREATE FUNCTION frt_lab.record_at(g text,cid0 integer,ord0 integer) RETURNS bytea
      LANGUAGE plpgsql STABLE STRICT PARALLEL SAFE AS $$
      DECLARE b bytea;fields bytea;cols bytea;out0 bytea[];out1 bytea[];j int:=ord0%{BLOCK};i int;
      BEGIN
        SELECT payload INTO STRICT b FROM frt_lab.blocks x WHERE x.generation=g AND x.cid=cid0 AND x.block=ord0/{BLOCK};
        IF frt_native_codec.i(b,0)=0 THEN RETURN frt_native_codec.path(b,ARRAY[1,j]);END IF;
        fields:=frt_native_codec.at(b,1);
        out0:=ARRAY(SELECT frt_native_codec.path(fields,ARRAY[k,j]) FROM generate_series(0,frt_native_codec.n(fields)-1) k ORDER BY k);
        IF {nested} THEN
          cols:=frt_native_codec.at(b,2);
          out1:=ARRAY(SELECT frt_native_codec.path(cols,ARRAY[k,j]) FROM generate_series(0,frt_native_codec.n(cols)-1) k ORDER BY k);
          out0[2]:=frt_lab.pack_nodes(out1);
        END IF;
        RETURN frt_lab.pack_nodes(out0);
      END $$""")
    reader=(ROOT/"sql-native-reader.sql").read_text()
    if shop:
        # Only decode the selected record. Chunk header retains UUID/description dictionaries.
        reader=reader.replace("chunk:=frt_catalog.native_shop(g,(h->>6)::int);","SELECT payload INTO STRICT chunk FROM frt_lab.head x WHERE x.generation=g AND x.cid=(h->>6)::int;")
        old_call="rec:=frt_native_codec.path(chunk,ARRAY[3,(h->>7)::int]);"
        assert reader.count(old_call)==2
        reader=reader.replace(old_call,"rec:=frt_lab.record_at(g,(h->>6)::int,(h->>7)::int);")
    else:
        old_call="rec:=frt_native_codec.at(frt_catalog.native_hist_chunk(g,(h->>8)::int),(h->>9)::int);"
        assert reader.count(old_call)==1
        reader=reader.replace(old_call,"rec:=frt_lab.record_at(g,(h->>8)::int,(h->>9)::int);")
    # Verify SQL's own reconstruction on every block's first and last record,
    # not merely binary storage; Python compares native semantic tree leaves.
    for cid,b in exp.groups(spool,"FRT_"+old):
        recs=children(at(b,3)) if shop else children(b)
        for j in sorted(set(k for start in range(0,len(recs),BLOCK) for k in (start,min(start+BLOCK-1,len(recs)-1)))):
            out=pg.execute("SELECT frt_lab.record_at(%s,%s,%s) b",(gen,cid,j)).fetchone()["b"]
            verify(recs[j],out)
            stats["sql_record_checks"]+=1
    return dict(stats),[old],(ROOT/"search.sql").read_text(),reader

def main(spool,mode):
    report=exp.report;report["mode"]=mode
    gen,manifest=exp.load_prepared(spool)
    report.update(generation=gen,stores=manifest["stores"],products=manifest["products"])
    exp.phase("baseline_import")
    with exp.disposable_postgres(exp.SETTINGS) as (pg,actual):
        exp.import_baseline(pg,gen,manifest,spool)
        baseline=exp.size(pg,"frt_catalog")
        report.update(postgres=actual,baseline_tables=baseline,baseline_bytes=sum(baseline.values()))
        pg.execute("CREATE SCHEMA frt_lab")
        exp.phase("candidate_build")
        if mode.startswith("search_"):audit,old,search,reader=search_candidate(pg,spool,gen,mode)
        else:audit,old,search,reader=physical_candidate(pg,spool,gen,mode)
        report["audit"]=audit
        measured=exp.size(pg,"frt_lab")
        replaced={k:baseline["FRT_"+k+"_"+gen] for k in old}
        report.update(candidate_tables=measured,replaced_tables=replaced,
          candidate_catalog_bytes=report["baseline_bytes"]-sum(replaced.values())+sum(measured.values()),
          saved_bytes=sum(replaced.values())-sum(measured.values()),full_storage_parity=True)
        exp.phase("capacity_measured")
        # Do not spend benchmark time on a larger candidate.
        if report["saved_bytes"]<=0:
            report.update(status="rejected_size",eligible=False);exp.phase("complete");return
        exp.phase("baseline_rpc")
        before,report["baseline_rpc"],report["baseline_rpc_errors"]=field.rpc(pg,gen,manifest,"baseline")
        pg.execute("GRANT USAGE ON SCHEMA frt_lab TO frt_catalog_reader; GRANT SELECT ON ALL TABLES IN SCHEMA frt_lab TO frt_catalog_reader")
        pg.execute(search);pg.execute(reader)
        exp.phase("candidate_rpc")
        after,report["candidate_rpc"],report["candidate_rpc_errors"]=field.rpc(pg,gen,manifest,"candidate")
        report["rpc_exact_parity"]=before==after and not report["baseline_rpc_errors"] and not report["candidate_rpc_errors"]
        report["rpc_case_counts"]=[len(before),len(after)]
        ratios={}
        for k,v in report["baseline_rpc"].items():
            c=report["candidate_rpc"].get(k)
            if c and v["p50_ms"] and v["p95_ms"]:ratios[k]={q:round(c[q+"_ms"]/v[q+"_ms"],4) for q in ("p50","p95")}
        report["latency_ratio"]=ratios
        report["eligible"]=report["rpc_exact_parity"] and len(ratios)==len(report["baseline_rpc"]) and all(r["p50"]<=1 and r["p95"]<=1 for r in ratios.values())
        report["status"]="complete" if report["rpc_exact_parity"] else "validation_failed"
        exp.phase("complete")
        if not report["rpc_exact_parity"]:raise ValueError("RPC acceptance failed")

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("spool",type=pathlib.Path);p.add_argument("mode",choices=MODES)
    a=p.parse_args()
    try:main(a.spool,a.mode)
    except BaseException as e:
        if exp.report.get("status")!="validation_failed":exp.report["status"]="failed"
        exp.report["error"]=repr(e);exp.save();raise
