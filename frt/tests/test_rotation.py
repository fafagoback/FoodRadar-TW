"""Read-only dual catalog planning; no live writes or network."""
import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"sql-serving"))
from rotation import choose_target,capacity_preflight,validate_route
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
if __name__=="__main__":unittest.main()
