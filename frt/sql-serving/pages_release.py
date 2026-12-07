"""02: publish static assets only after the first verified SQL/State cutover."""
import argparse,json,os,re,sys
from pathlib import Path
from urllib.request import Request,urlopen
ROOT=Path(__file__).resolve().parents[2]
def main():
    p=argparse.ArgumentParser();p.add_argument("--source-report",type=Path,required=True);p.add_argument("--check-state",action="store_true");a=p.parse_args()
    settings=json.loads((ROOT/"config.json").read_text());cfg=settings["sql_serving"]
    if cfg.get("enabled") is not True:raise ValueError("SQL cutover has not been enabled")
    rotating=cfg.get("rotation",{}).get("enabled") is True
    routed_reader=rotating or cfg.get("rotation",{}).get("reader_enabled") is True
    if rotating:
        from rotation import active_version
        meta=active_version()
    else:
        req=Request(cfg["endpoint"],data=b'{"method":"version","args":[]}',headers={"Content-Type":"application/json","Cache-Control":"no-store","apikey":"sb_publishable_fsrieSLUXlq-_WDpPY9K_w_eO-dN_jT"})
        with urlopen(req,timeout=30) as r:meta=json.load(r)["data"]
    if meta.get("reader_format")!="native-indexed-v2":raise ValueError("Native SQL reader not active")
    batch,sha,gen=meta["batch"],meta["sha256"],meta["generation"]
    if not re.fullmatch(r"\d{14}",batch) or not re.fullmatch(r"[a-f0-9]{64}",sha) or gen!=batch+"_"+sha[:16]:raise ValueError("Invalid active SQL release")
    if a.check_state:
        from huggingface_hub import HfApi,hf_hub_download
        if rotating:
            # Resume an already switched generation using its durable journal.
            from state_recovery import recover
            state=recover(HfApi(token=os.environ["HF_TOKEN"]),settings["hf_repo_id"],meta)
        else:
            state=json.loads(Path(hf_hub_download(settings["hf_repo_id"],"State/current/receipt.json",repo_type="dataset",token=os.environ["HF_TOKEN"])).read_text())
        if state.get("db",{}).get("backend")!="supabase":
            if os.environ.get("FR_PUBLICATION_SOURCE"):
                raise ValueError("01 supplied a publication but SQL State is not ready")
            print("FRT_SQL_CUTOVER_PENDING: keep existing website until 01 publishes native SQL",flush=True)
            with open(os.environ["GITHUB_OUTPUT"],"a") as f:f.write("ready=false\n")
            return
        if state["batch_id"]!=batch or any(state["db"].get(k)!=meta[k] for k in ("generation","batch","sha256")):
            raise ValueError("Active SQL and incremental State disagree; keep existing website")
    if a.source_report.is_file():
        expected=json.loads(a.source_report.read_text())["db"]
        if expected["backend"]!="supabase" or expected["batch"]!=batch or expected["sha256"]!=sha:raise ValueError("01 SQL publication mismatch")
    elif os.environ.get("FR_PUBLICATION_SOURCE"):raise FileNotFoundError(a.source_report)
    sys.path.insert(0,str(ROOT/"scripts"))
    from build_sqlite_site_version import version_assets
    web=ROOT/"web";commit=os.environ["GITHUB_SHA"];version=batch+"-sql-"+commit[:12]
    html=web/"index.html";s=html.read_text()
    if s.count("__FOODRADAR_RELEASE__")!=1:raise ValueError("Unexpected version placeholder")
    html.write_text(s.replace("__FOODRADAR_RELEASE__",version))
    tag=version_assets(web)
    (web/"version.json").write_text(json.dumps({"asset_hash":tag,"version":version,"batch":batch,
        "commit":commit,"db_sha256":sha,"generation":gen,"data_revision":"supabase-sql-v2",
        "storage":"supabase-sql","rotation_reader":"dual-v1" if routed_reader else "legacy","project_ref":meta.get("project_ref",""),"reader_formats":["foodradar-supabase-sql-v2"]},ensure_ascii=False))
    if a.check_state:
        with open(os.environ["GITHUB_OUTPUT"],"a") as f:
            f.write("ready=true\nrotating="+str(rotating).lower()+"\nproject_ref="+str(meta.get("project_ref",""))+"\n")
if __name__=="__main__":main()
