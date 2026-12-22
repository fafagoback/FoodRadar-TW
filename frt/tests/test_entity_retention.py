"""Run after python frt/bootstrap.py: python frt/tests/test_entity_retention.py."""
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "src/fr_db")]
from frt_entity_retention import retain_shop
from db_store_result import compute_store
sys.path.insert(0, str(ROOT / "src/fr_db/tests"))
from test_db_store_result import observation, SID
from price_retention import TW


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 8, 12, tzinfo=TW)
        self.old = (self.now - timedelta(days=61)).isoformat()
        self.edge = (self.now - timedelta(days=60)).isoformat()
        self.recent = (self.now - timedelta(days=1)).isoformat()

    def item(self, pid, at, status="active"):
        return {"product_uuid": pid, "last_seen": at, "status": status}

    def test_active_stale_product_removed_and_boundary_retained(self):
        store = {"status": "active", "last_seen": self.recent}
        products = [self.item("old", self.old), self.item("edge", self.edge),
                    self.item("recent", self.recent, "inactive")]
        kept, report = retain_shop((store, products, []), self.now)
        self.assertEqual([p["product_uuid"] for p in kept[1]], ["edge", "recent"])
        self.assertEqual(report["lifecycle"]["removed_inactive_products"], 1)

    def test_active_stale_store_removed(self):
        store = {"status": "active", "last_seen": self.old}
        kept, report = retain_shop((store, [self.item("old", self.old)], []), self.now)
        self.assertIsNone(kept)
        self.assertEqual(report["lifecycle"]["removed_inactive_stores"], 1)
        self.assertEqual(report["lifecycle"]["removed_inactive_products"], 1)

    def test_recent_price_evidence_preserved(self):
        store = {"status": "active", "last_seen": self.old}
        quote = ("batch", "store", "sku", self.recent)
        expired = ("oldbatch", "store", "sku", self.old)
        kept, report = retain_shop((store, [self.item("sku", self.old)], [quote, expired]), self.now)
        self.assertEqual(kept[2], [quote])
        self.assertEqual(len(kept[1]), 1)
        self.assertEqual(report["removed_observations"], 1)

    def test_failed_observation_does_not_keep_stale_active_shop(self):
        old = "20261001120000"
        current = "20261208120000"
        result = compute_store(SID, [(old, observation(100), False),
                                     (current, None, True)], retention_at=self.now)
        self.assertIsNone(result["shop"])
        self.assertEqual(result["retention"]["lifecycle"]["removed_inactive_stores"], 1)

    def test_reappearance_after_expiry_is_new(self):
        old = "20261001120000"
        current = "20261208120000"
        result = compute_store(SID, [(old, observation(100), False),
                                     (current, observation(150), False)], retention_at=self.now)
        store, products, quotes = result["shop"]
        self.assertEqual(store["first_seen"], self.now.isoformat())
        self.assertTrue(products)
        self.assertTrue(all(p["first_seen"] == self.now.isoformat() for p in products))
        self.assertTrue(all(p["listing_started_at"] == self.now.isoformat() for p in products))
        self.assertTrue(all(q[0] == current for q in quotes))
        self.assertEqual(result["retention"]["lifecycle"]["removed_inactive_stores"], 1)


if __name__ == "__main__":
    unittest.main()
