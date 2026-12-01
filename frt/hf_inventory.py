"""Read-only HF Raw/SQLite inventory. Never downloads Raw bodies."""
import argparse
import json
import os
from collections import Counter
from pathlib import Path
from huggingface_hub import HfApi, hf_hub_download

REPO = "hub-google/Foodradar-TW"

def inventory(api):
    sizes, counts, db_files, raw = Counter(), Counter(), [], []
    for entry in api.list_repo_tree(REPO, repo_type="dataset", recursive=True, expand=True):
        path = getattr(entry, "path", "")
        if not path or getattr(entry, "type", None) == "directory":
            continue
        group = path.split("/")[0]
        size = getattr(entry, "size", None)
        counts[group] += 1
        sizes[group] += int(size or 0)
        if path.endswith(".db"):
            db_files.append({"path": path, "bytes": size})
        if path.startswith("Raw/") and path.endswith("/manifest.json"):
            raw.append(path)
    return {"dataset": REPO, "groups": {
        group: {"files": counts[group], "bytes": sizes[group]} for group in sorted(counts)},
        "raw_manifests": len(raw), "latest_raw": sorted(raw)[-8:],
        "sqlite_files": sorted(db_files, key=lambda r: r["path"])}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    token = os.environ.get("HF_TOKEN")
    result = inventory(HfApi(token=token))
    try:
        location = hf_hub_download(REPO, "DB/current.json", repo_type="dataset", token=token)
        result["db_pointer"] = json.loads(Path(location).read_text(encoding="utf-8"))
    except Exception as error:
        result["db_pointer_error"] = type(error).__name__ + ": " + str(error)[:200]
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("FRT_HF_PRODUCTION_INVENTORY="+json.dumps(result, ensure_ascii=False), flush=True)

if __name__ == "__main__":
    main()
