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
        self.assertEqual(result["shop"][1:],shop[1:])
        from frt_serving_preprocess import prepare_shop
        store,products,quotes = copy.deepcopy(shop)
        product = products[0]
        product.update(price_evidence_status="VERIFIED_MENU",menu_quote_effective_price=70,
                       price=70,seven_day_reference_price=100,seven_day_discount_pct=30,
                       seven_day_is_price_deal=1,is_open=1,delivery_available=1,catalog_web="{}")
        store["is_open"]=1
        data=prepare_shop((store,products,quotes),NOW,"a"*64,scoped=True)
        self.assertTrue(data["quick"][11][0][4] & 2)
        self.assertTrue(data["quick"][11][0][4] & 8)
        self.assertEqual(data["quick"][10],shop[0]["last_seen"])
        # Exactly 1 second past the 24-hour window must drop out of current deals.
        expired_now = "2026-11-25T13:32:20+08:00"
        stale = prepare_shop((store,products,quotes),expired_now,"a"*64,scoped=True)
        self.assertFalse(stale["quick"][11][0][4] & 2)
        self.assertFalse(stale["quick"][11][0][4] & 8)
        # Multi-day stale snapshot (e.g. 3 days old) must also be excluded.
        three_days_later = "2026-11-27T17:35:00+08:00"
        very_stale = prepare_shop((store,products,quotes),three_days_later,"a"*64,scoped=True)
        self.assertFalse(very_stale["quick"][11][0][4] & 2)
        self.assertFalse(very_stale["quick"][11][0][4] & 8)
        from frt_serving_preprocess import scoped_for_plan, encode_prepared, decode_prepared
        self.assertTrue(scoped_for_plan({"batch_id": BATCHES[1], "selected_batches": [BATCHES[1]], "staged": {BATCHES[1]: {"scoped": True}}}))
        self.assertFalse(scoped_for_plan({"batch_id": BATCHES[1], "selected_batches": [BATCHES[1]], "staged": {BATCHES[1]: {"scoped": False}}}))
        self.assertTrue(scoped_for_plan({"batch_id": BATCHES[1], "selected_batches": [], "staged": {}, "previous": {"metadata": {"scoped": "1"}, "batches": []}}))
        self.assertTrue(scoped_for_plan({"batch_id": BATCHES[1], "selected_batches": [], "staged": {}, "stores": 100, "previous": {"metadata": {}, "batches": [[BATCHES[1], NOW, 40, 1000, 0, 0]]}}))
        frame = encode_prepared(data)
        self.assertEqual(decode_prepared(frame, sid, "a"*64, NOW, scoped=True)["scoped"], True)
        with self.assertRaises(ValueError):
            decode_prepared(frame, sid, "a"*64, NOW, scoped=False)
        self.assertEqual(result["counts"],{BATCHES[1]:{}})

    def test_item_deep_link(self):
        import base64
        import subprocess
        from test_direct_db16 import ROOT, IDS, PID
        sec_uuid = "11111111-1111-4111-8111-111111111111"
        sub_uuid = "22222222-2222-4222-8222-222222222222"
        item_b64 = base64.urlsafe_b64encode(uuid.UUID(PID).bytes).decode("ascii").rstrip("=")
        store_url = "https://www.ubereats.com/tw/store/watsons-test/abc123"
        script = f"""
import fs from 'node:fs';
import assert from 'node:assert/strict';
const src = fs.readFileSync({json.dumps(str(ROOT / "frt/cf-static/static-catalog-client.js"))}, 'utf8');
const fn = new Function(
  src.replace(/^export\\s+/gm, '') + '\\nreturn {{ b64ToUuid, buildItemOrderUrl }};'
);
const {{ b64ToUuid, buildItemOrderUrl }} = fn();
assert.equal(b64ToUuid({json.dumps(item_b64)}), {json.dumps(PID)});
const cell = {{ uuids: [{json.dumps(sec_uuid)}, {json.dumps(sub_uuid)}] }};
const url = buildItemOrderUrl({json.dumps(store_url)}, {json.dumps(IDS[0])}, cell, [{json.dumps(item_b64)}, 0, 1]);
const parsed = new URL(url);
assert.equal(parsed.searchParams.get('mod'), 'quickView');
assert.equal(parsed.searchParams.get('ps'), '1');
const ctx = JSON.parse(parsed.searchParams.get('modctx'));
assert.deepEqual(ctx, {{
  storeUuid: {json.dumps(IDS[0])},
  sectionUuid: {json.dumps(sec_uuid)},
  subsectionUuid: {json.dumps(sub_uuid)},
  itemUuid: {json.dumps(PID)},
  showSeeDetailsCTA: true,
}});
assert.equal(buildItemOrderUrl({json.dumps(store_url)}, {json.dumps(IDS[0])}, cell, null), {json.dumps(store_url)});
assert.equal(buildItemOrderUrl('https://example.com/shop', {json.dumps(IDS[0])}, cell, [{json.dumps(item_b64)}, 0, 1]), 'https://example.com/shop');
"""
        subprocess.run(["node", "--input-type=module", "-e", script], check=True)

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
