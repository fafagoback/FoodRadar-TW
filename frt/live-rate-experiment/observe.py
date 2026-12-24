"""One authorized, capped, read-only live sample. No production queues or State."""
import io, json, math, os, random, statistics, sys, threading, time, urllib.request, zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
import re
import requests
import zstandard as zstd

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"src"))
from menu_core import attach_delivery_location, normalize_store_uuid

REPO="fafagoback/FoodRadar-TW"
BASE="https://api.github.com/repos/"+REPO
CANDIDATES=[4,8,12,16]
N=240
MAX_TOTAL=1000
ROSTER_ARTIFACT=17728448675
ROSTER_RUN=51488621337
SOURCE_RUN=51528409338
ENDPOINT="https://www.ubereats.com/api/getCatalogPresentationV2"
HEADERS={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Safari/537.36",
         "Accept":"*/*","Accept-Language":"zh-TW,zh;q=0.9,en-US;q=0.8",
         "x-csrf-token":"x","Content-Type":"application/json"}
DEST=Path("live-rate-evidence")
DEST.mkdir(exist_ok=True)
stop=threading.Event()
guard_done=threading.Event()
guard_safe=threading.Event()
lock=threading.Lock()
result_lock=threading.Lock()
last_dispatch=0.
events=[]
total=0
block_reason=None

class NoCredentialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if not newurl.startswith("https://"): raise RuntimeError("Insecure redirect")
        out=super().redirect_request(req,fp,code,msg,headers,newurl)
        if out:
            out.remove_header("Authorization")
            out.remove_header("authorization")
        return out

def api(path, binary=False):
    req=urllib.request.Request(BASE+path,headers={
        "Authorization":"Bearer "+os.environ["GH_TOKEN"],
        "Accept":"application/vnd.github+json","X-GitHub-Api-Version":"2022-11-28"})
    with urllib.request.build_opener(NoCredentialRedirect).open(req,timeout=10) as response:
        data=response.read(32*1024*1024+1)
    if len(data)>32*1024*1024:raise RuntimeError("GitHub evidence exceeds bound")
    return data if binary else json.loads(data)

def active_crawls():
    # The official worker workflow is workflow_call only; its jobs belong to
    # crawl.yml. Conservatively wait for every noncompleted 01 run (DB included).
    response=api("/actions/workflows/crawl.yml/runs?per_page=100")
    runs=response["workflow_runs"]
    if len(runs)==100:
        # Check active statuses directly (page boundary cannot hide an active run).
        active=[]
        for status in ("queued","in_progress","waiting","pending","requested"):
            data=api(f"/actions/workflows/crawl.yml/runs?status={status}&per_page=100")
            active.extend(r["id"] for r in data["workflow_runs"])
        return sorted(set(active))
    return sorted({r["id"] for r in runs if r["status"]!="completed"} |
                  ({SOURCE_RUN} if api(f"/actions/runs/{SOURCE_RUN}")["status"]!="completed" else set()))

def initial_guard():
    expires=time.monotonic()+25*60
    while time.monotonic()<expires:
        active=active_crawls()
        if not active:
            print("GUARD: no active official 01 run",flush=True)
            return True
        print("GUARD: waiting for official runs "+",".join(map(str,active)),flush=True)
        time.sleep(20)
    return False

def monitor_guard():
    global block_reason
    try:
        while not guard_done.is_set():
            active=active_crawls()
            if active:
                block_reason="official_crawl_became_active"
                guard_safe.clear();stop.set();return
            guard_safe.set()
            guard_done.wait(2)
    except Exception:
        block_reason="guard_unverifiable"
        guard_safe.clear();stop.set()

def roster():
    raw=api(f"/actions/artifacts/{ROSTER_ARTIFACT}/zip",binary=True)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        names=[n for n in z.namelist() if n.endswith("/worker-roster.json.zst") or n=="worker-roster.json.zst"]
        if len(names)!=1:raise RuntimeError("Unexpected roster archive")
        doc=json.loads(zstd.ZstdDecompressor().decompress(z.read(names[0]),max_output_size=64*1024*1024))
    if doc.get("format")!="foodradar-worker-roster-v1" or str(doc.get("run_id"))!=str(ROSTER_RUN):
        raise RuntimeError("Wrong roster identity")
    selected={}
    for s in doc["stores"]:
        sid=normalize_store_uuid(s.get("store_uuid",""),s.get("store_url",""))
        if re.fullmatch(r"[0-9a-f-]{36}",sid or "") and s.get("discovered_points"):
            selected.setdefault(sid,s)
    values=list(selected.values())
    random.Random(20261224).shuffle(values)
    if len(values)<N*len(CANDIDATES)+1:raise RuntimeError("Insufficient verified sample")
    return values

def safe_retry_after(value):
    if value is None:return None,None
    if re.fullmatch(r"[0-9]{1,12}",value):return int(value),value
    try:
        date=parsedate_to_datetime(value)
        if date.tzinfo is not None and len(value)<=100:
            return max(0.,(date-datetime.now(timezone.utc)).total_seconds()),date.astimezone(timezone.utc).isoformat()
    except (ValueError,TypeError,OverflowError):pass
    return None,None

def one(store,rate,phase):
    global last_dispatch,total,block_reason
    with requests.Session() as session:
        session.trust_env=False
        adapter=requests.adapters.HTTPAdapter(max_retries=0)
        session.mount("https://",adapter)
        if not attach_delivery_location(session,store):
            stop.set();block_reason="invalid_sample_context";return
        sid=normalize_store_uuid(store["store_uuid"],store["store_url"])
        payload={"sortAndFilters":None,"storeFilters":{"storeUuid":sid,"sectionUuids":None,"subsectionUuids":None},
                 "pagingInfo":{"enabled":True,"offset":0},"source":"NV_L2_CATALOG"}
        with lock:
            if stop.is_set() or not guard_safe.is_set() or total>=MAX_TOTAL:return
            # Strict sliding-second cap including transitions. One gate process,
            # no competing IPs, no retries/redirects, one post per permit.
            interval=1./min(16,rate)+0.001
            wait=max(0,last_dispatch+interval-time.monotonic())
            if stop.wait(wait) or not guard_safe.is_set():return
            stamp=time.monotonic()
            total+=1;ordinal=total;last_dispatch=stamp
        row={"ordinal":ordinal,"phase":phase,"configured_rate":rate,"dispatch_s":stamp}
        try:
            response=session.post(ENDPOINT,json=payload,headers=HEADERS,timeout=12,allow_redirects=False)
            received=time.monotonic()
            row.update(response_s=received,http=response.status_code)
            seconds,header=safe_retry_after(response.headers.get("Retry-After"))
            row.update(retry_after_s=seconds,retry_after_valid=header)
            app_code=None;body=None
            if response.status_code==200:
                try:body=response.json()
                except ValueError:pass
                if isinstance(body,dict) and body.get("status")=="failure":
                    data=body.get("data")
                    raw=str(data.get("code","")) if isinstance(data,dict) else ""
                    app_code=raw if re.fullmatch(r"[0-9]{3}",raw) else "unknown"
            row["application_code"]=app_code
            if response.status_code==429 or app_code=="429":
                row["outcome"]="429"
                # Stop ramp at first actual 429; only already-dispatched requests
                # may finish. A later header can only make the deadline later.
                stop.set()
            elif response.status_code==200 and app_code is None and isinstance(body,dict) and isinstance(body.get("data"),dict) and "catalog" in body["data"] and isinstance(body["data"].get("pagingInfo"),dict):
                row["outcome"]="accepted"
            else:
                row["outcome"]="invalid_or_denied"
                block_reason="invalid_or_denied";stop.set()
        except Exception:
            row.update(response_s=time.monotonic(),http=None,application_code=None,outcome="transport_error")
            block_reason="transport_error";stop.set()
        finally:
            with result_lock:events.append(row)

def stage(stores,rate,phase):
    print(f"STAGE start configured={rate} target={len(stores)}",flush=True)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda s:one(s,rate,phase),stores))
    rows=[r for r in events if r["phase"]==phase]
    print(f"STAGE end configured={rate} dispatched={len(rows)} outcomes="+str(dict(Counter(r["outcome"] for r in rows))),flush=True)

def summaries():
    phases={}
    for phase in sorted({r["phase"] for r in events}):
        rows=sorted([r for r in events if r["phase"]==phase],key=lambda r:r["dispatch_s"])
        p95=sorted(r["response_s"]-r["dispatch_s"] for r in rows)[math.ceil(.95*len(rows))-1]
        interval=max(r["response_s"] for r in rows)-rows[0]["dispatch_s"]
        success=sum(r["outcome"]=="accepted" for r in rows)
        rates=[r["dispatch_s"] for r in rows]
        max_rolling=max(sum(0<=b-a<1 for b in rates) for a in rates)
        phases[phase]={"configured_req_s":rows[0]["configured_rate"],"dispatched":len(rows),
                      "outcomes":dict(Counter(r["outcome"] for r in rows)),
                      "wall_s":interval,"accepted_per_wall_s":success/interval if interval else None,
                      "max_dispatches_in_rolling_1s":max_rolling,"p95_response_s":p95}
    return phases

def save(status):
    origin=min((r["dispatch_s"] for r in events),default=0.)
    limited=[r for r in events if r["outcome"]=="429"]
    rows=[{**r,"dispatch_s":r["dispatch_s"]-origin,"response_s":r["response_s"]-origin} for r in events]
    (DEST/"request-timings.json").write_text(json.dumps(rows,indent=2))
    recovery=next((r for r in events if r["phase"]=="normal_continuation"),None)
    result={"status":status,"total_requests":len(events),"bound":MAX_TOTAL,
            "source_roster_run":ROSTER_RUN,"phase_summaries":summaries(),"guard_stop":block_reason,
            "first_429s":[{k:r.get(k) for k in ("ordinal","http","application_code","retry_after_s","retry_after_valid")} for r in limited],
            "continuation":({"outcome":recovery["outcome"],"elapsed_since_latest_429_s":recovery["dispatch_s"]-max(r["response_s"] for r in limited if r is not recovery)} if recovery and limited else None),
            "limits":"Short sample, no proof of global optimum or minimum cooldown; absent Retry-After defaults to 120s; no early retry. Single runner/no production changes."}
    (DEST/"summary.json").write_text(json.dumps(result,indent=2))
    print(json.dumps(result,indent=2),flush=True)

def main():
    global block_reason
    if os.environ.get("GITHUB_REPOSITORY")!=REPO:raise SystemExit("Wrong repository")
    status="blocked"
    try:
        sample=roster()
        if not initial_guard():
            block_reason="production_still_active_after_25min";return 2
        thread=threading.Thread(target=monitor_guard,daemon=True);thread.start()
        if not guard_safe.wait(15):
            block_reason="guard_unverifiable";return 2
        status="completed_short_sample"
        i=0
        for number,rate in enumerate(CANDIDATES):
            if stop.is_set() or not guard_safe.is_set():break
            stage(sample[i:i+N],rate,"rate_"+str(rate));i+=N
        limited=[r for r in events if r["outcome"]=="429"]
        if limited and not block_reason and guard_safe.is_set():
            status="rate_limited"
            deadline=max(r["response_s"]+(r["retry_after_s"] if r.get("retry_after_s") is not None else 120.) for r in limited)
            wait=max(0,deadline-time.monotonic())
            # Never retry early; if exceptionally long, stop without continuation.
            print(f"429: observed; permitted continuation wait={wait:.3f}s",flush=True)
            if wait<=180 and not guard_done.wait(wait) and guard_safe.is_set() and not block_reason:
                if not active_crawls():
                    stop.clear()
                    stage([sample[-1]],4,"normal_continuation")
        if block_reason:status="stopped_"+block_reason
        return 0 if events else 2
    except Exception as exc:
        block_reason=type(exc).__name__;return 2
    finally:
        guard_done.set();save(status)

if __name__=="__main__":raise SystemExit(main())
