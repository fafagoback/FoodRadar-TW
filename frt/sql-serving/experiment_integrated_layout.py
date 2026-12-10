"""Shared exact normalization followed by integrated native SQL compression."""
import argparse,collections,gzip,hashlib,json,pathlib
import experiment_global_normalization as exp
import experiment_field_normalization as field
import experiment_independent_layouts as lab
COMMON=pathlib.Path("common-layout")
CONFIG={
 "compact_pglz":dict(algorithm="pglz",frequency_order=False,toast_target=512,blob_algo="lz4",chunk=262144),
 "frequency_lz4":dict(algorithm="lz4",frequency_order=True,toast_target=512,blob_algo="lz4",chunk=1048576),
 "frequency_hybrid":dict(algorithm="hybrid",frequency_order=True,toast_target=512,blob_algo="pglz",chunk=524288),
 "frequency_default":dict(algorithm="hybrid",frequency_order=True,toast_target=2040,blob_algo="lz4",chunk=2097152),
}
def sha(p):
    h=hashlib.sha256()
    with p.open("rb") as f:
        for v in iter(lambda:f.read(1048576),b""):h.update(v)
    return h.hexdigest()
def prepare(spool,gen,manifest):
    COMMON.mkdir(exist_ok=True)
    prices={r["id"]:(r["original_cents"],r["effective_cents"]) for r in exp.rows(spool,"FRT_relational_prices")}
    mapping={};values=[];freq=collections.Counter();stats=collections.Counter()
    narrow={"category_ids","price_ids","seen_ids","first_ids"}
    with gzip.open(COMMON/"stores.jsonl.gz","wt",compresslevel=3) as f:
        for r in exp.rows(spool,"FRT_search_store"):
            arr=dict(zip(field.OTHER,field.typed_search_arrays(r)));arr["name_ids"]=r["name_ids"]
            n=len(arr["name_ids"]);assert n and all(len(v)==n for v in arr.values())
            for k in tuple(narrow):
                if any(x is not None and not -32768<=x<=32767 for x in arr[k]):narrow.remove(k)
            ids=[]
            for p,d,s,v in zip(arr["price_ids"],arr["discount_pct"],arr["savings"],arr["verified_pct"]):
                q=prices.get(p);calc=(q[0]-q[1])/100 if q is not None else None
                derived=s is not None and calc is not None and exp.bits(s)==exp.bits(calc)
                stats["exact_formula_savings"]+=int(derived)
                key=(p,exp.bits(d),None if derived else exp.bits(s),exp.bits(v),derived)
                idx=mapping.get(key)
                if idx is None:
                    idx=len(values)+1;mapping[key]=idx;values.append((idx,p,d,None if derived else s,v,derived))
                ids.append(idx);freq[idx]+=1
            for k in ("price_ids","discount_pct","savings","verified_pct"):del arr[k]
            arr["offer_ids"]=ids
            f.write(json.dumps([r["store_id"],arr],separators=(",",":"),allow_nan=False)+"\n")
            stats["stores"]+=1;stats["products"]+=n
            if stats["stores"]%5000==0:print("COMMON_PROGRESS",dict(stats),len(values),flush=True)
    assert stats["products"]==manifest["products"]==13267891
    assert (len(values),stats["exact_formula_savings"])==(17149,12732509)
    (COMMON/"offers.json").write_text(json.dumps(values,separators=(",",":"),allow_nan=False))
    meta=dict(stats,source_run=exp.report["source_run"],source_artifact=exp.report["source_artifact"],generation=gen,
        offer_combinations=len(values),narrow_fields=sorted(narrow),offer_frequencies=[freq[i] for i in range(1,len(values)+1)],
        hashes={k:sha(COMMON/k) for k in ("stores.jsonl.gz","offers.json")})
    (COMMON/"manifest.json").write_text(json.dumps(meta,separators=(",",":")))
    exp.report.update(status="complete",common={k:v for k,v in meta.items() if k!="offer_frequencies"})
    exp.phase("common_ready")
def load_common(gen,manifest):
    meta=json.loads((COMMON/"manifest.json").read_text())
    assert (meta["source_run"],meta["source_artifact"],meta["generation"],meta["products"])==(exp.report["source_run"],exp.report["source_artifact"],gen,manifest["products"])
    assert all(sha(COMMON/k)==v for k,v in meta["hashes"].items())
    offers=json.loads((COMMON/"offers.json").read_text())
    assert len(offers)==meta["offer_combinations"] and sum(meta["offer_frequencies"])==meta["products"]
    return {"path":COMMON,"meta":meta,"offers":offers}
def blob_rewrite(pg,spool,gen,baseline,cfg,reader):
    accepted=[];stats={}
    for name in ("shop_chunks","history_chunks","dictionary"):
        old="FRT_"+name;algo=cfg["blob_algo"]
        if name=="dictionary":
            pg.execute(f"""CREATE TABLE frt_lab.{name}(generation text NOT NULL,key text COLLATE "C" NOT NULL,
              payload bytea COMPRESSION {algo} NOT NULL,PRIMARY KEY(generation,key))""")
            pg.execute(f"""INSERT INTO frt_lab.{name} SELECT generation,key,payload||''::bytea FROM frt_catalog."{old}" """)
            parity=pg.execute(f"""SELECT count(*) n FROM frt_lab.{name} a FULL JOIN frt_catalog."{old}" b USING(generation,key)
               WHERE a.key IS NULL OR b.key IS NULL OR a.payload IS DISTINCT FROM b.payload""").fetchone()["n"]
        else:
            pg.execute(f"""CREATE TABLE frt_lab.{name}(generation text NOT NULL,id integer NOT NULL,
              payload bytea COMPRESSION {algo} NOT NULL,PRIMARY KEY(generation,id))""")
            with pg.cursor() as cur,cur.copy("COPY frt_lab."+name+" FROM STDIN") as cp:
                for cid,b in exp.groups(spool,old):
                    for i,start in enumerate(range(0,len(b),cfg["chunk"])):
                        assert i<1024
                        cp.write_row([gen,cid*1024+i,b[start:start+cfg["chunk"]]])
            parity=pg.execute(f"""WITH a AS (SELECT generation,id/1024 cid,string_agg(payload,''::bytea ORDER BY id) b
              FROM frt_lab.{name} GROUP BY 1,2), b AS (SELECT generation,id/1024 cid,string_agg(payload,''::bytea ORDER BY id) b
              FROM frt_catalog."{old}" GROUP BY 1,2) SELECT count(*) n FROM a FULL JOIN b USING(generation,cid)
              WHERE a.cid IS NULL OR b.cid IS NULL OR a.b IS DISTINCT FROM b.b""").fetchone()["n"]
        assert parity==0,(name,parity)
        pg.execute("ANALYZE frt_lab."+name)
        before=baseline[old+"_"+gen];after=exp.size(pg,"frt_lab")[name]
        retain=after<before
        stats[name]=dict(before=before,after=after,saved=before-after,parity=parity,retained=retain,algorithm=algo,chunk_size=cfg["chunk"] if name!="dictionary" else None)
        if retain:
            accepted.append(name);reader=reader.replace('frt_catalog."'+old+'"',"frt_lab."+name)
        else:pg.execute("DROP TABLE frt_lab."+name)
        print("BLOB_RESULT",name,json.dumps(stats[name]),flush=True)
    return accepted,stats,reader
def run(spool,gen,manifest,mode):
    cfg=CONFIG[mode];prepared=load_common(gen,manifest);report=exp.report
    report["config"]=cfg;report["common_hashes"]=prepared["meta"]["hashes"]
    exp.phase("baseline_import")
    with exp.disposable_postgres(exp.SETTINGS) as (pg,actual):
        exp.import_baseline(pg,gen,manifest,spool)
        baseline=exp.size(pg,"frt_catalog")
        report.update(postgres=actual,baseline_tables=baseline,baseline_bytes=sum(baseline.values()))
        pg.execute("CREATE SCHEMA frt_lab")
        exp.phase("integrated_search")
        audit,old,search,reader=lab.search_candidate(pg,spool,gen,"search_offer",prepared,cfg)
        report["search_audit"]=audit
        exp.phase("independent_blob_compression")
        accepted,report["blob_trials"],reader=blob_rewrite(pg,spool,gen,baseline,cfg,reader)
        old+=accepted
        measured=exp.size(pg,"frt_lab")
        replaced={k:baseline["FRT_"+k+"_"+gen] for k in old}
        report.update(candidate_tables=measured,replaced_tables=replaced,
            candidate_catalog_bytes=report["baseline_bytes"]-sum(replaced.values())+sum(measured.values()),
            saved_bytes=sum(replaced.values())-sum(measured.values()),full_storage_parity=True)
        exp.phase("capacity_measured")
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
        for k,b in report["baseline_rpc"].items():
            c=report["candidate_rpc"].get(k)
            if c and b["p50_ms"] and b["p95_ms"]:ratios[k]={q:round(c[q+"_ms"]/b[q+"_ms"],4) for q in ("p50","p95")}
        report["latency_ratio"]=ratios
        report["eligible"]=report["rpc_exact_parity"] and len(ratios)==len(report["baseline_rpc"]) and all(r["p50"]<=1 and r["p95"]<=1 for r in ratios.values())
        report["status"]="complete" if report["rpc_exact_parity"] else "validation_failed"
        exp.phase("complete")
        if not report["rpc_exact_parity"]:raise ValueError("RPC acceptance failed")
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("spool",type=pathlib.Path);p.add_argument("mode",choices=["prepare",*CONFIG])
    a=p.parse_args();exp.report["mode"]=a.mode
    try:
        gen,manifest=exp.load_prepared(a.spool)
        exp.report.update(generation=gen,stores=manifest["stores"],products=manifest["products"])
        if a.mode=="prepare":prepare(a.spool,gen,manifest)
        else:run(a.spool,gen,manifest,a.mode)
    except BaseException as e:
        if exp.report.get("status")!="validation_failed":exp.report["status"]="failed"
        exp.report["error"]=repr(e);exp.save();raise
