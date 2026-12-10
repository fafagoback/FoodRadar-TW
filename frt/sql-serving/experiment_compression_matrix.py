"""One validated normalized source; independent native PostgreSQL compression trials."""
import argparse, hashlib, json, pathlib, subprocess, time
from psycopg import sql
import experiment_global_normalization as exp

MODES=("pglz","lz4","hybrid","hybrid_default_toast")
ART=pathlib.Path("common")
PK={"description":"id","product_segment":"segment","number_dictionary":"singleton","price":"id",
    "promotion":"id","offer":"id","shop":"generation,id","dictionary":"generation,key",
    "menu_template":"generation,store_id","store_menu":"generation,store_id"}
REPLACED=("search_store","relational_prices","shop_chunks","dictionary")

def file_sha(p):
    h=hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""):h.update(chunk)
    return h.hexdigest()

def docker_name():
    names=subprocess.check_output(["docker","ps","--filter","name=frt-capacity-","--format","{{.Names}}"],text=True).splitlines()
    if len(names)!=1:raise ValueError("Expected exactly one disposable PostgreSQL")
    return names[0]

def inventory_hashes(pg):
    tables=exp.size(pg,"frt_field")
    assert set(tables)==set(PK),(set(tables)-set(PK),set(PK)-set(tables))
    out={}
    for table,order in PK.items():
        h=hashlib.sha256();n=0
        q=sql.SQL("COPY (SELECT * FROM {} ORDER BY {}) TO STDOUT (FORMAT binary)").format(
            sql.Identifier("frt_field",table),sql.SQL(",").join(sql.Identifier(k) for k in order.split(",")))
        with pg.cursor() as cur,cur.copy(q) as cp:
            for buf in cp:
                h.update(buf);n+=len(buf)
        out[table]={"sha256":h.hexdigest(),"binary_bytes":n}
        print("LOGICAL_HASH",table,n,out[table]["sha256"],flush=True)
    return out

def export_common(pg,report):
    ART.mkdir(exist_ok=True)
    exp.phase("shared_logical_hashes")
    hashes=inventory_hashes(pg)
    exp.phase("shared_export")
    path=ART/"candidate.dump"
    with path.open("wb") as f:
        subprocess.run(["docker","exec",docker_name(),"pg_dump","-U","frt_measure","-d","frt_measure",
            "--format=custom","--compress=1","--schema=frt_field","--no-owner","--no-privileges"],stdout=f,check=True)
    # Completion is explicit only after full parity and successful export.
    assert all(v==0 for v in report["full_sql_parity"].values())
    assert report["menu_templates"]["mismatched_stores"]==0
    payload={"source_run":report["source_run"],"source_artifact":report["source_artifact"],
        "generation":report["generation"],"products":report["products"],"stores":report["stores"],
        "candidate_sha256":file_sha(path),"candidate_artifact_bytes":path.stat().st_size,
        "logical_hashes":hashes,"identity":report["identity"],"menu_templates":report["menu_templates"],
        "full_sql_parity":report["full_sql_parity"],"description_rewrite":report["description_rewrite"],
        "numeric_dictionary_sizes":report["numeric_dictionary_sizes"],"status":"validated"}
    (ART/"manifest.json").write_text(json.dumps(payload,ensure_ascii=False,indent=2))
    report["shared_artifact"]={"bytes":path.stat().st_size,"sha256":payload["candidate_sha256"]}
    print("COMMON_ARTIFACT_READY",json.dumps(report["shared_artifact"]),flush=True)

def restore(pg,path,mode):
    name=docker_name()
    subprocess.run(["docker","cp",str(path),name+":/tmp/candidate.dump"],check=True)
    cmd=["docker","exec",name,"pg_restore","-U","frt_measure","-d","frt_measure",
         "--exit-on-error","--no-owner","--no-privileges"]
    subprocess.run(cmd+["--section=pre-data","/tmp/candidate.dump"],check=True)
    # Set the actual per-column TOAST algorithm BEFORE loading any values.
    # A dump/restore (not ALTER on populated tables) guarantees recompression.
    columns=pg.execute("""SELECT c.relname AS tbl,a.attname AS col,t.typname AS typ,t.typcategory AS category
        FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_type t ON t.oid=a.atttypid
        WHERE n.nspname='frt_field' AND c.relkind='r' AND a.attnum>0 AND NOT a.attisdropped
          AND a.attstorage IN ('x','m') ORDER BY c.relname,a.attnum""").fetchall()
    assert columns and any(r["category"]=="A" for r in columns)
    settings={}
    for r in columns:
        algo=mode if mode in ("pglz","lz4") else ("pglz" if r["category"]=="A" else "lz4")
        pg.execute(sql.SQL("ALTER TABLE {} ALTER COLUMN {} SET COMPRESSION {}").format(
            sql.Identifier("frt_field",r["tbl"]),sql.Identifier(r["col"]),sql.SQL(algo)))
        settings[r["tbl"]+"."+r["col"]]=algo
    target=2040 if mode=="hybrid_default_toast" else 512
    for table in ("menu_template","store_menu"):
        pg.execute(sql.SQL("ALTER TABLE {} SET (toast_tuple_target={})").format(
            sql.Identifier("frt_field",table),sql.Literal(target)))
    exp.phase("compression_data_load")
    started=time.monotonic()
    subprocess.run(cmd+["--section=data","/tmp/candidate.dump"],check=True)
    subprocess.run(cmd+["--section=post-data","/tmp/candidate.dump"],check=True)
    pg.execute("ANALYZE")
    return {"column_algorithms":settings,"menu_toast_tuple_target":target,
            "load_and_index_seconds":round(time.monotonic()-started,2)}

def main(spool,mode,common):
    import experiment_field_normalization as field
    exp.report["mode"]=mode
    report=exp.report
    started=time.monotonic()
    exp.phase("verify_common_artifact")
    gen,manifest=exp.load_prepared(spool)
    data=json.loads((common/"manifest.json").read_text())
    assert (data["status"],data["source_run"],data["source_artifact"],data["generation"],data["products"],data["stores"])==(
        "validated",report["source_run"],report["source_artifact"],gen,manifest["products"],manifest["stores"])
    assert file_sha(common/"candidate.dump")==data["candidate_sha256"]
    assert all(v==0 for v in data["full_sql_parity"].values())
    report.update(generation=gen,products=data["products"],stores=data["stores"],
        identity=data["identity"],menu_templates=data["menu_templates"],common_artifact_sha256=data["candidate_sha256"],
        full_sql_parity=data["full_sql_parity"],description_rewrite=data["description_rewrite"],
        numeric_dictionary_sizes=data["numeric_dictionary_sizes"])
    exp.phase("local_baseline_import")
    with exp.disposable_postgres(exp.SETTINGS) as (pg,actual):
        exp.import_baseline(pg,gen,manifest,spool)
        baseline=exp.size(pg,"frt_catalog")
        report.update(postgres=actual,baseline_tables=baseline,baseline_bytes=sum(baseline.values()))
        exp.phase("restore_with_new_compression")
        report["compression"]=restore(pg,common/"candidate.dump",mode)
        measured=exp.size(pg,"frt_field")
        old={k:baseline["FRT_"+k+"_"+gen] for k in REPLACED}
        report.update(replaced_tables=old,candidate_tables=measured,
            candidate_catalog_bytes=report["baseline_bytes"]-sum(old.values())+sum(measured.values()),
            saved_bytes=sum(old.values())-sum(measured.values()))
        exp.phase("physical_capacity")
        # Verify every physical table against the shared exact logical binary
        # stream. A matching hash verifies all rows, values and array order.
        hashes=inventory_hashes(pg)
        report["logical_hashes"]=hashes
        report["compression_exact_parity"]=hashes==data["logical_hashes"]
        assert report["compression_exact_parity"],"Restored candidate differs from shared source"
        exp.phase("lossless_restore_verified")
        field.benchmark(pg,gen,manifest,report)
        ratios={}
        for k,b in report["baseline_rpc"].items():
            c=report["candidate_rpc"].get(k)
            if c and b["p50_ms"]>0 and b["p95_ms"]>0:
                ratios[k]={q:round(c[q+"_ms"]/b[q+"_ms"],4) for q in ("p50","p95")}
        report["latency_ratio"]=ratios
        # No capacity/performance claim from parity alone. Strict observed
        # no-slower gate on each endpoint; timing variability remains visible.
        report["no_slower_observed"]=len(ratios)==len(report["baseline_rpc"]) and all(
            r["p50"]<=1.0 and r["p95"]<=1.0 for r in ratios.values())
        report["eligible"]=report["saved_bytes"]>0 and report["rpc_exact_parity"] and report["compression_exact_parity"] and report["no_slower_observed"]
    report["elapsed_seconds"]=round(time.monotonic()-started,2)
    exp.phase("compression_comparison_complete")

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("spool",type=pathlib.Path)
    p.add_argument("mode",choices=MODES)
    p.add_argument("--common",type=pathlib.Path,default=ART)
    a=p.parse_args()
    try:main(a.spool,a.mode,a.common)
    except BaseException as e:
        if exp.report["status"]!="validation_failed":exp.report["status"]="failed"
        exp.report["error"]=repr(e);exp.save();raise
