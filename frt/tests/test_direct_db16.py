"""Compare DB16 direct State to the old SQLite path without contacting SB/HF."""
import csv
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/p) for p in ("frt/sql-serving", "src", "src/fr_db", "tests", "scripts")]
import zstandard as zstd
from compact_direct import open_collection
from compact_checkpoint import binary_uuid
from db_16 import merge_artifacts
from db_store_result import compute_store
from direct_db16 import merge_verified
from direct_state import StateCollection, ServingCache, load_serving_source
from fr_db.compact_web_adapter import load_serving_source as old_source
from native import build_native, TRANSIENT_FORMAT, SqlStoreWriter
from state_pack import encode_shop
from test_packed_updates import document
from verified_prices import quote_from_native_item

BATCHES = ["20261124133219", "20261125133219"]
NOW = "2026-11-25T13:32:19+08:00"
IDS = ["ffffffff-ffff-4fff-8fff-ffffffffffff", "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"]
PID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def production_points(ids):
    cfg=json.loads((ROOT/'config.json').read_text())
    with (ROOT/cfg['scan_points_csv']).open(encoding='utf-8',newline='') as f:
        return [[row['id'],float(row['latitude']),float(row['longitude']),sorted(ids)] for row in csv.DictReader(f)]


def fixture(root,ids=IDS,preprocessed=False):
    root.mkdir()
    plan = {"source_run_id":"123", "stores":len(ids), "weights":dict.fromkeys(ids,1),
            "batch_id":BATCHES[-1], "selected_batches":BATCHES, "previous":None,
            "retention_at":NOW}
    registry = []
    for i,sid in enumerate(ids):
        snapshots=[]
        for j,batch in enumerate(BATCHES):
            doc=document(sid,[PID])
            doc["geo"] = {"latitude":25.04, "longitude":121.52}
            item=doc["hasMenu"]["hasMenuSection"][0]["hasMenuItem"][0]
            price=100 if j==0 else 70
            item["offers"]["price"]=price
            item["verified_price"]=quote_from_native_item({
                "uuid":PID,"title":item["name"],"price":price*100,
                "catalogItemAnalyticsData":{"promoType":None}})
            snapshots.append((batch,doc,False))
        record=compute_store(sid,snapshots,retention_at=datetime.fromisoformat(NOW))
        shop=record.pop("shop")
        raw,frame=encode_shop(sid,shop)
        record["frame"]=[0,len(frame),hashlib.sha256(raw).hexdigest(),hashlib.sha256(frame).hexdigest()]
        if preprocessed:
            from frt_serving_preprocess import prepare_shop, encode_prepared, latest_for_plan
            payload=encode_prepared(prepare_shop(shop,latest_for_plan(plan),record["frame"][2]))
            record["serving"]=[0,len(payload),hashlib.sha256(payload).hexdigest()]
        line=(json.dumps(record,ensure_ascii=False,separators=(",",":"))+"\n").encode()
        name=f"frt-db-output-123-{i:02d}"
        path=root/name
        path.mkdir()
        (path/"state.frames.zst").write_bytes(frame)
        if preprocessed:(path/"serving.frames.zst").write_bytes(payload)
        (path/"stores.jsonl.zst").write_bytes(zstd.ZstdCompressor().compress(line))
        registry.append({"status":"completed","store_uuid":sid,
                         "result":{"artifact":name,"sha256":hashlib.sha256(line).hexdigest()}})
    return plan, registry


class DirectDB16Tests(unittest.TestCase):
    def test_state_and_serving_parity(self):
        from sql_native_layout import transform
        from publish import prepare,rows_for
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            plan,registry=fixture(root/"artifacts")
            legacy=root/"old"/"working.sqlite"
            old_report=merge_artifacts(root/"artifacts",registry,legacy,plan)
            report=merge_verified(root/"artifacts",registry,root/"direct",plan,workers=2)
            self.assertFalse(list((root/"direct").rglob("*.sqlite")))
            for key in ("stores","products","history_prices","verified_tasks","retired_observations"):
                self.assertEqual(old_report[key],report[key],key)
            self.assertEqual((legacy.parent/"state"/"stores.pack.zst").read_bytes(),
                             (root/"direct/state/stores.pack.zst").read_bytes())
            self.assertEqual((legacy.parent/"state"/"stores.index.json.zst").read_bytes(),
                             (root/"direct/state/stores.index.json.zst").read_bytes())
            old=open_collection([legacy])
            new=StateCollection(root/"direct/state",plan)
            try:
                a,arows=old_source(old)
                b,brows=load_serving_source(new)
                self.assertEqual(arows,brows)
                self.assertEqual(a.f_shops,b.f_shops)
                self.assertEqual(a.price_rows,b.price_rows)
                self.assertEqual(a.dicts,b.dicts)
                for sid in IDS:
                    key=binary_uuid(sid)
                    self.assertEqual(a.raw_ph[key],b.raw_ph[key])
                    ah,ap=a.raw_stores[key];bh,bp=b.raw_stores[key]
                    for col in a.s_idx:
                        self.assertEqual(a.get_s(ah,col),b.get_s(bh,col),col)
                    self.assertEqual(len(ap),len(bp))
                    for x,y in zip(ap,bp):
                        for col in a.p_idx:
                            self.assertEqual(a.get_p(x,col),b.get_p(y,col),col)
                source={"batch_id":BATCHES[-1],"source_run_id":"123","source_sha":"a"*40,
                        "discovery_sha256":"b"*64,"raw_receipt_sha256":"c"*64}
                roster={"format":"delivery-roster-v1","source":source,
                        "points":production_points(IDS)}
                roster["sha256"]=hashlib.sha256(json.dumps(roster,ensure_ascii=False,sort_keys=True,
                                   separators=(",",":"),allow_nan=False).encode()).hexdigest()
                aa,bb=root/"old-rows",root/"new-rows"
                r1,r2=build_native(old,aa,roster),build_native(new,bb,roster)
                self.assertEqual(r2['format'],TRANSIENT_FORMAT)
                self.assertEqual(r2['detail_codec'],'native-indexed-v2')
                self.assertEqual(r2['dictionary_codec'],'plain-text-msgpack-v1')
                self.assertEqual(r2['search_codec'],'sql-store-columns-v1')
                self.assertEqual((aa/'search.jsonl').read_bytes(),(bb/'search.jsonl').read_bytes())
                self.assertEqual(r1["counts"],r2["counts"])
                for path in aa.glob("*.jsonl"):
                    other=bb/path.name
                    if path.name=="relational_meta.jsonl":
                        def metadata(p):
                            return {r["key"]:r["value"] for r in map(json.loads,p.read_text().splitlines())
                                    if r["key"]!="original_bytes"}
                        self.assertEqual(metadata(path),metadata(other))
                    else:
                        self.assertEqual(path.read_bytes(),other.read_bytes(),path.name)
                for path in aa.glob('*.bin'):
                    self.assertEqual(path.read_bytes(),(bb/path.name).read_bytes(),path.name)
                compressed=root/'legacy-compressed'
                build_native(new,compressed,roster,legacy_compressed=True)
                old_sql,new_sql=root/'legacy-sql',root/'raw-sql'
                transform(compressed,old_sql);transform(bb,new_sql)
                for path in old_sql.glob('*.jsonl'):
                    self.assertEqual(path.read_bytes(),(new_sql/path.name).read_bytes(),path.name)
                reader=os.environ.get('FRT_TEST_READER_DIR')
                if reader:
                    for source,dest in ((compressed,root/'legacy-projection'),(bb,root/'raw-projection')):
                        dest.mkdir()
                        subprocess.run(['node',str(ROOT/'frt/sql-serving/project.mjs'),str(source),reader,str(dest)],check=True)
                    for path in (root/'legacy-projection').iterdir():
                        other=root/'raw-projection'/path.name
                        if path.name=='geo.json':
                            a_geo,b_geo=json.loads(path.read_text()),json.loads(other.read_text())
                            self.assertEqual(a_geo,b_geo)
                        elif path.name=='search.jsonl':
                            self.assertEqual(list(map(json.loads,path.read_text().splitlines())),list(map(json.loads,other.read_text().splitlines())))
                        else:self.assertEqual(path.read_bytes(),other.read_bytes(),path.name)
                    prepared=[]
                    for sql,projection in ((old_sql,root/'legacy-projection'),(new_sql,root/'raw-projection')):
                        spool=projection/'spool';spool.mkdir()
                        gen,manifest=prepare(sql,projection,spool)
                        prepared.append((gen,manifest))
                        for table,rows in rows_for(sql,projection):
                            expected=[{'generation':gen,**row} for row in rows]
                            actual=[row for path in sorted((spool/table).glob('*.json')) for row in json.loads(path.read_text())]
                            self.assertEqual(expected,actual,table)
                    self.assertEqual(prepared[0],prepared[1], 'identical SQL generation and upload chunk hashes')
                    if os.environ.get('FRT_TEST_POSTGRES')=='1':
                        from measure_capacity import measure
                        from publish import publish
                        gen,manifest=prepared[1]
                        measured=measure(gen,manifest,root/'raw-projection'/'spool',
                            {'version_num':'170006','block_size':'8192','toast':'pglz','encoding':'UTF8','locale':'en-US','provider':'i'},publish,inline=True)
                        self.assertTrue(measured['validated'])
                        print('FRT_END_TO_END_POSTGRES_PASS',flush=True)
                from native_checkpoint import mark_ready,verify
                cp=root/'checkpoint';cp.mkdir();(cp/'rows').symlink_to(bb,target_is_directory=True)
                (cp/'native-report.json').write_text(json.dumps(r2))
                receipt={'batch_id':r2['batch'],'source_run_id':'123','state':{k:{'path':f"State/versions/{r2['batch']}/123/{name}",'sha256':'a'*64,'bytes':1} for k,name in [('pack','stores.pack.zst'),('index','stores.index.json.zst')]}}
                (cp/'state-draft.json').write_text(json.dumps({'receipt':receipt,'counts':r2['counts'],'prior':None}))
                (cp/'db16-report.json').write_text('{}')
                mark_ready(cp);self.assertEqual(verify(cp)[0],r2)
                bad=bb/'dictionary.bin'
                blob=bad.read_bytes();bad.write_bytes(bytes([blob[0]^1])+blob[1:])
                with self.assertRaisesRegex(ValueError,'Native checkpoint payload checksum mismatch'):verify(cp)
                with self.assertRaisesRegex(ValueError,'Binary payload identity mismatch'):
                    transform(bb,root/'corrupt-sql')
            finally:
                old.close()
                new.close()

    def test_worker_token_missing_uses_global_empty_string(self):
        from frt_serving_preprocess import prepare_shop, merge_projection, latest_for_plan, FIELDS
        from relational_overlay_v9 import project_overlay_inventory
        from types import SimpleNamespace
        from state_pack import load_shop
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            plan,registry=fixture(root/"artifacts")
            shops=[]
            for i,row in enumerate(sorted(registry,key=lambda r:r["store_uuid"])):
                sid=row["store_uuid"]
                folder=root/"artifacts"/row["result"]["artifact"]
                frame=(folder/"state.frames.zst").read_bytes()
                raw=zstd.ZstdDecompressor().decompress(frame)
                shop=json.loads(raw)["shop"]
                shop[1][0]["description"]=None if i==0 else ""
                shop[1][0]["category"]=None if i==0 else ""
                shops.append(shop)
            latest=latest_for_plan(plan)
            tokens={f:sorted({p[f] for _,ps,_ in shops for p in ps if isinstance(p.get(f),str)}) for f in FIELDS}
            counts={"stores":len(shops),"products":sum(len(s[1]) for s in shops),
                    "observations":sum(len(s[2]) for s in shops)}
            logical=SimpleNamespace(parts=[SimpleNamespace(d=tokens)],shops=lambda:iter(shops),
                                    stats=lambda:counts,batch_rows=lambda:[(None,latest)])
            original=project_overlay_inventory(logical)
            distributed=merge_projection((prepare_shop(s,latest,"0"*64) for s in shops),tokens,counts)
            for k in ("store_full_rows","fast_shops","price_by_id","counts"):
                self.assertEqual(original[k],distributed[k],k)

    def test_worker_preprocessing_exact_v3_parity_and_corruption(self):
        from sql_native_layout import transform
        from compact_web_v2 import _build_token_pools
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            plan,registry=fixture(root/'original')
            _,prepared_registry=fixture(root/'prepared',preprocessed=True)
            merge_verified(root/'original',registry,root/'baseline',plan,workers=2)
            report=merge_verified(root/'prepared',prepared_registry,root/'distributed',plan,workers=2)
            self.assertEqual(report['worker_preprocessed_stores'],len(IDS))
            a=StateCollection(root/'baseline/state',plan)
            b=StateCollection(root/'distributed/state',plan)
            try:
                sa,ar=load_serving_source(a);sb,br=load_serving_source(b)
                self.assertEqual(ar,br)
                self.assertEqual(sa.f_shops,sb.f_shops)
                self.assertEqual(sa.price_rows,sb.price_rows)
                self.assertEqual(_build_token_pools(sa),_build_token_pools(sb))
                for sid in IDS:
                    key=binary_uuid(sid)
                    self.assertEqual(sa.raw_ph[key],sb.raw_ph[key])
                source={"batch_id":BATCHES[-1],"source_run_id":"123","source_sha":"a"*40,
                        "discovery_sha256":"b"*64,"raw_receipt_sha256":"c"*64}
                roster={"format":"delivery-roster-v1","source":source,
                        "points":production_points(IDS)}
                roster["sha256"]=hashlib.sha256(json.dumps(roster,ensure_ascii=False,sort_keys=True,
                    separators=(",",":"),allow_nan=False).encode()).hexdigest()
                build_native(a,root/'a',roster);build_native(b,root/'b',roster)
                for p in (root/'a').iterdir():
                    self.assertEqual(p.read_bytes(),(root/'b'/p.name).read_bytes(),p.name)
                transform(root/'a',root/'a-sql');transform(root/'b',root/'b-sql')
                for p in (root/'a-sql').iterdir():
                    self.assertEqual(p.read_bytes(),(root/'b-sql'/p.name).read_bytes(),p.name)
            finally:a.close();b.close()
            bad=next((root/'prepared').glob('*/serving.frames.zst'))
            raw=bad.read_bytes();bad.write_bytes(bytes([raw[0]^1])+raw[1:])
            with self.assertRaisesRegex(ValueError,"Corrupted worker serving frame"):
                merge_verified(root/'prepared',prepared_registry,root/'bad',plan,workers=2)

    def test_serving_cache_reads_verified_frame_once_and_falls_back(self):
        from sql_native_layout import transform
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            ids=[str(uuid.UUID(int=i+1,version=4)) for i in range(12)]
            plan,registry=fixture(root/'artifacts',ids)
            merge_verified(root/'artifacts',registry,root/'direct',plan,workers=2)
            source={"batch_id":BATCHES[-1],"source_run_id":"123","source_sha":"a"*40,
                    "discovery_sha256":"b"*64,"raw_receipt_sha256":"c"*64}
            roster={"format":"delivery-roster-v1","source":source,
                    "points":[["100001",25.03,121.56,sorted(ids)]]}
            roster["sha256"]=hashlib.sha256(json.dumps(roster,ensure_ascii=False,sort_keys=True,
                               separators=(",",":"),allow_nan=False).encode()).hexdigest()
            for label,cap in [('cached',0),('fallback',1<<62)]:
                state=StateCollection(root/'direct/state',plan)
                try:
                    with patch.object(ServingCache,'RESERVE',cap):
                        build_native(state,root/label,roster)
                    cache=state._serving_caches[0]
                    if label=='cached':
                        self.assertEqual(state.frame_decodes,len(ids))
                        self.assertEqual(cache.fallback_reads,0)
                        self.assertEqual(len(cache.entries),len(ids))
                    else:
                        self.assertGreater(state.frame_decodes,len(ids))
                        self.assertGreater(cache.fallback_reads,0)
                    transform(root/label,root/(label+'-sql'))
                finally:state.close()
            for path in (root/'cached-sql').glob('*.jsonl'):
                self.assertEqual(path.read_bytes(),(root/'fallback-sql'/path.name).read_bytes(),path.name)

    def test_direct_store_writer_columns_and_deals(self):
        from sql_native_codec import decode
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'search.jsonl'
            writer=SqlStoreWriter(path)
            writer.add('normal',[2,0,11,12,13,1,14,15,16,17,18,None,None])
            writer.add('deal',[2,1,21,22,23,3,24,25,26,27,28,'date',['card']])
            writer.add('normal',[3,0,31,32,33,1,34,35,36,37,38,None,None])
            writer.finish()
            self.assertEqual(list(map(json.loads,path.read_text().splitlines())),
                             [[2,[11,21],[12,22],[13,23],[1,3],[.14,.24],[.15,.25],[.18,.28],[16,26],[17,27]],
                              [3,[31],[32],[33],[1],[.34],[.35],[.38],[36],[37]]])
            self.assertEqual(decode(writer.payloads['sql-deal:2']),[[1,'date',['card']]])
            self.assertEqual((writer.products,writer.deal_count),(3,1))

    def test_worker_writes_exact_frame_without_uncompressed_files(self):
        from unittest.mock import patch,MagicMock
        import live_db_worker as worker
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);sid=IDS[0]
            plan={'source_run_id':'123','stores':1,'weights':{sid:1},
                  'selected_batches':BATCHES,'retention_at':NOW}
            lease={'sid':sid,'store_uuid':sid,'lease_token':'test-token'}
            shop=[{'store_uuid':sid},[{'product_uuid':PID}],[]]
            raw,frame=encode_shop(sid,shop)
            result={'store_uuid':sid,'shop':shop}
            captured={}
            def artifact(_,name,folder):
                captured['frame']=(folder/'state.frames.zst').read_bytes()
                captured['row']=json.loads(zstd.ZstdDecompressor().decompress(
                    (folder/'stores.jsonl.zst').read_bytes(),max_output_size=1000000))
                captured['finalize']=json.loads((folder/'finalize.json').read_text())
                return {'id':7}
            def execute(**kw):
                path,summary=kw['process'](lease)
                self.assertEqual({x.name for x in path.iterdir()},{'shop.frame.zst'})
                self.assertEqual((path/'shop.frame.zst').read_bytes(),frame)
                self.assertEqual(kw['publish'](1,[(lease,(path,summary))]),1)
                self.assertFalse(path.exists())
                return {'committed':1}
            pool=MagicMock()
            with patch.multiple(worker,ROOT=root,identity=MagicMock(return_value=('123',1)),
                    DBTaskPool=MagicMock(return_value=pool),load_inputs=MagicMock(return_value=({},{})),
                    StoreInput=MagicMock(),compute_task=MagicMock(return_value=result),artifact=artifact,
                    execute=execute,diagnostic=MagicMock()),patch.dict(os.environ,{'GITHUB_RUN_ID':'123'}):
                self.assertEqual(worker.run(1,plan),{'committed':1})
            self.assertEqual(captured['frame'],frame)
            self.assertEqual(captured['row']['frame'],[0,len(frame),hashlib.sha256(raw).hexdigest(),hashlib.sha256(frame).hexdigest()])
            pool.finalize_batch.assert_called_once()

    def test_shared_uuid_across_shop_chunks(self):
        from sql_native_layout import transform
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            ids=[str(uuid.UUID(int=i+1,version=4)) for i in range(120)]
            plan,registry=fixture(root/'artifacts',ids)
            merge_verified(root/'artifacts',registry,root/'direct',plan,workers=2)
            state=StateCollection(root/'direct/state',plan)
            try:
                source={"batch_id":BATCHES[-1],"source_run_id":"123","source_sha":"a"*40,
                        "discovery_sha256":"b"*64,"raw_receipt_sha256":"c"*64}
                roster={"format":"delivery-roster-v1","source":source,
                        "points":production_points(ids)}
                roster["sha256"]=hashlib.sha256(json.dumps(roster,ensure_ascii=False,sort_keys=True,
                                   separators=(",",":"),allow_nan=False).encode()).hexdigest()
                old,new=root/'old',root/'new'
                report=build_native(state,new,roster)
                build_native(state,old,roster,legacy_compressed=True)
                self.assertGreater(report['counts']['shop_chunks'],1)
                self.assertGreater(report['counts']['uuid_chunks'],0)
                transform(old,root/'old-sql');transform(new,root/'new-sql')
                for path in (root/'old-sql').glob('*.jsonl'):
                    self.assertEqual(path.read_bytes(),(root/'new-sql'/path.name).read_bytes(),path.name)
                reader=os.environ.get('FRT_TEST_READER_DIR')
                if reader:
                    for src,dest in ((old,root/'old-proj'),(new,root/'new-proj')):
                        dest.mkdir()
                        subprocess.run(['node',str(ROOT/'frt/sql-serving/project.mjs'),str(src),reader,str(dest)],check=True)
                    for name in ('search.jsonl','expected.json','search-text.jsonl','store-search.jsonl'):
                        self.assertEqual([json.loads(x) for x in (root/'old-proj'/name).read_text().splitlines()],
                                         [json.loads(x) for x in (root/'new-proj'/name).read_text().splitlines()],name)
            finally:
                state.close()

    def test_reject_duplicate_and_corrupted_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            plan,registry=fixture(root/"artifacts")
            with self.assertRaisesRegex(ValueError,"duplicate"):
                merge_verified(root/"artifacts",registry+[registry[0]],root/"duplicate",plan,workers=2)
            registry[0]["result"]["sha256"]="0"*64
            with self.assertRaisesRegex(ValueError,"corrupted"):
                merge_verified(root/"artifacts",registry,root/"corrupt",plan,workers=2)

    def test_reject_corrupted_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            plan,registry=fixture(root/"artifacts")
            path=root/"artifacts"/registry[0]["result"]["artifact"]/"state.frames.zst"
            data=path.read_bytes()
            path.write_bytes(bytes([data[0]^1])+data[1:])
            with self.assertRaisesRegex(ValueError,"Corrupted"):
                merge_verified(root/"artifacts",registry,root/"corrupt-frame",plan,workers=2)


if __name__=="__main__":
    unittest.main()
