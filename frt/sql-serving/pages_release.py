"""02: validate active SQL generation and publish static asset version. No HF reads."""
import argparse,json,os,re,sys
from pathlib import Path
from urllib.request import Request,urlopen
ROOT=Path(__file__).resolve().parents[2]
def main():
    p=argparse.ArgumentParser();p.add_argument("--source-report",type=Path,required=True);a=p.parse_args()
    cfg=json.loads((ROOT/"config.json").read_text())["sql_serving"]
    if cfg.get("enabled") is not True:raise ValueError("SQL cutover has not been enabled")
    req=Request(cfg["endpoint"],data=b'{"method":"version","args":[]}',headers={"Content-Type":"application/json","Cache-Control":"no-store"})
    with urlopen(req,timeout=30) as r:meta=json.load(r)["data"]
    batch,sha,gen=meta["batch"],meta["sha256"],meta["generation"]
    if not re.fullmatch(r"\d{14}",batch) or not re.fullmatch(r"[a-f0-9]{64}",sha) or gen!=batch+"_"+sha[:16]:raise ValueError("Invalid active SQL release")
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
        "commit":commit,"db_sha256":sha,"generation":gen,"data_revision":"supabase-sql-v1",
        "storage":"supabase-sql","reader_formats":["foodradar-supabase-sql-v1"]},ensure_ascii=False))
if __name__=="__main__":main()
