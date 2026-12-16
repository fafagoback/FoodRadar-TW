"""Parallel run-372 experiment. Each worker saves a validated reusable artifact."""
import argparse, hashlib, json, pathlib, re, subprocess, time
import experiment_global_normalization as exp

def digest(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""):
            h.update(chunk)
    return h.hexdigest()

def container_name():
    names=subprocess.check_output(["docker","ps","--filter","name=frt-capacity-","--format","{{.Names}}"],text=True).splitlines()
    if len(names)!=1:raise RuntimeError("Expected exactly one disposable PostgreSQL container")
    return names[0]

def dump_candidate(path):
    with path.open("wb") as f:
        subprocess.run(["docker","exec",container_name(),"pg_dump","-U","frt_measure","-d","frt_measure",
            "--format=custom","--compress=1","--schema=frt_exp","--no-owner","--no-privileges"],stdout=f,check=True)
    return digest(path)

def restore_candidate(pg,path,expected):
    if digest(path)!=expected:raise ValueError("Candidate artifact digest mismatch: "+str(path))
    name=container_name()
    subprocess.run(["docker","cp",str(path),name+":/tmp/frt-candidate.dump"],check=True)
    toc=subprocess.check_output(["docker","exec",name,"pg_restore","--list","/tmp/frt-candidate.dump"],text=True)
    lines=toc.splitlines()
    matches=[x for x in lines if re.search(r"\bSCHEMA - frt_exp(?:\s|$)",x)]
    if len(matches)!=1:raise ValueError("Unexpected candidate schema TOC")
    # Both worker dumps contain the same schema; all other objects are distinct.
    pg.execute("CREATE SCHEMA IF NOT EXISTS frt_exp")
    toc="\n".join(x for x in lines if x not in matches)+"\n"
    subprocess.run(["docker","exec","-i",name,"sh","-c","cat > /tmp/frt-candidate.list"],input=toc.encode(),check=True)
    subprocess.run(["docker","exec",name,"pg_restore","-U","frt_measure","-d","frt_measure","--exit-on-error",
        "--no-owner","--no-privileges","--use-list=/tmp/frt-candidate.list","/tmp/frt-candidate.dump"],check=True)

def read_stage(root,mode,gen,manifest):
    folder=root/("frt-372-stage-"+mode)
    data=json.loads((folder/"normalization-report.json").read_text())
    if (data["status"],data["generation"],data["stores"],data["products"],data["mode"])!=("complete",gen,manifest["stores"],manifest["products"],mode):
        raise ValueError("Invalid stage artifact: "+mode)
    return folder,data

def main(mode,spool,out,inputs):
    started=time.monotonic()
    out.mkdir(parents=True,exist_ok=True)
    exp.REPORT=out/"normalization-report.json"
    report=exp.report
    report["mode"]=mode
    exp.phase("preflight")
    exp.self_test()
    search,reader=exp.candidate_reader_sql()
    gen,manifest=exp.load_prepared(spool)
    report.update(generation=gen,stores=manifest["stores"],products=manifest["products"])
    exp.phase("baseline_import")
    with exp.disposable_postgres(exp.SETTINGS) as (pg,actual):
        report["postgres"]=actual
        exp.import_baseline(pg,gen,manifest,spool)
        baseline=exp.size(pg,"frt_catalog")
        report.update(baseline_tables=baseline,baseline_bytes=sum(baseline.values()))
        if mode=="baseline":
            exp.phase("baseline_rpc")
            values,timing=exp.rpc_cases(pg,gen,manifest)
            (out/"rpc.json").write_text(json.dumps(values,ensure_ascii=False,separators=(",",":")))
            report["baseline_rpc"]=timing
            report["rpc_sha256"]=digest(out/"rpc.json")
        elif mode in ("search","detail"):
            exp.phase(mode+"_normalization")
            if mode=="search":
                report["search"]=exp.search_experiment(pg,spool,gen)
            else:
                pg.execute("CREATE SCHEMA frt_exp")
                report["detail"]=exp.detail_experiment(pg,spool,gen)
            report["candidate_tables"]=exp.size(pg,"frt_exp")
            exp.phase("export_validated_candidate")
            report["candidate_sha256"]=dump_candidate(out/"candidate.dump")
        elif mode=="integrate":
            if inputs is None:raise ValueError("Missing stage artifacts")
            basefolder,base=read_stage(inputs,"baseline",gen,manifest)
            if digest(basefolder/"rpc.json")!=base["rpc_sha256"]:raise ValueError("Baseline RPC digest mismatch")
            expected=json.loads((basefolder/"rpc.json").read_text())
            report["baseline_rpc"]=base["baseline_rpc"]
            report["stage_seconds"]={"baseline":base["elapsed_seconds"]}
            for m in ("search","detail"):
                folder,stage=read_stage(inputs,m,gen,manifest)
                report[m]=stage[m]
                report["stage_seconds"][m]=stage["elapsed_seconds"]
                exp.phase("restore_"+m)
                restore_candidate(pg,folder/"candidate.dump",stage["candidate_sha256"])
            pg.execute("ANALYZE")
            candidate=exp.size(pg,"frt_exp")
            report["candidate_tables"]=candidate
            old_search=baseline["FRT_search_store_"+gen]
            old_detail=baseline["FRT_shop_chunks_"+gen]+baseline["FRT_history_chunks_"+gen]
            new_search=sum(v for k,v in candidate.items() if k.startswith("search_") or k=="number_dictionary")
            new_detail=sum(v for k,v in candidate.items() if k.startswith("blob_"))
            report["variants"]={"search":{"old":old_search,"new":new_search,"saved":old_search-new_search},
                "detail_history":{"old":old_detail,"new":new_detail,"saved":old_detail-new_detail}}
            report["candidate_catalog_bytes_if_both_replaced"]=report["baseline_bytes"]-old_search-old_detail+new_search+new_detail
            report["best_size_only_catalog_bytes"]=report["baseline_bytes"]-max(0,old_search-new_search)-max(0,old_detail-new_detail)
            exp.phase("candidate_reader_install")
            pg.execute("GRANT USAGE ON SCHEMA frt_exp TO frt_catalog_reader; GRANT SELECT ON ALL TABLES IN SCHEMA frt_exp TO frt_catalog_reader")
            pg.execute(search)
            pg.execute(reader)
            exp.phase("candidate_rpc_parity")
            got,report["candidate_rpc"]=exp.rpc_cases(pg,gen,manifest)
            got=json.loads(json.dumps(got,ensure_ascii=False))
            if got!=expected:
                for i,(x,y) in enumerate(zip(expected,got)):
                    if x!=y:raise ValueError("RPC parity failure case %d: %s"%(i,x[0]))
                raise ValueError("RPC count differs")
            report["rpc_exact_parity"]=True
        else:raise ValueError("Unknown mode")
    report["elapsed_seconds"]=round(time.monotonic()-started,2)
    report["status"]="complete"
    exp.phase("complete")

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["baseline","search","detail","integrate"])
    p.add_argument("spool",type=pathlib.Path)
    p.add_argument("--out",type=pathlib.Path,default=pathlib.Path("stage"))
    p.add_argument("--inputs",type=pathlib.Path)
    args=p.parse_args()
    try:main(args.mode,args.spool,args.out,args.inputs)
    except BaseException as e:
        exp.report.update(status="failed",error=repr(e))
        exp.save()
        raise
