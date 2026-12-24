"""Recompute aggregates from existing GitHub Actions logs, not upstream APIs."""
import csv
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import statistics
import urllib.error
import urllib.request

JOBS = [[51023626531,157567100368],[51023626531,157567100413],[51023626531,157567100416],[51023626531,157567100449],[51023626531,157567100566],[51023626531,157567100694],[51023626531,157567100736],[51023626531,157567100816],[51023626531,157567100847],[51023626531,157567100951],[51023626531,157567100978],[51023626531,157567101012],[51243356819,158287839240],[51243356819,158287839374],[51243356819,158287839486],[51243356819,158287839501],[51243356819,158287839562],[51243356819,158287839583],[51243356819,158287839604],[51243356819,158287839688],[51243356819,158287839710],[51243356819,158287839764],[51243356819,158287839777],[51243356819,158287839805],[51449174358,158989712913],[51449174358,158989712935],[51449174358,158989712988],[51449174358,158989713043],[51449174358,158989713087],[51449174358,158989713122],[51449174358,158989713235],[51449174358,158989713243],[51449174358,158989713373],[51449174358,158989713375],[51449174358,158989713502],[51449174358,158989713567],[51488621337,159121478773],[51488621337,159121478792],[51488621337,159121478846],[51488621337,159121478878],[51488621337,159121478896],[51488621337,159121478908],[51488621337,159121478912],[51488621337,159121478919],[51488621337,159121479003],[51488621337,159121479028],[51488621337,159121479037],[51488621337,159121479062],[51243356819,158287839908]]
REPO = "fafagoback/FoodRadar-TW"

class StripCredentialsOnRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise RuntimeError("Non-HTTPS log redirect refused")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            redirected.remove_header("Authorization")
            redirected.remove_header("authorization")
        return redirected

def fetch(job):
    run_id, job_id = job
    token=os.environ["GH_TOKEN"]
    request=urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/actions/jobs/{job_id}/logs",
        headers={"Authorization": "Bearer "+token, "Accept":"application/vnd.github+json",
                 "X-GitHub-Api-Version":"2022-11-28"})
    try:
        with urllib.request.build_opener(StripCredentialsOnRedirect()).open(request, timeout=90) as response:
            data=response.read(32*1024*1024+1)
        if len(data)>32*1024*1024:
            raise RuntimeError("log exceeds limit")
        return parse(run_id,job_id,data.decode("utf-8",errors="replace"))
    except urllib.error.HTTPError as exc:
        return {"run_id":run_id,"job_id":job_id,"read_error":"HTTP_"+str(exc.code)}
    except Exception as exc:
        return {"run_id":run_id,"job_id":job_id,"read_error":type(exc).__name__}

def parse(run_id,job_id,log):
    start=end=None
    rates=[]
    stores=[]
    keys=Counter()
    for line in log.splitlines():
        m=re.match(r"^(\S+)\s+(API_RATE_POLICY_START|API_RATE_LIMIT|CATALOG_CAPTURE|LIVE_CRAWL_WORKER_END)=(\{.*\})\s*$",line)
        if not m:
            continue
        try:
            stamp=datetime.fromisoformat(m[1].replace("Z","+00:00")).timestamp()
            value=json.loads(m[3])
        except (ValueError,TypeError):
            continue
        keys[m[2]]+=1
        if m[2]=="API_RATE_POLICY_START":
            start=(stamp,value["interval_seconds"])
        elif m[2]=="API_RATE_LIMIT":
            reason=value.get("reason")
            # Allowlisted classification only; never archive raw logs or arbitrary reason text.
            kind=("catalog_application_429" if reason=="Catalog application 429"
                  else "catalog_http_429" if reason=="Catalog HTTP 429" else "other")
            rates.append((stamp,float(value["cooldown_seconds"]),kind))
        elif m[2]=="CATALOG_CAPTURE":
            stores.append(stamp) # whole store, NOT first accepted response
        elif m[2]=="LIVE_CRAWL_WORKER_END":
            end=value
    row={"run_id":run_id,"job_id":job_id,"complete_summary":end is not None,
         "start_req_s":(1/start[1] if start and start[1]>0 else None),
         "log_429":len(rates),"cooldowns":dict(Counter(str(r[1]) for r in rates)),
         "reason_counts":dict(Counter(r[2] for r in rates)),
         "first_429_since_start_s":(rates[0][0]-start[0] if rates and start else None),
         "catalog_capture_count":len(stores),
         "raw_retry_after_records":0, "first_response_after_429_records":0}
    if rates:
        later=[x for x in stores if x>rates[-1][0]]
        row["last_429_to_next_store_complete_s"]=(min(later)-rates[-1][0] if later else None)
    if end:
        api=end["api"]
        seconds=end["timing"]["worker_seconds"]
        row.update(requests=api["requests"],successes=api["successes"],
                   summary_429=api["rate_limit_events"],worker_seconds=seconds,
                   cooldown_elapsed_seconds=api["cooldown_elapsed_seconds"],
                   accepted_per_worker_second=api["successes"]/seconds if seconds else None)
    return row

def summarize(rows):
    groups=defaultdict(list)
    for row in rows:
        groups[row["run_id"]].append(row)
    summaries=[]
    for run, rr in sorted(groups.items()):
        good=[r for r in rr if r.get("complete_summary")]
        attempted=sum(r["requests"] for r in good)
        success=sum(r["successes"] for r in good)
        sec=sum(r["worker_seconds"] for r in good)
        counts=Counter()
        reasons=Counter()
        for row in good:
            counts.update(row["cooldowns"]); reasons.update(row["reason_counts"])
        summaries.append({"run_id":run,"jobs_selected":len(rr),"jobs_complete":len(good),
                          "requests":attempted,"successes":success,
                          "logged_429":sum(r["log_429"] for r in good),
                          "summary_429":sum(r["summary_429"] for r in good),
                          "cooldown_worker_seconds":sum(r["cooldown_elapsed_seconds"] for r in good),
                          "worker_seconds":sec,"success_per_worker_second":success/sec if sec else None,
                          "zero_429_workers":sum(r["log_429"]==0 for r in good),
                          "start_rates":dict(Counter(str(r["start_req_s"]) for r in good)),
                          "logged_cooldown_setting_counts":dict(counts),
                          "reasons":dict(reasons)})
    good=[r for r in rows if r.get("complete_summary")]
    return {"source":"existing real GitHub Actions logs only",
            "jobs_selected":len(rows),"jobs_read":sum("read_error" not in r for r in rows),
            "jobs_complete":len(good),"requests":sum(r["requests"] for r in good),
            "logged_429":sum(r["log_429"] for r in good),
            "read_errors":[r for r in rows if "read_error" in r],"runs":summaries,
            "fixed_3_3_5_4_start_comparison":"absent",
            "first_response_after_429":"not logged by historical worker",
            "upstream_calls":0,
            "limitations":["Convenience sample of first workers, not a full pool census.",
                           "Catalog completion is not first successful response.",
                           "Cooldown settings describe client policy, not provider minimum.",
                           "No hidden threshold or fastest rate inferred."]}

def main():
    if os.environ.get("GITHUB_REPOSITORY")!=REPO:
        raise SystemExit("Unexpected repo")
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows=list(pool.map(fetch,JOBS))
    result=summarize(rows)
    dest=Path("rate-evidence");dest.mkdir(exist_ok=True)
    (dest/"historical_summary.json").write_text(json.dumps(result,indent=2,ensure_ascii=False))
    fields=sorted({key for row in rows for key in row})
    with (dest/"historical_workers.csv").open("w",newline="") as out:
        writer=csv.DictWriter(out,fieldnames=fields);writer.writeheader()
        for row in rows:
            writer.writerow({k:json.dumps(v,separators=(",",":")) if isinstance(v,dict) else v for k,v in row.items()})
    # Print only sanitized aggregates. Never raw payloads, log lines or redirect addresses.
    print(json.dumps(result,indent=2,ensure_ascii=False))
    if result["jobs_read"]!=len(JOBS):
        raise SystemExit("Historical fetch incomplete; inspect sanitized artifact.")

if __name__=="__main__":
    main()
