"""Read-only pilot using pinned FR core and real discovery roster. No production writes."""
import collections, concurrent.futures, datetime, hashlib, json, os, pathlib, sys, tempfile, threading, time
import requests, zstandard as zstd
from huggingface_hub import hf_hub_download
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
import raw_capture, catalog_complete
from crawl_transport import TransportPool
from menu_core import global_limiter
global_limiter.stop_on_access_rejection=True
os.environ["FOODRADAR_CATALOG_429_RETRIES"]="1"
lock=threading.Lock()
TARGETS=[int(os.environ.get('FRT_PHASE_RATE','4'))]
STAGE_SECONDS=60
BUDGET=TARGETS[0]*STAGE_SECONDS+8
state={"total":0,"halt":False,"reason":None,"inflight":0,"peak":0,"start":None,"events":[],"consecutive_errors":0,"first_refusal":None}
original_post=requests.Session.post

def measured_post(self,url,*args,**kwargs):
    started=time.monotonic()
    utc_started=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds")
    with lock:
        if state["start"] is None or state["halt"] or state["total"]>=BUDGET or started>=state["deadline"]:
            raise RuntimeError("Bounded experiment ended; no further requests")
        state["total"]+=1
        state["inflight"]+=1
        state["peak"]=max(state["peak"],state["inflight"])
        event={"t":round(started-state["start"],4),"utc_started":utc_started,"inflight":state["inflight"],"endpoint":"store" if "getStoreV1" in url else "catalog" if "getCatalogPresentationV2" in url else "other"}
        state["events"].append(event)
    response=None
    code="transport_error"
    refusal=None
    try:
        response=original_post(self,url,*args,**kwargs)
        code=str(response.status_code)
        try:
            body=response.json()
            if body.get("status")=="failure":
                code=str((body.get("data") or {}).get("code") or "application_failure")
        except (ValueError,AttributeError):pass
        if response.status_code in (401,403,429):code=str(response.status_code)
        if code in ("401","403","429"):refusal=code
        return response
    finally:
        ended=time.monotonic()
        utc_ended=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds")
        stop=False
        with lock:
            state["inflight"]-=1
            event.update(code=code,utc_ended=utc_ended,latency=round(ended-started,4),response_t=round(ended-state["start"],4))
            unhealthy=code=="transport_error" or code=="application_failure" or code.startswith("5") or code in ("408","timeout")
            state["consecutive_errors"]=state["consecutive_errors"]+1 if unhealthy else 0
            if refusal:
                event["retry_after"]=response.headers.get("Retry-After") if response is not None else None
            if refusal and state["first_refusal"] is None:
                state["first_refusal"]={**event,"retry_after":response.headers.get("Retry-After") if response is not None else None}
                state["halt"]=True
                state["reason"]="service_"+refusal
                stop=True
            elif state["consecutive_errors"]>=3 and not state["halt"]:
                state["halt"]=True
                state["reason"]="three_consecutive_service_or_transport_errors"
                stop=True
        if stop:
            global_limiter.reject_access(refusal or "error")
            print("RAMP_STOP="+json.dumps({"reason":state["reason"],"first_refusal":state["first_refusal"]}),flush=True)
requests.Session.post=measured_post

def rows(obj):
    if isinstance(obj,dict):return list(obj.values())
    return obj or []

def choose(config):
    roster_path=next((ROOT/"experiment-roster").rglob("worker-roster.json.zst"))
    with roster_path.open("rb") as f,zstd.ZstdDecompressor().stream_reader(f) as stream:
        roster=json.load(stream)
    real={s["store_uuid"]:s for s in rows(roster["stores"]) if isinstance(s,dict) and s.get("store_uuid") and s.get("discovered_points")}
    history={}
    for pointer in ("latest.json","latest-partial.json"):
        try:
            p=hf_hub_download(config["hf_repo_id"],config["hf_folder"].strip("/")+"/"+pointer,repo_type="dataset",token=os.environ.get("HF_TOKEN"))
            manifest=json.loads(pathlib.Path(p).read_text())
            for s in rows(manifest.get("stores")):
                if s.get("store_uuid") in real and s.get("success") and not s.get("inactive"):
                    history.setdefault(s["store_uuid"],s)
        except Exception as e:print("POINTER_ERROR",pointer,type(e).__name__,flush=True)
    candidates=[]
    for sid,s in history.items():
        reports=s.get("catalog_section_reports") or []
        pages=int(s.get("crawl_api_requests") or len(s.get("catalog_responses") or []))
        if pages<3 or not reports:continue
        candidates.append((sid,s,pages,len(reports),sum(int(r.get("pages") or 0)==1 for r in reports)))
    print("SAMPLE_ROSTER="+json.dumps({"current":len(real),"historical":len(history),"eligible":len(candidates),"multi_section":sum(c[3]>=2 for c in candidates)}),flush=True)
    # Historical native request counts are a reproducible proxy for catalog size.
    # Cap the sample at 90 prior requests per store to keep the two-pass pilot bounded.
    eligible=sorted((c for c in candidates if c[3]>=2 and 30<=c[2]<=90),key=lambda c:(c[2],c[3],c[0]))
    if len(eligible)<8:
        raise RuntimeError(f"Need 8 large multi-section stores; found {len(eligible)}")
    picked=list(reversed(eligible[-120:]))
    print("RATE_SAMPLE="+json.dumps({"eligible":len(eligible),"sample_size":len(picked),"prior_requests_min":picked[0][2],"prior_requests_max":picked[-1][2]}),flush=True)
    return [(real[c[0]],c[2],c[3]) for c in picked]

def inventory(root,result):
    items=collections.defaultdict(set)
    for row in result.get("catalog_responses",[]):
        body=json.loads((root/row["path"]).read_bytes())
        _,groups=catalog_complete._catalog_entries(body)
        for group in groups:
            for item in ((group.get("payload") or {}).get("standardItemsPayload") or {}).get("catalogItems") or []:
                if not isinstance(item,dict):continue
                sku=item.get("uuid") or item.get("itemUuid") or item.get("id")
                if sku:
                    items[sku].add(hashlib.sha256(json.dumps(item,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest())
    return items


def capture_one(sample,pool):
    store,prior_requests,prior_sections=sample
    started=time.monotonic()
    row={"store_uuid":store["store_uuid"],"name":store.get("name"),"prior_requests":prior_requests,"prior_sections":prior_sections}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp)
            result=raw_capture.fetch_store_raw(store,root,max_retries=1,session_factory=pool.session,catalog_options={"grouped_catalog":False})
            items=inventory(root,result)
            row.update(success=bool(result.get("success")),complete=result.get("catalog_complete"),partial=bool(result.get("catalog_partial")),error=result.get("error"),items=len(items),pages=len(result.get("catalog_responses",[])))
    except Exception as exc:
        items={}
        row.update(success=False,complete=False,partial=True,error=type(exc).__name__+": "+str(exc)[:300],items=0)
    row["elapsed_seconds"]=round(time.monotonic()-started,3)
    return row,items


def percentile(values,p):
    if not values:return None
    v=sorted(values)
    return round(v[min(len(v)-1,max(0,int((len(v)-1)*p+0.999999)))],4)

def summarize(events,index,elapsed):
    lower=index*STAGE_SECONDS
    upper=min((index+1)*STAGE_SECONDS,elapsed)
    duration=max(0,upper-lower)
    selected=[e for e in events if lower<=e["t"]<upper]
    completed=[e for e in selected if "code" in e]
    codes=collections.Counter(e["code"] for e in completed)
    buckets=collections.Counter(int(e["t"]-lower) for e in selected)
    per_second=[buckets[i] for i in range(max(0,int(duration)))]
    latency=[e["latency"] for e in completed]
    return {"minute":index+1,"target_req_s":TARGETS[index],"seconds":round(duration,3),"full_minute":duration>=59.99,"sent":len(selected),"completed":len(completed),"successful_200":codes.get("200",0),"actual_req_s":round(len(selected)/duration,3) if duration else None,"success_req_s":round(codes.get("200",0)/duration,3) if duration else None,"peak_1s":max(buckets.values(),default=0),"per_second":per_second,"p50_latency_s":percentile(latency,.5),"p95_latency_s":percentile(latency,.95),"p99_latency_s":percentile(latency,.99),"peak_inflight":max((e["inflight"] for e in selected),default=0),"statuses":dict(codes)}

def main():
    config=json.loads((ROOT/"config.json").read_text())
    samples=choose(config)
    pool=TransportPool()
    not_before=os.environ.get("FRT_NOT_BEFORE_MONOTONIC")
    if not_before:
        gate=float(not_before)
        wait=max(0.0,gate-time.monotonic())
        print("RECOVERY_READY_BARRIER="+json.dumps({"target_monotonic":gate,"wait_after_preparation_seconds":round(wait,4)}),flush=True)
        if wait:
            time.sleep(wait)
    report={"threads":8,"step_seconds":STAGE_SECONDS,"targets":TARGETS,"request_budget":BUDGET,"stores":[],"stop_on_first_401_403_429":True}
    state["start"]=time.monotonic()
    report["clock_origin_monotonic"]=state["start"]
    state["deadline"]=state["start"]+len(TARGETS)*STAGE_SECONDS
    last=-1
    def set_rate(idx):
        interval=1/TARGETS[idx]
        with global_limiter.condition:
            global_limiter.min_interval=interval
            global_limiter.max_interval=interval
            global_limiter.current_interval=interval
            global_limiter.condition.notify_all()
        print("RAMP_STAGE="+json.dumps({"minute":idx+1,"target_req_s":TARGETS[idx],"interval_s":interval,"elapsed":round(time.monotonic()-state["start"],3)}),flush=True)
    def save(final=False):
        elapsed=min(time.monotonic()-state["start"],len(TARGETS)*STAGE_SECONDS)
        with lock:
            events=[dict(e) for e in state["events"]]
            if state["first_refusal"]:
                elapsed=min(elapsed,state["first_refusal"]["response_t"])
            report.update(elapsed_seconds=round(elapsed,3),total_requests=state["total"],stop_reason=state["reason"],first_refusal=state["first_refusal"],peak_inflight=state["peak"])
        report["minutes"]=[summarize(events,i,elapsed) for i in range(len(TARGETS)) if i*STAGE_SECONDS<elapsed]
        valid=[m for m in report["minutes"] if m["full_minute"] and m["sent"]>0 and m["completed"]==m["sent"] and m["successful_200"]==m["sent"]]
        report["highest_verified_60s_req_s"]=max((m["actual_req_s"] for m in valid),default=None)
        report["verified_60s_minutes"]=len(valid)
        report["events"]=events
        report["limiter"]=global_limiter.snapshot()
        (ROOT/"experiment-results.json").write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str))
        if final:
            for minute in report["minutes"]:print("RAMP_MINUTE="+json.dumps(minute),flush=True)
            print("RAMP_RESULT="+json.dumps({k:v for k,v in report.items() if k not in ("events","stores","minutes")}),flush=True)
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            pending={}
            iterator=iter(samples)
            set_rate(0)
            last=0
            def refill():
                while len(pending)<8 and not state["halt"] and state["total"]<BUDGET and time.monotonic()<state["deadline"]:
                    sample=next(iterator,None)
                    if sample is None:break
                    pending[ex.submit(capture_one,sample,pool)]=sample
            refill()
            while pending:
                now=time.monotonic()
                idx=int((now-state["start"])/STAGE_SECONDS)
                if not state["halt"] and idx<len(TARGETS) and idx!=last:
                    set_rate(idx)
                    save()
                    last=idx
                if not state["halt"] and (now>=state["deadline"] or state["total"]>=BUDGET):
                    with lock:
                        state["halt"]=True
                        state["reason"]="time_cap" if now>=state["deadline"] else "request_budget"
                    global_limiter.reject_access("experiment_end")
                done,_=concurrent.futures.wait(pending,timeout=.2,return_when=concurrent.futures.FIRST_COMPLETED)
                for f in done:
                    pending.pop(f)
                    row,_=f.result()
                    report["stores"].append(row)
                    print("RAMP_STORE="+json.dumps(row,ensure_ascii=False,default=str),flush=True)
                if done:refill()
            if not state["reason"]:
                state["reason"]="sample_exhausted"
    finally:
        pool.close()
        save(final=True)
    if state["reason"] in ("service_401","service_403","three_consecutive_service_or_transport_errors"):
        raise SystemExit(1)

if __name__=="__main__":main()
