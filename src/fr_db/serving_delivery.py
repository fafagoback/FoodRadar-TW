"""Supply verified latest-batch delivery evidence to DB16, with no UE request.

Normal current-run builds reuse GitHub metadata. Only old/rebuild batches
without a retained projection read the immutable HF Feed ranges.
"""
import csv
import io
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from huggingface_hub import HfApi,hf_hub_download
from fr_db.delivery_projection import read_roster
from fr_db.recover_delivery_raw import recover
from fr_db.hf_index import RemoteRange,digest,read_index

ROOT=Path(__file__).resolve().parents[2]

def plan_delivery_artifact(current,batch,config):
    current=Path(current)
    path=current/"delivery-roster.json.zst"
    source=current/"delivery-identity.json"
    receipt=current/"raw-receipt.json"
    if not path.is_file() and not source.is_file():
        return None
    if not all(p.is_file() for p in (path,source,receipt)):
        raise ValueError("Incomplete verified delivery metadata artifact")
    run=os.getenv("FRT_DELIVERY_RAW_RUN","")
    if not run.isdecimal():
        raise ValueError("Missing delivery artifact run identity")
    identity=json.loads(source.read_text())
    raw=json.loads(receipt.read_text())
    if raw["batch_id"]!=batch or identity["batch_id"]!=batch or identity["raw_receipt_sha256"]!=digest(receipt):
        raise ValueError("Delivery artifact belongs to a different Raw batch")
    return {"run_id":run,"identity":identity,"roster_sha256":digest(path),
            "raw_manifest_sha256":raw["manifest_sha256"]}

def _raw_source_points(config, sha):
    """Only for expired delivery metadata: recover coordinates used to capture Raw."""
    if not config.get("project", "").lower().startswith("frt") and not os.environ.get("GITHUB_REPOSITORY", "").lower().endswith("/foodradar-tw"):
        return config["discovery_points"]
    # No comparison against today's grid, and no new version-management table.
    # The original immutable commit supplies the actual coordinates for archived Feed IDs.
    repo=os.environ["GITHUB_REPOSITORY"]
    def get(path):
        return subprocess.check_output(
            ["gh","api",f"repos/{repo}/contents/{path}?ref={sha}",
             "-H","Accept: application/vnd.github.raw+json"],text=True)
    source=json.loads(get("config.json"))
    if source.get("scan_points_csv"):
        rows=csv.DictReader(io.StringIO(get(source["scan_points_csv"]).lstrip("\ufeff")))
        return [{"id":str(int(row["id"])), "latitude":float(row["latitude"]),
                 "longitude":float(row["longitude"]), "county":row.get("county","台灣")}
                for row in rows]
    return source["discovery_points"]

def delivery_for_plan(plan):
    import sys
    if str(ROOT/"src") not in sys.path:
        sys.path.insert(0,str(ROOT/"src"))
    if str(ROOT/"scripts") not in sys.path:
        sys.path.insert(0,str(ROOT/"scripts"))
    import hf_storage
    import artifact_vault
    cfg=hf_storage.load_storage_config(ROOT)
    batch=plan["batch_id"]
    ref=plan.get("delivery_artifact")
    fallback_run=os.getenv("FRT_DELIVERY_RAW_RUN","").strip()
    tried=set()
    if ref:
        tried.add(str(ref["run_id"]))
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as dl_dir:
            args=["gh","run","download",str(ref["run_id"]),"--repo",os.environ["GITHUB_REPOSITORY"],
                  "--name","fr-current-raw-metadata","--dir",dl_dir]
            result=subprocess.run(args,capture_output=True,text=True)
            if result.returncode==0:
                root=Path(folder)
                artifact_vault.unpack_bundle(Path(dl_dir),root)
                path=root/"delivery-roster.json.zst"
                receipt=root/"raw-receipt.json"
                if digest(path)!=ref["roster_sha256"] or digest(receipt)!=ref["identity"]["raw_receipt_sha256"]:
                    raise ValueError("Delivery metadata artifact checksum mismatch")
                if ref["identity"]["batch_id"]!=batch or json.loads(receipt.read_text())["manifest_sha256"]!=ref["raw_manifest_sha256"]:
                    raise ValueError("Delivery artifact provenance mismatch")
                return read_roster(path,ref["identity"])
    candidates=[]
    for cand in (fallback_run, str(plan.get("source_run_id") or "").strip()):
        if cand and cand.isdecimal() and cand not in tried and cand not in candidates:
            candidates.append(cand)
    for cand_run in candidates:
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as dl_dir:
            args=["gh","run","download",cand_run,"--repo",os.environ["GITHUB_REPOSITORY"],
                  "--name","fr-current-raw-metadata","--dir",dl_dir]
            result=subprocess.run(args,capture_output=True,text=True)
            if result.returncode==0:
                root=Path(folder)
                artifact_vault.unpack_bundle(Path(dl_dir),root)
                path=root/"delivery-roster.json.zst"
                source=root/"delivery-identity.json"
                receipt=root/"raw-receipt.json"
                if all(p.is_file() for p in (path,source,receipt)):
                    identity=json.loads(source.read_text())
                    raw_receipt=json.loads(receipt.read_text())
                    expected_manifest=plan.get("direct_raw",{}).get(batch,{}).get("manifest",{}).get("sha256")
                    if (raw_receipt.get("batch_id")==batch and identity.get("batch_id")==batch
                            and identity.get("raw_receipt_sha256")==digest(receipt)
                            and (not expected_manifest or raw_receipt.get("manifest_sha256")==expected_manifest)):
                        return read_roster(path,identity)
    if ref or candidates:
        # Expired or unavailable artifact is recoverable from verified same-batch immutable Raw.
        print("FRT_DELIVERY_ARTIFACT_UNAVAILABLE: recovering verified Feed ranges",flush=True)
    repo=cfg.get("hf_repo_id") or ""
    token=os.getenv("HF_TOKEN")
    api=HfApi(token=token)
    rev=hf_storage.head_rev(api,cfg=cfg,repo_override=repo or None)
    def fetch(name):
        return hf_storage.download_file(api,name,rev=rev,cfg=cfg,repo_override=repo or None)
    manifest_file=fetch("Raw/"+batch+"/manifest.json")
    manifest_hash=digest(manifest_file)
    expected=plan.get("direct_raw",{}).get(batch,{}).get("manifest",{}).get("sha256")
    if expected and manifest_hash!=expected:
        raise ValueError("Delivery Raw manifest differs from planned immutable source")
    raw=json.loads(manifest_file.read_text())
    ix=fetch(raw["index_path"])
    if digest(ix)!=raw["index_sha256"]:
        raise ValueError("Delivery Raw index checksum mismatch")
    with ix.open("rb") as stream:
        index=read_index(stream)
    run=plan["source_run_id"]
    sha=os.getenv("GITHUB_SHA","")
    if run!=os.getenv("GITHUB_RUN_ID"):
        sha=subprocess.check_output(["gh","api","repos/"+os.environ["GITHUB_REPOSITORY"]+"/actions/runs/"+run,"--jq",".head_sha"],text=True).strip()
    if not re.fullmatch(r"[0-9a-f]{40}",sha):
        raise ValueError("Missing recovery source commit")
    identity={"batch_id":batch,"source_run_id":run,"source_sha":sha,"raw_receipt_sha256":manifest_hash}
    reader=RemoteRange(repo,raw["archive_path"],token)
    if not hf_storage.is_bucket_backend(cfg):
        reader.url=reader.url.replace("/resolve/main/","/resolve/"+rev+"/")
    return recover(raw,index,_raw_source_points(cfg,sha),reader,identity)
