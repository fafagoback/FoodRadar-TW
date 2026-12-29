import sys,threading,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"src"))
from menu_core import AdaptiveRateLimiter
from crawl_rate_policy import install

CFG={"initial_req_s":11,"fallback_req_s":8,"cooldown_seconds":75}

class TieredRateTests(unittest.TestCase):
    def setup_policy(self,config=None,**kwargs):
        l=AdaptiveRateLimiter()
        p=install(l,config or CFG,**kwargs)
        return l,p
    def test_rate_stages_cooldown_and_no_recovery(self):
        l,p=self.setup_policy()
        self.assertAlmostEqual(l.current_interval,1/11)
        with patch("crawl_rate_policy.time.monotonic",return_value=100):
            p.local.epoch=0
            l.trigger_backoff(15)
            self.assertEqual(p.stage,1)
            self.assertEqual(l.current_interval,1/8)
            self.assertEqual(l.pause_until,175)
        with patch("crawl_rate_policy.time.monotonic",return_value=101):
            p.local.epoch=0
            l.trigger_backoff(15,retry_after=120)
            self.assertEqual(p.stage,1)
            self.assertEqual(l.pause_until,221)
        with patch("crawl_rate_policy.time.monotonic",return_value=222):
            p.local.epoch=1
            l.trigger_backoff(15)
            self.assertEqual(p.stage,2)
            self.assertEqual((l.min_interval,l.max_interval),(.18,.30))
            self.assertEqual(l.pause_until,297)
        for _ in range(1000):l.record_success()
        self.assertEqual(l.current_interval,.18)
    def test_eight_concurrent_old_responses_one_stage(self):
        l,p=self.setup_policy()
        barrier=threading.Barrier(8)
        def worker():
            p.local.epoch=0
            barrier.wait()
            l.trigger_backoff(15)
        threads=[threading.Thread(target=worker) for _ in range(8)]
        for t in threads:t.start()
        for t in threads:t.join()
        self.assertEqual(p.stage,1)
        self.assertEqual(l.throttle_events,8)
    def test_replacement_inherits_and_does_not_reset(self):
        l,p=self.setup_policy(inherited={"stage":1,"remaining_seconds":150},replacement=True)
        self.assertEqual(l.current_interval,.125)
        self.assertGreater(l.cooldown_remaining(),149)
        l,p=self.setup_policy(replacement=True)
        self.assertEqual(p.stage,2)
        self.assertEqual(l.cooldown_remaining(),0)
        l,p=self.setup_policy(inherited={"stage":2,"blocked":True},replacement=True)
        self.assertTrue(l.access_stopped())
        with self.assertRaises(RuntimeError):l.wait()
    def test_equal_initial_rate_skips_duplicate_stage(self):
        l,p=self.setup_policy(config={**CFG,"initial_req_s":8})
        self.assertEqual(p.stage,1)
        self.assertEqual(l.current_interval,.125)
        l.trigger_backoff(15)
        self.assertEqual(p.stage,2)
        self.assertEqual(l.current_interval,.18)
    def test_replacement_only_waits_remaining_cooldown(self):
        l,p=self.setup_policy(inherited={"stage":1,"remaining_seconds":5},replacement=True)
        self.assertGreater(l.cooldown_remaining(),4)
        self.assertLessEqual(l.cooldown_remaining(),5)
    def test_persistent_final_stage_stops(self):
        l,p=self.setup_policy(inherited={"stage":2})
        for epoch in range(3):
            p.local.epoch=epoch
            l.trigger_backoff(15)
        self.assertTrue(l.access_stopped())
        self.assertEqual(p.stage,2)
    def test_retry_after_response_hook(self):
        l,p=self.setup_policy()
        class Response:headers={"Retry-After":"180"}
        with patch("crawl_rate_policy.time.monotonic",return_value=100):
            p.remember_response(Response())
            l.trigger_backoff(15)
            self.assertEqual(l.pause_until,280)
    def test_recycle_preserves_cooldown_and_stops_admission(self):
        states=[]
        cfg={**CFG,"restart_on_rate_drop":True,"start_at_legacy":True}
        l,p=self.setup_policy(config=cfg,publish=states.append)
        self.assertEqual(p.stage,2)
        l.wait()
        l.trigger_backoff(15,retry_after=180)
        self.assertTrue(p.should_recycle())
        self.assertTrue(l.access_stopped())
        self.assertFalse(p.state()["blocked"])
        self.assertGreater(states[-1]["remaining_seconds"],179)
        with self.assertRaises(RuntimeError):l.wait()
        successor,q=self.setup_policy(config=cfg,publish=states.append,inherited=p.state(),replacement=True)
        self.assertFalse(q.should_recycle())
        self.assertFalse(successor.access_stopped())
        self.assertGreater(successor.cooldown_remaining(),179)
        self.assertEqual(successor.current_interval,.65)
        self.assertEqual(q.legacy_throttles,1)

    def test_hard_stop_never_requests_recycle(self):
        cfg={**CFG,"restart_on_rate_drop":True,"start_at_legacy":True}
        l,p=self.setup_policy(config=cfg,publish=lambda state:None,
                              inherited={"stage":2,"legacy_throttles":2,"interval_seconds":1.04})
        l.trigger_backoff(15)
        self.assertTrue(p.state()["blocked"])
        self.assertFalse(p.should_recycle())

    def test_other_limiter_unchanged(self):
        l,p=self.setup_policy()
        original=AdaptiveRateLimiter()
        self.assertEqual(original.min_interval,.18)
        self.assertEqual(original.max_interval,.30)

    def test_registry_isolates_and_inherits_logical_slot_state(self):
        from runner_pool.replacement import Registry,physical_id
        from runner_pool.storage import Pool
        import tempfile,uuid
        with tempfile.TemporaryDirectory() as tmp:
            pool=Pool(Path(tmp)/"pool.sqlite","123",1,"crawl")
            try:
                pool.dispatch(0,"seed","seed",{"rows":[{"sid":"a"}],"epoch":"e","source_sha":"s"})
                r=Registry(pool)
                def call(peer,op,args):
                    return r.dispatch(peer,uuid.uuid4().hex,op,args)
                def admit(slot,gen):
                    peer=physical_id(slot,gen)
                    proofs=[call(peer,"slot_probe",{"nonce":uuid.uuid4().hex})["proof"] for _ in range(3)]
                    call(peer,"slot_confirm",{"proofs":proofs,"rtt_ms":1})
                    return peer
                one=admit(1,1)
                two=admit(2,1)
                self.assertEqual(call(one,"crawl_rate_state",{}),{})
                sample={"stage":1,"interval_seconds":.125,"remaining_seconds":120,
                        "legacy_throttles":0,"blocked":False}
                call(one,"crawl_rate_state",{"state":sample})
                self.assertEqual(call(two,"crawl_rate_state",{}),{})
                r.retire(1,1,"hardware failure")
                replacement=admit(1,2)
                inherited=call(replacement,"crawl_rate_state",{})
                self.assertEqual(inherited["stage"],1)
                self.assertGreater(inherited["remaining_seconds"],119)
                with self.assertRaises(ValueError):
                    call(one,"crawl_rate_state",{"state":sample})
                call(replacement,"crawl_rate_state",{"state":{**sample,"stage":2,"interval_seconds":.18,"blocked":True}})
                r.retire(1,2,"completed with access stop")
                third=admit(1,3)
                self.assertTrue(call(third,"crawl_rate_state",{})["blocked"])
                self.assertEqual(call(two,"crawl_rate_state",{}),{})
                fresh=Registry(pool)
                self.assertTrue(fresh.rate_states[1]["blocked"])
                self.assertGreater(fresh.rate_states[1]["until"]-__import__("time").monotonic(),119)
                self.assertNotIn(2,fresh.rate_states)
            finally:
                pool.db.close()

    def test_queued_waiter_obeys_new_stage_and_cooldown(self):
        import time
        l,p=self.setup_policy()
        l.wait()
        started=threading.Event()
        done=threading.Event()
        def waiter():
            started.set()
            l.wait()
            done.set()
        t=threading.Thread(target=waiter,daemon=True)
        t.start()
        self.assertTrue(started.wait(1))
        l.trigger_backoff(15)
        self.assertFalse(done.wait(.15))
        with l.condition:
            l.pause_until=time.monotonic()+.06
            l.condition.notify_all()
        self.assertFalse(done.wait(.025))
        self.assertTrue(done.wait(1))
        t.join(1)
        self.assertEqual(p.stage,1)

    def test_fixed_floor_rate_transitions_and_replacement(self):
        cfg={"initial_req_s":8,"fallback_req_s":6,"floor_req_s":4.17,
             "cooldown_seconds":0,"restart_on_rate_drop":True}
        states=[]
        l,p=self.setup_policy(config=cfg,publish=states.append)
        self.assertAlmostEqual(l.current_interval,1/8)
        l.trigger_backoff(15)
        self.assertEqual(p.stage,1)
        self.assertAlmostEqual(l.current_interval,1/6)
        self.assertEqual(l.cooldown_remaining(),0)
        self.assertTrue(p.should_recycle())
        l,p=self.setup_policy(config=cfg,publish=states.append,inherited=p.state(),replacement=True)
        self.assertAlmostEqual(l.current_interval,1/6)
        l.trigger_backoff(15)
        self.assertEqual(p.stage,2)
        self.assertAlmostEqual(l.current_interval,1/4.17)
        self.assertEqual(l.cooldown_remaining(),0)
        for _ in range(4):
            l,p=self.setup_policy(config=cfg,publish=states.append,inherited=p.state(),replacement=True)
            l.trigger_backoff(15)
            self.assertAlmostEqual(l.current_interval,1/4.17)
            self.assertTrue(p.should_recycle())
            self.assertFalse(p.state()["blocked"])
        self.assertEqual(l.snapshot()["target_req_s"],4.17)

    def test_fixed_floor_respects_server_retry_after(self):
        cfg={"initial_req_s":8,"fallback_req_s":6,"floor_req_s":4.17,
             "cooldown_seconds":0,"restart_on_rate_drop":True}
        l,p=self.setup_policy(config=cfg,publish=lambda state:None)
        l.trigger_backoff(15,retry_after=90)
        self.assertGreater(l.cooldown_remaining(),89)
        l,p=self.setup_policy(config=cfg,publish=lambda state:None,inherited=p.state(),replacement=True)
        self.assertGreater(l.cooldown_remaining(),89)
        self.assertAlmostEqual(l.current_interval,1/6)

    def test_catalog_lane_isolates_app_429_and_enforces_catalog_cap(self):
        cfg={"initial_req_s":8,"fallback_req_s":6,"floor_req_s":4.17,
             "cooldown_seconds":5,"http_429_cooldown_seconds":30,
             "catalog_max_req_s":3.5,"catalog_cooldown_seconds":180}
        l,p=self.setup_policy(config=cfg)
        self.assertAlmostEqual(l.catalog_min_interval,1/3.5)
        self.assertEqual(l.snapshot()["catalog_target_req_s"],3.5)
        with patch("crawl_rate_policy.time.monotonic",return_value=100):
            l.trigger_backoff(180,"Catalog application 429",endpoint="catalog")
            self.assertEqual(p.stage,0)
            self.assertEqual(l.pause_until,0.0)
            self.assertEqual(l.catalog_pause_until,280.0)
            self.assertEqual(l.catalog_throttle_events,1)
            self.assertFalse(p.should_recycle())

    def test_edge_http_429_enforces_global_cooldown_and_ignores_zero_retry_after(self):
        from menu_core import response_retry_after
        class ZeroHeader: headers={"Retry-After":"0"}
        self.assertIsNone(response_retry_after(ZeroHeader()))
        cfg={"initial_req_s":8,"fallback_req_s":6,"floor_req_s":4.17,
             "cooldown_seconds":5,"http_429_cooldown_seconds":30,
             "catalog_max_req_s":3.5,"catalog_cooldown_seconds":180}
        l,p=self.setup_policy(config=cfg)
        with patch("crawl_rate_policy.time.monotonic",return_value=100):
            p.local.epoch=0
            l.trigger_backoff(30,"Store HTTP 429",endpoint="store")
            self.assertEqual(p.stage,1)
            self.assertEqual(l.pause_until,130.0)

    def test_catalog_http_429_isolated_and_floor_store_app_429_stays_short(self):
        cfg={"initial_req_s":8,"fallback_req_s":6,"floor_req_s":4.17,
             "cooldown_seconds":5,"http_429_cooldown_seconds":30,
             "catalog_max_req_s":3.5,"catalog_cooldown_seconds":180}
        l,p=self.setup_policy(config=cfg)
        l.success_streak=12
        with patch("crawl_rate_policy.time.monotonic",return_value=100):
            l.trigger_backoff(180,"Catalog HTTP 429",endpoint="catalog")
            self.assertEqual(p.stage,0)
            self.assertEqual(l.pause_until,0.0)
            self.assertEqual(l.catalog_pause_until,280.0)
            self.assertEqual(l.success_streak,12)
            self.assertEqual(l.throttle_events,0)
            # Reach stage 2 (floor) and verify Store application 429 keeps 5s cooldown instead of 120s
            p.stage=2
            p.epoch=2
            p.local.epoch=2
            l.trigger_backoff(5,"Store application 429",endpoint="store")
            self.assertEqual(l.pause_until,105.0)

    def test_nat_replacement_with_empty_coordinator_state_stays_stage_zero(self):
        cfg={"initial_req_s":10,"fallback_req_s":6,"floor_req_s":4.17,
             "cooldown_seconds":5,"http_429_cooldown_seconds":30,
             "catalog_max_req_s":3.5,"catalog_cooldown_seconds":180}
        # Coordinator queried and has no 429 record (e.g. gen 1 exited during NAT precheck)
        l,p=self.setup_policy(config=cfg,inherited={},replacement=True,inherited_known=True)
        self.assertEqual(p.stage,0)
        self.assertAlmostEqual(l.current_interval,1/10)
        # Coordinator queried and HAS a 429 record -> must inherit stage and cooldown
        l2,p2=self.setup_policy(config=cfg,inherited={"stage":1,"remaining_seconds":25},replacement=True,inherited_known=True)
        self.assertEqual(p2.stage,1)
        self.assertAlmostEqual(l2.current_interval,1/6)
        self.assertGreater(l2.cooldown_remaining(),24)
        # Coordinator NOT queried (inherited_known=False) -> fail closed to floor stage=2
        l3,p3=self.setup_policy(config=cfg,inherited=None,replacement=True,inherited_known=False)
        self.assertEqual(p3.stage,2)
        self.assertAlmostEqual(l3.current_interval,1/4.17)

    def test_catalog_and_store_lanes_decoupled_with_catalog_fifo(self):
        import time
        cfg={"initial_req_s":10,"fallback_req_s":6,"floor_req_s":4.17,
             "cooldown_seconds":5,"http_429_cooldown_seconds":30,
             "catalog_max_req_s":20,"catalog_cooldown_seconds":180}
        l,p=self.setup_policy(config=cfg)
        # Store wait updates last_request_time, NOT catalog_last_request_time
        l.wait(endpoint="store")
        store_ts=l.last_request_time
        self.assertGreater(store_ts,0.0)
        self.assertEqual(l.catalog_last_request_time,0.0)
        # Catalog wait does NOT wait on store's last_request_time and does NOT overwrite it
        t0=time.monotonic()
        l.wait(endpoint="catalog")
        self.assertLess(time.monotonic()-t0,0.05)
        self.assertEqual(l.last_request_time,store_ts)
        self.assertGreater(l.catalog_last_request_time,0.0)
        # Catalog FIFO ordering under contention
        order=[]
        ready=[threading.Event(),threading.Event()]
        def cat_waiter(idx):
            ready[idx].set()
            l.wait(endpoint="catalog")
            order.append(idx)
        t1=threading.Thread(target=cat_waiter,args=(0,))
        t2=threading.Thread(target=cat_waiter,args=(1,))
        t1.start()
        self.assertTrue(ready[0].wait(1))
        time.sleep(0.01)
        t2.start()
        self.assertTrue(ready[1].wait(1))
        t1.join(2)
        t2.join(2)
        self.assertEqual(order,[0,1])

    def test_catalog_429_triggers_ip_recycle_within_generation_budget(self):
        cfg={"initial_req_s":12,"fallback_req_s":8,"floor_req_s":6,
             "cooldown_seconds":5,"http_429_cooldown_seconds":30,
             "catalog_max_req_s":4.0,"catalog_cooldown_seconds":180,
             "catalog_recycle_on_429":True,"catalog_recycle_max_generation":12}
        # Generation 1 -> recycles to get a fresh IP without dropping store stage or pausing store
        l,p=self.setup_policy(config=cfg,publish=lambda state:None,generation=1)
        with patch("crawl_rate_policy.time.monotonic",return_value=100):
            l.trigger_backoff(180,"Catalog application 429",endpoint="catalog")
            self.assertTrue(p.should_recycle())
            self.assertTrue(l.access_stopped())
            self.assertEqual(p.stage,0)
            self.assertEqual(p.state()["remaining_seconds"],0.0)
            self.assertEqual(l.catalog_throttle_events,1)
        # Generation 12 (at budget cap) -> falls back to waiting 180s in place
        l2,p2=self.setup_policy(config=cfg,publish=lambda state:None,generation=12)
        with patch("crawl_rate_policy.time.monotonic",return_value=100):
            l2.trigger_backoff(180,"Catalog application 429",endpoint="catalog")
            self.assertFalse(p2.should_recycle())
            self.assertFalse(l2.access_stopped())
            self.assertEqual(l2.catalog_pause_until,280.0)

    def test_catalog_rates_ladder_steps_down_publishes_and_inherits_across_recycle(self):
        cfg={"initial_req_s":12,"fallback_req_s":8,"floor_req_s":6,
             "cooldown_seconds":5,"http_429_cooldown_seconds":30,
             "catalog_rates":[10.0,7.5,5.5,4.5,4.0],"catalog_cooldown_seconds":180,
             "catalog_recycle_on_429":True,"catalog_recycle_max_generation":12}
        published=[]
        l,p=self.setup_policy(config=cfg,publish=lambda state:published.append(dict(state)),generation=1)
        self.assertEqual(p.catalog_stage,0)
        self.assertAlmostEqual(l.catalog_min_interval,1/10.0)
        self.assertEqual(l.snapshot()["catalog_target_req_s"],10.0)
        self.assertEqual(l.snapshot()["catalog_rate_stage"],1)
        with patch("crawl_rate_policy.time.monotonic",return_value=100):
            p.local.catalog_epoch=0
            # Two concurrent 429s from the same catalog_epoch only step down once (0 -> 1)
            l.trigger_backoff(180,"Catalog application 429",endpoint="catalog")
            l.trigger_backoff(180,"Catalog HTTP 429",endpoint="catalog")
            self.assertEqual(p.catalog_stage,1)
            self.assertAlmostEqual(l.catalog_min_interval,1/7.5)
            self.assertEqual(l.snapshot()["catalog_target_req_s"],7.5)
            self.assertEqual(l.snapshot()["catalog_rate_stage"],2)
            self.assertTrue(p.should_recycle())
            self.assertEqual(p.stage,0)
            self.assertEqual(published[-1]["catalog_stage"],1)
        # Replacement gen 2 inherits catalog_stage=1 on a fresh IP (no catalog cooldown inherited)
        l2,p2=self.setup_policy(config=cfg,inherited=published[-1],replacement=True,
                                inherited_known=True,publish=lambda state:published.append(dict(state)),generation=2)
        self.assertEqual(p2.catalog_stage,1)
        self.assertAlmostEqual(l2.catalog_min_interval,1/7.5)
        self.assertEqual(l2.catalog_pause_until,0.0)
        self.assertEqual(p2.stage,0)
        # Step all the way down to floor (4.0) and verify it clamps at floor
        with patch("crawl_rate_policy.time.monotonic",return_value=200):
            for expected_stage,expected_rate in ((2,5.5),(3,4.5),(4,4.0),(4,4.0)):
                p2.local.catalog_epoch=p2.catalog_epoch
                l2.trigger_backoff(180,"Catalog application 429",endpoint="catalog")
                self.assertEqual(p2.catalog_stage,expected_stage)
                self.assertEqual(l2.snapshot()["catalog_target_req_s"],expected_rate)
        # NAT replacement with empty coordinator state stays at catalog_stage=0 (10.0)
        l3,p3=self.setup_policy(config=cfg,inherited={},replacement=True,inherited_known=True,generation=2)
        self.assertEqual(p3.catalog_stage,0)
        self.assertEqual(l3.snapshot()["catalog_target_req_s"],10.0)
        # Unknown replacement fails closed to floor (4.0)
        l4,p4=self.setup_policy(config=cfg,inherited=None,replacement=True,inherited_known=False,generation=2)
        self.assertEqual(p4.catalog_stage,4)
        self.assertEqual(l4.snapshot()["catalog_target_req_s"],4.0)
        # Invalid catalog_rates rejected
        with self.assertRaises(ValueError):
            self.setup_policy(config={**cfg,"catalog_rates":[4.0,6.0]})
        with self.assertRaises(ValueError):
            self.setup_policy(config={**cfg,"catalog_rates":[]})

    def test_coordinator_registry_persists_catalog_stage_across_replacement(self):
        from runner_pool.replacement import Registry,physical_id
        from runner_pool.storage import Pool
        import tempfile,uuid
        with tempfile.TemporaryDirectory() as tmp:
            pool=Pool(Path(tmp)/"pool.sqlite","123",1,"crawl")
            try:
                pool.dispatch(0,"seed","seed",{"rows":[{"sid":"a"}],"epoch":"e","source_sha":"s"})
                r=Registry(pool)
                def call(reg,peer,op,args):
                    return reg.dispatch(peer,uuid.uuid4().hex,op,args)
                def admit(reg,slot,gen):
                    peer=physical_id(slot,gen)
                    proofs=[call(reg,peer,"slot_probe",{"nonce":uuid.uuid4().hex})["proof"] for _ in range(3)]
                    call(reg,peer,"slot_confirm",{"proofs":proofs,"rtt_ms":1})
                    return peer
                one=admit(r,1,1)
                self.assertEqual(call(r,one,"crawl_rate_state",{}),{})
                call(r,one,"crawl_rate_state",{"state":{"stage":0,"interval_seconds":1/12,"remaining_seconds":0.0,
                                                        "legacy_throttles":0,"blocked":False,"catalog_stage":2}})
                r.retire(1,1,"catalog 429 recycle")
                # Reload registry from SQLite to simulate coordinator handoff
                r2=Registry(pool)
                two=admit(r2,1,2)
                inherited=call(r2,two,"crawl_rate_state",{})
                self.assertEqual(inherited["catalog_stage"],2)
                self.assertEqual(inherited["stage"],0)
            finally:
                pool.db.close()

if __name__=="__main__":unittest.main()
