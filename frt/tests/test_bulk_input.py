import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from bulk_input import balance, roster_digest, LocalRange
from raw_store_input import route_archive
from test_raw_store_input import fixture

class BulkInputTests(unittest.TestCase):
    def test_balancing_deterministic_and_complete(self):
        weights={str(i):i+1 for i in range(100)}
        assigned, loads=balance(weights)
        self.assertEqual(assigned,balance(dict(reversed(list(weights.items()))))[0])
        self.assertEqual(set(assigned),set(weights))
        self.assertEqual(sum(loads.values()),sum(weights.values()))
        self.assertLessEqual(max(loads.values())-min(loads.values()),max(weights.values()))

    def test_local_read_and_roster(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"frames"
            p.write_bytes(b"123456")
            r=LocalRange(p)
            try:
                self.assertEqual(r(2,3),b"345")
                with self.assertRaises(ValueError):r(4,4)
            finally:r.close()
        self.assertEqual(roster_digest(["b","a"]),roster_digest(["a","b"]))

    def test_raw_routed_without_cross_store_reads(self):
        body, manifest=fixture()
        reference=route_archive(io.BytesIO(body),manifest,io.BytesIO())
        ids=sorted(reference)
        self.assertEqual(len(ids),2)
        mapping={ids[0]:1,ids[1]:2}
        outputs={1:io.BytesIO(),2:io.BytesIO()}
        routed=route_archive(io.BytesIO(body),manifest,outputs,mapping)
        self.assertEqual(set(routed),set(reference))
        for sid,task in routed.items():
            self.assertEqual(set(task["responses"]),set(reference[sid]["responses"]))
            for offset,size,_,_ in task["responses"].values():
                self.assertLessEqual(offset+size,len(outputs[mapping[sid]].getvalue()))

if __name__=="__main__":unittest.main()
