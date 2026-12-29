"""Compare worker pricing and SQLite writes against the pinned FR path."""
import contextlib
import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / path) for path in ("src", "tests", "src/fr_db")]

from compact_direct import CompactCollection, CompactStore
from db_store_result import compute_store, write_store
def document(sid, pids):
    return {'@type': 'Restaurant', '@id': f'https://www.ubereats.com/tw/store/test/{sid}',
            'store_uuid': sid, 'name': '測試餐廳', 'isOpen': True,
            'openingHoursSpecification': [{'dayOfWeek': ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'], 'opens': '00:00', 'closes': '00:00'}],
            'address': {'streetAddress': '台北市測試路1號'},
            'hasMenu': {'hasMenuSection': [{'name': '飯', 'hasMenuItem': [
                {'identifier': pid, 'name': '雞肉飯', 'offers': {'price': 100}} for pid in pids]}]}}

SID = "ffffffff-ffff-4fff-8fff-ffffffffffff"
PID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def observation(price):
    doc = document(SID, [PID])
    doc["hasMenu"]["hasMenuSection"][0]["hasMenuItem"][0]["offers"]["price"] = price
    return doc


class StoreResultTests(unittest.TestCase):
    def test_initial_and_incremental_match_fr(self):
        snapshots = [
            ("20261121133219", observation(100), False),
            ("20261122133219", observation(150), False),
            ("20261123133219", observation(100), False),
            ("20261124133219", None, True),
            ("20261125133219", None, False),
        ]
        baseline = CompactCollection([CompactStore(":memory:", empty=True)])
        output = CompactStore(":memory:", empty=True)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                initial = compute_store(SID, snapshots[:2])
                for batch, doc, excluded in snapshots[:2]:
                    baseline.apply_batch([doc], batch)
                    baseline.refresh_weekly(batch)
                self.assertEqual(initial["shop"], baseline.shop(SID))
                incremental = compute_store(
                    SID, snapshots[2:], prior_shop=baseline.shop(SID),
                    prior_metadata=baseline.metadata(), prior_batches=baseline.batch_rows(),
                )
                for batch, doc, excluded in snapshots[2:]:
                    baseline.apply_batch([doc] if doc else [], batch, [SID] if excluded else [])
                    baseline.refresh_weekly(batch)
                write_store(output, incremental)
                self.assertEqual(output.read_shop(SID), baseline.shop(SID))
        finally:
            baseline.close()
            output.close()
