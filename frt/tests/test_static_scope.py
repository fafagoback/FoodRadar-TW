import gzip
import tempfile
import unittest
import json
import hashlib
import uuid
from pathlib import Path

from test_direct_db16 import (fixture, merge_verified, StateCollection, production_points,
                              build_native, BATCHES)
from release import run_projection, build_from_native


class StaticParity(unittest.TestCase):
    def test_prior_only_store(self):
        from db_worker import compute_task
        from db_store_result import compute_store
        from test_direct_db16 import document, PID, IDS, NOW
        from datetime import datetime
        from types import SimpleNamespace
        import copy
        sid = IDS[0]
        shop = compute_store(sid,[(BATCHES[0],document(sid,[PID]),False)])["shop"]
        inputs = SimpleNamespace(plan={"staged":{BATCHES[1]:{"scoped":True}}},
                                 history=lambda key:copy.deepcopy(shop))
        result = compute_task(sid,[BATCHES[1]],{BATCHES[1]:{}},{},inputs=inputs,
                              retention_at=datetime.fromisoformat(NOW))
        self.assertEqual(result["shop"][0],shop[0])
        self.assertEqual(result["shop"][2],shop[2])
        self.assertEqual(result["counts"],{BATCHES[1]:{}})

    def test_geo_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ids = [str(uuid.UUID(int=i+1,version=4)) for i in range(20)]
            plan,registry = fixture(root/"artifacts",ids,preprocessed=True)
            merge_verified(root/"artifacts",registry,root/"direct",plan,workers=2)
            source = dict(batch_id=BATCHES[-1],source_run_id="123",source_sha="a"*40,
                          discovery_sha256="b"*64,raw_receipt_sha256="c"*64)
            roster = dict(format="delivery-roster-v1",source=source,points=production_points(ids))
            roster["sha256"] = hashlib.sha256(json.dumps(roster,ensure_ascii=False,sort_keys=True,
                                                       separators=(",",":")).encode()).hexdigest()
            results = []
            for static in [False, True]:
                folder = root/str(static)
                state = StateCollection(root/"direct/state",plan)
                try:
                    build_native(state,folder/"native",roster,static=static)
                finally:
                    state.close()
                run_projection(folder/"native",folder/"proj")
                report = build_from_native(folder/"native",folder/"proj",folder/"shards")
                self.assertGreater(report["products"],0)
                output = folder/"shards/data"/report["generation"]
                data = {str(p.relative_to(output)):json.loads(gzip.decompress(p.read_bytes()))
                        for p in output.rglob("*.gz")}
                for key in ["generation","sha256"]:
                    data["manifest.json.gz"].pop(key)
                results.append(data)
            self.assertEqual(results[0],results[1])

