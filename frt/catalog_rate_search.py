"""Single-runner sequential 60s throughput validation.
Never continue on access denial, never switch IPs; honor the upstream cooldown
before a lower-rate follow-up. No production writes.
"""
import datetime,email.utils,json,math,os,pathlib,subprocess,sys,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
RESULT=ROOT/"experiment-results.json"
PHASE_DIR=ROOT/"rate-phase-results"
WINDOW=60
MIN_COOLDOWN=60
# Operational time budget, not a claim about the rate limit.
TIME_BUDGET=22*60

def next_rate(low,high,current,passed):
    if passed:
        low=max(low,current)
    else:
        high=current if high is None else min(high,current)
    if high is not None:
        return low,high,None if high-low<=1 else (low+high)//2
    return low,high,max(1,current*2)

def classify_window(m, refused=(), rc=0):
    codes={str(k):v for k,v in m.get("statuses",{}).items()}
    denied=set(refused)|{k for k,v in codes.items() if v and k in ("401","403","429")}
    if denied&{"401","403"}:return "aborted"
    if "429" in denied:return "429"
    if rc:return "aborted"
    if not (m.get("full_minute") and m.get("seconds",0)>=59.99
            and m.get("sent",0)>0 and m.get("sent")==m.get("completed")
            and sum(codes.values())==m.get("completed")):
        return "inconclusive"
    return "pass"

def replay(path):
    fixture=json.loads(pathlib.Path(path).read_text())
    rows=[]
    for m in fixture["minutes"]:
        outcome=classify_window(m)
        rows.append({"target_req_s":m["target_req_s"],"actual_req_s":m["actual_req_s"],
                     "successful_req_s":m["success_req_s"],"seconds":m["seconds"],
                     "statuses":m["statuses"],"outcome":outcome})
    passed=[r for r in rows if r["outcome"]=="pass"]
    failed=[r for r in rows if r["outcome"]=="429"]
    best=max(passed,key=lambda r:r["actual_req_s"])
    result={"mode":"historical_replay_only","source_run":fixture["source_run"],
            "new_upstream_requests":0,"windows":rows,
            "highest_verified_60s_req_s":best["actual_req_s"],
            "successful_req_s_at_best":best["successful_req_s"],
            "last_passing_target_req_s":max(r["target_req_s"] for r in passed),
            "first_failing_target_req_s":min(r["target_req_s"] for r in failed),
            "converged":False}
    assert [r["outcome"] for r in rows]==["pass","pass","429","pass"], rows
    assert best["actual_req_s"]==11.467 and best["statuses"]=={"200":687,"ETIMEDOUT":1}
    RESULT.write_text(json.dumps(result,ensure_ascii=False,indent=2))
    print("REPLAY_RESULT="+json.dumps(result),flush=True)

def selftest():
    lo,hi,rate=0,None,4
    seen=[]
    while rate is not None:
        seen.append(rate)
        lo,hi,rate=next_rate(lo,hi,rate,rate<=11)
    assert seen==[4,8,16,12,10,11] and (lo,hi)==(11,12), (seen,lo,hi)
    assert next_rate(0,None,4,False)==(0,4,2)
    assert next_rate(0,2,1,False)==(0,1,None)
    sample={"full_minute":True,"seconds":60,"sent":688,"completed":688,"statuses":{"200":687,"ETIMEDOUT":1}}
    assert classify_window(sample)=="pass"
    assert classify_window({**sample,"statuses":{"200":687,"429":1}})=="429"
    assert classify_window({**sample,"statuses":{"200":687,"403":1}})=="aborted"
    assert classify_window({**sample,"completed":687})=="inconclusive"
    assert classify_window({**sample,"full_minute":False})=="inconclusive"
    assert classify_window(sample,rc=1)=="aborted"
    print("SEARCH_SELFTEST=PASS",flush=True)

def retry_after(value):
    if not value:return 0
    try:
        return max(0,float(value))
    except (TypeError,ValueError):
        try:
            d=email.utils.parsedate_to_datetime(value)
            if d.tzinfo is None:d=d.replace(tzinfo=datetime.timezone.utc)
            return max(0,(d-datetime.datetime.now(datetime.timezone.utc)).total_seconds())
        except (ValueError,TypeError,OverflowError):
            return 0

def main():
    selftest()
    if "--self-test" in sys.argv:return
    if "--replay" in sys.argv:
        replay(sys.argv[sys.argv.index("--replay")+1]);return
    PHASE_DIR.mkdir(exist_ok=True)
    started=time.monotonic()
    low,high,rate=0,None,4
    report={"threads":8,"window_seconds":WINDOW,"method":"exponential_then_binary","phases":[]}
    best=0.0
    underdelivered=0
    reason=None
    def save():
        report.update(last_passing_target_req_s=low,first_failing_target_req_s=high,
                      highest_verified_60s_req_s=round(best,3) if best else None,
                      stop_reason=reason,converged=bool(high is not None and high-low<=1 and low>0))
        tmp=RESULT.with_suffix(".tmp")
        tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2))
        tmp.replace(RESULT)
    while rate is not None:
        if time.monotonic()-started+WINDOW+30>TIME_BUDGET:
            reason="workflow_time_budget";break
        # Worker phase has independent report file; save the controller's
        # results separately before entering the phase.
        archive=PHASE_DIR/f"phase-{len(report['phases'])+1:02d}-{rate}.json"
        tmp_result=ROOT/"experiment-results.json"
        save()
        tmp_result.unlink(missing_ok=True)
        print("SEARCH_TEST="+json.dumps({"target_req_s":rate,"low":low,"high":high}),flush=True)
        env={**os.environ,"FRT_PHASE_RATE":str(rate)}
        rc=subprocess.run([sys.executable,str(ROOT/"frt/catalog_speed_experiment.py")],env=env).returncode
        if not tmp_result.exists():
            reason="worker_missing_result";save();raise RuntimeError(reason)
        phase=json.loads(tmp_result.read_text())
        archive.write_text(json.dumps(phase,ensure_ascii=False,indent=2))
        m=(phase.get("minutes") or [{}])[0]
        statuses=m.get("statuses",{})
        events=phase.get("events",[])
        refused={str(e.get("code")) for e in events}&{"401","403","429"}
        row={"target_req_s":rate,"actual_req_s":m.get("actual_req_s"),"seconds":m.get("seconds"),
             "sent":m.get("sent"),"completed":m.get("completed"),"statuses":statuses,
             "peak_inflight":m.get("peak_inflight"),"p95_latency_s":m.get("p95_latency_s"),
             "first_refusal":phase.get("first_refusal"),"worker_stop":phase.get("stop_reason"),
             "artifact":str(archive.relative_to(ROOT))}
        report["phases"].append(row)
        if refused&{"401","403"} or rc!=0 and "429" not in refused:
            row["outcome"]="aborted"
            reason="access_denial_or_worker_error";save();break
        passed=classify_window(m,refused,rc)=="pass"
        if "429" in refused:
            row["outcome"]="429"
            low,high,nxt=next_rate(low,high,rate,False)
            save()
            if nxt is None:
                reason="adjacent_bracket";break
            # Do not resume before every observed Retry-After and the
            # crawler's shared backoff have elapsed. Next target is lower.
            if nxt>=rate:
                reason="invalid_recovery_target";break
            delay=max(MIN_COOLDOWN,float(phase.get("limiter",{}).get("cooldown_remaining_seconds") or 0),
                      max((retry_after(e.get("retry_after")) for e in events),default=0))
            if time.monotonic()-started+delay+WINDOW+30>TIME_BUDGET:
                reason="retry_after_exceeds_workflow_budget";break
            print("SEARCH_COOLDOWN="+json.dumps({"seconds":delay,"next_target":nxt}),flush=True)
            time.sleep(delay)
            rate=nxt
        elif passed:
            actual=float(m["actual_req_s"])
            row["outcome"]="pass"
            # A target is not the observed throughput. If eight threads
            # cannot generate more load, do not call the configured rate
            # an achieved limit.
            if actual<rate*.95 and actual<=best*1.03:
                underdelivered+=1
            else:underdelivered=0
            best=max(best,actual)
            low,high,rate=next_rate(low,high,rate,True)
            if underdelivered>=2:
                reason="eight_thread_throughput_plateau";rate=None
            elif rate is None:
                reason="adjacent_bracket"
            save()
        else:
            row["outcome"]="inconclusive"
            reason="incomplete_or_non429_errors";save();break
        print("SEARCH_PHASE="+json.dumps(row,ensure_ascii=False),flush=True)
    if not reason:reason="adjacent_bracket" if high is not None else "no_bracket"
    save()
    print("SEARCH_RESULT="+json.dumps(report,ensure_ascii=False),flush=True)
    if reason in ("access_denial_or_worker_error","worker_missing_result","invalid_recovery_target","incomplete_or_non429_errors"):
        raise SystemExit(1)

if __name__=="__main__":main()
