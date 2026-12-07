"""Reuse the shared FR Artifact transport with fifteen bounded download lanes."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"src"), str(ROOT/"src/fr_db")]
import requests
from fr_db.download_db_artifacts import Gate, list_artifacts, download_one


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--run-id", required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--allow-empty", action="store_true")
    a = p.parse_args()
    if not a.run_id.isdecimal():
        raise ValueError("Invalid run ID")
    repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"]
    a.output.mkdir(parents=True, exist_ok=True)
    gate = Gate()
    with requests.Session() as session:
        artifacts = list_artifacts(session, repo, a.run_id, gate, token)
    if not artifacts and not a.allow_empty:
        raise RuntimeError("No DB output artifacts")
    print(f"DB16 下載：{len(artifacts):,} 份成果，15 路並行，共 {sum(int(x['size_in_bytes']) for x in artifacts)/1048576:,.2f} MiB", flush=True)
    with ThreadPoolExecutor(max_workers=15) as executor:
        futures = [executor.submit(download_one, repo, artifact, a.output, gate, token) for artifact in artifacts]
        for i, future in enumerate(as_completed(futures), 1):
            future.result()
            if i % 20 == 0 or i == len(futures):
                print(f"DB16 下載完成 {i:,}/{len(futures):,}", flush=True)


if __name__ == "__main__":
    main()
