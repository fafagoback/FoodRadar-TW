"""Read-only HF Raw/SQLite inventory. Never downloads Raw bodies."""
import argparse
import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from huggingface_hub import HfApi, hf_hub_download

import sys
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
import hf_storage
REPO = hf_storage.load_storage_config(ROOT).get("hf_repo_id", "")

def inventory(api):
    sizes, counts, db_files, raw = Counter(), Counter(), [], []
    for entry in api.list_repo_tree(REPO, repo_type="dataset", recursive=True):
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
        "sqlite_files": sorted(db_files, key=lambda r: r["path"]),
        "raw_manifest_paths": sorted(raw)}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    token = os.environ.get("HF_TOKEN")
    api = HfApi(token=token)
    result = inventory(api)
    manifest_paths = result.pop("raw_manifest_paths")
    def fetch_manifest(manifest_path):
        try:
            file = hf_hub_download(REPO, manifest_path, repo_type="dataset", token=token)
            metadata = json.loads(Path(file).read_text(encoding="utf-8"))
            successful = sum(x.get("success") is True for x in metadata.get("stores", []))
            rows = metadata.get("stores", [])
            return {
                "path": manifest_path, "batch_id": metadata.get("batch_id"),
                "format": metadata.get("format"), "complete": metadata.get("complete"),
                "partial_replayable": metadata.get("partial_replayable"),
                "shops": len(rows), "successful_shops": successful,
                "responses": len(metadata.get("responses", {})),
                "archive_path": metadata.get("archive_path"),
                "archive_sha256_present": bool(metadata.get("frames_sha256") or metadata.get("archive_sha256")),
                "index_path": metadata.get("index_path"),
                "sample_store_fields": sorted(rows[0]) if rows else []
            }
        except Exception as error:
            return {"path": manifest_path, "error": type(error).__name__ + ": " + str(error)[:200]}
    with ThreadPoolExecutor(max_workers=8) as pool:
        batches = list(pool.map(fetch_manifest, manifest_paths))
    result["raw_batches"] = batches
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
