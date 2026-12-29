"""03 protects active static-shard State and computed checkpoints while retiring expired Raw and legacy DB/."""
import sys, unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str((Path(__file__).resolve().parents[2] / "frt") / "sql-serving"))
from cleanup import selection, STATE, COMPUTED, PENDING


def state(batch, backend="cf-static"):
    return {
        "format": "frt-incremental-state-v1",
        "retention_days": 60,
        "batch_id": batch,
        "db": {"backend": backend, "batch": batch},
        "state": {k: {"path": f"State/versions/{batch}/42/{k}.zst"} for k in ("pack", "index")},
    }


class CleanupStaticStateTests(unittest.TestCase):
    def setUp(self):
        self.old = state("20261203063000")
        self.computed = {k: v for k, v in state("20261205183000").items() if k != "db"}
        self.paths = {
            STATE,
            COMPUTED,
            PENDING,
            *[v["path"] for x in (self.old, self.computed) for v in x["state"].values()],
            "DB/old.sqlite",
            "State/versions/20261201063000/1/pack.zst",
        }

    def test_keeps_current_and_computed_packs_and_retires_pending(self):
        self.assertEqual(
            selection(self.paths, self.old, datetime(2026, 12, 6, tzinfo=timezone.utc), self.computed),
            [PENDING, "State/versions/20261201063000/1/pack.zst"],
        )

    def test_manual_legacy_db_selection(self):
        self.assertIn("DB/old.sqlite", selection(self.paths, self.old, computed=self.computed, include_legacy_db=True))
        self.assertNotIn("DB/old.sqlite", selection(self.paths, self.old, computed=self.computed))

    def test_raw_180_day_boundary_independent_of_state_60(self):
        tw = timezone(timedelta(hours=8))
        now = datetime(2026, 12, 6, 7, tzinfo=tw)

        def raw(days, seconds=0):
            stamp = (now - timedelta(days=days, seconds=seconds)).strftime("%Y%m%d%H%M%S")
            return f"Raw/{stamp}/manifest.json"

        expired = raw(180, 1)
        kept = {raw(180), raw(179), raw(61), raw(60), raw(10)}
        paths = self.paths | kept | {expired}
        targets = selection(paths, self.old, now, self.computed, retention_days=180)
        self.assertIn(expired, targets)
        self.assertFalse(kept.intersection(targets))
        self.assertEqual(targets, selection(paths, self.old, now.astimezone(timezone.utc), self.computed, retention_days=180))

    def test_retention_days_zero_never_deletes_unarchived_raw(self):
        tw = timezone(timedelta(hours=8))
        now = datetime(2028, 12, 6, 7, tzinfo=tw)
        very_old_unarchived = "Raw/20260101060000/manifest.json"
        archived_batch = "Raw/20261202060000/manifest.json"
        paths = self.paths | {very_old_unarchived, archived_batch}
        targets = selection(paths, self.old, now, self.computed, archived_batches={"20261202060000"}, retention_days=0)
        self.assertNotIn(very_old_unarchived, targets)
        self.assertIn(archived_batch, targets)

    def test_refuses_legacy_supabase_backend(self):
        with self.assertRaisesRegex(ValueError, "State not ready"):
            selection(self.paths, state("20261203063000", backend="supabase"), computed=self.computed)

    def test_refuses_unread_computed_state(self):
        with self.assertRaisesRegex(ValueError, "must be inspected"):
            selection(self.paths, self.old)


if __name__ == "__main__":
    unittest.main()
