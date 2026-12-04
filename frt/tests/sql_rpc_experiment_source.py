"""Read-only recovery of the exact prior serving fixture; never publish or upload data."""
import hashlib,json,os,shutil
from pathlib import Path
from huggingface_hub import HfApi,hf_hub_download
cfg=json.load(open("config.json"))
repo=cfg["hf_repo_id"];token=os.environ["HF_TOKEN"];api=HfApi(token=token)
expected="67f25093647b90614df53e7bb3d14db1f0ba23c09ad7c8b6cf83e78bdfc66817"
for c in api.list_repo_commits(repo_id=repo,repo_type="dataset",revision="main")[:80]:
    try:
        rev=c.commit_id
        if not api.file_exists(repo,"DB/current.json",repo_type="dataset",revision=rev):continue
        p=json.loads(Path(hf_hub_download(repo,"DB/current.json",repo_type="dataset",revision=rev,token=token)).read_text())
        if p.get("sha256")!=expected or p.get("batch")!="20261203013838":continue
        if not p["path"].startswith("DB/"):raise ValueError("Unexpected source path")
        src=Path(hf_hub_download(repo,p["path"],repo_type="dataset",revision=rev,token=token))
        with src.open("rb") as f:assert hashlib.file_digest(f,"sha256").hexdigest()==expected
        assert src.stat().st_size==p["size"]
        Path("sizing-input").mkdir(exist_ok=True)
        shutil.copyfile(src,"sizing-input/catalog.db")
        print("FRT_EXACT_FIXTURE="+json.dumps({"batch":p["batch"],"bytes":p["size"],"sha256":expected}),flush=True)
        break
    except (OSError,ValueError,AssertionError) as exc:
        print("Historical fixture unavailable at one revision:",type(exc).__name__,flush=True)
else:
    raise RuntimeError("Exact historical serving fixture not retained; do not substitute unknown source")
