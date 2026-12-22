"""Regression tests for standalone DB16 direct shard pipeline, fast-path, NAT rate, and adaptive prefetch."""
import copy
import gzip
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("frt/sql-serving", "frt/cf-static", "frt/tests", "src", "src/fr_db")]

from build_shards import build_from_state
from crawl_rate_policy import install as install_rate_policy
from db_store_result import compute_store
from direct_db16 import merge_verified
from direct_state import StateCollection
from live_pool_worker import execute
from shard_prep import decode_shard_prep, encode_shard_prep, prepare_store_shard, scoped_for_plan
from test_helpers import BATCHES, IDS, NOW, PID, document, fixture, production_points
from validate_delivery import verified_delivery


class DirectDB16PipelineTests(unittest.TestCase):
    def test_direct_merge_and_parallel_shard_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            artifacts, registry, plan, roster = fixture(root, with_serving=True)
            verified = root / "db16"
            report = merge_verified(artifacts, registry, verified, plan, workers=2)
            self.assertEqual(report["verified_tasks"], len(IDS))
            self.assertEqual(report["worker_preprocessed_stores"], len(IDS))
            self.assertFalse(list(verified.rglob("*.sqlite")))

            out_single = root / "shards-single"
            out_multi = root / "shards-multi"
            s1 = build_from_state(verified / "state", plan, roster, out_single, workers=1)
            s2 = build_from_state(verified / "state", plan, roster, out_multi, workers=2)

            self.assertEqual(s1["stores"], len(IDS))
            self.assertEqual(s1["products"], len(IDS))
            self.assertEqual(s1["generation"], s2["generation"])
            self.assertEqual(s1["cells"], s2["cells"])
            self.assertEqual(s1["link_blocks"], 1)

            m1 = json.loads(gzip.decompress((out_single / "data" / s1["generation"] / "manifest.json.gz").read_bytes()))
            m2 = json.loads(gzip.decompress((out_multi / "data" / s2["generation"] / "manifest.json.gz").read_bytes()))
            self.assertEqual(m1["format"], "cf-static-shards-v1")
            self.assertEqual(m1["batch"], BATCHES[1])
            self.assertEqual(m1["categories"], m2["categories"])
            self.assertEqual(m1["prices"], m2["prices"])
            self.assertEqual(m1["store_cell"], m2["store_cell"])
            self.assertEqual(m1["store_link_block"], m2["store_link_block"])
            self.assertGreater(len(m1["delivery_triangles"]), 3000)

            # Verify cell payload & deal_info & history bucket
            ck = next(iter(m1["cells"]))
            cell = json.loads(gzip.decompress((out_single / "data" / s1["generation"] / "cells" / f"{ck}.json.gz").read_bytes()))
            self.assertEqual(len(cell["stores"]), len(IDS))
            items_s1 = cell["items"]["1"]
            self.assertEqual(len(items_s1), 1)
            row = items_s1[0]
            self.assertEqual(len(row), 37)  # 36 base fields + deal_info (120 -> 84 is a 30% deal!)
            self.assertEqual(row[5], 30)  # discount_pct = 30%
            self.assertEqual(row[6], 36)  # savings = 36
            self.assertIsNotNone(row[36][0])  # discount_started detected!

            # Verify binary FRTL link block
            link_raw = gzip.decompress((out_single / "data" / s1["generation"] / "links" / "000.bin.gz").read_bytes())
            self.assertTrue(link_raw.startswith(b"FRTL\x01"))

            # Verify lossless history bucket contains all 2 batch observations
            hist_b = json.loads(gzip.decompress((out_single / "data" / s1["generation"] / "hist" / "001.json.gz").read_bytes()))
            self.assertIn("1", hist_b)
            self.assertEqual(len(hist_b["1"]["0"]), 2)

    def test_fallback_without_worker_serving_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            artifacts, registry, plan, roster = fixture(root, with_serving=False)
            verified = root / "db16"
            report = merge_verified(artifacts, registry, verified, plan, workers=1)
            self.assertEqual(report["worker_preprocessed_stores"], 0)
            out = root / "shards"
            summary = build_from_state(verified / "state", plan, roster, out, workers=1)
            self.assertEqual(summary["stores"], len(IDS))
            self.assertEqual(summary["products"], len(IDS))

    def test_excluded_store_fast_path_matches_sqlite_exactly(self):
        sid = IDS[0]
        retention = datetime.fromisoformat(NOW)
        prior_shop = compute_store(sid, [(BATCHES[0], document(sid, [PID], price_cents=10000), False)])["shop"]
        fast = compute_store(
            sid,
            [(BATCHES[1], None, True)],
            prior_shop=copy.deepcopy(prior_shop),
            prior_metadata={"latest_batch": BATCHES[0]},
            retention_at=retention,
        )
        # Compare against explicit SQLite path (single non-excluded batch with identical outcome or manual retain)
        from frt_entity_retention import StrictRetentionStore, retain_shop
        from compact_direct import CompactCollection, weekly_shop
        part = StrictRetentionStore(":memory:", empty=True)
        state = CompactCollection([part])
        try:
            part.put_shop(*copy.deepcopy(prior_shop))
            state.lookup[sid] = part
            state.meta["latest_batch"] = BATCHES[0]
            state.apply_batch([], BATCHES[1], [sid])
            slow_shop, slow_ret = retain_shop(state.shop(sid), retention)
            weekly_shop(*slow_shop, BATCHES[1])
        finally:
            state.close()
        self.assertEqual(fast["shop"], slow_shop)
        self.assertEqual(fast["retention"], slow_ret)
        self.assertEqual(fast["counts"], {BATCHES[1]: {}})

    def test_nat_handoff_fresh_pool_keeps_8_req_s_while_mid_crawl_stays_conservative(self):
        from menu_core import AdaptiveRateLimiter
        from runner_pool.replacement import Registry, physical_id
        from runner_pool.storage import Pool

        with tempfile.TemporaryDirectory() as tmp:
            pool = Pool(Path(tmp) / "pool.sqlite", "100", 1, "crawl")
            pool.command(0, "seed", {
                "epoch": "e1",
                "source_sha": "a" * 40,
                "rows": [{"sid": IDS[0], "weight": 400}],
            })
            reg = Registry(pool)
            phys = physical_id(1, 1)
            proofs = [reg.dispatch(phys, f"p{i}", "slot_probe", {"nonce": f"{i:032x}"})["proof"] for i in range(3)]
            reg.dispatch(phys, "c1", "slot_confirm", {"proofs": proofs, "rtt_ms": 12.0})
            # Fresh pool (0 completed, 0 failed — e.g. Wave 0 died on Symmetric NAT): must return fresh_pool=True
            st = reg.dispatch(phys, "r2", "crawl_rate_state", {})
            self.assertTrue(st.get("fresh_pool"))

            cfg = {"initial_req_s": 8, "fallback_req_s": 6, "floor_req_s": 4.17, "cooldown_seconds": 0}
            limiter1 = AdaptiveRateLimiter(0.24, 0.24)
            fresh = bool(st.pop("fresh_pool", False))
            p1 = install_rate_policy(limiter1, cfg, st, replacement=(True and not fresh))
            self.assertEqual(p1.stage, 0)
            self.assertAlmostEqual(limiter1.current_interval, 0.125)

            # Now simulate mid-crawl completion (completed=1) without saved rate state: must stay conservative (stage=2)
            pool.db.execute("UPDATE tasks SET status='completed' WHERE sid=?", (IDS[0],))
            st2 = reg.dispatch(phys, "r3", "crawl_rate_state", {})
            self.assertFalse(st2.get("fresh_pool"))
            limiter2 = AdaptiveRateLimiter(0.24, 0.24)
            p2 = install_rate_policy(limiter2, cfg, st2, replacement=True)
            self.assertEqual(p2.stage, 2)
            self.assertAlmostEqual(limiter2.current_interval, 1 / 4.17, places=4)
            pool.db.close()

    def test_adaptive_prefetch_and_retire_release(self):
        # 500 pending tasks: with threads=4, prefetch=16, first claim should ask for > 4 (adaptive batch)
        total = 500
        pending = [{"sid": f"s{i}", "token": f"t{i}"} for i in range(total)]
        claim_sizes = []
        done_ids = []

        def claim(n):
            claim_sizes.append(n)
            batch = pending[:n]
            del pending[:n]
            return batch

        def pulse():
            running = total - len(pending) - len(done_ids)
            return {"pending": len(pending), "retry": 0, "running": running, "local_done": 0, "completed": len(done_ids), "failed": 0}

        def process(lease):
            return lease["sid"]

        def publish(seq, rows):
            done_ids.extend(r[1] for r in rows)
            return len(rows)

        report = execute(
            expected=total,
            threads=4,
            claim=claim,
            pulse=pulse,
            process=process,
            publish=publish,
            retry=lambda l, e: None,
            single_artifact=True,
            prefetch=16,
            pulse_interval=0.01,
        )
        self.assertEqual(report["committed"], total)
        self.assertGreater(max(claim_sizes), 4, "Should claim adaptive batch > threads when queue is deep")
        self.assertLessEqual(claim_sizes[-2], 4, "Should shrink back to <= threads near the tail")

    def test_validate_delivery_cache_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "verified-delivery.json"
            plan = {"batch_id": BATCHES[1], "source_run_id": "100"}
            cached_roster = {"source": {"batch_id": BATCHES[1]}, "points": [[100001, 25.0, 121.5, []]]}
            cache.write_text(json.dumps({"batch_id": BATCHES[1], "source_run_id": "100", "roster": cached_roster}))
            self.assertEqual(verified_delivery(plan, cache_path=cache), cached_roster)


if __name__ == "__main__":
    unittest.main()
