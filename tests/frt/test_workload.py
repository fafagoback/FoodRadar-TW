import json
import os
import tempfile
from unittest.mock import patch
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"src"), str(ROOT/"frt")]
from frt_workload import Ledger, INDEX, freeze, select, observe, pack, unpack, slot, TW, datetime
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

    def test_scope_audit_compacted_manifest(self):
        import verify_crawl_scope as verifier
        from unittest.mock import MagicMock
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data/discovery").mkdir(parents=True)
            (root / "data/worker-roster").mkdir()
            (root / "config.json").write_text(json.dumps(CFG))
            snapshot = freeze({"a":{"workload_weight":T}}, "2026-12-16", T)
            plan = dict(day=snapshot["day"], slot="noon", started_at="2026-12-16T12:00:00+08:00")
            scope = select(["a","b"], snapshot, plan)
            manifest = root / "data/discovery/discovery.json"
            manifest.write_text(json.dumps({"crawl_scope":scope,"roster_source":"sb"}))
            snap = root / "snapshot.zst"
            snap.write_bytes(pack(snapshot))
            with sqlite3.connect(root / "data/pool.sqlite") as db:
                db.execute("CREATE TABLE tasks (sid TEXT)")
                db.execute("INSERT INTO tasks VALUES ('a')")
            (root / "data/worker-roster/worker-roster.json.zst").write_bytes(pack({"stores":[{"store_uuid":"a"}]}))
            ledger = MagicMock()
            ledger.read.return_value = snap
            with patch.object(verifier, "ROOT", root), patch.object(verifier, "Ledger", return_value=ledger), patch.object(verifier, "read_manifest", return_value={"crawl_scope":scope,"stores":[{"store_uuid":"a"},{"store_uuid":"b"}]}) as reader, patch.dict(os.environ, {"FRT_SLOT":"noon"}):
                verifier.main()
                reader.assert_called_once_with(manifest)
            report = json.loads((root / "data/crawl-scope-audit.json").read_text())
            self.assertEqual(report["scheduled_large"], 1)
            self.assertEqual(report["scheduled_regular"], 0)

    def test_scope_audit_verified_ids_cache_and_tamper_fallback(self):
        import hashlib
        import verify_crawl_scope as verifier
        from unittest.mock import MagicMock
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data/discovery").mkdir(parents=True)
            (root / "data/worker-roster").mkdir()
            (root / "config.json").write_text(json.dumps(CFG))
            snapshot = freeze({"a": {"workload_weight": T}}, "2026-12-16", T)
            plan = dict(day=snapshot["day"], slot="noon", started_at="2026-12-16T12:00:00+08:00")
            scope = select(["a", "b"], snapshot, plan)
            manifest = root / "data/discovery/discovery.json"
            manifest_bytes = json.dumps({"crawl_scope": scope, "roster_source": "sb"}).encode("utf-8")
            manifest.write_bytes(manifest_bytes)
            digest = hashlib.sha256(manifest_bytes).hexdigest()
            snap = root / "snapshot.zst"
            snap.write_bytes(pack(snapshot))
            with sqlite3.connect(root / "data/pool.sqlite") as db:
                db.execute("CREATE TABLE tasks (sid TEXT)")
                db.execute("INSERT INTO tasks VALUES ('a')")
            (root / "data/worker-roster/worker-roster.json.zst").write_bytes(pack({"stores": [{"store_uuid": "a"}]}))
            ledger = MagicMock()
            ledger.read.return_value = snap
            cache_path = root / "data/verified-discovery-ids.json"
            # Matching SHA-256 -> skips read_manifest completely
            cache_path.write_text(json.dumps({"discovery_sha256": digest, "store_uuids": ["a", "b"]}), encoding="utf-8")
            with patch.object(verifier, "ROOT", root), patch.object(verifier, "Ledger", return_value=ledger), patch.object(verifier, "read_manifest", side_effect=AssertionError("should not reconstruct")) as reader, patch.dict(os.environ, {"FRT_SLOT": "noon"}):
                verifier.main()
                reader.assert_not_called()
            cached_report = json.loads((root / "data/crawl-scope-audit.json").read_text())
            # Tampered SHA-256 -> falls back to read_manifest
            cache_path.write_text(json.dumps({"discovery_sha256": "0" * 64, "store_uuids": ["a", "b"]}), encoding="utf-8")
            with patch.object(verifier, "ROOT", root), patch.object(verifier, "Ledger", return_value=ledger), patch.object(verifier, "read_manifest", return_value={"crawl_scope": scope, "stores": [{"store_uuid": "a"}, {"store_uuid": "b"}]}) as reader, patch.dict(os.environ, {"FRT_SLOT": "noon"}):
                verifier.main()
                reader.assert_called_once_with(manifest)
            fallback_report = json.loads((root / "data/crawl-scope-audit.json").read_text())
            self.assertEqual(cached_report, fallback_report)

    def test_scope_audit(self):
        from verify_crawl_scope import audit
        snapshot = freeze({"a": {"workload_weight": T}, "b": {"workload_weight": T-1}}, "2026-12-16", T)
        for name, expected in (("morning", ["b", "c"]), ("noon", ["a"]), ("evening", ["b", "c"])):
            plan = dict(day=snapshot["day"], slot=name, started_at="2026-12-16T06:00:00+08:00")
            scope = select(["a", "b", "c"], snapshot, plan)
            report = audit(scope, ["a", "b", "c"], snapshot, expected, T, name)
            self.assertEqual(report["scheduled"], len(expected))
            self.assertEqual(report["scheduled_large"], 1 if name == "noon" else 0)
            self.assertEqual(report["scheduled_regular"], 0 if name == "noon" else 2)
            with self.assertRaises(ValueError):
                audit(scope, ["a", "b", "c"], snapshot, ["a", "b", "c"], T, name)
            with self.assertRaises(ValueError):
                audit(dict(scope, excluded=[]), ["a", "b", "c"], snapshot, expected, T, name)

    def test_dispatch_time_and_primary(self):
        from schedule import due
        now = datetime(2026,12,16,16,0,tzinfo=TW)
        with patch.dict(os.environ, {"FRT_SLOT":"auto","FRT_DISPATCHED_AT":"2026-12-16T04:00:00Z"}):
            self.assertEqual(slot(CFG, now)["slot"], "noon")
        now = datetime(2026,12,16,12,0,tzinfo=TW)
        self.assertEqual(due(now, CFG["crawl_hours_tw"], [], "noon"), "noon")
        previous = {"display_title":"FRT 01｜資料爬取與更新｜中午大型店家｜#100",
                    "created_at":now.isoformat()}
        self.assertIsNone(due(now.replace(minute=25), CFG["crawl_hours_tw"], [previous]))

    def test_budgets(self):
        from release_policy import check_scope_budget
        scope = dict(discovered=1000, excluded=list(range(900)))
        check_scope_budget(scope,100,5,50)
        with self.assertRaises(ValueError):
            check_scope_budget(scope,100,6,0)
        with self.assertRaises(ValueError):
            check_scope_budget(scope,100,0,51)

    def test_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            class Offline(Ledger):
                def __init__(self):
                    self.threshold=T
                    self.commit({INDEX:{"a":{"workload_weight":T},"b":{"workload_weight":T-1}}})

                def refresh(self):
                    pass

                def read(self,key):
                    path = Path(tmp)/key
                    return path if path.is_file() else None

                def commit(self,changes):
                    for key,val in changes.items():
                        path = Path(tmp)/key
                        path.parent.mkdir(exist_ok=True,parents=True)
                        path.write_bytes(pack(val))

            ledger=Offline()
            discovered = {sid:dict(store_uuid=sid) for sid in "abc"}
            plan = dict(day="2026-12-16", slot="morning", started_at="2026-12-16T06:00:00+08:00")
            am,weights = ledger.prepare(plan,discovered)
            self.assertEqual(scheduled_ids(discovered,am),["b","c"])
            self.assertEqual(weights,{"a":T,"b":T-1,"c":T})
            captured=[
                dict(store_uuid="b",success=True,catalog_complete=True,crawl_elapsed_ms=T+1),
                dict(store_uuid="c",success=True,catalog_complete=True,crawl_elapsed_ms=400),
            ]
            with patch("frt_workload.export"):
                ledger.finish(am,discovered,captured,"20261216063000")
                first=ledger.read(INDEX).read_bytes()
                ledger.finish(am,discovered,captured,"20261216063000")
                self.assertEqual(ledger.read(INDEX).read_bytes(),first)
            noon,weights=ledger.prepare(dict(plan,slot="noon"),discovered)
            self.assertEqual(noon["snapshot"],am["snapshot"])
            self.assertEqual(noon["excluded"],["b","c"])
            self.assertEqual(weights["b"],T+1)
            self.assertEqual(weights["c"],400)
            tomorrow,_=ledger.prepare(dict(plan,slot="noon",day="2026-12-17"),discovered)
            self.assertEqual(tomorrow["excluded"],["c"])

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
