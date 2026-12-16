"""Read-only dual catalog planning; no live writes or network."""
import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"sql-serving"))
from rotation import choose_target,capacity_preflight,validate_route,publication_target,require_candidate,switch_verified,retirement_plan,require_retirement_rpcs
from preflight_candidate import preflight_candidate_batch
from unittest.mock import patch
from urllib.error import HTTPError
from io import BytesIO
def settings():
    return {"route_endpoint":"https://db1.supabase.co/rest/v1/rpc/frt_catalog_route_rpc","projects":{ref:{"read_endpoint":f"https://{ref}.supabase.co/rest/v1/rpc/frt_catalog_read_rpc","publish_endpoint":f"https://{ref}.supabase.co/rest/v1/rpc/frt_catalog_publish_rpc","publishable_key":"fixture-"+ref} for ref in ("db1","db2")}}
def route(ref):
    return {"project_ref":ref,"mode":"dual-v1","batch":"20261205183000","generation":"20261205183000_"+"a"*16,"sha256":"a"*64,"reader_format":"native-indexed-v2"}
class RotationTests(unittest.TestCase):
    def test_alternates(self):
        self.assertEqual(choose_target(route("db1"),settings()),"db2")
        self.assertEqual(choose_target(route("db2"),settings()),"db1")
    def test_staging_is_not_route(self):
        with self.assertRaises(ValueError):validate_route(dict(route("db1"),mode="staging"),settings())
        with self.assertRaises(ValueError):validate_route(dict(route("db1"),generation="bad"),settings())
    def test_capacity_and_retirement(self):
        capacity={"db2":{"project_database_bytes":191000000,"replaceable_partition_bytes":0,"active_generation":None}}
        self.assertEqual(capacity_preflight(route("db1"),settings(),capacity,219000000)["project_database_peak_bytes"],410000000)
        capacity["db2"]["project_database_bytes"]=442000000
        with self.assertRaisesRegex(ValueError,"capacity exceeded"):capacity_preflight(route("db1"),settings(),capacity,219000000)
        capacity["db2"]["active_generation"]="old"
        with self.assertRaisesRegex(ValueError,"unretired"):capacity_preflight(route("db1"),settings(),capacity,219000000)
    def test_retry_same_generation_does_not_flip_again(self):
        r=route("db1")
        self.assertEqual(publication_target(r,settings(),r["generation"],r["sha256"]),"db1")
        gen="20261206183000_"+"b"*16
        self.assertEqual(publication_target(r,settings(),gen,"b"*64),"db2")
        rebuilt=r["batch"]+"_"+"c"*16
        self.assertEqual(publication_target(r,settings(),rebuilt,"c"*64),"db2")
        self.assertEqual(retirement_plan(r,settings(),{"data":dict(r,generation=rebuilt,sha256="c"*64)})["old_generation"],rebuilt)
        self.assertEqual(require_candidate(r,settings(),gen,"b"*64,{"active_generation":gen}),"db2")
        with self.assertRaisesRegex(ValueError,"unretired"):
            require_candidate(r,settings(),gen,"b"*64,{"active_generation":"other"})
        with self.assertRaisesRegex(ValueError,"older"):
            publication_target(r,settings(),"20261204183000_"+"b"*16,"b"*64)

    def test_preflight_rejects_protected_old_target_but_not_same_batch_retry(self):
        cfg=dict(settings(),enabled=True)
        live=route("db2")
        old=dict(route("db1"),batch="20261203000000",generation="20261203000000_"+"a"*16)
        with patch("preflight_candidate.read_route",return_value=live),patch("preflight_candidate.read_replica",return_value={"data":old}) as read:
            with self.assertRaisesRegex(ValueError,"unretired generation"):
                preflight_candidate_batch("20261207075743",cfg)
            read.assert_called_once_with("db1",cfg)
            self.assertEqual(preflight_candidate_batch(live["batch"],cfg)["status"],"defer_exact_retry_check")
            self.assertEqual(read.call_count,1)
            with self.assertRaisesRegex(ValueError,"older publication"):
                preflight_candidate_batch("20261201000000",cfg)
        with patch("preflight_candidate.read_route",return_value=live),patch("preflight_candidate.read_replica",return_value={"error":"catalog_not_ready"}):
            self.assertEqual(preflight_candidate_batch("20261207075743",cfg)["status"],"no_visible_active_catalog")
        new=dict(route("db1"),batch="20261207075743",generation="20261207075743_"+"a"*16)
        with patch("preflight_candidate.read_route",return_value=live),patch("preflight_candidate.read_replica",return_value={"data":new}):
            self.assertEqual(preflight_candidate_batch("20261207075743",cfg)["status"],"defer_exact_retry_check")
            with self.assertRaisesRegex(ValueError,"unretired"):
                require_candidate(live,cfg,"20261207075743_"+"b"*16,"b"*64,{"active_generation":new["generation"]})

    def test_preflight_transport_error_leaves_authoritative_checks_in_place(self):
        cfg=dict(settings(),enabled=True)
        with patch("preflight_candidate.read_route",side_effect=TimeoutError("fixture")):
            self.assertEqual(preflight_candidate_batch("20261207075743",cfg)["status"],"defer_unavailable_check")
        with patch("preflight_candidate.read_route",side_effect=AssertionError("rotation disabled")):
            self.assertEqual(preflight_candidate_batch("20261207075743",dict(cfg,enabled=False))["status"],"disabled")

    def test_switch_immediate_without_extra_reads(self):
        r=route("db1")
        gen="20261206183000_"+"b"*16
        new=dict(route("db2"),generation=gen,batch=gen[:14],sha256="b"*64)
        with patch("rotation.verify_replica",side_effect=AssertionError("no extra validation")),patch("rotation.read_route",side_effect=AssertionError("no recheck")),patch("rotation.read_json",return_value=new) as send:
            self.assertEqual(switch_verified(r,settings(),"db2",gen,"b"*64,"fixture"),new)
            self.assertEqual(send.call_count,1)

    def test_lost_switch_reply_is_idempotent(self):
        r=route("db1")
        gen="20261206183000_"+"b"*16
        newer=dict(route("db2"),generation=gen,batch=gen[:14],sha256="b"*64)
        with patch("rotation.read_json",return_value=newer) as send:
            self.assertEqual(switch_verified(r,settings(),"db2",gen,"b"*64,"fixture"),newer)
            self.assertEqual(send.call_count,1)

    def test_retirement_targets_only_verified_inactive_generation(self):
        r=route("db2")
        old=dict(route("db1"),batch="20261205063000",generation="20261205063000_"+"c"*16,sha256="c"*64)
        plan=retirement_plan(r,settings(),{"data":old})
        self.assertEqual(plan["project_ref"],"db1")
        self.assertEqual(plan["old_generation"],old["generation"])
        self.assertIsNone(retirement_plan(r,settings(),{"error":"catalog_not_ready"}))
        with self.assertRaisesRegex(ValueError,"older verified"):
            retirement_plan(r,settings(),{"data":r})
        with self.assertRaisesRegex(ValueError,"not active"):
            retirement_plan(dict(r,mode="legacy"),settings(),{"data":old})

    def test_verified_switch_alternates_in_both_directions(self):
        for a,b in (("db1","db2"),("db2","db1")):
            old=route(a)
            gen="20261206183000_"+"b"*16
            new=dict(route(b),generation=gen,batch=gen[:14],sha256="b"*64)
            with patch("rotation.verify_replica",side_effect=AssertionError("no validation")),patch("rotation.read_json",return_value=new) as send:
                self.assertEqual(switch_verified(old,settings(),b,gen,"b"*64,"fixture"),new)
                self.assertEqual(send.call_args.args[1],{"expected_generation":old["generation"],"target_project":b,"target_generation":gen,"target_sha":"b"*64})

    def test_retirement_probe_never_sends_authorization_or_valid_identity(self):
        def denied(url,*args,**kw):
            self.assertEqual(len(args),2)
            self.assertTrue(all(v is None for v in args[0].values()))
            self.assertNotIn("token",kw)
            raise HTTPError(url,401,"denied",{},BytesIO(b'{"error":"invalid_workflow_token"}'))
        with patch("rotation.read_json",side_effect=denied) as rpc:
            require_retirement_rpcs(settings())
            self.assertEqual(rpc.call_count,2)
        with patch("rotation.read_json",return_value={}):
            with self.assertRaisesRegex(ValueError,"did not reject"):
                require_retirement_rpcs(settings())
        with patch("rotation.read_json",side_effect=HTTPError("fixture",404,"missing",{},BytesIO(b"{}"))):
            with self.assertRaisesRegex(ValueError,"not ready"):
                require_retirement_rpcs(settings())

if __name__=="__main__":unittest.main()
