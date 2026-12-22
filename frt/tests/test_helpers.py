"""Self-contained test fixtures for standalone FRT unit tests."""
import csv
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("frt/sql-serving", "frt/cf-static", "src", "src/fr_db")]

import zstandard as zstd
from db_store_result import compute_store
from direct_db16 import merge_verified
from direct_state import StateCollection
from shard_prep import encode_shard_prep, latest_for_plan, prepare_store_shard, scoped_for_plan
from state_pack import encode_shop
from verified_prices import quote_from_native_item

SID = "11111111-1111-4111-8111-111111111111"
PID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
IDS = [
    "11111111-1111-4111-8111-111111111111",
    "22222222-2222-4222-8222-222222222222",
    "33333333-3333-4333-8333-333333333333",
]
BATCHES = ["20261124133219", "20261125133219"]
NOW = "2026-11-25T13:32:19+08:00"


def document(sid, pids, *, name="測試商店", lat=25.033, lon=121.5654, price_cents=10000, promo=None, sec_uuid=None, sub_uuid=None):
    items = []
    for i, pid in enumerate(pids):
        title = f"測試商品{i+1}"
        vp = quote_from_native_item({
            "uuid": pid,
            "title": title,
            "price": price_cents,
            "catalogItemAnalyticsData": {"promoType": promo},
        })
        cw = {"is_available": True, "is_sold_out": False}
        if sec_uuid:
            cw["section_uuid"] = sec_uuid
        if sub_uuid:
            cw["subsection_uuid"] = sub_uuid
        items.append({
            "identifier": pid,
            "name": title,
            "description": f"商品描述{i+1}",
            "offers": {"price": str(price_cents / 100.0)},
            "verified_price": vp,
            "catalog_web": cw,
        })
    return {
        "store_uuid": sid,
        "name": name,
        "url": f"https://www.ubereats.com/tw/store/{sid}/abc",
        "address": {"addressRegion": "台北市", "addressLocality": "信義區", "streetAddress": "松壽路1號"},
        "geo": {"latitude": lat, "longitude": lon},
        "aggregateRating": {"ratingValue": 4.8, "reviewCount": 120},
        "is_open": 1,
        "isOpen": True,
        "workingHoursTagline": "營業中",
        "delivery_available": True,
        "price_validity": "valid",
        "menu_status": "present",
        "hasMenu": {"hasMenuSection": [{"name": "主食", "hasMenuItem": items}]},
    }


def observation(price, sid=SID, pid=PID):
    return document(sid, [pid], price_cents=int(round(price * 100)))


def production_points():
    pts = []
    with (ROOT / "data/seeds/taiwan_scan_points_3km_land_only.csv").open(newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            pts.append([int(row["id"]), float(row["latitude"]), float(row["longitude"])])
    return pts


def fixture(root: Path, *, with_serving: bool = True, scoped: bool = False):
    """Build a verified worker artifact directory + plan + registry for DB16 tests."""
    root = Path(root)
    artifacts = root / "artifacts"
    art = artifacts / "frt-db-output-100-01-r100-a1-w0-b0001"
    art.mkdir(parents=True, exist_ok=True)

    plan = {
        "source_run_id": "100",
        "pool_run_id": "100",
        "pool_attempt": 1,
        "batch_id": BATCHES[1],
        "retention_at": NOW,
        "selected_batches": list(BATCHES),
        "stores": len(IDS),
        "weights": {sid: 100 for sid in IDS},
        "staged": {BATCHES[1]: {"scoped": scoped}},
        "batch_stores": {BATCHES[0]: len(IDS), BATCHES[1]: len(IDS)},
        "previous": None,
    }
    latest = latest_for_plan(plan)
    is_scoped = scoped_for_plan(plan)
    retention = datetime.fromisoformat(NOW)

    sec_u = "11111111-1111-4111-8111-111111111111"
    sub_u = "22222222-2222-4222-8222-222222222222"

    registry = []
    with (art / "stores.jsonl.zst").open("wb") as out, (art / "state.frames.zst").open("wb") as frames, (
        (art / "serving.frames.zst").open("wb") if with_serving else open("/dev/null", "wb")
    ) as serving:
        with zstd.ZstdCompressor(level=3).stream_writer(out, closefd=False) as stream:
            for idx, sid in enumerate(IDS):
                doc0 = document(sid, [PID], name=f"商店{idx+1}", price_cents=12000, sec_uuid=sec_u, sub_uuid=sub_u)
                doc1 = document(sid, [PID], name=f"商店{idx+1}", price_cents=8400, sec_uuid=sec_u, sub_uuid=sub_u)
                res = compute_store(sid, [(BATCHES[0], doc0, False), (BATCHES[1], doc1, False)], retention_at=retention)
                for b in BATCHES:
                    res["counts"].setdefault(b, {}).update({
                        "_task": 1, "_observed": 1, "_excluded": 0, "_menu": 1, "_valid": 1, "_banner": 0,
                    })
                shop = res.pop("shop")
                raw, frame = encode_shop(sid, shop)
                raw_sha = hashlib.sha256(raw).hexdigest()
                frame_sha = hashlib.sha256(frame).hexdigest()
                res["frame"] = [frames.tell(), len(frame), raw_sha, frame_sha]
                frames.write(frame)
                if with_serving:
                    prep = encode_shard_prep(prepare_store_shard(shop, latest, raw_sha, scoped=is_scoped))
                    res["serving"] = [serving.tell(), len(prep), hashlib.sha256(prep).hexdigest()]
                    serving.write(prep)
                line = (json.dumps(res, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                stream.write(line)
                registry.append({
                    "store_uuid": sid,
                    "status": "completed",
                    "result": {"artifact": art.name, "sha256": hashlib.sha256(line).hexdigest()},
                })

    pts = production_points()
    source = {
        "batch_id": BATCHES[1],
        "source_run_id": "100",
        "source_sha": "a" * 40,
        "discovery_sha256": "b" * 64,
        "raw_receipt_sha256": "c" * 64,
    }
    roster = {
        "format": "delivery-roster-v1",
        "source": source,
        "points": [[str(pid), lat, lon, list(IDS) if i == 0 else []] for i, (pid, lat, lon) in enumerate(pts)],
    }
    roster["sha256"] = hashlib.sha256(
        json.dumps(roster, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return artifacts, registry, plan, roster
