#!/usr/bin/env python3
"""Offline rate-control contract tests. Artificial quotas; no provider discovery.

Uses exact ASTs of production limiter functions/classes and imports the real
TieredRatePolicy. Virtual clock and response scheduler replace all HTTP I/O.
The numbers below describe only this MOCK, never any live endpoint or quota.
"""
import argparse, ast, collections, contextlib, csv, datetime, email.utils
import heapq, importlib.util, io, itertools, json, math, os, random, resource
import sys, threading, time as real_time, types
from pathlib import Path

def no_network(event, args):
    if event.startswith("socket.") or event.startswith("subprocess.") or event in ("os.system", "os.exec", "os.posix_spawn"):
        raise RuntimeError("Isolation guard: " + event)
sys.addaudithook(no_network)

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "src"
NWORKERS, PRODUCERS, PER_PRODUCER = 15, 8, 30
N = NWORKERS * PRODUCERS * PER_PRODUCER
WINDOW, MOCK_QUOTA = 60., 2100  # Arbitrary, NOT measured/derived from Uber.
SEEDS = [51, 52, 53]
# Shared virtual monotonic clock. No real external service or retries.
CLOCK = types.SimpleNamespace(t=0.)
CLOCK.monotonic = lambda: CLOCK.t
class VirtualDate(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime.datetime.fromtimestamp(1800000000 + CLOCK.t, tz)
def load_real_policy():
    # Only import the pure limiter definitions, so importing menu_core cannot
    # read settings/credentials, instantiate HTTP sessions, or execute crawler.
    p = BASE / "menu_core.py"
    nodes = [x for x in ast.parse(p.read_text()).body if isinstance(x, (ast.ClassDef,ast.FunctionDef))
             and x.name in {"AdaptiveRateLimiter","response_retry_after"}]
    assert {x.name for x in nodes} == {"AdaptiveRateLimiter","response_retry_after"}
    m = types.ModuleType("menu_core")
    m.__dict__.update(time=CLOCK,random=random,threading=threading,json=json,deque=collections.deque,
        datetime=VirtualDate, timezone=datetime.timezone,parsedate_to_datetime=email.utils.parsedate_to_datetime)
    exec(compile(ast.Module(body=nodes,type_ignores=[]),str(p),"exec"),m.__dict__)
    sys.modules["menu_core"] = m
    spec=importlib.util.spec_from_file_location("isolated_actual_policy",BASE/"crawl_rate_policy.py")
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.time=CLOCK
    return m,mod
MENU,POLICY=load_real_policy()

class NullIO(io.TextIOBase):
    def write(self, s): return len(s)
QUIET=NullIO()
class Response:
    def __init__(self, status, app_code=None, headers=None):
        self.status_code=status
        self.document={"status":"failure" if app_code else "success",
                       "data":{"code":app_code} if app_code else {}}
        self.headers=headers or {}
    def status(self):
        # The source class does not parse response body; exercise both real
        # raw_capture/catalog conditions as equivalent HTTP/app detection.
        return self.document["data"].get("code") or self.status_code

class Mock:
    def __init__(self, model, seed):
        self.model=model; self.fixed=collections.Counter(); self.sliding=collections.deque()
        self.until=0.; self.max_fixed=0; self.max_sliding=0; self.sent=0; self.served=0
        self.all=collections.deque(); self.requested=collections.Counter()
        self.penalty=0; self.seed=seed
    def send(self,t,item,attempt):
        self.sent+=1
        w=int(t//WINDOW);self.requested[w]+=1
        self.max_fixed=max(self.max_fixed,self.requested[w])
        self.all.append(t)
        while self.all and self.all[0] <= t-WINDOW:self.all.popleft()
        self.max_sliding=max(self.max_sliding,len(self.all))
        while self.sliding and self.sliding[0]<=t-WINDOW:self.sliding.popleft()
        # Forced synthetic independent event, to test reaction even under
        # compliant admission. It is the SAME task and attempt in every group.
        forced=(item in (731,2521) and attempt==1)
        if self.model=="fixed":
            violation=self.fixed[w]>=MOCK_QUOTA
            reset=(w+1)*WINDOW
        else:
            violation=len(self.sliding)>=MOCK_QUOTA
            reset=self.sliding[0]+WINDOW if violation else t+WINDOW
        blocked=t<self.until
        reject=forced or blocked or violation
        if forced:
            self.until=max(self.until,t+75.);reset=max(reset,self.until)
        elif reject and self.model=="extend":
            self.until=max(self.until,t+75.)
            self.penalty+=1
            reset=max(reset,self.until)
        if reject:
            reset=max(reset,self.until)
            # Header policy is deliberately varied by fixture, not inferred.
            remaining=max(1,math.ceil(reset-t))
            if self.model=="fixed":
                headers={"Retry-After":str(remaining),"Ratelimit-Remaining":"0","Ratelimit-Reset":str(remaining)}
            elif self.model=="sliding":
                headers={"Retry-After":email.utils.format_datetime(VirtualDate.now(datetime.timezone.utc)+datetime.timedelta(seconds=remaining)),
                         "Ratelimit-Remaining":"0","Ratelimit-Reset":str(remaining)}
            elif self.model=="invalid":
                headers={"Retry-After":"bad","Ratelimit-Reset":"unknown","Ratelimit-Remaining":"?"}
            else:
                headers={} # Missing header, extending penalty.
            return Response(429,None,headers) if item%2==0 else Response(200,429,headers)
        self.fixed[w]+=1;self.sliding.append(t);self.served+=1
        return Response(200)

RATES={
    "A_8_6_4.17":(8.,6.,4.17),
    "B_4":(4.,4.,4.),
    "C_3.5":(3.5,3.5,3.5),
    "D_3":(3.,3.,3.),
}

class Legacy:
    """Exact production policy. Scheduler only invokes wait at its due tick."""
    def __init__(self,rates):
        self.l=MENU.AdaptiveRateLimiter()
        self.l.stop_on_access_rejection=True
        cfg=dict(zip(("initial_req_s","fallback_req_s","floor_req_s"),rates))
        cfg.update(cooldown_seconds=0,start_at_legacy=False,restart_on_rate_drop=False)
        self.p=POLICY.TieredRatePolicy(self.l,cfg)
    def due(self):
        l=self.l
        return math.inf if l.access_stopped() else max(l.last_request_time+l.current_interval,l.pause_until)
    def admit(self):
        assert CLOCK.t+1e-9>=self.due()
        # Exact wait would block at an infinitesimal float rounding boundary.
        # event simulator always adds epsilon before invoking it.
        self.p.wait()
        return self.p.local.epoch
    def recv(self,response,epoch,attempt):
        self.p.local.epoch=epoch
        self.p.remember_response(response)
        s=response.status()
        if s in (401,403):
            self.l.reject_access(s)
        elif s==429:
            self.p.trigger_backoff(min(120,15*2**(attempt-1)),
                       "synthetic HTTP" if response.status_code==429 else "synthetic application",
                       retry_after=MENU.response_retry_after(response))
        elif s==200:
            self.p.record_success()

class Guard:
    """Proposed conservative policy: explicit shared scope and known mock quota.
    No automatic speed-up or reset from a success streak. Not production code.
    """
    def __init__(self,rates,scope,cap=False):
        self.rates=rates; self.rate=rates[0]; self.last=0.;self.scope=scope;self.cap=cap
        self.stage=0;self.stopped=False;self.seen=0
    def due(self):
        s=self.scope
        if self.stopped or s["stopped"]:return math.inf
        d=max(self.last+1/self.rate,s["until"])
        if self.cap:d=max(d,s["last"]+WINDOW/(MOCK_QUOTA*.9)) # known mock quota minus reserve
        return d
    def admit(self):
        self.last=CLOCK.t
        if self.cap:self.scope["last"]=CLOCK.t
        return self.scope["episode"]
    def recv(self,r,epoch,attempt,all_workers):
        s=self.scope; status=r.status()
        if status in (401,403):
            s["stopped"]=True
        elif status==429:
            first=epoch==s["episode"]
            if first:
                s["episode"]+=1;s["strikes"]+=1
                for w in all_workers:
                    if w.scope is s:
                        w.stage=min(2,w.stage+1)
                        w.rate=max(.30,min(w.rate*.75,w.rates[w.stage]))
            retry=MENU.response_retry_after(r)
            # Only this MOCK has a documented relative Reset contract.
            try:
                reset=float(r.headers.get("Ratelimit-Reset",""))
                if not math.isfinite(reset) or reset<0:reset=0.
            except ValueError:reset=0.
            wait=max(retry or 0.,reset, min(720.,120.*2**min(s["strikes"]-1,3)))
            new_until=max(s["until"],CLOCK.t+wait)
            s["scheduled"]+=max(0.,new_until-max(CLOCK.t,s["until"]))
            s["until"]=new_until
            # Finite budget; do not keep requesting during persistent refusal.
            if s["strikes"]>=7:s["stopped"]=True
        # 200 does not clear strike count, floor, or deadline.

def scope():
    return dict(until=0.,last=0.,episode=0,strikes=0,stopped=False,scheduled=0.)
def make(policy,rates):
    if policy=="legacy_real":
        with contextlib.redirect_stdout(QUIET):
            return [Legacy(rates) for _ in range(NWORKERS)]
    scopes=[scope()] * NWORKERS if policy=="shared_known_cap" else [scope() for _ in range(NWORKERS)]
    return [Guard(rates,s,policy=="shared_known_cap") for s in scopes]

def run(model,seed,rate_name,policy):
    CLOCK.t=0.; rates=RATES[rate_name]
    clients=make(policy,rates)
    mock=Mock(model,seed)
    rng=random.Random(seed)
    # Same precomputed per-task RTT for all variants, including retries.
    latency=[(.06+.42*rng.random(), .06+.42*rng.random(), .06+.42*rng.random(),
              .06+.42*rng.random(), .06+.42*rng.random()) for _ in range(N)]
    pending=[collections.deque(range(w*PRODUCERS*PER_PRODUCER,
                  (w+1)*PRODUCERS*PER_PRODUCER)) for w in range(NWORKERS)]
    inflight=[0]*NWORKERS;attempts=collections.Counter();done=set();failed=set()
    events=[]; seq=itertools.count(); waits=0.; hits=collections.Counter()
    requirement_until=0.; new_while_blocked=0; peak_inflight=0; inflight_at_limit=0
    violations=collections.Counter(); last_for_worker=[0.]*NWORKERS
    # Requirement for no-header variants is the declared mock fixture's
    # conservative MINIMUM client wait, not a hidden provider deadline.
    def response_wait(resp):
        v=MENU.response_retry_after(resp)
        try:
            r=float(resp.headers.get("Ratelimit-Reset",""))
            if not math.isfinite(r) or r<0:r=0.
        except ValueError:r=0.
        return max(120.,v or 0.,r)
    with contextlib.redirect_stdout(QUIET):
        while len(done)+len(failed)<N:
            candidates=[(c.due(),w) for w,c in enumerate(clients)
                        if pending[w] and inflight[w]<PRODUCERS]
            next_due,w=min(candidates,default=(math.inf,-1))
            next_recv=events[0][0] if events else math.inf
            nxt=min(next_due,next_recv)
            if not math.isfinite(nxt) or nxt>14400.:
                break
            CLOCK.t=max(CLOCK.t,nxt)+1e-8
            # Process a response first if send/receive ties, so no new
            # admission may race after the processed rate-limit response.
            if next_recv<=next_due:
                received,_,w,j,epoch,resp=heapq.heappop(events)
                inflight[w]-=1
                status=resp.status()
                if policy=="legacy_real":clients[w].recv(resp,epoch,attempts[j])
                else:clients[w].recv(resp,epoch,attempts[j],clients)
                if status==200:
                    assert j not in done and j not in failed
                    done.add(j)
                elif status==429:
                    hits["http" if resp.status_code==429 else "application"]+=1
                    inflight_at_limit+=sum(inflight)
                    requirement_until=max(requirement_until,CLOCK.t+response_wait(resp))
                    if attempts[j]<5:pending[w].append(j)
                    else:failed.add(j)
                else:failed.add(j)
            else:
                if CLOCK.t<requirement_until-1e-7:
                    new_while_blocked+=1
                if CLOCK.t>=clients[w].due():
                    j=pending[w].popleft()
                    epoch=clients[w].admit()
                    attempts[j]+=1
                    assert attempts[j]<=5
                    response=mock.send(CLOCK.t,j,attempts[j])
                    inflight[w]+=1
                    peak_inflight=max(peak_inflight,sum(inflight))
                    # Count admission gaps, not sum per-thread wait as wall clock.
                    waits+=max(0.,CLOCK.t-last_for_worker[w]-1/rates[0])
                    last_for_worker[w]=CLOCK.t
                    heapq.heappush(events,(CLOCK.t+latency[j][attempts[j]-1],next(seq),w,j,epoch,response))
        # Fail-closed/unfinished are reported separately; no fabricated success.
        assert len(done.intersection(failed))==0
        assert sum(attempts.values())==mock.sent
        assert len(done)<=N and peak_inflight<=NWORKERS*PRODUCERS
        assert mock.served>=len(done)
        unassigned=N-len(done)-len(failed)
    if policy=="legacy_real":
        cd=sum(max(0.,w.l.cooldown_scheduled_seconds-max(0.,w.l.pause_until-CLOCK.t)) for w in clients)
    else:
        cd=sum(max(0.,w.scope["scheduled"]-max(0.,w.scope["until"]-CLOCK.t)) for w in clients)
    return dict(model=model,seed=seed,rate=rate_name,policy=policy,tasks=N,completed=len(done),
        failed=len(failed),unfinished=unassigned,completion_pct=round(100.*len(done)/N,3),
        fake_wall_seconds=round(CLOCK.t,4),successful_per_second=round(len(done)/max(.001,CLOCK.t),4),
        requests=mock.sent,retries=sum(max(n-1,0) for n in attempts.values()),
        http429=hits["http"],app429=hits["application"],new_after429_before_mock_deadline=new_while_blocked,
        inflight_seen_at_responses=inflight_at_limit,max_req_fixed60=mock.max_fixed,
        max_req_sliding60=mock.max_sliding,extend_events=mock.penalty,
        worker_gap_sum_seconds_not_wall=round(waits,2),cooldown_machine_sum_seconds_not_wall=round(cd,2),peak_inflight=peak_inflight,
        unique_done=len(done),mock_accepted=mock.served)

def tests():
    CLOCK.t=10.
    x=Response(429,headers={"Retry-After":"180"})
    assert MENU.response_retry_after(x)==180.
    x=Response(429,headers={"Retry-After":email.utils.format_datetime(VirtualDate.now(datetime.timezone.utc)+datetime.timedelta(seconds=45))})
    assert MENU.response_retry_after(x)==45.
    for h in ({},{"Retry-After":"not-a-date"}):
        assert MENU.response_retry_after(Response(429,headers=h)) is None
    # Explicit proof that equally long windows can differ around the same
    # boundary, using ONLY artificial server state.
    fixed,sliding=Mock("fixed",0),Mock("sliding",0)
    for n in range(MOCK_QUOTA):
        assert fixed.send(59.,10000+n,1).status()==200
        assert sliding.send(59.,10000+n,1).status()==200
    assert fixed.send(60.01,50000,1).status()==200
    assert sliding.send(60.01,50000,1).status()==429
    assert sliding.send(119.01,50001,1).status()==200
    # Extending penalty mock: 429 during penalty prolongs expiry, not a
    # simple 60s reset. In-flight sends are simulated, never made to network.
    extend=Mock("extend",0)
    assert extend.send(1.,731,1).status()==429 and extend.until==76.
    assert extend.send(2.,50002,1).status()==429 and extend.until==77.
    # Direct real policy test: two-stage zero pause and floor 120.
    a=make("legacy_real",RATES["A_8_6_4.17"])[0]
    for stage in (1,2,2):
        CLOCK.t=max(CLOCK.t,a.due())+.0001
        e=a.admit()
        with contextlib.redirect_stdout(QUIET):a.recv(Response(200,429),e,1)
        assert a.p.stage==stage
    assert a.l.pause_until>=CLOCK.t+120
    # Guard recognizes HTTP and application 429; same-scope pending send blocked,
    # in-flight responses may extend the deadline. No 40-success reset.
    for response in (Response(429,headers={"Retry-After":"180"}),
                     Response(200,429,{"Ratelimit-Reset":"200"}),Response(200,429,{}),
                     Response(429,headers={"Retry-After":"bad"})):
        CLOCK.t=1.
        gs=make("shared_known_cap",RATES["B_4"])
        e=gs[0].admit()
        gs[0].recv(response,e,1,gs)
        before=gs[0].scope["until"]; rate=gs[1].rate
        assert gs[1].due()>=before and before>=121.
        if response.headers.get("Retry-After")=="180":assert before>=181.
        if response.headers.get("Ratelimit-Reset")=="200":assert before>=201.
        for i in range(40):gs[1].recv(Response(200),e,1,gs)
        assert gs[0].scope["strikes"]==1 and gs[1].rate==rate
        gs[1].recv(response,e,1,gs)
        assert gs[0].scope["strikes"]==1 and gs[0].scope["until"]>=before
    for code in (401,403):
        for typ in (Response(code),Response(200,code)):
            gs=make("shared_known_cap",RATES["A_8_6_4.17"])
            gs[0].recv(typ,0,1,gs)
            assert all(math.isinf(g.due()) for g in gs)
            a=make("legacy_real",RATES["A_8_6_4.17"])[0]
            a.recv(typ,0,1)
            assert math.isinf(a.due())
    # No-socket guard itself is verified without initiating contact.
    try:sys.audit("socket.connect",None,None)
    except RuntimeError:pass
    else:raise AssertionError("network guard not enforced")

def main():
    p=argparse.ArgumentParser();p.add_argument("--output",type=Path,required=True)
    p.add_argument("--only-tests",action="store_true");args=p.parse_args()
    tests()
    print("OFFLINE_CONTRACT_TESTS=PASS")
    if args.only_tests:return
    start=real_time.monotonic()
    rows=[]
    for model in ("fixed","sliding","extend","invalid"):
        for rate in RATES:
            for policy in ("legacy_real","local_backoff_only","shared_known_cap"):
                for seed in SEEDS:
                    r=run(model,seed,rate,policy); rows.append(r)
                    print("MOCK_RESULT="+json.dumps(r,sort_keys=True),flush=True)
    assert len(rows)==4*4*3*3
    strict=[r for r in rows if r["policy"]=="shared_known_cap"]
    assert all(r["new_after429_before_mock_deadline"]==0 for r in strict), "Shared control deadline violation"
    assert all(r["completed"]==r["tasks"] and r["unique_done"]==r["tasks"] for r in strict), "Strict control data parity failure"
    assert all(r["max_req_sliding60"]<=MOCK_QUOTA and r["max_req_fixed60"]<=MOCK_QUOTA for r in strict)
    output=args.output;output.mkdir(parents=True,exist_ok=True)
    with (output/"results.csv").open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    meta={"scenario_rows":len(rows),"seed_count":len(SEEDS),"fake_workers":NWORKERS,
        "fake_producers_per_worker":PRODUCERS,"tasks_per_case":N,"invented_mock_quota_per60":MOCK_QUOTA,
        "suite_real_seconds":round(real_time.monotonic()-start,3),
        "suite_peak_rss_kib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "strict_capacity_and_integrity":"PASS","real_provider_access":"NONE; Python audit guard",
        "baseline":"actual AST menu_core.AdaptiveRateLimiter/response_retry_after + actual src/crawl_rate_policy.TieredRatePolicy; simulated admission and HTTP/app429 detection"}
    (output/"meta.json").write_text(json.dumps(meta,ensure_ascii=False,indent=2)+"\n")
    groups={}
    for r in rows:groups.setdefault((r["model"],r["rate"],r["policy"]),[]).append(r)
    lines=["# Synthetic 429 benchmark","", "**No live provider calls, no inference about provider quotas.** All times are virtual.","",
        "| Model | Rate | Policy | completed avg | virtual seconds avg | valid/s avg | 429 avg | cooldown machine sum (not wall) avg | retries avg | post-429 admissions avg |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for (m,a,pol),rs in groups.items():
        avg=lambda k:sum(r[k] for r in rs)/len(rs)
        hit=avg("http429")+avg("app429")
        lines.append(f"| {m} | {a} | {pol} | {avg('completion_pct'):.1f}% | {avg('fake_wall_seconds'):.1f} | {avg('successful_per_second'):.2f} | {hit:.1f} | {avg('cooldown_machine_sum_seconds_not_wall'):.1f} | {avg('retries'):.1f} | {avg('new_after429_before_mock_deadline'):.1f} |")
    lines+=["","All identical seeds and work IDs; duplicate or unfinished results are not counted as completion.",
            "The mock quota is arbitrary and known ONLY to the synthetic shared controller.",
            "Local-only and legacy comparisons show violations of this artificial shared scope.",
            "The deadline metric uses a conservative 120s fallback (or a longer documented mock header).",
            "Cooldown machine sum and worker-gap sum are across machines; neither is elapsed wall time.",
            "Peak RSS measures the real Python event simulator, not production crawler RAM.",
            "No secrets read and no network clients used; no repository/deploy/State mutation.", "",
            "Metadata:",'~~~json',json.dumps(meta,indent=2), '~~~']
    (output/"summary.md").write_text("\n".join(lines)+"\n")
    print("MOCK_BENCHMARK_COMPLETE="+json.dumps(meta),flush=True)

if __name__=="__main__":main()
