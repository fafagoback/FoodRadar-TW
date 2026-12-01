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
        "sqlite_files": sorted(db_files, key=lambda r: r["path"]),
        "raw_manifest_paths": sorted(raw)}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    token = os.environ.get("HF_TOKEN")
    api = HfApi(token=token)
    result = inventory(api)
    batches = []
    for manifest_path in result.pop("raw_manifest_paths"):
        try:
            file = hf_hub_download(REPO, manifest_path, repo_type="dataset", token=token)
            metadata = json.loads(Path(file).read_text(encoding="utf-8"))
            successful = sum(x.get("success") is True for x in metadata.get("stores", []))
            rows = metadata.get("stores", [])
            batches.append({
                "path": manifest_path, "batch_id": metadata.get("batch_id"),
                "format": metadata.get("format"), "complete": metadata.get("complete"),
                "partial_replayable": metadata.get("partial_replayable"),
                "shops": len(rows), "successful_shops": successful,
                "responses": len(metadata.get("responses", {})),
                "archive_path": metadata.get("archive_path"),
                "archive_sha256_present": bool(metadata.get("frames_sha256") or metadata.get("archive_sha256")),
                "index_path": metadata.get("index_path"),
                "sample_store_fields": sorted(rows[0]) if rows else []
            })
        except Exception as error:
            batches.append({"path": manifest_path, "error": type(error).__name__ + ": " + str(error)[:200]})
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
