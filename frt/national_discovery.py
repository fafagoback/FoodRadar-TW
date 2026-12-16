#!/usr/bin/env python3
"""Only FRT addition to FR: scan the reviewed nationwide UE points using FR Feed API.

The output is the native FR shared-feed-v1 contract. All later tasks and
algorithms are delegated to unmodified FR modules.
"""
import argparse
import hashlib
import json
import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from discovery_coverage import get_points, validate_points, merge_store_points
from discovery_evidence import FeedEvidence,pack_feed
from distributed_crawl import latest_raw_workload_weights
from feed_core import scan_single_point
from menu_core import canonical_store_uuid
from worker_threads import MAX_WORKER_THREADS, run_fixed

WORKERS = 15


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def digest(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def checksums(root):
    root = Path(root)
    if not (root/"feed-packs").exists():
        return {p.relative_to(root).as_posix(): digest(p) for p in sorted(root.rglob("*.body"))}
    with FeedEvidence(root) as evidence:
        return {name:hashlib.sha256(evidence.read(name)).hexdigest() for name in sorted(evidence.sources)}


def identity():
    return {
        "run_id": os.getenv("GITHUB_RUN_ID", "local"),
        "source_sha": os.getenv("GITHUB_SHA", "local"),
        "run_attempt": int(os.getenv("FR_POOL_ATTEMPT","1")),
    }


def expected_points(config):
    points = get_points(config)
    count = config.get("discovery_expected_points")
    if type(count) is not int or count < 1 or len(points) != count:
        raise ValueError("FRT nationwide point count differs from the reviewed seed")
    return points


def plan(config, root=ROOT):
    points = expected_points(config)
    data = {**identity(), "scope": "custom", "points": points, "workers": WORKERS}
    if os.getenv("FRT_SLOT"):
        from frt_workload import slot, TW, datetime
        data["batch"] = slot(config, datetime.now(TW))
    write(root / "data/national-plan.json", data)
    print(f"【掃描計畫】全台 {len(points):,} 個掃描點，分配給 {WORKERS} 台工作機。", flush=True)
    print(f"FRT_ORIGINAL_UE_COORDINATES={len(points)}", flush=True)
    return data


def read_plan(root, config):
    path = root / "data/national-plan.json"
    data = load(path)
    if (
        data.get("workers") != WORKERS
        or data.get("scope") != "custom"
        or any(data.get(k) != v for k, v in identity().items())
    ):
        raise ValueError("FRT national plan from wrong run or invalid scope")
    validate_points(data["points"])
    if data["points"] != expected_points(config):
        raise ValueError("UE plan differs from the reviewed coordinates for this run")
    return data, digest(path)


def _scan(point, index, config, raw):
    return scan_single_point(
        point,
        max_pages=config["max_pages"],
        raw_dir=raw / "feed" / f"shard-{index:02d}" / point["id"],
    )


def worker(config, index, root=ROOT):
    if type(index) is not int or not 0 <= index < WORKERS:
        raise ValueError("Invalid FRT discovery worker")
    source, sha = read_plan(root, config)
    points = source["points"][index::WORKERS]
    base = root / "data/national-worker"
    raw = base / "raw"
    raw.mkdir(parents=True, exist_ok=False)
    results = {}

    def completed_point(result):
        pid, found, pages = result
        if pid in results or not isinstance(pages, int) or pages < 1:
            raise RuntimeError("Duplicate or incomplete FRT UE point: " + pid)
        results[pid] = (found, pages)

    run_fixed(points, lambda point: _scan(point, index, config, raw), completed_point)
    unique = {}
    reports = []
    pages = 0
    for point in points:
        found, n = results[point["id"]]
        pages += n
        reports.append({"point_id": point["id"], "pages": n, "stores": len(found)})
        for item in found:
            sid = canonical_store_uuid(item["store_uuid"], item["store_url"])
            try:
                sid = str(uuid.UUID(sid))
            except (TypeError, ValueError) as exc:
                raise ValueError("Invalid canonical UUID in scanned UE store") from exc
            if sid not in unique:
                unique[sid] = {**item, "store_uuid": sid}
            else:
                merge_store_points(unique[sid], item)
    raw_hashes = checksums(raw)
    if {p["id"] for p in points} != {p.split("/")[2] for p in raw_hashes}:
        raise ValueError("Missing original HTTP capture from one or more UE points")
    pack_feed(raw,f"shard-{index:02d}")
    write(
        base / "part.json",
        {
            **identity(),
            "plan_sha256": sha,
            "index": index,
            "coverage": {"scope": "custom", "plan": points, "reports": reports},
            "pages": pages,
            "stores": list(unique.values()),
            "raw_checksums": raw_hashes,
            "worker_threads": MAX_WORKER_THREADS,
        },
    )
    print(f"【店家探索工作機 {index}】完成 {len(points):,} 個掃描點、{pages:,} 頁，找到 {len(unique):,} 家不重複店家。", flush=True)
    print(
        f"FRT_UE_SHARD={index} POINTS={len(points)} UNIQUE_STORES={len(unique)} "
        f"PAGES={pages} THREADS={MAX_WORKER_THREADS}",
        flush=True,
    )


def merge(config, root=ROOT):
    master, sha = read_plan(root, config)
    points = master["points"]
    parts = root / "data/discovery-parts"
    folder = root / "data/discovery"
    raw = folder / "raw"
    if folder.exists():
        raise FileExistsError(folder)
    expected_dirs = {f"frt-discovery-{i}" for i in range(WORKERS)}
    if not parts.is_dir() or {p.name for p in parts.iterdir()} != expected_dirs:
        raise ValueError("All 15 FRT UE scans must be present")
    raw.mkdir(parents=True)
    (raw / "feed").mkdir()
    stores = {}
    reports = {}
    pages = 0
    bodies = {}
    for index in range(WORKERS):
        subset = points[index::WORKERS]
        subset_ids = {point["id"] for point in subset}
        part = parts / f"frt-discovery-{index}"
        obj = load(part / "part.json")
        coverage = obj["coverage"]
        if (
            obj.get("index") != index
            or obj.get("plan_sha256") != sha
            or any(obj.get(k) != v for k, v in identity().items())
            or coverage.get("scope") != "custom"
            or coverage.get("plan") != subset
            or [q["point_id"] for q in coverage["reports"]] != [p["id"] for p in subset]
        ):
            raise ValueError(f"FRT scan shard {index}: wrong run/coordinates")
        if any(type(q["pages"]) is not int or q["pages"] < 1 for q in coverage["reports"]):
            raise ValueError(f"FRT scan shard {index}: truncated point")
        if sum(q["pages"] for q in coverage["reports"]) != obj["pages"]:
            raise ValueError("FRT Feed scan pagination mismatch")
        part_raw = part / "raw"
        actual = checksums(part_raw)
        if not actual or actual != obj["raw_checksums"]:
            raise ValueError(f"FRT scan shard {index}: immutable HTTP hash mismatch")
        if any(not name.startswith(f"feed/shard-{index:02d}/") for name in actual):
            raise ValueError("FRT Feed HTTP shard mixup")
        if {name.split("/")[2] for name in actual} != subset_ids:
            raise ValueError("Missing raw HTTP evidence for UE coordinate")
        if set(actual).intersection(bodies):
            raise ValueError("Duplicate FRT Feed Raw response between shards")
        bodies.update(actual)
        for item in obj["stores"]:
            sid = canonical_store_uuid(item["store_uuid"], item["store_url"])
            if sid != item["store_uuid"] or not item.get("discovered_points"):
                raise ValueError("Invalid FRT scanned store UUID/provenance")
            if any(p["point_id"] not in subset_ids for p in item["discovered_points"]):
                raise ValueError("FRT store from another coordinate partition")
            if sid in stores:
                merge_store_points(stores[sid], item)
            else:
                stores[sid] = item
        for report in coverage["reports"]:
            if report["point_id"] in reports:
                raise ValueError("Duplicate UE scan point")
            reports[report["point_id"]] = report
        pages += obj["pages"]
        # Both directories are in the same Actions workspace: rename is atomic.
        # The input bytes were already hashed and verified above.
        shard=f"shard-{index:02d}"
        if (part_raw/"feed-packs").exists():
            target=raw/"feed-packs"
            target.mkdir(exist_ok=True)
            for suffix in (".frames.zst",".index.json.zst"):
                filename=shard+suffix
                os.replace(part_raw/"feed-packs"/filename,target/filename)
        else:
            os.replace(part_raw/"feed"/shard,raw/"feed"/shard)
    if not stores or set(reports) != {p["id"] for p in points}:
        raise ValueError("Incomplete FRT nationwide store roster")
    # Verify the final path inventory without reading and hashing all Feed
    # HTTP bodies for a second time. Atomic renames preserve verified bytes.
    with FeedEvidence(raw) as evidence:
        if set(evidence.sources)!=set(bodies):
            raise ValueError("FRT Feed Raw inventory changed during merge")
    section_weights = {}
    if master.get("batch"):
        from frt_workload import Ledger
        schedule, estimates = Ledger(config).prepare(master["batch"], stores)
    else:
        estimates = latest_raw_workload_weights(config, section_weights)
    feed = {
        "ownership": None,
        "owner_count": WORKERS,
        "assignment_mode": "dynamic",
        "workload_weights": estimates,
        "section_workload_weights": section_weights,
        "format": "foodradar-shared-feed-v1",
        **identity(),
        "latitude": config["latitude"],
        "longitude": config["longitude"],
        "feed_pages": pages,
        "stores": [stores[sid] for sid in sorted(stores)],
        "raw_checksums": bodies,
        "discovery_coverage": {
            "scope": "custom",
            "plan": points,
            "reports": [reports[p["id"]] for p in points],
        },
    }
    if os.getenv("FR_QUEUE_BACKEND") in ("sb","runner"):
        feed["roster_source"]="sb"
    if master.get("batch"):
        feed["crawl_scope"] = schedule
    location = folder / "discovery.json"
    # The shared manifest is downloaded by all 15 crawl workers; compact
    # JSON keeps its identical content/contract with fewer transferred bytes.
    location.write_text(json.dumps(feed, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"【全台店家彙整】{len(points):,} 個掃描點、{pages:,} 頁已合併去重，合計 {len(stores):,} 家店。", flush=True)
    print(
        f"FRT_UE_UNIQUE_STORES={len(stores)} POINTS={len(points)} PAGES={pages} "
        f"FR_FORMAT=foodradar-shared-feed-v1 FEED_MANIFEST_BYTES={location.stat().st_size}",
        flush=True,
    )
    return feed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["plan", "worker", "merge"])
    parser.add_argument("--index", type=int)
    args = parser.parse_args()
    config = load(ROOT / "config.json")
    if args.command == "plan":
        plan(config)
    elif args.command == "worker":
        worker(config, args.index)
    else:
        merge(config)


if __name__ == "__main__":
    main()
