import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"frt"),str(ROOT/"frt/tests")]
from bulk_input import balance, roster_digest, LocalRange, load_local_inputs, write_index, file_info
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

    def test_package_is_verified_and_never_needs_hf(self):
        import json
        from state_pack import read_index as read_state_index
        import zstandard as zstd
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder=root/"frt-input-part-01-prior"
            folder.mkdir()
            data=b"verified historical state"
            (folder/"frames.zst").write_bytes(data)
            packed={"format":"frt-store-state-pack-v1","stores":{"s":[0,len(data),"unused"]}}
            write_index(folder/"index.zst",packed)
            roster=roster_digest(["s"])
            plan={"source_run_id":"123","source_rosters":{"prior":{"1":roster}},
                  "assignments":{"s":1},"previous":{"state":{"pack":{"sha256":"prior-hash"}}}}
            receipt={"format":"frt-bulk-input-v1","source":"prior","source_run":"123","worker":1,
                     "roster":roster,"archive_sha256":"prior-hash","index":file_info(folder/"index.zst"),
                     "frames":file_info(folder/"frames.zst")}
            (folder/"receipt.json").write_text(json.dumps(receipt))
            with patch("bulk_input.hf_hub_download",side_effect=AssertionError("Worker must not call HF")):
                _,_,_,index,reader=load_local_inputs(plan,1,root)
                try:
                    self.assertEqual(index,packed["stores"])
                    self.assertEqual(reader(0,len(data)),data)
                finally:
                    reader.close()
                (folder/"frames.zst").write_bytes(b"x")
                with self.assertRaisesRegex(ValueError,"checksum"):
                    load_local_inputs(plan,1,root)

if __name__=="__main__":unittest.main()
