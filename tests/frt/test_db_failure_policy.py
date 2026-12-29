"""Offline regression: terminal budget, exact roster, and history quarantine."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/p) for p in ("frt/sql-serving", "src", "src/fr_db", "tests")]
from db_failure_policy import terminal_counts, terminal_registry, quarantine_record
from db_store_result import compute_store
import sys as _sys; _sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/core"))
from _fixtures import document
from verified_prices import quote_from_native_item

class DBFailurePolicyTests(unittest.TestCase):
    def test_budget(self):
        self.assertEqual(terminal_counts({"completed":89633,"failed":1},89634),(89633,1))
        self.assertEqual(terminal_counts({"completed":95,"failed":5},100),(95,5))
        for status in ({"completed":94,"failed":6},{"completed":99,"pending":1},
                       {"completed":99,"local_done":1},{"completed":99},
                       {"completed":99,"unexpected":1},{"completed":99.0,"failed":1}):
            with self.subTest(status=status), self.assertRaises(ValueError):
                terminal_counts(status,100)

    def test_exact_roster(self):
        ids = [str(i) for i in range(20)]
        plan = {"stores":20,"weights":dict.fromkeys(ids,1)}
        rows = [{"store_uuid":sid,"status":"completed" if sid!="0" else "failed"} for sid in ids]
        status = {"completed":19,"failed":1}
        good,bad = terminal_registry(SimpleNamespace(results=lambda:iter(rows)),plan,status)
        self.assertEqual(len(good),19)
        self.assertEqual(bad[0]["store_uuid"],"0")
        with self.assertRaises(ValueError):
            terminal_registry(SimpleNamespace(results=lambda:iter(rows[:-1]+[rows[0]])),plan,status)

    def test_quarantine_keeps_history_and_does_not_add_observations(self):
        sid="ffffffff-ffff-4fff-8fff-ffffffffffff"
        pid="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        old_batch="20261124133219"
        new_batch="20261125133219"
        now="2026-11-25T13:32:19+08:00"
        doc=document(sid,[pid])
        item=doc["hasMenu"]["hasMenuSection"][0]["hasMenuItem"][0]
        item["verified_price"]=quote_from_native_item({
            "uuid":pid,"title":item["name"],"price":10000,
            "catalogItemAnalyticsData":{"promoType":None}})
        prior=compute_store(sid,[(old_batch,doc,False)],
                            retention_at=datetime.fromisoformat(now))["shop"]
        self.assertTrue(prior[2])
        plan={"previous":{"metadata":{"latest_batch":old_batch},"batches":[[old_batch,"2026-11-24T13:32:19+08:00",1,1,0,0]]},
              "selected_batches":[new_batch],"retention_at":now}
        result=quarantine_record(sid,plan,{new_batch:{sid:{}}},prior)
        self.assertEqual(result["shop"][0]["missing_streak"],prior[0]["missing_streak"])
        self.assertEqual(result["shop"][0]["last_seen"],prior[0]["last_seen"])
        self.assertEqual(result["shop"][2],prior[2])
        self.assertEqual(result["counts"][new_batch]["_excluded"],1)
        self.assertEqual(result["counts"][new_batch]["_observed"],0)
        self.assertIsNone(quarantine_record(sid,plan,{new_batch:{sid:{}}},None)["shop"])

if __name__=="__main__":
    unittest.main()
