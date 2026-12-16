"""Run only against the disposable local PostgreSQL created by the test workflow."""
import os, uuid, concurrent.futures, json
import psycopg
from psycopg.types.json import Jsonb
DSN=os.environ["FRT_FIXTURE_DSN"]
assert "127.0.0.1" in DSN and "frt_fixture" in DSN
run="1001"
def cmd(phase,op,args=None,run_id=run,attempt=1):
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute("SET ROLE frt_pool_runner")
        return c.execute("SELECT frt_pool_api.command(%s,%s,%s,%s,%s,%s)",
                         (phase,run_id,attempt,"workflow_dispatch",op,Jsonb(args or {}))).fetchone()[0]
def status(phase):
    return cmd(phase,"control",{"action":"status"}) if phase=="crawl" else cmd(phase,"status")
assert cmd("clear","clear")["cleared"]
rows=[{"sid":"store-"+str(i),"weight":i+1} for i in range(120)]
assert cmd("crawl","seed",{"epoch":"fixture","source_sha":"fixture","rows":rows})["inserted"]==120
def crawl_worker(w):
    owner=str(w)+"-"+uuid.uuid4().hex
    claimed=[]
    while True:
        args={"worker":w,"owner":owner,"slots":1,"finished":[],"request_id":uuid.uuid4().hex}
        result=cmd("crawl","exchange",args)
        if not result["claimed"]: break
        item=result["claimed"][0]
        again=cmd("crawl","exchange",args)
        assert again["claimed"][0]["lease_token"]==item["lease_token"]
        finished=[{"task_key":item["task_key"],"token":item["lease_token"]}]
        # One explicit failed lease is returned to the queue and later reclaimed.
        if item["task_key"]=="store-119" and item["retry_count"]==1:
            assert cmd("crawl","control",{"action":"retry","worker":w,"owner":owner,"store_uuid":item["task_key"],"token":item["lease_token"],"reason":"fixture retry"})["released"]==1
            continue
        assert cmd("crawl","exchange",{**args,"slots":0,"request_id":uuid.uuid4().hex,"finished":finished})["finished"]==1
        finalize={"owner":owner,"finished":finished,"artifact_id":w,"batch_name":"fixture-"+str(w)}
        assert cmd("crawl","finalize",finalize)["completed"]==1
        assert cmd("crawl","finalize",finalize)["completed"]==1
        claimed.append(item["task_key"])
    return claimed
with concurrent.futures.ThreadPoolExecutor(max_workers=15) as e:
    got=sum(e.map(crawl_worker,range(1,16)),[])
assert len(got)==len(set(got))==120, got
assert status("crawl")=={"completed":120}
print("FRT_CRAWL_FIXTURE=120 unique, 15 workers, idempotency, retry and finalize passed",flush=True)
assert cmd("db","seed_from_crawl",{"source_run_id":run,"source_attempt":1,"after_id":0})["inserted"]==120
def db_worker(w):
    ids=[]
    while True:
        args={"worker":w,"preferred_artifact":"","request_id":str(uuid.uuid4())}
        res=cmd("db","claim",args)
        if res["claimed"] is None: break
        item=res["claimed"]
        assert cmd("db","claim",args)["claimed"]["lease_token"]==item["lease_token"]
        if item["store_uuid"]=="store-118" and item["retry_count"]==1:
            assert cmd("db","control",{"action":"retry","worker":w,"store_uuid":item["store_uuid"],"token":item["lease_token"],"reason":"fixture retry"})["released"]==1
            continue
        finalize={"worker":w,"artifact":"db-fixture-"+str(w),"rows":[{"store_uuid":item["store_uuid"],"token":item["lease_token"],"sha256":"fixture"}]}
        assert cmd("db","finalize_batch",finalize)["completed"]==1
        assert cmd("db","finalize_batch",finalize)["completed"]==1
        ids.append(item["store_uuid"])
    return ids
with concurrent.futures.ThreadPoolExecutor(max_workers=15) as e:
    got=sum(e.map(db_worker,range(1,16)),[])
assert len(got)==len(set(got))==120
assert status("db")=={"completed":120}
assert len(cmd("db","results",{"after_id":0}))==120
assert cmd("db","status",{"pool_run_id":run,"pool_attempt":1},run_id="1002")=={"completed":120}
print("FRT_DB_FIXTURE=120 unique, 15 workers, idempotency, retry, finalize, resume and results passed",flush=True)
try:
    cmd("clear","clear",attempt=2)
except psycopg.Error: pass
else: raise AssertionError("clear allowed on rerun")
assert status("crawl")=={"completed":120} and status("db")=={"completed":120}
assert cmd("clear","clear",run_id="1002")["cleared"]
assert status("crawl")=={} and status("db")=={}
with psycopg.connect(DSN,autocommit=True) as c:
    c.execute("SET ROLE anon")
    try: c.execute("SELECT frt_pool_api.command('clear','1003',1,'workflow_dispatch','clear','{}')")
    except psycopg.Error: pass
    else: raise AssertionError("anon may dispatch without OIDC")
print("FRT_FIXTURE_RESET_AND_ACCESS=passed",flush=True)
