import csv
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from national_discovery import WORKERS, plan, worker, merge, load, read_plan
from discovery_coverage import get_points
from distributed_crawl import load_shared_discovery


class FRTOneSourceAcceptance(unittest.TestCase):
    def test_no_cross_project_resource_defaults(self):
        cfg = load(ROOT / "config.json")
        self.assertEqual(cfg["hf_repo_id"], "hub-google/Foodradar-TW")
        self.assertEqual(cfg["project"],"frt")
        self.assertIs(cfg.get("catalog_grouping"),False)
        for filename in ("scripts/audit_full_catalog.py",
                         "scripts/publish_relational_overlay_v9.py",
                         "scripts/repair_hf_batch.py"):
            contents = (ROOT / filename).read_text(encoding="utf-8")
            self.assertIn('["hf_repo_id"]', contents)
            self.assertNotIn("hub-google/FoodRadar", contents)
        from sb_task_pool import pool_identity_for_project
        from db_task_pool import ENDPOINT
        endpoint, audience = pool_identity_for_project(ROOT)
        self.assertEqual(endpoint, "https://pool-test.invalid/frt-task-pool")
        self.assertEqual(audience, "foodradar-tw:task-pool")
        self.assertEqual(ENDPOINT, "https://pool-test.invalid/foodradar-db-pool")
        clear_pool = (ROOT / "scripts/fr_clear_task_pool.py").read_text(encoding="utf-8")
        self.assertNotIn("supabase.co", clear_pool)
        self.assertIn("舊 SB 工作池清空入口已停用", clear_pool)
        self.assertFalse((ROOT / "frt/bootstrap.py").exists())
        export_snap = (ROOT / "src/export_static_snapshots.py").read_text(encoding="utf-8")
        self.assertIn("hub-google/Foodradar-TW", export_snap)
        self.assertNotIn("hub-google/UberEat", export_snap)

    def test_exact_reviewed_ue_coordinates(self):
        cfg = load(ROOT / "config.json")
        with open(ROOT / "data/seeds/taiwan_scan_points_1.5km_land_only.csv", newline="", encoding="utf-8-sig") as f:
            original = list(csv.DictReader(f))
        actual = get_points(cfg)
        self.assertEqual(len(actual), 6696)
        self.assertEqual(len({p["id"] for p in actual}), 6696)
        self.assertEqual(len({(p["latitude"], p["longitude"]) for p in actual}), 6696)
        self.assertEqual(len({p["county"] for p in actual}), 22)
        self.assertEqual(cfg["discovery_expected_points"], 6696)
        self.assertEqual([p["id"] for p in actual], [str(i) for i in range(100001, 106697)])
        from hashlib import sha256
        coordinate_bytes = "".join(f'{p["latitude"]:.8f},{p["longitude"]:.8f}\n' for p in actual).encode("ascii")
        self.assertEqual(sha256(coordinate_bytes).hexdigest(),
                         "cc6cbe2a3548ef490e88429d19b312a17e1ab2d1a77883beda351737baf3af56")
        self.assertEqual(
            [(p["id"], p["latitude"], p["longitude"], p["county"]) for p in actual],
            [(str(int(p["id"])), float(p["latitude"]), float(p["longitude"]), p["county"]) for p in original],
        )
        self.assertEqual(cfg["hf_repo_id"], "hub-google/Foodradar-TW")
        self.assertEqual(cfg["discovery_scope"], "custom")

    def test_reviewed_plan_rejects_coordinate_changes(self):
        import json
        cfg = load(ROOT / "config.json")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = plan(cfg, root=root)
            self.assertEqual(read_plan(root, cfg)[0], data)
            # Reload the manifest to avoid mutating the config's own point list.
            data = load(root / "data/national-plan.json")
            data["points"][0]["latitude"] += 0.001
            (root / "data/national-plan.json").write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "reviewed coordinates"):
                read_plan(root, cfg)

    def test_current_fr_compact_contract_for_isolated_frt(self):
        from state_checkpoint import direct_contract_digest, compatible_direct_contract
        contract = direct_contract_digest(ROOT)
        self.assertEqual(len(contract), 64)
        self.assertTrue(compatible_direct_contract(
            {"format": "foodradar-checkpoint-v4", "contract_digest": contract}, ROOT
        ))
        self.assertFalse(compatible_direct_contract(
            {"format": "foodradar-checkpoint-v4", "contract_digest": "foreign"}, ROOT
        ))

    def test_current_incremental_checkpoint_is_reusable_without_legacy_migration(self):
        import json
        sys.path.insert(0, str(ROOT / "src/fr_db"))
        sys.path.insert(0, str(ROOT / "frt/sql-serving"))
        from hf_plan import read_current, select_batches
        import state_recovery as recovery
        from unittest.mock import Mock
        batch = "20261202011050"
        receipt = {"format": "frt-incremental-state-v1", "batch_id": batch,
                   "batches": [batch], "state": {
                       key: {"path": f"State/versions/{batch}/{key}", "bytes": 1, "sha256": char * 64}
                       for key, char in (("pack", "b"), ("index", "c"))}}
        api = Mock()
        api.file_exists.return_value = True
        api.repo_info.return_value.sha = "fixture"
        files = {recovery.STATE: receipt}
        with patch.object(recovery, "read", side_effect=lambda api, repo, path, rev: files.get(path)), patch(
                "hf_plan.migrate_legacy", side_effect=AssertionError("Unexpected legacy migration")):
            previous = read_current(api, "fixture", "fixture")
            self.assertEqual(previous, receipt)
            self.assertEqual(select_batches(["Raw/" + batch + "/manifest.json",
                "Raw/20261202103000/manifest.json"], previous), ["20261202103000"])
            files[recovery.COMPUTED] = {**receipt, "state": {**receipt["state"],
                "index": {**receipt["state"]["index"], "sha256": "d" * 64}}}
            with self.assertRaisesRegex(ValueError, "differ for the same batch"):
                read_current(api, "fixture", "fixture")
            del files[recovery.COMPUTED]
            files[recovery.STATE] = {**receipt, "format": "unknown"}
            with self.assertRaisesRegex(ValueError, "Invalid historical State receipt"):
                read_current(api, "fixture", "fixture")

    def test_15_way_concurrent_ue_scan_merges_into_genuine_fr_format(self):
        cfg = load(ROOT / "config.json")
        uid = str(uuid.UUID(int=123))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Use the exact real 6,696 coordinate manifest, but mocked HTTP responses.
            with patch.dict(os.environ, {"GITHUB_RUN_ID": "frt-test", "GITHUB_SHA": "frt-test-sha"}):
                master = plan(cfg, root=root)
                self.assertEqual(len(master["points"]), 6696)

                def fake_scan(point, index, config, raw):
                    rawfile = raw / "feed" / f"shard-{index:02d}" / point["id"] / "response.body"
                    rawfile.parent.mkdir(parents=True, exist_ok=True)
                    rawfile.write_bytes(point["id"].encode())
                    store = {
                        "store_uuid": uid,
                        "store_url": "https://example.invalid/store/" + uid,
                        "store_lat": point["latitude"],
                        "store_lon": point["longitude"],
                        "discovered_points": [{
                            "point_id": point["id"],
                            "lat": point["latitude"],
                            "lon": point["longitude"],
                            "county": point["county"],
                        }],
                    }
                    return point["id"], [store], 1

                with patch("national_discovery._scan", side_effect=fake_scan):
                    (root / "data/discovery-parts").mkdir(parents=True)
                    for i in range(WORKERS):
                        worker(cfg, i, root=root)
                        p = root / "data/national-worker"
                        p.rename(root / "data/discovery-parts" / f"frt-discovery-{i}")
                with patch("national_discovery.latest_raw_workload_weights", return_value={}):
                    result = merge(cfg, root=root)
                self.assertEqual(len(result["stores"]), 1)
                self.assertEqual(result["owner_count"], 15)
                self.assertEqual(result["feed_pages"], 6696)
                self.assertEqual(len(result["raw_checksums"]), 6696)
                self.assertEqual(len(result["stores"][0]["discovered_points"]), 6696)
                stores, pages, _, owners = load_shared_discovery(
                    root / "data/discovery/discovery.json", cfg, root / "worker", -1
                )
                self.assertEqual(set(stores), {uid})
                self.assertEqual(pages, 6696)
                self.assertIsNone(owners)
