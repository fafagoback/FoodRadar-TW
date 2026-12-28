#!/usr/bin/env python3
"""Fetch the newest durable coordinator snapshot for a specific source run and stage."""
import argparse,json,os,re,sqlite3,subprocess,tempfile,shutil,time

class SnapshotNotFound(FileNotFoundError):pass
from pathlib import Path

def choose(items,phase,kind,wave=None):
    pattern=re.compile(r"fr-runner-pool-"+phase+r"-a(\d+)-w(\d+)-(seed|final|checkpoint-(\d+))$")
    rows=[]
    for a in items:
        if a.get("expired"):continue
        match=pattern.fullmatch(a["name"])
        if not match:continue
        attempt,w,label,n=match.groups()
        if wave is not None and int(w)!=wave:continue
        if kind=="final" and label!="final":continue
        rank=2 if label=="final" else 1 if label.startswith("checkpoint") else 0
        rows.append(((int(attempt),int(w),rank,int(n or 0)),a))
    if not rows:raise SnapshotNotFound(f"No {phase} {kind} Runner pool snapshot")
    rows.sort(key=lambda r:r[0])
    if len(rows)>1 and rows[-1][0]==rows[-2][0]:raise ValueError("Ambiguous snapshot identity")
    return rows[-1][1]

def _runtime_helper():
    helper=Path(__file__).resolve().parents[1]/".github/actions/fr-dynamic-crawl/artifact.cjs"
    return helper if os.environ.get("ACTIONS_RUNTIME_TOKEN") and helper.is_file() else None

def _list_runtime():
    helper=_runtime_helper()
    if not helper:return None
    p=subprocess.run(["node",str(helper),"list","","."],capture_output=True,text=True,timeout=120)
    if p.returncode:return None
    for line in reversed(p.stdout.splitlines()):
        if line.startswith("FR_ARTIFACT_RESULT="):
            return json.loads(line.split("=",1)[1])
    return None

def _download_runtime(name,tmp):
    helper=_runtime_helper()
    if not helper:return False
    p=subprocess.run(["node",str(helper),"recover",name,str(tmp)],capture_output=True,text=True,timeout=180)
    if p.returncode:return False
    for line in reversed(p.stdout.splitlines()):
        if line.startswith("FR_ARTIFACT_RESULT="):
            return json.loads(line.split("=",1)[1]) is not None
    return False

def load(phase,source,output,kind,wave=None):
    if not source.isdecimal():raise ValueError("Invalid source run")
    repo=os.environ["GITHUB_REPOSITORY"]
    same_run=source==os.environ.get("GITHUB_RUN_ID","")
    rows=_list_runtime() if same_run else None
    if rows is None:
        for _retry in range(4):
            try:
                raw=subprocess.check_output(["gh","api",f"repos/{repo}/actions/runs/{source}/artifacts?per_page=100",
                                              "--paginate","--jq",".artifacts[]"],text=True)
                break
            except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
                if _retry==3:raise
                time.sleep(5*(2**_retry))
        rows=[json.loads(line) for line in raw.splitlines() if line.strip()]
    chosen=choose(rows,phase,kind,wave)
    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        for retry in range(5):
            try:
                if same_run and _download_runtime(chosen["name"],tmp):
                    break
                import sys
                scripts_dir=str(Path(__file__).resolve().parent)
                if scripts_dir not in sys.path:sys.path.insert(0,scripts_dir)
                import artifact_vault
                artifact_vault.download_and_unpack(source,chosen["name"],Path(tmp),repo=repo,timeout=180)
                break
            except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
                if retry==4:raise
                for item in Path(tmp).iterdir():
                    if item.is_dir():shutil.rmtree(item)
                    else:item.unlink()
                time.sleep(2**retry)
        p=Path(tmp)/"pool.sqlite"
        with sqlite3.connect(f"file:{p.resolve()}?mode=ro",uri=True) as db:
            if db.execute("PRAGMA quick_check").fetchone()[0]!="ok":raise ValueError("Invalid SQLite pool snapshot")
            identity=json.loads(db.execute("SELECT value FROM meta WHERE key='identity'").fetchone()[0])
            # The logical pool may originate in an explicitly selected historical run.
            allowed={source}
            if os.environ.get("FR_POOL_RESUME_RUN"):allowed.add(os.environ["FR_POOL_RESUME_RUN"])
            if str(identity[0]) not in allowed or identity[2]!=phase:raise ValueError("Wrong snapshot identity")
        if output.exists():raise FileExistsError(output)
        shutil.copy2(p,output)
    print("RUNNER_POOL_RESTORED="+json.dumps({"artifact":chosen["name"],"source_run":source,"identity":identity}),flush=True)
    return chosen

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--phase",required=True,choices=["crawl","db"])
    p.add_argument("--source-run",default=os.environ.get("GITHUB_RUN_ID",""))
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--kind",choices=["latest","final"],default="latest")
    p.add_argument("--wave",type=int)
    p.add_argument("--optional",action="store_true")
    p.add_argument("--fallback-source",default="")
    a=p.parse_args()
    try:load(a.phase,a.source_run,a.output,a.kind,a.wave)
    except SnapshotNotFound:
        if a.output.exists():raise
        if a.fallback_source and a.fallback_source!=a.source_run:
            try:load(a.phase,a.fallback_source,a.output,a.kind,a.wave)
            except SnapshotNotFound:
                if not a.optional:raise
        elif not a.optional:raise
