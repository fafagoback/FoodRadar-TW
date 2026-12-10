"""Run 372 field-level normalization; actual PostgreSQL sizes, no hosted writes."""
import argparse, collections, functools, json, pathlib, re, time, math
from psycopg.types.json import Jsonb
import experiment_global_normalization as exp
from sql_native_codec import at, count, decode, encode
from sql_native_adaptive import plain, checkpoint, templates

ROOT=pathlib.Path(__file__).resolve().parent
F=exp.FIELDS
OTHER=F[1:]
def keyed(spool,table,prefix):
    parts=collections.defaultdict(list)
    for r in exp.rows(spool,table):
        k=r["key"]
        if not k.startswith(prefix):continue
        name,sep,part=k.partition(":part:")
        parts[name].append((int(part) if sep else 0,bytes.fromhex(r["payload"][2:])))
    for k,p in parts.items():
        p.sort()
        assert [i for i,v in p]==list(range(len(p))),k
        yield k,b"".join(v for i,v in p)

def expand_col(b,n):
    k,v=decode(b)
    if k==0:out=v
    elif k==1:out=[v]*n
    elif k==3:out=[(v[i//8]>>(i%8))&1 for i in range(n)]
    elif k==5:out=list(v)
    elif k==6:
        d,ix,vals=v
        assert len(ix)==len(vals)
        out=[d]*n
        for i,x in zip(ix,vals):
            assert 0<=i<n
            out[i]=x
    else:raise ValueError("unknown column encoding "+str(k))
    assert len(out)==n
    return out

def children(b):return [at(b,i) for i in range(count(b))]
def rebuild(ch):
    options=[plain(ch)]
    if len(ch)>=32:options.append(checkpoint(ch))
    if len(ch)>=4:
        t=templates(ch)
        if t is not None:options.append(t)
    return min(options,key=len)

def intern(mapping,values,key):
    x=mapping.get(key)
    if x is None:
        x=len(values)+1
        mapping[key]=x
        values.append(key)
    return x

def typed_search_arrays(row):
    # JSON represents whole-valued floating fields as integers. psycopg's
    # array dumper requires homogeneous Python types, even for a float8 column.
    out=[]
    for key in OTHER:
        cast=float if key in ("discount_pct","savings","verified_pct") else int
        out.append([None if x is None else cast(x) for x in row[key]])
    return out

def copy_preflight(pg):
    pg.execute("CREATE TEMP TABLE field_copy_preflight(i integer[],f double precision[],s smallint[])")
    with pg.cursor() as cur,cur.copy("COPY field_copy_preflight FROM STDIN") as cp:
        cp.write_row([[1,32768,None],[0.0,1.25,None],[0,128,255]])
    v=pg.execute("SELECT * FROM field_copy_preflight").fetchone()
    assert v["i"]==[1,32768,None] and v["f"]==[0.0,1.25,None] and v["s"]==[0,128,255]
    pg.execute("DROP TABLE field_copy_preflight")
    print("FIELD_COPY_PREFLIGHT OK",flush=True)

def selftest():
    exp.self_test()
    mixed={k:[0,1.25,None] if k in ("discount_pct","savings","verified_pct") else [0,1,None] for k in OTHER}
    arrays=typed_search_arrays(mixed)
    for k,v in zip(OTHER,arrays):
        assert all(x is None or type(x) is (float if k in ("discount_pct","savings","verified_pct") else int) for x in v)
    assert arrays[3]==[0.0,1.25,None]
    assert expand_col(encode([6,[-1,[1,3],[-2,5]]]),4)==[-1,-2,-1,5]
    d={};dv=[];p={};pv=[]
    desc=intern(d,dv,"巧克力冰淇淋")
    assert intern(p,pv,(10,desc))==intern(p,pv,(10,desc))
    assert intern(d,dv,None)!=intern(d,dv,"")
    assert intern(p,pv,(10,desc))!=intern(p,pv,(11,desc))
    for n in (2,40):
        ch=[encode(i%3) for i in range(n)]
        assert children(rebuild(ch))==ch
    print("FIELD_SELF_TEST OK",flush=True)

def rpc(pg,gen,manifest,label):
    # Never allow one bad plan to hang the entire experiment. Keep the exact
    # response for comparison and report each timeout as a failed acceptance test.
    out=[];metrics=collections.defaultdict(list);errors=[]
    def run(method,args):
        start=time.perf_counter()
        try:
            v=pg.execute("SELECT public.frt_catalog_read_rpc(%s,%s,%s) v",(method,Jsonb(args),gen)).fetchone()["v"]
            if "data" not in v:raise ValueError(str(v)[:500])
            data=v["data"]
            out.append((method,args,data))
            return data
        except Exception as e:
            errors.append({"method":method,"args":args,"error":str(e)[:500]})
            out.append((method,args,None))
            return None
        finally:
            ms=round((time.perf_counter()-start)*1000,2)
            metrics[method].append(ms)
            print("RPC",label,len(out),method,ms,flush=True)
    pg.execute("SET statement_timeout='20s'")
    try:
        for c in manifest["cases"]:
            loc={"enabled":True,"latitude":c["latitude"],"longitude":c["longitude"],"radiusKm":c["radiusKm"]}
            run("overview",[loc])
            run("searchStoresPage",[{"location":loc,"sort":"rating_desc","newOnly":False,"page":1,"pageSize":50}])
            q={"location":loc,"kind":"global","sort":"price_asc","page":1,"pageSize":30}
            data=run("searchProductsPage",[q])
            if data is not None and data["total"]!=c["products"]:
                errors.append({"method":"searchProductsPage","error":"product total differs from source"})
            for patch in ({"sort":"price_desc"},{"keyword":"雞"},{"sort":"discount_desc"},{"sort":"discount_asc"},{"sort":"savings_desc"},{"sort":"savings_asc"},{"kind":"promos"},{"kind":"discounts"},{"kind":"newProducts"},{"sort":"product_name_asc"},{"sort":"product_name_desc"},{"sort":"store_name_asc"},{"sort":"store_name_desc"},{"sort":"new_desc"}):
                run("searchProductsPage",[{**q,**patch}])
            # Include details/history for the exact baseline products in both runs.
            if label=="baseline" and data and data["rows"]:
                card=data["rows"][0];pair=[card["store_uuid"],card["product_uuid"]]
                run("packedCurrentProduct",pair);run("packedHistory",pair)
            if label=="candidate":
                for method,args in baseline_details.get((loc["latitude"],loc["longitude"],loc["radiusKm"]),[]):
                    run(method,args)
            elif data and data["rows"]:
                baseline_details[(loc["latitude"],loc["longitude"],loc["radiusKm"])]=[
                    ("packedCurrentProduct",pair),("packedHistory",pair)]
    finally:pg.execute("SET statement_timeout=0")
    stats={k:{"n":len(v),"p50_ms":sorted(v)[len(v)//2],"p95_ms":sorted(v)[math.ceil(len(v)*.95)-1]} for k,v in metrics.items()}
    return out,stats,errors

baseline_details={}

def main(spool,mode):
    exp.report["mode"]=mode
    exp.phase("preflight");selftest()
    gen,manifest=exp.load_prepared(spool)
    report=exp.report
    report.update(generation=gen,stores=manifest["stores"],products=manifest["products"])
    exp.phase("baseline")
    with exp.disposable_postgres(exp.SETTINGS) as (pg,actual):
        copy_preflight(pg)
        exp.import_baseline(pg,gen,manifest,spool)
        base=exp.size(pg,"frt_catalog")
        report.update(postgres=actual,baseline_tables=base,baseline_bytes=sum(base.values()))
        exp.phase("source_fields")
        headers={}
        for key,b in keyed(spool,"FRT_relational_frontend_index","h:"):
            for h in decode(b):
                if h is not None:
                    assert h[0] not in headers
                    headers[h[0]]=(h[6],h[7])
        assert len(headers)==manifest["stores"]
        chunks=dict(exp.groups(spool,"FRT_shop_chunks"))
        shared={}
        for key,b in keyed(spool,"FRT_dictionary","shared_descs:"):
            seg=int(key.split(":")[1])
            for i,v in enumerate(decode(b)):shared[seg*2048+i]=v
        @functools.lru_cache(maxsize=16)
        def chunk_data(cid):
            b=chunks[cid]
            return decode(at(b,2)),children(at(b,3))

        pg.execute("""CREATE SCHEMA frt_field;
          CREATE TABLE frt_field.description(id integer PRIMARY KEY,value text COMPRESSION lz4);
          CREATE TABLE frt_field.product(id integer PRIMARY KEY,name_id integer NOT NULL,description_id integer NOT NULL);
          CREATE TABLE frt_field.price(id integer PRIMARY KEY,original_cents bigint NOT NULL,effective_cents bigint NOT NULL);
          CREATE TABLE frt_field.promotion(id integer PRIMARY KEY,quantity integer NOT NULL,promotion text NOT NULL);
          CREATE TABLE frt_field.offer(id integer PRIMARY KEY,price_id integer NOT NULL,promotion_id integer NOT NULL);
          CREATE TABLE frt_field.store_product(generation text NOT NULL,store_id integer NOT NULL,
            product_ids integer[] COMPRESSION pglz NOT NULL,category_ids integer[] COMPRESSION pglz NOT NULL,
            price_ids integer[] COMPRESSION pglz NOT NULL,flags smallint[] COMPRESSION pglz NOT NULL,
            discount_pct double precision[] COMPRESSION pglz NOT NULL,savings double precision[] COMPRESSION pglz NOT NULL,
            verified_pct double precision[] COMPRESSION pglz NOT NULL,seen_ids integer[] COMPRESSION pglz NOT NULL,
            first_ids integer[] COMPRESSION pglz NOT NULL,PRIMARY KEY(generation,store_id)) WITH(toast_tuple_target=512);
          CREATE TEMP TABLE expected_desc(store_id integer PRIMARY KEY,description_ids integer[] NOT NULL);
          CREATE TABLE frt_field.shop(generation text NOT NULL,id integer NOT NULL,payload bytea COMPRESSION lz4 NOT NULL,PRIMARY KEY(generation,id));
          CREATE TABLE frt_field.dictionary(generation text NOT NULL,key text COLLATE "C" NOT NULL,payload bytea COMPRESSION lz4 NOT NULL,PRIMARY KEY(generation,key));
        """)
        # Keep the original price-combination ID as an offer ID so every existing
        # exact price/quantity/promotion value can be reconstructed.
        prices={};price_values=[];promos={};promo_values=[]
        offers=[]
        for r in exp.rows(spool,"FRT_relational_prices"):
            pid=intern(prices,price_values,(r["original_cents"],r["effective_cents"]))
            qid=intern(promos,promo_values,(r["quantity"],r["promotion"]))
            offers.append((r["id"],pid,qid))
        def copy(sql,values):
            with pg.cursor() as cur,cur.copy(sql) as cp:
                for v in values:cp.write_row(v)
        copy("COPY frt_field.price FROM STDIN",((i,*v) for i,v in enumerate(price_values,1)))
        copy("COPY frt_field.promotion FROM STDIN",((i,*v) for i,v in enumerate(promo_values,1)))
        copy("COPY frt_field.offer FROM STDIN",offers)
        exp.phase("product_identity_and_store_links")
        descriptions={};desc_values=[];products={};prod_values=[]
        covered=collections.defaultdict(set);total=0;stores=0
        # Temp desc arrays provide independent whole-population SQL verification.
        expected_file=pathlib.Path("field-expected-desc.jsonl")
        with expected_file.open("w") as ef, pg.cursor() as cur,cur.copy("COPY frt_field.store_product FROM STDIN") as cp:
            for r in exp.rows(spool,"FRT_search_store"):
                sid=r["store_id"];names=r["name_ids"];n=len(names)
                assert n and all(len(r[k])==n for k in F)
                cid,pos=headers[sid]
                local,recs=chunk_data(cid)
                rec=recs[pos];cols=at(rec,1)
                refs=expand_col(at(cols,3),n)
                dids=[];pids=[]
                for name,ref in zip(names,refs):
                    desc=None if ref==-1 else "" if ref==-2 else shared[ref] if ref>=0 else local[-ref-3]
                    assert desc is None or isinstance(desc,str)
                    did=intern(descriptions,desc_values,desc)
                    pid=intern(products,prod_values,(name,did))
                    dids.append(did);pids.append(pid)
                assert pos not in covered[cid];covered[cid].add(pos)
                cp.write_row([gen,sid,pids,*typed_search_arrays(r)])
                ef.write(json.dumps([sid,dids],separators=(",",":"))+"\n")
                total+=n;stores+=1
                if stores%5000==0:print("FIELD_PROGRESS",stores,total,len(prod_values),flush=True)
        assert total==manifest["products"],(total,manifest["products"])
        with expected_file.open() as f:copy("COPY expected_desc FROM STDIN",(json.loads(l) for l in f))
        expected_file.unlink()
        copy("COPY frt_field.description FROM STDIN",enumerate(desc_values,1))
        copy("COPY frt_field.product FROM STDIN",((i,*v) for i,v in enumerate(prod_values,1)))
        stored=pg.execute("SELECT id,value FROM frt_field.description ORDER BY id").fetchall()
        assert len(stored)==len(desc_values)
        assert all(r["id"]==i and r["value"]==v for i,(r,v) in enumerate(zip(stored,desc_values),1))
        del stored
        print("DESCRIPTION_DICTIONARY_PARITY OK",len(desc_values),flush=True)
        report["identity"]={"product_links":total,"stores_with_products":stores,"distinct_product_name_description":len(prod_values),
          "distinct_descriptions":len(desc_values),"distinct_price_pairs":len(price_values),"distinct_promotions":len(promo_values),
          "offer_combinations":len(offers),"identity_rule":"exact source name ID plus exact description, no fuzzy merge; store UUID/ordinal retained"}
        # Rewrite only the description field of covered product records.
        # Uncovered records remain byte-for-byte unchanged; their shared/local
        # dictionaries are retained conservatively whenever required.
        exp.phase("remove_duplicate_descriptions")
        fallback=0;rewritten=0
        with pg.cursor() as cur,cur.copy("COPY frt_field.shop FROM STDIN") as cp:
            for cid,b in sorted(chunks.items()):
                root=children(b);recnode=root[3];n=count(recnode)
                if covered.get(cid,set())==set(range(n)):
                    recs=[]
                    for rec in children(recnode):
                        rr=children(rec);cc=children(rr[1]);cc[3]=encode([1,-1])
                        rr[1]=rebuild(cc);recs.append(rebuild(rr))
                    root[2]=encode([]);root[3]=rebuild(recs)
                    b=rebuild(root);rewritten+=1
                else:fallback+=1
                for i,start in enumerate(range(0,len(b),1500000)):
                    assert i<1024
                    cp.write_row([gen,cid*1024+i,b[start:start+1500000]])
        # If any old records remain, preserve shared descriptions rather than
        # assume all other consumers are absent.
        pg.execute('INSERT INTO frt_field.dictionary SELECT * FROM frt_catalog."FRT_dictionary" WHERE %s OR key NOT LIKE %s',(fallback>0,'shared_descs:%'))
        report["description_rewrite"]={"chunks_rewritten":rewritten,"chunks_retained":fallback,"original_shared_dictionary_retained":fallback>0}
        exp.phase("relation_layout")
        if mode=="rows":
            pg.execute("""CREATE TABLE frt_field.store_index AS SELECT generation,store_id FROM frt_field.store_product;
              ALTER TABLE frt_field.store_index ADD PRIMARY KEY(generation,store_id);
              CREATE TABLE frt_field.store_item(generation text NOT NULL,store_id integer NOT NULL,ordinal integer NOT NULL,
                product_id integer NOT NULL,category_id integer NOT NULL,price_id integer NOT NULL,flags smallint NOT NULL,
                discount_pct double precision,savings double precision,verified_pct double precision,seen_id integer,first_id integer);
              INSERT INTO frt_field.store_item SELECT s.generation,s.store_id,u.ord::int-1,u.product_id,u.category_id,u.price_id,u.flags,
                u.discount_pct,u.savings,u.verified_pct,u.seen_id,u.first_id
              FROM frt_field.store_product s CROSS JOIN LATERAL unnest(s.product_ids,s.category_ids,s.price_ids,s.flags,
                s.discount_pct,s.savings,s.verified_pct,s.seen_ids,s.first_ids)
              WITH ORDINALITY u(product_id,category_id,price_id,flags,discount_pct,savings,verified_pct,seen_id,first_id,ord);
              ALTER TABLE frt_field.store_item ADD PRIMARY KEY(generation,store_id,ordinal);
              DROP TABLE frt_field.store_product;
              CREATE VIEW frt_field.links AS SELECT s.generation,s.store_id,a.* FROM frt_field.store_index s
              CROSS JOIN LATERAL (SELECT array_agg(i.product_id ORDER BY i.ordinal) product_ids,
                array_agg(i.category_id ORDER BY i.ordinal) category_ids,array_agg(i.price_id ORDER BY i.ordinal) price_ids,
                array_agg(i.flags ORDER BY i.ordinal) flags,array_agg(i.discount_pct ORDER BY i.ordinal) discount_pct,
                array_agg(i.savings ORDER BY i.ordinal) savings,array_agg(i.verified_pct ORDER BY i.ordinal) verified_pct,
                array_agg(i.seen_id ORDER BY i.ordinal) seen_ids,array_agg(i.first_id ORDER BY i.ordinal) first_ids
                FROM frt_field.store_item i WHERE i.generation=s.generation AND i.store_id=s.store_id) a;
            """)
        else:
            pg.execute("CREATE VIEW frt_field.links AS SELECT * FROM frt_field.store_product")
        pg.execute("""CREATE VIEW frt_field.search_view AS SELECT s.generation,s.store_id,
              ARRAY(SELECT p.name_id FROM unnest(s.product_ids) WITH ORDINALITY u(id,ord)
              JOIN frt_field.product p ON p.id=u.id ORDER BY u.ord) name_ids,
              s.category_ids,s.price_ids,s.flags,s.discount_pct,s.savings,s.verified_pct,s.seen_ids,s.first_ids
              FROM frt_field.links s;
            CREATE VIEW frt_field.price_view AS SELECT %s::text generation,o.id,p.original_cents,p.effective_cents,q.quantity,q.promotion
              FROM frt_field.offer o JOIN frt_field.price p ON p.id=o.price_id JOIN frt_field.promotion q ON q.id=o.promotion_id;
        """.replace("%s", "'"+gen+"'"))
        pg.execute("ANALYZE")
        measured=exp.size(pg,"frt_field")
        old={k:base["FRT_"+k+"_"+gen] for k in ("search_store","relational_prices","shop_chunks","dictionary")}
        report["replaced_tables"]=old
        report["candidate_tables"]=measured
        report["candidate_catalog_bytes"]=report["baseline_bytes"]-sum(old.values())+sum(measured.values())
        report["saved_bytes"]=report["baseline_bytes"]-report["candidate_catalog_bytes"]
        exp.phase("measured_capacity")
        # Verify every original searchable link and all nine search arrays.
        pg.execute("SET statement_timeout='8min'")
        condition=" OR ".join(f"a.{f} IS DISTINCT FROM b.{f}" for f in F)
        mismatches=pg.execute(f'''SELECT count(*) n FROM frt_catalog."FRT_search_store" a
            FULL JOIN frt_field.search_view b USING(generation,store_id)
            WHERE a.store_id IS NULL OR b.store_id IS NULL OR {condition}''').fetchone()["n"]
        desc_mismatch=pg.execute("""SELECT count(*) n FROM expected_desc e FULL JOIN frt_field.links s USING(store_id)
            WHERE e.store_id IS NULL OR s.store_id IS NULL OR e.description_ids IS DISTINCT FROM
            ARRAY(SELECT p.description_id FROM unnest(s.product_ids) WITH ORDINALITY u(id,ord)
                  JOIN frt_field.product p ON p.id=u.id JOIN frt_field.description d ON d.id=p.description_id ORDER BY u.ord)""").fetchone()["n"]
        price_mismatch=pg.execute('''SELECT count(*) n FROM frt_catalog."FRT_relational_prices" a
            FULL JOIN frt_field.price_view b USING(generation,id) WHERE a.id IS NULL OR b.id IS NULL
            OR ROW(a.original_cents,a.effective_cents,a.quantity,a.promotion) IS DISTINCT FROM
            ROW(b.original_cents,b.effective_cents,b.quantity,b.promotion)''').fetchone()["n"]
        pg.execute("SET statement_timeout=0")
        report["full_sql_parity"]={"search_store_mismatches":mismatches,"description_store_mismatches":desc_mismatch,"offer_mismatches":price_mismatch}
        exp.phase("full_data_validation")
        assert mismatches==desc_mismatch==price_mismatch==0
        exp.phase("baseline_rpc")
        expected,report["baseline_rpc"],report["baseline_rpc_errors"]=rpc(pg,gen,manifest,"baseline")
        exp.save()
        search=(ROOT/"search.sql").read_text()
        reader=(ROOT/"sql-native-reader.sql").read_text()
        # Search directly against the normalized relationship storage. Avoid
        # rebuilding every store's name-ID array for each ordinary query.
        source='frt_catalog."FRT_search_store"'
        assert search.count(source)==1
        search=search.replace(source,"frt_field.store_product" if mode=="packed" else "frt_field.store_index")
        select="SELECT s.store_id,s.outside_radius,s.city,s.search_norm,s.rating,s.name_rank,u.*"
        assert search.count(select)==1
        select_new="SELECT s.store_id,s.outside_radius,s.city,s.search_norm,s.rating,s.name_rank,p.name_id,u.category_id,u.price_id,u.flags,u.discount_pct,u.savings,u.verified_pct,u.seen_id,u.first_id,"
        search=search.replace(select,select_new+("u.ord" if mode=="packed" else "(u.ordinal+1)::bigint AS ord"))
        old_expand="""CROSS JOIN LATERAL unnest(s.name_ids,s.category_ids,s.price_ids,s.flags,s.discount_pct,s.savings,s.verified_pct,s.seen_ids,s.first_ids)
 WITH ORDINALITY u(name_id,category_id,price_id,flags,discount_pct,savings,verified_pct,seen_id,first_id,ord)"""
        assert search.count(old_expand)==1
        if mode=="packed":
            new_expand="""CROSS JOIN LATERAL unnest(s.product_ids,s.category_ids,s.price_ids,s.flags,s.discount_pct,s.savings,s.verified_pct,s.seen_ids,s.first_ids)
 WITH ORDINALITY u(product_id,category_id,price_id,flags,discount_pct,savings,verified_pct,seen_id,first_id,ord)"""
        else:
            new_expand="JOIN frt_field.store_item u ON u.generation=s.generation AND u.store_id=s.store_id"
        search=search.replace(old_expand,new_expand+" LEFT JOIN frt_field.product p ON x.need_names AND p.id=u.product_id")
        search=search.replace('frt_catalog."FRT_relational_prices"',"frt_field.price_view")
        for old,new in (("FRT_search_store","search_view"),("FRT_relational_prices","price_view")):
            reader=reader.replace('frt_catalog."'+old+'"',"frt_field."+new)
        reader=reader.replace('frt_catalog."FRT_shop_chunks"',"frt_field.shop").replace('frt_catalog."FRT_dictionary"',"frt_field.dictionary")
        reader,n=re.subn(r"desc0:=CASE WHEN dr=-1 THEN NULL WHEN dr=-2 THEN '' WHEN dr>=0 THEN .*? END;",
          "SELECT d.value INTO STRICT desc0 FROM frt_field.links l JOIN frt_field.product p ON p.id=l.product_ids[j] JOIN frt_field.description d ON d.id=p.description_id WHERE l.generation=g AND l.store_id=id0;",reader)
        assert n==1,"description reader replacement"
        pg.execute("GRANT USAGE ON SCHEMA frt_field TO frt_catalog_reader; GRANT SELECT ON ALL TABLES IN SCHEMA frt_field TO frt_catalog_reader")
        exp.phase("candidate_reader_install")
        pg.execute(search);pg.execute(reader)
        exp.phase("candidate_rpc")
        got,report["candidate_rpc"],report["candidate_rpc_errors"]=rpc(pg,gen,manifest,"candidate")
        report["rpc_exact_parity"]=got==expected and not report["baseline_rpc_errors"] and not report["candidate_rpc_errors"]
        report["rpc_differences"]=[{"index":i,"method":a[0]} for i,(a,b) in enumerate(zip(expected,got)) if a!=b]
        report["rpc_case_counts"]=[len(expected),len(got)]
        report["status"]="complete" if report["rpc_exact_parity"] else "validation_failed"
        exp.phase("complete")
        if not report["rpc_exact_parity"]:raise ValueError("RPC acceptance failed; candidate is not deployable")

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("spool",type=pathlib.Path)
    p.add_argument("mode",choices=["packed","rows"])
    args=p.parse_args()
    try:main(args.spool,args.mode)
    except BaseException as e:
        if exp.report["status"]!="validation_failed":exp.report["status"]="failed"
        exp.report["error"]=repr(e);exp.save();raise
