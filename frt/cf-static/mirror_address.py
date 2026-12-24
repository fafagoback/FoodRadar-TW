"""Mirror only the public, licensed address lookup assets at build time.

The browser uses the first-party CF domain; neither public frontend receives
the upstream hosting URL. Keep licence/attribution metadata and GAS fallback.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import time
from urllib.request import Request, urlopen

UPSTREAM = "https://lab-google.github.io/Address/"
MAX_FILE = 25 * 1024 * 1024

def fetch(relative):
    for attempt in range(4):
        try:
            req = Request(UPSTREAM + relative, headers={"Accept-Encoding": "identity", "User-Agent": "StaticAddressMirror/1.0"})
            with urlopen(req, timeout=45) as res:
                data = res.read(MAX_FILE + 1)
            if not data or len(data) >= MAX_FILE:
                raise ValueError("Empty or oversized address asset: " + relative)
            return data
        except Exception:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)

def mirror(root):
    manifest_bytes = fetch("data/manifest.json")
    m = json.loads(manifest_bytes)
    revision = m["revision"]
    buckets = m["buckets"]
    if not re.fullmatch(r"[0-9a-f]{16}", revision) or not m.get("total") or not buckets or len(buckets) > 4096 or len(set(buckets)) != len(buckets) or not all(re.fullmatch(r"[0-9a-f]{3}", k) for k in buckets):
        raise ValueError("Unexpected address manifest")
    paths = ["engine.mjs", "fallback-batch.mjs", "data/admin.json",
             "google-batch/config.json", "google-batch/public-key.json"]
    if m.get("quality_flags_sha256"):
        paths.append("data/quality-review.json")
    paths += [f"data/{revision}/{k}.json.gz" for k in buckets]
    def save(relative):
        data = fetch(relative)
        if relative.endswith(".json"):
            json.loads(data)
        if relative.endswith(".json.gz") and not data.startswith(b"\x1f\x8b"):
            raise ValueError("Expected gzip address shard: " + relative)
        if relative == "data/quality-review.json" and hashlib.sha256(data).hexdigest()[:16] != m["quality_flags_sha256"]:
            raise ValueError("Address quality flags do not match manifest")
        dest = root / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return len(data)
    with ThreadPoolExecutor(max_workers=16) as pool:
        size = sum(pool.map(save, paths))
    if fetch("data/manifest.json") != manifest_bytes:
        raise ValueError("Address source changed during mirror; retry the frontend deployment")
    (root / "data/manifest.json").write_bytes(manifest_bytes)
    print(f"Address mirror: {len(paths)+1} files, {size/1024**2:.1f} MiB, revision {revision}", flush=True)

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    mirror(parser.parse_args().root)
