"""Bounded normal-rate observation. No deliberate throttling or IP switching."""
import datetime,email.utils,json,os,pathlib,subprocess,sys,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
PHASE=ROOT/"experiment-results.json"
OUT=ROOT/"cooldown-observation.json"

def delay(value):
    if value is None:return 0
    try:return max(0,float(value))
    except (ValueError,TypeError):
        try:
            d=email.utils.parsedate_to_datetime(value)
            if d.tzinfo is None:d=d.replace(tzinfo=datetime.timezone.utc)
            return max(0,(d-datetime.datetime.now(datetime.timezone.utc)).total_seconds())
        except (ValueError,TypeError,OverflowError):return 0

def run_phase(rate,label):
    PHASE.unlink(missing_ok=True)
    rc=subprocess.run([sys.executable,str(ROOT/"frt/catalog_speed_experiment.py")],
                      env={**os.environ,"FRT_PHASE_RATE":str(rate)}).returncode
    if not PHASE.exists():raise RuntimeError("Missing phase report")
    p=json.loads(PHASE.read_text())
    PHASE.rename(ROOT/f"cooldown-{label}.json")
    return rc,p

def main():
    assert delay("120")==120
    assert delay(None)==0
    report={"mode":"normal_rate_observation","same_runner":True,"normal_target_req_s":4,
            "recovery_target_req_s":1,"minimum_wait_policy_seconds":120,
            "deliberately_induced_429":False,"shortest_cooldown_seconds":None}
    try:
        rc,p=run_phase(4,"normal")
        report["normal_windows"]=p.get("minutes",[])
        refusals=[e for e in p.get("events",[]) if str(e.get("code")) in ("401","403","429")]
        if rc or any(str(e.get("code")) in ("401","403") for e in refusals):
            report["outcome"]="stopped_on_access_denial_or_error"
            return
        if not refusals:
            report["outcome"]="no_natural_429_no_cooldown_sample"
            return
        last=max(e["response_t"] for e in refusals)
        last_absolute=p["clock_origin_monotonic"]+last
        wait=max(120,float(p.get("limiter",{}).get("cooldown_remaining_seconds") or 0),
                 max((delay(e.get("retry_after")) for e in refusals),default=0))
        report["refusals"]=refusals
        report["wait_policy_seconds"]=wait
        if wait>300:
            report["outcome"]="retry_after_exceeds_observation_budget"
            return
        time.sleep(wait)
        rc,q=run_phase(1,"recovery")
        report["recovery_windows"]=q.get("minutes",[])
        events=q.get("events",[])
        if events:
            first=min(e["t"] for e in events)
            report["actual_silent_gap_seconds"]=round(q["clock_origin_monotonic"]+first-last_absolute,3)
        successful=[e for e in events if str(e.get("code"))=="200"]
        if successful:
            report["first_success_after_last_429_seconds"]=round(q["clock_origin_monotonic"]+min(e["response_t"] for e in successful)-last_absolute,3)
        denied=any(str(e.get("code")) in ("401","403","429") for e in events)
        report["outcome"]="recovery_not_confirmed" if rc or denied or not successful else "recovery_observed_at_wait_not_minimum"
    finally:
        OUT.write_text(json.dumps(report,ensure_ascii=False,indent=2))
        print("COOLDOWN_OBSERVATION="+json.dumps(report,ensure_ascii=False),flush=True)

if __name__=="__main__":main()
