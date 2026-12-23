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
        # Exactly 23 hours after last_seen must stay active in scoped mode.
        within_window = "2026-11-25T12:32:19+08:00"
        data=prepare_shop((store,products,quotes),within_window,"a"*64,scoped=True)
        self.assertEqual(data["quick"][8], 1)
        self.assertTrue(data["quick"][11][0][4] & 1)
        self.assertTrue(data["quick"][11][0][4] & 2)
        self.assertTrue(data["quick"][11][0][4] & 8)
        self.assertEqual(data["quick"][10],shop[0]["last_seen"])
        # Exactly 1 second past the 23-hour window must drop out of active stores, searchable items, and current deals.
        expired_now = "2026-11-25T12:32:20+08:00"
        stale = prepare_shop((store,products,quotes),expired_now,"a"*64,scoped=True)
        self.assertEqual(stale["quick"][8], 0)
        self.assertFalse(stale["quick"][11][0][4] & 1)
        self.assertFalse(stale["quick"][11][0][4] & 2)
        self.assertFalse(stale["quick"][11][0][4] & 8)
        # 24 hours later (same slot next day) must also be excluded.
        next_day_same_slot = prepare_shop((store,products,quotes),NOW,"a"*64,scoped=True)
        self.assertEqual(next_day_same_slot["quick"][8], 0)
        self.assertFalse(next_day_same_slot["quick"][11][0][4] & 1)
        self.assertFalse(next_day_same_slot["quick"][11][0][4] & 2)
        self.assertFalse(next_day_same_slot["quick"][11][0][4] & 8)
        # Multi-day stale snapshot (e.g. 3 days old) must also be excluded.
        three_days_later = "2026-11-27T17:35:00+08:00"
        very_stale = prepare_shop((store,products,quotes),three_days_later,"a"*64,scoped=True)
        self.assertEqual(very_stale["quick"][8], 0)
        self.assertFalse(very_stale["quick"][11][0][4] & 1)
        self.assertFalse(very_stale["quick"][11][0][4] & 2)
        self.assertFalse(very_stale["quick"][11][0][4] & 8)
        from frt_serving_preprocess import scoped_for_plan, encode_prepared, decode_prepared
        self.assertTrue(scoped_for_plan({"batch_id": BATCHES[1], "selected_batches": [BATCHES[1]], "staged": {BATCHES[1]: {"scoped": True}}}))
        self.assertFalse(scoped_for_plan({"batch_id": BATCHES[1], "selected_batches": [BATCHES[1]], "staged": {BATCHES[1]: {"scoped": False}}}))
        self.assertTrue(scoped_for_plan({"batch_id": BATCHES[1], "selected_batches": [], "staged": {}, "previous": {"metadata": {"scoped": "1"}, "batches": []}}))
        self.assertTrue(scoped_for_plan({"batch_id": BATCHES[1], "selected_batches": [], "staged": {}, "stores": 100, "previous": {"metadata": {}, "batches": [[BATCHES[1], NOW, 40, 1000, 0, 0]]}}))
        frame = encode_prepared(data)
        self.assertEqual(decode_prepared(frame, sid, "a"*64, within_window, scoped=True)["scoped"], True)
        with self.assertRaises(ValueError):
            decode_prepared(frame, sid, "a"*64, within_window, scoped=False)
        self.assertEqual(result["counts"],{BATCHES[1]:{}})

    def test_batch_id_uses_workflow_run_created_at(self):
        import stream_ingest

        class FakeGH:
            def get(self, path):
                assert path == "/actions/runs/999"
                return {
                    "status": "completed",
                    "conclusion": "failure",
                    "head_branch": "main",
                    "path": ".github/workflows/crawl.yml",
                    "head_sha": "a" * 40,
                    "created_at": "2026-12-22T22:05:00Z",  # 2026-12-23 06:05:00+08:00
                }

            def pages(self, path, key):
                return [
                    {"name": "全台店家去重", "conclusion": "success", "run_attempt": 1,
                     "started_at": "2026-12-22T22:05:30Z", "completed_at": "2026-12-22T22:15:00Z"},
                    {"name": "16｜彙整", "conclusion": "failure", "run_attempt": 1,
                     "started_at": "2026-12-23T00:20:00Z", "completed_at": "2026-12-23T00:25:00Z"},
                ]

        _, _, batch, _, _ = stream_ingest.recovery_evidence(FakeGH(), "999")
        self.assertEqual(batch, "20261223060500")
        src = Path(stream_ingest.__file__).read_text(encoding="utf-8")
        self.assertIn('run = gh.get("/actions/runs/" + source_run)', src)
        self.assertIn('created_at = run.get("created_at")', src)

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

    def test_binary_links_and_25mb_auto_splitting(self):
        import subprocess
        import sys
        from test_direct_db16 import ROOT
        sys.path.insert(0, str(ROOT / "frt/cf-static"))
        import build_shards

        sec_u = "11111111-1111-4111-8111-111111111111"
        sub_u = "22222222-2222-4222-8222-222222222222"
        item1_u = "33333333-3333-4333-8333-333333333333"
        item2_u = "44444444-4444-4444-8444-444444444444"
        store_u = "55555555-5555-4555-8555-555555555555"

        raw_block = build_shards.encode_link_block([
            (101, [
                (0, uuid.UUID(item1_u).bytes, uuid.UUID(sec_u).bytes, uuid.UUID(sub_u).bytes),
                (5, uuid.UUID(item2_u).bytes, uuid.UUID(sec_u).bytes, uuid.UUID(sub_u).bytes),
            ]),
        ])
        gz_block = gzip.compress(raw_block, compresslevel=9, mtime=0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cells_dir = root / "cells"
            hist_dir = root / "hist"

            # 1) Quadtree split across 4 quadrants when cell exceeds tiny test limit
            names = [f"UniqueProductName_{i}_" + ("X" * 24) for i in range(40)]
            descs = [f"UniqueDesc_{i}_" + ("Y" * 30) for i in range(40)]
            stores = []
            items = {}
            coords = [
                (25.005, 121.525),
                (25.005, 121.555),
                (25.035, 121.525),
                (25.035, 121.555),
            ]
            for si, (lat, lon) in enumerate(coords, 1):
                stores.append([si, store_u, f"Shop {si}", "台北市", "大安區", lat, lon, 4.8, 100, si, f"shop {si}", 10, 10, 10, 0, 0, 0, 0, 0, 0, 0, 10, "addr", "https://www.ubereats.com/tw/store/s/abc"])
                items[str(si)] = [[j, (si - 1) * 10 + j, 0, 1, 1, 0, 0, 0, 0, 0, (si - 1) * 10 + j, 100, 100, None, 100, 1, None, "", "", None, 0, 0, 3, 0, 100, 100, 0, 0, None, None, -1, -1, -1, 0, 0, 1] for j in range(10)]

            ck = build_shards.cell_key(25.005, 121.525)
            meta, updates = build_shards.write_cell_shard(cells_dir, ck, names, descs, stores, items, max_file_bytes=600)
            self.assertIn("sub", meta)
            self.assertGreaterEqual(len(meta["sub"]), 2)
            self.assertEqual(len(updates), 4)
            for p in cells_dir.rglob("*.gz"):
                self.assertLess(p.stat().st_size, 600)

            # 2) Multi-part fallback when all stores share identical coordinates
            same_dir = root / "same"
            same_stores = [[si, store_u, f"Same {si}", "台北市", "大安區", 25.01, 121.53, 4.8, 100, si, f"same {si}", 10, 10, 10, 0, 0, 0, 0, 0, 0, 0, 10, "addr", "https://www.ubereats.com/tw/store/s/abc"] for si in range(1, 5)]
            mp_meta, _ = build_shards.write_cell_shard(same_dir, ck, names, descs, same_stores, items, max_file_bytes=600)
            self.assertGreater(mp_meta.get("parts", 1), 1)
            for p in same_dir.rglob("*.gz"):
                self.assertLess(p.stat().st_size, 600)

            # 3) Multi-part history bucket split
            bdata = {str(si): {str(j): [[f"{si:02x}{j:02x}", 10000 + si * 100 + j, 0, 1, 0, 1, 10000 + si * 100 + j]] for j in range(20)} for si in range(1, 9)}
            _, _, hparts = build_shards.write_hist_bucket(hist_dir, 7, bdata, max_file_bytes=600)
            self.assertGreater(hparts, 1)
            for p in hist_dir.rglob("*.gz"):
                self.assertLess(p.stat().st_size, 600)

            # 4) Verify Node.js client decodes FRTL binary links, merges multi-part cells, and resolves quadtree
            link_path = root / "000.bin.gz"
            link_path.write_bytes(gz_block)
            script = f"""
import fs from 'node:fs';
import zlib from 'node:zlib';
import assert from 'node:assert/strict';
const src = fs.readFileSync({json.dumps(str(ROOT / "frt/cf-static/static-catalog-client.js"))}, 'utf8');
const fn = new Function(
  src.replace(/^export\\s+/gm, '') + '\\nreturn {{ decodeLinkBlock, lookupBlockLink, buildItemOrderUrl, mergeCellParts }};'
);
const {{ decodeLinkBlock, lookupBlockLink, buildItemOrderUrl, mergeCellParts }} = fn();
const raw = new Uint8Array(zlib.gunzipSync(fs.readFileSync({json.dumps(str(link_path))})));
const block = decodeLinkBlock(raw);
const l0 = lookupBlockLink(block, 101, 0);
const l5 = lookupBlockLink(block, 101, 5);
assert.deepEqual(l0, {{ itemUuid: {json.dumps(item1_u)}, sectionUuid: {json.dumps(sec_u)}, subsectionUuid: {json.dumps(sub_u)} }});
assert.deepEqual(l5, {{ itemUuid: {json.dumps(item2_u)}, sectionUuid: {json.dumps(sec_u)}, subsectionUuid: {json.dumps(sub_u)} }});
assert.equal(lookupBlockLink(block, 101, 99), null);
const url = buildItemOrderUrl('https://www.ubereats.com/tw/store/s/abc', {json.dumps(store_u)}, null, l5);
const ctx = JSON.parse(new URL(url).searchParams.get('modctx'));
assert.equal(ctx.itemUuid, {json.dumps(item2_u)});
assert.equal(ctx.sectionUuid, {json.dumps(sec_u)});
assert.equal(ctx.subsectionUuid, {json.dumps(sub_u)});

const partFiles = fs.readdirSync({json.dumps(str(same_dir))}).filter(f => f.endsWith('.json.gz')).sort();
const parts = partFiles.map(f => JSON.parse(zlib.gunzipSync(fs.readFileSync({json.dumps(str(same_dir))} + '/' + f))));
const merged = mergeCellParts(parts);
assert.equal(merged.stores.length, 4);
let totalItems = 0;
for (const [sidStr, arr] of Object.entries(merged.items)) {{
  totalItems += arr.length;
  for (const it of arr) {{
    assert.ok(merged.names[it[1]].startsWith('UniqueProductName_'));
    assert.ok(merged.descs[it[10]].startsWith('UniqueDesc_'));
  }}
}}
assert.equal(totalItems, 40);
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
            for static, direct in [(False, False), (True, False), (True, True)]:
                folder = root/f"{static}-{direct}"
                state = StateCollection(root/"direct/state",plan)
                try:
                    build_native(state,folder/"native",roster,static=static,direct_static=direct)
                finally:
                    state.close()
                run_projection(folder/"native",folder/"proj")
                report = build_from_native(folder/"native",folder/"proj",folder/"shards")
                self.assertGreater(report["products"],0)
                output = folder/"shards/data"/report["generation"]
                data = {}
                for p in output.rglob("*.gz"):
                    raw = gzip.decompress(p.read_bytes())
                    rel = str(p.relative_to(output))
                    data[rel] = raw if rel.endswith(".bin.gz") else json.loads(raw)
                for key in ["generation","sha256"]:
                    data["manifest.json.gz"].pop(key)
                results.append(data)
            self.assertEqual(results[0],results[1])
            self.assertEqual(results[0],results[2])
