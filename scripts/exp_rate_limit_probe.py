"""Controlled 429 rate-limit & sustained-ceiling experiment for Uber Eats APIs (GitHub Actions).

Modes:
- `quiet`: burst at rate_req_s until 1st 429, stay silent for wait_s, then probe (+3 follow-ups).
- `noisy`: burst until 1st 429, hit every noisy_interval_s during [0, wait_s - 2], then probe.
- `cross_api`: burst until 1st 429, immediately send 1 probe to the other two APIs, then quiet-wait wait_s.
- `sustained`: run at steady constant `rate_req_s` for `duration_s` seconds (default 180s), stopping on
  first 429 (or completing full duration with 0 429s). Records exact trigger count, elapsed time,
  effective req/min, and optional cooldown probe after 429.
"""
from __future__ import annotations

import argparse
import csv
import json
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


def load_scan_points(limit: int = 200) -> list[tuple[float, float, str]]:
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
    """Fetch real store UUIDs and valid catalog (storeUuid, sectionUuid) pairs gently."""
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

    catalog_targets: list[tuple[str, str]] = []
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
        "scan_points": load_scan_points(200),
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


def run_paced_stream(session: requests.Session, api: str, targets: dict, rate_req_s: float,
                     max_requests: int = 2500, max_duration_s: float = 0.0,
                     max_workers: int = 100) -> dict:
    stop = threading.Event()
    lock = threading.Lock()
    results: list[dict] = []
    first_429: list[dict] = []
    sent_count = 0
    interval = 1.0 / max(0.1, rate_req_s)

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
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        i = 0
        while True:
            if stop.is_set():
                break
            if max_requests > 0 and i >= max_requests:
                break
            target_t = t_start + i * interval
            now = time.monotonic()
            if max_duration_s > 0 and (now - t_start) >= max_duration_s:
                break
            if target_t > now:
                wait_dt = target_t - now
                if max_duration_s > 0:
                    rem = (t_start + max_duration_s) - now
                    if rem <= 0:
                        break
                    wait_dt = min(wait_dt, rem)
                time.sleep(wait_dt)
            if stop.is_set():
                break
            if max_duration_s > 0 and (time.monotonic() - t_start) >= max_duration_s:
                break
            sent_count += 1
            futures.append(ex.submit(worker, i))
            i += 1
        for fut in futures:
            fut.result()

    t_end = time.monotonic()
    ok_cnt = sum(1 for r in results if r["is_ok"])
    r429_list = sorted([r for r in results if r["is_429"]], key=lambda x: x["mono"])
    other_cnt = len(results) - ok_cnt - len(r429_list)
    first = r429_list[0] if r429_list else None
    last_429 = r429_list[-1] if r429_list else None
    denom = (first["mono"] - t_start) if first else (t_end - t_start)

    return {
        "utc_start": utc_start,
        "burst_duration_s": round(t_end - t_start, 3),
        "dispatched": sent_count,
        "completed": len(results),
        "actual_dispatch_req_s": round(sent_count / max(0.001, denom), 2),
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
    p.add_argument("--mode", required=True, choices=["quiet", "noisy", "cross_api", "sustained"])
    p.add_argument("--wait-s", type=float, default=30.0)
    p.add_argument("--rate-req-s", type=float, default=100.0)
    p.add_argument("--noisy-interval-s", type=float, default=5.0)
    p.add_argument("--max-burst", type=int, default=2500)
    p.add_argument("--duration-s", type=float, default=180.0)
    p.add_argument("--worker-id", default="w1")
    p.add_argument("--out-json", default="")
    args = p.parse_args()

    ip = get_egress_ip()
    print(f"=== WORKER {args.worker_id} | IP={ip} | API={args.api} | MODE={args.mode} | RATE={args.rate_req_s} req/s | WAIT={args.wait_s}s | DUR={args.duration_s}s ===", flush=True)

    session = make_session()
    targets = discover_targets(session)
    print(f"Targets: stores={len(targets['store_uuids'])}, catalog_sections={len(targets['catalog_targets'])}, scan_points={len(targets['scan_points'])}", flush=True)

    if args.api == "getStoreV1" and not targets["store_uuids"]:
        raise RuntimeError("No store UUIDs discovered")
    if args.api == "getCatalogPresentationV2" and not targets["catalog_targets"]:
        raise RuntimeError("No catalog targets discovered")

    # Wait 5s after discovery so discovery requests don't pollute measurements
    time.sleep(5.0)

    baseline = post_api(session, args.api, make_payload(args.api, targets, 0))
    print(f"[Baseline] UTC={baseline['utc']} HTTP={baseline['http']} ok={baseline['is_ok']} 429={baseline['is_429']} lat={baseline['latency']}s", flush=True)
    time.sleep(2.0)

    if args.mode == "sustained":
        workers = min(40, max(4, int(args.rate_req_s * 3)))
        print(f"\n[Sustained] Running {args.api} at {args.rate_req_s} req/s for up to {args.duration_s}s...", flush=True)
        burst = run_paced_stream(
            session, args.api, targets, args.rate_req_s,
            max_requests=0, max_duration_s=args.duration_s, max_workers=workers,
        )
    else:
        print(f"\n[Burst] Firing {args.api} at {args.rate_req_s} req/s (max {args.max_burst})...", flush=True)
        burst = run_paced_stream(
            session, args.api, targets, args.rate_req_s,
            max_requests=args.max_burst, max_duration_s=0.0, max_workers=100,
        )

    print(
        f"[Stream Done] dispatched={burst['dispatched']} ok={burst['ok_count']} 429={burst['r429_count']} other={burst['other_count']} "
        f"dur={burst['burst_duration_s']}s t_1st_429={burst['time_to_first_429_s']}s actual_rate={burst['actual_dispatch_req_s']} req/s",
        flush=True,
    )

    report = {
        "worker_id": args.worker_id,
        "ip": ip,
        "api": args.api,
        "mode": args.mode,
        "wait_s": args.wait_s,
        "duration_s": args.duration_s,
        "rate_req_s": args.rate_req_s,
        "noisy_interval_s": args.noisy_interval_s,
        "baseline": baseline,
        "burst": {k: v for k, v in burst.items() if k not in ("first_429", "last_429")},
        "first_429": burst["first_429"],
        "last_burst_429": burst["last_429"],
        "probes": [],
        "cross_api_probes": [],
    }

    if args.mode == "sustained":
        if burst["first_429"]:
            f429 = burst["first_429"]
            print(f"[Sustained 429 Hit!] t={burst['time_to_first_429_s']}s ok_before_429={burst['ok_count']} HTTP={f429['http']} app={f429['app_status']}/{f429['app_code']}", flush=True)
        else:
            print(f"[Sustained PASS!] 0 x 429 over {burst['burst_duration_s']}s ({burst['ok_count']} OK requests at {burst['actual_dispatch_req_s']} req/s)", flush=True)
        if args.out_json:
            Path(args.out_json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        session.close()
        return

    if not burst["first_429"]:
        print("WARNING: Did NOT trigger 429 within max_burst!", flush=True)
        if args.out_json:
            Path(args.out_json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        session.close()
        return

    f429 = burst["first_429"]
    l429 = burst["last_429"]
    print(f"[First 429] UTC={f429['utc']} HTTP={f429['http']} app={f429['app_status']}/{f429['app_code']} ra={f429['headers'].get('Retry-After') or f429['headers'].get('retry-after')}", flush=True)

    t0_first = f429["mono"]
    t0_last = l429["mono"]
    seq = 10000

    if args.mode == "cross_api":
        print("\n[Isolation Check] Testing fresh Session (no old cookies) + other APIs immediately after 429...", flush=True)
        fresh_s = make_session()
        try:
            fs_res = post_api(fresh_s, args.api, make_payload(args.api, targets, seq))
            seq += 1
            fs_entry = {
                "target_api": f"{args.api}__FRESH_SESSION",
                "dt_from_first_429": round(fs_res["mono"] - t0_first, 2),
                "utc": fs_res["utc"],
                "http": fs_res["http"],
                "is_ok": fs_res["is_ok"],
                "is_429": fs_res["is_429"],
                "app_code": fs_res["app_code"],
            }
            report["cross_api_probes"].append(fs_entry)
            print(f"  [Fresh Session {args.api}] dt=+{fs_entry['dt_from_first_429']}s HTTP={fs_entry['http']} ok={fs_entry['is_ok']} 429={fs_entry['is_429']}", flush=True)
        finally:
            fresh_s.close()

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

    if args.mode in ("quiet", "cross_api"):
        sleep_s = (t0_first + args.wait_s) - time.monotonic()
        print(f"\n[Quiet Wait] Sleeping {max(0.0, sleep_s):.2f}s until t_first_429 + {args.wait_s}s...", flush=True)
        if sleep_s > 0:
            time.sleep(sleep_s)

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
        }
        report["probes"].append(rec)
        print(f"[Primary Probe] dt_first=+{rec['dt_from_first_429']}s UTC={rec['utc']} HTTP={rec['http']} ok={rec['is_ok']} 429={rec['is_429']}", flush=True)

        if pr["is_ok"]:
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
            next_t = args.wait_s + 5.0
            while next_t <= 180.0:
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
        print(f"[Primary After Noise] dt_first=+{rec['dt_from_first_429']}s dt_last_noisy=+{rec['dt_from_last_noisy_429']}s HTTP={rec['http']} ok={rec['is_ok']} 429={rec['is_429']}", flush=True)
        if not pr["is_ok"]:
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
                print(f"  [Post-Noise] dt_first=+{drec['dt_from_first_429']}s HTTP={drec['http']} ok={drec['is_ok']} 429={drec['is_429']}", flush=True)
                if dp["is_ok"]:
                    break
                next_t += 5.0

    if args.out_json:
        Path(args.out_json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    session.close()


if __name__ == "__main__":
    main()
