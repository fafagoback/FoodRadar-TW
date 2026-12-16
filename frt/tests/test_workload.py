import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"src"), str(ROOT/"frt")]
from workload import freeze, select, observe, pack, unpack, slot, TW, datetime
from discovery_evidence import scheduled_ids

CFG = json.loads((ROOT/"config.json").read_bytes())
T = CFG["large_store_weight_threshold"]


class WorkloadTests(unittest.TestCase):
    def test_backup(self):
        from schedule import due
        hours = CFG["crawl_hours_tw"]
        for name, hour in hours.items():
            now = datetime(2026,12,16,hour,25,tzinfo=TW)
            self.assertEqual(due(now,hours,[]),name)
            run = {"display_title":"FRT 01｜資料爬取與更新", "created_at":now.replace(minute=1).isoformat()}
            self.assertIsNone(due(now,hours,[run]))
            self.assertIsNone(due(now.replace(hour=hour+3),hours,[]))

    def test_budgets(self):
        from release_policy import check_scope_budget
        scope = dict(discovered=1000, excluded=list(range(900)))
        check_scope_budget(scope,100,5,50)
        with self.assertRaises(ValueError):
            check_scope_budget(scope,100,6,0)
        with self.assertRaises(ValueError):
            check_scope_budget(scope,100,0,51)

    def test_schedule(self):
        rows = {"a":{"workload_weight":T}, "b":{"workload_weight":T-1}}
        day = "2026-12-16"
        snapshot = unpack(pack(freeze(rows, day, T)))
        rows["b"]["workload_weight"] = T
        for hour, name, expected in [(6,"morning",["b","c"]), (12,"noon",["a"]), (18,"evening",["b","c"])]:
            plan = slot(CFG, datetime(2026,12,16,hour,tzinfo=TW))
            self.assertEqual(plan["slot"], name)
            scope = select(["a","b","c"], snapshot, plan)
            self.assertEqual(scheduled_ids(["a","b","c"], scope),expected)
            with self.assertRaises(ValueError):
                scheduled_ids(["b","c"],scope)
        self.assertEqual(freeze(rows,"2026-12-17",T)["large"],["a","b"])

    def test_order_and_partial(self):
        rows = {"b":{"workload_weight":T}}
        a = dict(store_uuid="a",success=True,catalog_complete=True,crawl_elapsed_ms=T)
        observe(rows,[a],"20261216060000",T)
        for changes in ({"catalog_complete":False},{"success":False}):
            observe(rows,[dict(a, crawl_elapsed_ms=1, **changes)],"20261216120000" if "success" in changes else "20261216110000",T)
        self.assertEqual(rows["a"]["workload_weight"],T)
        observe(rows,[dict(a,crawl_elapsed_ms=300)],"20261216180000",T)
        original=pack(rows)
        for batch in ("20261216060000","20261216180000"):
            observe(rows,[a],batch,T)
            self.assertEqual(original,pack(rows))
        self.assertEqual(rows["a"]["workload_weight"],300)
        self.assertEqual(rows["b"],{"workload_weight":T})


if __name__ == "__main__":
    unittest.main()
