"""Read-only dual catalog planning; no live writes or network."""
import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"sql-serving"))
from rotation import choose_target,capacity_preflight,validate_route,publication_target,require_candidate,switch_verified,retirement_plan
from unittest.mock import patch
def settings():
    return {"projects":{ref:{"read_endpoint":f"https://{ref}.supabase.co/rest/v1/rpc/frt_catalog_read_rpc","publish_endpoint":f"https://{ref}.supabase.co/rest/v1/rpc/frt_catalog_publish_rpc"} for ref in ("db1","db2")}}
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
        self.assertEqual(require_candidate(r,settings(),gen,"b"*64,{"active_generation":gen}),"db2")
        with self.assertRaisesRegex(ValueError,"unretired"):
            require_candidate(r,settings(),gen,"b"*64,{"active_generation":"other"})
        with self.assertRaisesRegex(ValueError,"older"):
            publication_target(r,settings(),"20261204183000_"+"b"*16,"b"*64)

    def test_switch_cannot_publish_unverified_candidate(self):
        r=route("db1")
        gen="20261206183000_"+"b"*16
        with patch("rotation.verify_replica",side_effect=ValueError("candidate")),patch("rotation.read_json") as send:
            with self.assertRaisesRegex(ValueError,"candidate"):
                switch_verified(r,settings(),"db2",gen,"b"*64,"fixture")
            send.assert_not_called()

    def test_lost_switch_reply_is_idempotent(self):
        r=route("db1")
        gen="20261206183000_"+"b"*16
        newer=dict(route("db2"),generation=gen,batch=gen[:14],sha256="b"*64)
        with patch("rotation.verify_replica"),patch("rotation.read_route",return_value=newer),patch("rotation.read_json") as send:
            self.assertEqual(switch_verified(r,settings(),"db2",gen,"b"*64,"fixture"),newer)
            send.assert_not_called()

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

if __name__=="__main__":unittest.main()
