"""Controlled 429 rate-limit experiment for Uber Eats APIs (run on GitHub Actions).

Each runner executes independently on its own egress IP:
1. Prepares real TW targets (store UUIDs / catalog sections / feed coordinates).
2. Verifies 1 baseline request returns 200, then pauses briefly.
3. Bursts the target API at `rate_req_s` (default 100 req/s) until the first 429
   (HTTP 429 or HTTP 200 application code 429) is observed, then stops immediately.
4. Executes either:
   - `quiet`: stays completely silent for `wait_s` seconds, then sends Probe 1 (+2 follow-up probes 1s apart if 200).
     If Probe 1 is still 429, optionally checks recovery every 5s up to 180s (for diagnostics).
   - `noisy`: during [0, wait_s), intentionally sends 1 request every `noisy_interval_s` seconds
     to trigger repeated 429s, then tests at t_0 + wait_s and continues every 5s until recovery
     to measure whether 429s extend/reset the cooldown timer.
   - `cross_api`: immediately after triggering 429 on `api`, sends 1 probe to each of the
     other two APIs to see whether they share the same rate-limit bucket.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import requests

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8",
    "x-csrf-token": "x",
    "Content-Type": "application/json",
}

API_URLS = {
    "getStoreV1": "https://www.ubereats.com/api/getStoreV1",
    "getFeedV1": "https://www.ubereats.com/api/getFeedV1",
    "getCatalogPresentationV2": "https://www.ubereats.com/api/getCatalogPresentationV2",
}

LAT, LON, COUNTY = 25.0478, 121.5170, "台北市"


def utc_now_str() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3]


def get_egress_ip() -> str:
    try:
        r = requests.get("https://api.ipify.org?format=json", timeout=5)
        return r.json().get("ip", "unknown")
    except Exception:
        return "unknown"


def make_session(lat: float = LAT, lon: float = LON, county: str = COUNTY) -> requests.Session:
    s = requests.Session()
    adapter = requests.adapters.HTTPAdapter(pool_connections=120, pool_maxsize=120, max_retries=0)
    s.mount("https://", adapter)
    addr_ref = f"{county}座標點#foodradar"
    loc_cookie = {
        "address": {
            "address1": addr_ref, "address2": "", "aptOrSuite": "",
            "city": county, "country": "TW", "postalCode": "100", "region": ""
        },
        "latitude": lat, "longitude": lon,
        "reference": addr_ref, "referenceType": "google_places", "type": "google_places",
    }
    s.cookies.set("uev2.loc", urllib.parse.quote(json.dumps(loc_cookie, ensure_ascii=False)), domain=".ubereats.com")
    return s


def load_scan_points(limit: int = 80) -> list[tuple[float, float, str]]:
    csv_path = Path("data/seeds/taiwan_scan_points_1.5km_land_only.csv")
    points = []
    if csv_path.exists():
        with csv_path.open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                try:
                    points.append((float(row["latitude"]), float(row["longitude"]), row.get("county") or COUNTY))
                except (KeyError, ValueError):
                    continue
                if len(points) >= limit:
                    break
    if not points:
        points.append((LAT, LON, COUNTY))
    return points


def feed_payload(lat: float, lon: float, county: str, offset: int = 0) -> dict:
    addr_ref = f"{county}座標點#foodradar"
    return {
        "userQuery": "",
        "feedProviderType": "LOCATION",
        "feedVersion": 2,
        "targetLocation": {
            "latitude": lat, "longitude": lon,
            "reference": addr_ref, "referenceType": "google_places",
            "address": {"address1": addr_ref, "city": county, "country": "TW", "postalCode": "100"},
        },
        "pageInfo": {"offset": offset},
    }


def classify_response(resp: requests.Response, elapsed_s: float) -> dict:
    app_status = None
    app_code = ""
    app_msg = ""
    if resp.status_code == 200:
        try:
            body = resp.json()
            if isinstance(body, dict):
                app_status = body.get("status")
                data = body.get("data")
                if isinstance(data, dict):
                    app_code = str(data.get("code") or "")
                    app_msg = str(data.get("message") or "")[:120]
        except Exception:
            pass
    is_429 = (resp.status_code == 429) or (app_status == "failure" and app_code == "429")
    is_ok = (resp.status_code == 200) and (app_status != "failure")
    interesting_headers = {
        k: v for k, v in resp.headers.items()
        if any(tok in k.lower() for tok in ("retry", "rate", "limit", "date", "cf-", "x-uber", "via", "server"))
    }
    return {
        "utc": utc_now_str(),
        "mono": time.monotonic(),
        "latency": round(elapsed_s, 3),
        "http": resp.status_code,
        "app_status": app_status,
        "app_code": app_code,
        "app_msg": app_msg,
        "is_429": is_429,
        "is_ok": is_ok,
        "headers": interesting_headers,
        "body_preview": resp.text[:250] if is_429 or not is_ok else "",
    }


def post_api(session: requests.Session, api: str, payload: dict, timeout: float = 12.0) -> dict:
    t0 = time.monotonic()
    try:
        resp = session.post(API_URLS[api], json=payload, headers=HEADERS, timeout=timeout)
        return classify_response(resp, time.monotonic() - t0)
    except Exception as exc:
        return {
            "utc": utc_now_str(),
            "mono": time.monotonic(),
            "latency": round(time.monotonic() - t0, 3),
            "http": -1,
            "app_status": None,
            "app_code": "",
            "app_msg": str(exc)[:120],
            "is_429": False,
            "is_ok": False,
            "headers": {},
            "body_preview": str(exc)[:200],
        }


def discover_targets(session: requests.Session) -> dict:
    """Fetch real store UUIDs and a valid catalog (storeUuid, sectionUuid) pair gently."""
    store_uuids: list[str] = []
    offset = 0
    for _ in range(2):
        r = session.post(API_URLS["getFeedV1"], json=feed_payload(LAT, LON, COUNTY, offset), headers=HEADERS, timeout=12)
        if r.status_code != 200:
            break
        data = r.json().get("data") or {}
        for it in data.get("feedItems") or []:
            u = (it.get("store") or {}).get("storeUuid")
            if u and u not in store_uuids:
                store_uuids.append(u)
        meta = data.get("meta") or {}
        if not meta.get("hasMore"):
            break
        offset = meta.get("offset", offset + 20)
        time.sleep(0.5)

    # Find a store with aisles/sections for getCatalogPresentationV2
    catalog_targets: list[tuple[str, str]] = []
    # Also try a direct grocery search via getFeedV1 if needed
    for u in store_uuids[:12]:
        r = session.post(API_URLS["getStoreV1"], json={"storeUuid": u, "sfNuggetCount": 24}, headers=HEADERS, timeout=12)
        if r.status_code == 200:
            data = (r.json() or {}).get("data") or {}
            aisles = data.get("aisles") or {}
            for entries in aisles.values() if isinstance(aisles, dict) else []:
                if isinstance(entries, list):
                    for e in entries:
                        sec = e.get("catalogSectionUUID") if isinstance(e, dict) else None
                        if isinstance(sec, str) and sec:
                            catalog_targets.append((u, sec))
            if not catalog_targets:
                for sec_obj in data.get("sections") or []:
                    sec = sec_obj.get("uuid") if isinstance(sec_obj, dict) else None
                    if isinstance(sec, str) and sec:
                        catalog_targets.append((u, sec))
        if len(catalog_targets) >= 5:
            break
        time.sleep(0.25)

    # Fallback: query getFeedV1 with userQuery="全聯" or "7-ELEVEN" to find a grocery store with aisles
    if not catalog_targets:
        q_payload = feed_payload(LAT, LON, COUNTY, 0)
        q_payload["userQuery"] = "7-ELEVEN"
        r = session.post(API_URLS["getFeedV1"], json=q_payload, headers=HEADERS, timeout=12)
        if r.status_code == 200:
            for it in ((r.json().get("data") or {}).get("feedItems") or [])[:5]:
                u = (it.get("store") or {}).get("storeUuid")
                if not u:
                    continue
                sr = session.post(API_URLS["getStoreV1"], json={"storeUuid": u, "sfNuggetCount": 24}, headers=HEADERS, timeout=12)
                if sr.status_code == 200:
                    data = (sr.json() or {}).get("data") or {}
                    aisles = data.get("aisles") or {}
                    for entries in aisles.values() if isinstance(aisles, dict) else []:
                        if isinstance(entries, list):
                            for e in entries:
                                sec = e.get("catalogSectionUUID") if isinstance(e, dict) else None
                                if isinstance(sec, str) and sec:
                                    catalog_targets.append((u, sec))
                if catalog_targets:
                    break
                time.sleep(0.25)

    return {
        "store_uuids": store_uuids,
        "catalog_targets": catalog_targets,
        "scan_points": load_scan_points(80),
    }


def make_payload(api: str, targets: dict, seq: int) -> dict:
    if api == "getStoreV1":
        uuids = targets["store_uuids"]
        return {"storeUuid": uuids[seq % len(uuids)], "sfNuggetCount": 24}
    if api == "getFeedV1":
        pts = targets["scan_points"]
        lat, lon, county = pts[seq % len(pts)]
        return feed_payload(lat, lon, county, offset=0)
    if api == "getCatalogPresentationV2":
        ct = targets["catalog_targets"]
        store_uuid, section_uuid = ct[seq % len(ct)]
        return {
            "sortAndFilters": None,
            "storeFilters": {
                "storeUuid": store_uuid,
                "sectionUuids": [section_uuid],
                "subsectionUuids": None,
            },
            "pagingInfo": {"enabled": True, "offset": 0},
            "source": "NV_L2_CATALOG",
        }
    raise ValueError(f"Unknown API: {api}")


def run_burst(session: requests.Session, api: str, targets: dict, rate_req_s: float, max_requests: int = 800) -> dict:
    stop = threading.Event()
    lock = threading.Lock()
    results: list[dict] = []
    first_429: list[dict] = []
    sent_count = 0
    interval = 1.0 / max(1.0, rate_req_s)

    def worker(seq_id: int):
        res = post_api(session, api, make_payload(api, targets, seq_id))
        res["seq"] = seq_id
        with lock:
            results.append(res)
            if res["is_429"] and not first_429:
                first_429.append(res)
                stop.set()

    t_start = time.monotonic()
    utc_start = utc_now_str()
    futures = []
    with ThreadPoolExecutor(max_workers=100) as ex:
        for i in range(max_requests):
            if stop.is_set():
                break
            target_t = t_start + i * interval
            now = time.monotonic()
            if target_t > now:
                time.sleep(target_t - now)
            if stop.is_set():
                break
            sent_count += 1
            futures.append(ex.submit(worker, i))
        # Wait for all already-dispatched in-flight requests to finish so we know exact overshoot
        for fut in futures:
            fut.result()

    t_end = time.monotonic()
    ok_cnt = sum(1 for r in results if r["is_ok"])
    r429_list = sorted([r for r in results if r["is_429"]], key=lambda x: x["mono"])
    other_cnt = len(results) - ok_cnt - len(r429_list)
    first = r429_list[0] if r429_list else None
    last_429 = r429_list[-1] if r429_list else None

    return {
        "utc_start": utc_start,
        "burst_duration_s": round(t_end - t_start, 3),
        "dispatched": sent_count,
        "completed": len(results),
        "actual_dispatch_req_s": round(sent_count / max(0.001, (first["mono"] - t_start) if first else (t_end - t_start)), 2),
        "ok_count": ok_cnt,
        "r429_count": len(r429_list),
        "other_count": other_cnt,
        "first_429": first,
        "last_429": last_429,
        "time_to_first_429_s": round(first["mono"] - t_start, 3) if first else None,
        "burst_drain_after_first_429_s": round(last_429["mono"] - first["mono"], 3) if (first and last_429) else None,
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--api", required=True, choices=list(API_URLS.keys()))
    p.add_argument("--mode", required=True, choices=["quiet", "noisy", "cross_api"])
    p.add_argument("--wait-s", type=float, required=True)
    p.add_argument("--rate-req-s", type=float, default=100.0)
    p.add_argument("--noisy-interval-s", type=float, default=5.0)
    p.add_argument("--max-burst", type=int, default=800)
    p.add_argument("--worker-id", default="w1")
    p.add_argument("--out-json", default="")
    args = p.parse_args()

    ip = get_egress_ip()
    print(f"=== WORKER {args.worker_id} | IP={ip} | API={args.api} | MODE={args.mode} | WAIT={args.wait_s}s | RATE={args.rate_req_s} req/s ===", flush=True)

    session = make_session()
    targets = discover_targets(session)
    print(f"Targets discovered: stores={len(targets['store_uuids'])}, catalog_sections={len(targets['catalog_targets'])}, scan_points={len(targets['scan_points'])}", flush=True)

    if args.api == "getStoreV1" and not targets["store_uuids"]:
        raise RuntimeError("No store UUIDs discovered")
    if args.api == "getCatalogPresentationV2" and not targets["catalog_targets"]:
        raise RuntimeError("No catalog targets discovered")

    # Wait 3s after discovery so discovery requests don't pollute burst
    time.sleep(3.0)

    baseline = post_api(session, args.api, make_payload(args.api, targets, 0))
    print(f"[Baseline] UTC={baseline['utc']} HTTP={baseline['http']} ok={baseline['is_ok']} 429={baseline['is_429']} lat={baseline['latency']}s", flush=True)
    time.sleep(2.0)

    print(f"\n[Burst] Firing {args.api} at {args.rate_req_s} req/s (max {args.max_burst})...", flush=True)
    burst = run_burst(session, args.api, targets, args.rate_req_s, max_requests=args.max_burst)
    print(
        f"[Burst Done] dispatched={burst['dispatched']} ok={burst['ok_count']} 429={burst['r429_count']} other={burst['other_count']} "
        f"time_to_1st_429={burst['time_to_first_429_s']}s actual_rate={burst['actual_dispatch_req_s']} req/s "
        f"drain_after_1st_429={burst['burst_drain_after_first_429_s']}s",
        flush=True,
    )

    report = {
        "worker_id": args.worker_id,
        "ip": ip,
        "api": args.api,
        "mode": args.mode,
        "wait_s": args.wait_s,
        "rate_req_s": args.rate_req_s,
        "noisy_interval_s": args.noisy_interval_s,
        "baseline": baseline,
        "burst": {k: v for k, v in burst.items() if k not in ("first_429", "last_429")},
        "first_429": burst["first_429"],
        "last_burst_429": burst["last_429"],
        "probes": [],
        "cross_api_probes": [],
    }

    if not burst["first_429"]:
        print("WARNING: Did NOT trigger 429 within max_burst!", flush=True)
        if args.out_json:
            Path(args.out_json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return

    f429 = burst["first_429"]
    l429 = burst["last_429"]
    print(f"[First 429] UTC={f429['utc']} HTTP={f429['http']} app={f429['app_status']}/{f429['app_code']} headers={json.dumps(f429['headers'])}", flush=True)
    if f429["body_preview"]:
        print(f"[First 429 Body] {f429['body_preview']}", flush=True)

    # Anchor timer at t0 = last_burst_429 (also record delta from first_429 so both are exact)
    t0_first = f429["mono"]
    t0_last = l429["mono"]
    seq = 1000

    if args.mode == "cross_api":
        print("\n[Cross-API Check] Testing other APIs immediately after 429...", flush=True)
        for other_api in API_URLS:
            if other_api == args.api:
                continue
            if other_api == "getCatalogPresentationV2" and not targets["catalog_targets"]:
                continue
            res = post_api(session, other_api, make_payload(other_api, targets, seq))
            seq += 1
            entry = {
                "target_api": other_api,
                "dt_from_first_429": round(res["mono"] - t0_first, 2),
                "utc": res["utc"],
                "http": res["http"],
                "is_ok": res["is_ok"],
                "is_429": res["is_429"],
                "app_code": res["app_code"],
            }
            report["cross_api_probes"].append(entry)
            print(f"  [Cross {other_api}] dt=+{entry['dt_from_first_429']}s HTTP={entry['http']} ok={entry['is_ok']} 429={entry['is_429']}", flush=True)

    if args.mode == "quiet" or args.mode == "cross_api":
        sleep_s = (t0_first + args.wait_s) - time.monotonic()
        print(f"\n[Quiet Wait] Sleeping {max(0.0, sleep_s):.2f}s until t_first_429 + {args.wait_s}s...", flush=True)
        if sleep_s > 0:
            time.sleep(sleep_s)

        # Primary probe at wait_s
        pr = post_api(session, args.api, make_payload(args.api, targets, seq))
        seq += 1
        rec = {
            "phase": "primary",
            "dt_from_first_429": round(pr["mono"] - t0_first, 2),
            "dt_from_last_burst_429": round(pr["mono"] - t0_last, 2),
            "utc": pr["utc"],
            "http": pr["http"],
            "app_code": pr["app_code"],
            "is_ok": pr["is_ok"],
            "is_429": pr["is_429"],
            "latency": pr["latency"],
            "headers": pr["headers"],
        }
        report["probes"].append(rec)
        print(
            f"[Primary Probe] dt_first=+{rec['dt_from_first_429']}s dt_last_burst=+{rec['dt_from_last_burst_429']}s "
            f"UTC={rec['utc']} HTTP={rec['http']} ok={rec['is_ok']} 429={rec['is_429']} lat={rec['latency']}s",
            flush=True,
        )

        if pr["is_ok"]:
            # Send 3 rapid follow-up probes (0.5s apart) to verify sustained recovery vs single-token refill
            for k in range(1, 4):
                time.sleep(0.5)
                fp = post_api(session, args.api, make_payload(args.api, targets, seq))
                seq += 1
                frec = {
                    "phase": f"followup_{k}",
                    "dt_from_first_429": round(fp["mono"] - t0_first, 2),
                    "utc": fp["utc"],
                    "http": fp["http"],
                    "is_ok": fp["is_ok"],
                    "is_429": fp["is_429"],
                }
                report["probes"].append(frec)
                print(f"  [Follow-up {k}] dt_first=+{frec['dt_from_first_429']}s HTTP={frec['http']} ok={frec['is_ok']} 429={frec['is_429']}", flush=True)
        else:
            # Still 429 at wait_s: keep probing every 5s up to +150s for diagnostic visibility
            print(f"[Diagnostic] Still 429 at +{args.wait_s}s; probing every 5s up to +150s...", flush=True)
            next_t = args.wait_s + 5.0
            while next_t <= 150.0:
                s_rem = (t0_first + next_t) - time.monotonic()
                if s_rem > 0:
                    time.sleep(s_rem)
                dp = post_api(session, args.api, make_payload(args.api, targets, seq))
                seq += 1
                drec = {
                    "phase": "diag_5s",
                    "dt_from_first_429": round(dp["mono"] - t0_first, 2),
                    "utc": dp["utc"],
                    "http": dp["http"],
                    "is_ok": dp["is_ok"],
                    "is_429": dp["is_429"],
                }
                report["probes"].append(drec)
                print(f"  [Diag] dt_first=+{drec['dt_from_first_429']}s UTC={drec['utc']} HTTP={drec['http']} ok={drec['is_ok']} 429={drec['is_429']}", flush=True)
                if dp["is_ok"]:
                    break
                next_t += 5.0

    elif args.mode == "noisy":
        # Deliberately hit the API every noisy_interval_s during [noisy_interval_s, wait_s - 2]
        # Then check at wait_s; if still 429, STOP hitting for wait_s or probe every 5s to see exact unlock!
        print(f"\n[Noisy Wait] Firing 1 interfering request every {args.noisy_interval_s}s up to {args.wait_s - 2}s...", flush=True)
        last_429_mono = t0_last
        t_hit = args.noisy_interval_s
        while t_hit <= args.wait_s - 2.0:
            s_rem = (t0_first + t_hit) - time.monotonic()
            if s_rem > 0:
                time.sleep(s_rem)
            np = post_api(session, args.api, make_payload(args.api, targets, seq))
            seq += 1
            if np["is_429"]:
                last_429_mono = np["mono"]
            nrec = {
                "phase": "noisy_hit",
                "dt_from_first_429": round(np["mono"] - t0_first, 2),
                "dt_from_last_429": round(np["mono"] - last_429_mono, 2),
                "utc": np["utc"],
                "http": np["http"],
                "is_ok": np["is_ok"],
                "is_429": np["is_429"],
            }
            report["probes"].append(nrec)
            print(f"  [Noisy Hit] dt_first=+{nrec['dt_from_first_429']}s UTC={nrec['utc']} HTTP={nrec['http']} ok={nrec['is_ok']} 429={nrec['is_429']}", flush=True)
            t_hit += args.noisy_interval_s

        # Now probe at t0_first + wait_s
        s_rem = (t0_first + args.wait_s) - time.monotonic()
        if s_rem > 0:
            time.sleep(s_rem)
        pr = post_api(session, args.api, make_payload(args.api, targets, seq))
        seq += 1
        rec = {
            "phase": "primary_after_noise",
            "dt_from_first_429": round(pr["mono"] - t0_first, 2),
            "dt_from_last_noisy_429": round(pr["mono"] - last_429_mono, 2),
            "utc": pr["utc"],
            "http": pr["http"],
            "is_ok": pr["is_ok"],
            "is_429": pr["is_429"],
        }
        report["probes"].append(rec)
        print(
            f"[Primary After Noise] dt_first=+{rec['dt_from_first_429']}s dt_last_noisy_429=+{rec['dt_from_last_noisy_429']}s "
            f"UTC={rec['utc']} HTTP={rec['http']} ok={rec['is_ok']} 429={rec['is_429']}",
            flush=True,
        )
        if not pr["is_ok"]:
            # Continue probing every 5s up to +180s
            next_t = args.wait_s + 5.0
            while next_t <= 180.0:
                s_rem = (t0_first + next_t) - time.monotonic()
                if s_rem > 0:
                    time.sleep(s_rem)
                dp = post_api(session, args.api, make_payload(args.api, targets, seq))
                seq += 1
                drec = {
                    "phase": "post_noise_5s",
                    "dt_from_first_429": round(dp["mono"] - t0_first, 2),
                    "dt_from_last_noisy_429": round(dp["mono"] - last_429_mono, 2),
                    "utc": dp["utc"],
                    "http": dp["http"],
                    "is_ok": dp["is_ok"],
                    "is_429": dp["is_429"],
                }
                report["probes"].append(drec)
                print(
                    f"  [Post-Noise] dt_first=+{drec['dt_from_first_429']}s dt_last_noisy=+{drec['dt_from_last_noisy_429']}s "
                    f"UTC={drec['utc']} HTTP={drec['http']} ok={drec['is_ok']} 429={drec['is_429']}",
                    flush=True,
                )
                if dp["is_ok"]:
                    break
                next_t += 5.0

    if args.out_json:
        Path(args.out_json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    session.close()


if __name__ == "__main__":
    main()
