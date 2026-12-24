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
from catalog_complete import _section_ids, _catalog_entries

REPO="fafagoback/FoodRadar-TW"
BASE="https://api.github.com/repos/"+REPO
CANDIDATES=[16]
N=150
MAX_TOTAL=9600
ROSTER_ARTIFACT=17744731713
ROSTER_RUN=51528409338
SOURCE_RUN=51528409338
ENDPOINTS={"store":"https://www.ubereats.com/api/getStoreV1","catalog":"https://www.ubereats.com/api/getCatalogPresentationV2"}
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
limited_context=[]
live_deadline=0.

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
    expires=time.monotonic()+120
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
    if len(values)<=600:raise RuntimeError("No new distinct roster sample remains")
    return values[600:]  # prior four groups each used 150 different store IDs

def safe_retry_after(value):
    if value is None:return None,None
    if re.fullmatch(r"[0-9]{1,12}",value):return int(value),value
    try:
        date=parsedate_to_datetime(value)
        if date.tzinfo is not None and len(value)<=100:
            return max(0.,(date-datetime.now(timezone.utc)).total_seconds()),date.astimezone(timezone.utc).isoformat()
    except (ValueError,TypeError,OverflowError):pass
    return None,None

def classify(response, endpoint):
    """Locally classify only safe enumerations; never persist body/messages."""
    http=response.status_code
    body=None
    try:body=response.json()
    except (ValueError,TypeError):pass
    candidates=[]
    strings=[]
    if isinstance(body,dict):
        nodes=[body]
        for k in ("data","error"):
            if isinstance(body.get(k),dict):nodes.append(body[k])
        # A nested error object can carry status; don't inspect product content.
        if isinstance(body.get("data"),dict) and isinstance(body["data"].get("error"),dict):
            nodes.append(body["data"]["error"])
        for n in nodes:
            for key in ("code","statusCode","errorCode"):
                raw=n.get(key)
                if isinstance(raw,(str,int)) and not isinstance(raw,bool):
                    val=str(raw).strip().lower()
                    if re.fullmatch(r"[0-9]{3}",val):candidates.append(val)
                    else:strings.append(val[:300])
            for key in ("message","error","reason","status"):
                if isinstance(n.get(key),str):strings.append(n[key].strip().lower()[:300])
    deny=any(re.search(r"\b(unauthorized|forbidden|captcha|blocked|access.denied|access.rejected|permission.denied|verify.you.are.human)\b",x) for x in strings)
    limited=any(re.search(r"\b(too.many.requests|rate.limit(?:ed|ing)?|request.limit.exceeded)\b",x) for x in strings)
    failure=isinstance(body,dict) and body.get("status")=="failure"
    relevant=candidates if failure or http!=200 else []
    app=relevant[0] if relevant and len(set(relevant))==1 else ("unknown" if failure else None)
    if http in (401,403) or any(x in ("401","403") for x in relevant) or deny:
        return "access_denied",app,None
    if http==429 or "429" in relevant or (failure and limited):
        return "429",app,None
    if http in (404,410) or (failure and app in ("404","410")) or (failure and endpoint=="store" and any(x=="inactive_account" for x in strings)):
        return "item_unavailable",app,None
    if failure:
        # Existing FRT only whitelists explicit missing/inactive cases. Unknown
        # app failures are unsafe for further traffic, not ignored.
        return "unknown_application_failure",app,None
    if http!=200 or not isinstance(body,dict) or not isinstance(body.get("data"),dict):
        return "invalid_or_denied",app,None
    data=body["data"]
    if endpoint=="store":
        if data.get("title") or data.get("catalogSectionsMap"):
            return "accepted",app,data
        return "invalid_or_denied",app,None
    try:_catalog_entries(body)
    except (ValueError,TypeError,KeyError):
        return "invalid_or_denied",app,None
    return "accepted",app,data

def request_one(session,endpoint,payload,rate,phase):
    global last_dispatch,total,block_reason
    with lock:
        if stop.is_set() or not guard_safe.is_set() or total>=MAX_TOTAL or time.monotonic()>=live_deadline:return None
        # One strict shared admission gate. Margin prevents 17 permits in any
        # rolling second at rate16. Requests never follow redirects or retry.
        interval=1./min(16,rate)+0.001
        wait=max(0,last_dispatch+interval-time.monotonic())
        if stop.wait(wait) or not guard_safe.is_set() or time.monotonic()>=live_deadline:return None
        stamp=time.monotonic()
        total+=1;ordinal=total;last_dispatch=stamp
    row={"ordinal":ordinal,"phase":phase,"endpoint":endpoint,"configured_rate":rate,"dispatch_s":stamp}
    preserve=False
    data=None
    try:
        response=session.post(ENDPOINTS[endpoint],json=payload,headers=HEADERS,timeout=min(12.,max(.1,live_deadline-time.monotonic())),allow_redirects=False)
        received=time.monotonic()
        row.update(response_s=received,http=response.status_code)
        seconds,header=safe_retry_after(response.headers.get("Retry-After"))
        row.update(retry_after_s=seconds,retry_after_valid=header)
        outcome,app,data=classify(response,endpoint)
        row.update(application_code=app,outcome=outcome)
        if outcome=="429":
            stop.set()
            with result_lock:
                # Preserve original logical session and exact legitimate read
                # context for *one* allowed continuation only.
                if not limited_context:
                    limited_context.append((session,endpoint,payload))
                    preserve=True
        elif outcome not in ("accepted","item_unavailable"):
            block_reason=outcome;stop.set()
    except Exception:
        row.update(response_s=time.monotonic(),http=None,application_code=None,outcome="transport_error")
        block_reason="transport_error";stop.set()
    finally:
        with result_lock:events.append(row)
    return (row["outcome"],data,preserve)

def one(store,rate,phase):
    global block_reason
    if stop.is_set() or not guard_safe.is_set() or time.monotonic()>=live_deadline or total>=MAX_TOTAL:return
    session=requests.Session()
    retain=False
    try:
        session.trust_env=False
        adapter=requests.adapters.HTTPAdapter(max_retries=0)
        session.mount("https://",adapter)
        if not attach_delivery_location(session,store):
            block_reason="invalid_sample_context";stop.set();return
        sid=normalize_store_uuid(store["store_uuid"],store["store_url"])
        meta=request_one(session,"store",{"storeUuid":sid,"sfNuggetCount":24},rate,phase)
        if not meta:return
        outcome,data,retain=meta
        if outcome!="accepted" or stop.is_set():return
        # Use the same metadata-derived native section(s) and session as FRT.
        # This is a normal read prefix, deliberately not a full store publish.
        sections=_section_ids(data) or [None]
        # Only distinct native sections and validated offsets; no guessed
        # deep pages, repeat traffic or synthetic retries.
        seen_pages=set()
        for section in sections:
            offset=0
            while offset<1000:
                if stop.is_set() or not guard_safe.is_set() or time.monotonic()>=live_deadline or total>=MAX_TOTAL:return
                key=(section,offset)
                if key in seen_pages:
                    block_reason="invalid_paging_loop";stop.set();return
                seen_pages.add(key)
                catalog={"sortAndFilters":None,"storeFilters":{"storeUuid":sid,
                          "sectionUuids":[section] if section else None,"subsectionUuids":None},
                         "pagingInfo":{"enabled":True,"offset":offset},"source":"NV_L2_CATALOG"}
                page=request_one(session,"catalog",catalog,rate,phase)
                if not page:return
                outcome,page_data,retain=page
                if outcome=="item_unavailable":break
                if outcome!="accepted" or stop.is_set():return
                paging=page_data["pagingInfo"]
                if paging["hasMore"] is False:break
                nxt=paging.get("offset")
                if not isinstance(nxt,int) or nxt<=offset:
                    block_reason="invalid_paging_offset";stop.set();return
                offset=nxt
    finally:
        if not retain:session.close()

def stage(stores,rate,phase):
    print(f"STAGE start configured={rate} sampled_stores={len(stores)}",flush=True)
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
                      "endpoints":dict(Counter(r["endpoint"] for r in rows)),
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
            "source_roster_run":ROSTER_RUN,"active_limit_s":600,
            "dispatch_span_s":(max(r["dispatch_s"] for r in events)-origin if events else 0),
            "wall_after_first_dispatch_s":(max(r["response_s"] for r in events)-origin if events else 0),"phase_summaries":summaries(),"guard_stop":block_reason,
            "nonaccepted_classes":dict(Counter((str(r.get("http"))+"/"+str(r.get("application_code"))+"/"+r["outcome"]) for r in events if r["outcome"]!="accepted")),
            "first_429s":[{k:r.get(k) for k in ("ordinal","http","application_code","retry_after_s","retry_after_valid")} for r in limited],
            "continuation":({"outcome":recovery["outcome"],"elapsed_since_latest_429_s":recovery["dispatch_s"]-max(r["response_s"] for r in limited if r is not recovery)} if recovery and limited else None),
            "limits":"Bounded sustained single-runner observation, no proof of global optimum or minimum cooldown; absent Retry-After defaults to 120s; no early retry. Single runner/no production changes."}
    (DEST/"summary.json").write_text(json.dumps(result,indent=2))
    print(json.dumps(result,indent=2),flush=True)

def main():
    global block_reason,live_deadline
    if os.environ.get("GITHUB_REPOSITORY")!=REPO:raise SystemExit("Wrong repository")
    status="blocked"
    try:
        sample=roster()
        if not initial_guard():
            block_reason="production_still_active_after_2min";return 2
        thread=threading.Thread(target=monitor_guard,daemon=True);thread.start()
        if not guard_safe.wait(15):
            block_reason="guard_unverifiable";return 2
        status="completed_short_sample"
        live_deadline=time.monotonic()+600
        stage(sample,16,"steady16")
        limited=[r for r in events if r["outcome"]=="429"]
        if limited and not block_reason and guard_safe.is_set():
            status="rate_limited"
            deadline=max(r["response_s"]+(r["retry_after_s"] if r.get("retry_after_s") is not None else 120.) for r in limited)
            wait=max(0,deadline-time.monotonic())
            # Never retry early; if exceptionally long, stop without continuation.
            print(f"429: observed; permitted continuation wait={wait:.3f}s",flush=True)
            if limited_context and time.monotonic()+wait+12<live_deadline and not guard_done.wait(wait) and guard_safe.is_set() and not block_reason:
                if not active_crawls():
                    stop.clear()
                    preserved_session,endpoint,payload=limited_context[0]
                    request_one(preserved_session,endpoint,payload,4,"normal_continuation")
        if not limited and not block_reason:
            if time.monotonic()>=live_deadline:status="ten_minute_deadline"
            elif total>=MAX_TOTAL:status="request_cap"
            else:status="distinct_roster_exhausted"
        if block_reason:status="stopped_"+block_reason
        return 0 if events else 2
    except Exception as exc:
        block_reason=type(exc).__name__;return 2
    finally:
        guard_done.set()
        for session,_,_ in limited_context:session.close()
        save(status)

if __name__=="__main__":raise SystemExit(main())
