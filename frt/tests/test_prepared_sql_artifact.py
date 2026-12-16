"""Offline regression: the persisted upload archive contains exact chunks."""
import hashlib
import json
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"sql-serving"))
from publish import SOURCE_COLUMNS,load_prepared,raw_chunk_payload,prepare,rows_for,RemoteTransport

class PreparedSpoolTest(unittest.TestCase):
    def test_roundtrip_and_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);spool=root/"spool";spool.mkdir()
            names={"FRT_"+t for t in SOURCE_COLUMNS}|{"FRT_delivery_scope","FRT_search_store","FRT_search_text","FRT_search_time"}
            tables={name:{"chunks":0,"rows":0,"sha256":[]} for name in names}
            table="FRT_relational_stores";folder=spool/table;folder.mkdir()
            data=b'[{"id":1}]';chunk=folder/"00000.json";chunk.write_bytes(data)
            tables[table]={"chunks":1,"rows":1,"sha256":[hashlib.sha256(data).hexdigest()]}
            manifest={"batch":"20261208063000","sha256":"a"*64,"tables":tables}
            (root/"manifest.json").write_text(json.dumps(manifest))
            gen,actual=load_prepared(spool)
            self.assertEqual(gen,"20261208063000_"+"a"*16)
            self.assertEqual(actual,manifest)
            self.assertTrue(all((spool/name).is_dir() for name in names))
            chunk.write_bytes(b'[]')
            with self.assertRaisesRegex(ValueError,"checksum mismatch"):load_prepared(spool)

    def test_raw_chunk_payload(self):
        raw='[{"name":"繁體中文","payload":"\\\\x12","n":1}]'
        meta={'table':'FRT_dictionary','chunk':0,'sha256':'a'*64}
        self.assertEqual(json.loads(raw_chunk_payload(meta,raw)),{**meta,'rows':json.loads(raw)})
        with self.assertRaises(ValueError):raw_chunk_payload(meta,'{}')

    def test_v3_real_prepare(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);src=root/'native';proj=root/'projection';spool=root/'spool'
            for p in (src,proj,spool):p.mkdir()
            def lines(p,rows):
                p.write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows),encoding='utf-8')
            counts={'stores':2,'searchable_links':2}
            rows={t:[] for t in SOURCE_COLUMNS}
            rows['relational_meta']=[{'key':k,'value':json.dumps(v)} for k,v in {'batch':'20261208063000','format':'foodradar-relational-overlay-v10','counts':counts}.items()]
            rows['relational_stores']=[dict(id=i,uuid='\\x'+f'{i:032x}',name='店'+str(i),city='台北',locality='中正',lat=25.0,lon=121.0,rating=4.0,review_count=3,active=1) for i in (1,2)]
            identity=hashlib.sha256();inventory={}
            for t in sorted(rows):
                p=src/(t+'.jsonl');lines(p,rows[t]);h=hashlib.sha256(p.read_bytes()).digest()
                inventory[t]={'rows':len(rows[t]),'sha256':h.hex()};identity.update(t.encode()+b'\0'+h)
            (src/'manifest.json').write_text(json.dumps({'format':'frt-native-rows-v1','sha256':identity.hexdigest(),'tables':inventory,'source_bytes':1}))
            lines(proj/'store-search.jsonl',[{'id':i,'name_rank':i,'search_norm':'店'} for i in (1,2)])
            (proj/'geo.json').write_text(json.dumps({'geo':[[1,25.0,121.0,True,1,1,1,0,1,0,0,0,4.0],[2,None,121.0,False,1,1,1,0,0,0,0,0,None]],'points':[[10,25.0,121.0,[1]],[11,25.01,121.0,[1]],[12,25.0,121.01,[1]]],'triangles':[[10,11,12,25.0,121.0,25.01,121.0,25.0,121.01]]}))
            lines(proj/'search.jsonl',[[1,[1],[1],[1],[1],[0],[0],[0.123456789012345],[1],[1]],[2,[1],[1],[1],[0],[0],[0],[0],[1],[1]]])
            lines(proj/'search-text.jsonl',[{'kind':0,'segment':0,'vals':[],'norms':['商品'],'ranks':[1]},{'kind':1,'segment':0,'vals':['分類'],'norms':['分類'],'ranks':[]}])
            (proj/'timestamps.json').write_text('[null,0]')
            (proj/'expected.json').write_text(json.dumps({'stores':2,'products':2,'cases':[]}))
            gen,m=prepare(src,proj,spool)
            (root/'manifest.json').write_text(json.dumps(m))
            self.assertEqual(load_prepared(spool),(gen,m))
            self.assertNotIn('FRT_geo_scope',m['tables'])
            meta_rows=json.loads((spool/'FRT_relational_meta'/'00000.json').read_text())
            self.assertEqual(json.loads(next(x['value'] for x in meta_rows if x['key']=='delivery_triangles')),[[10,11,12,25.0,121.0,25.01,121.0,25.0,121.01]])
            rr=json.loads((spool/'FRT_relational_stores'/'00000.json').read_text())
            self.assertEqual(len(rr),2)
            self.assertEqual(rr[0]['geo_override'],False)
            self.assertEqual(rr[1]['geo_override'],True)
            self.assertIsNone(rr[1]['geo_lat'])
            self.assertIsNone(rr[1]['geo_rating'])
            self.assertEqual(rr[1]['geo_active'],False)
            self.assertEqual(rr[1]['active'],1)
            sr=json.loads((spool/'FRT_search_store'/'00000.json').read_text())
            self.assertEqual(sr[0]['ver_ords'],[0])
            self.assertEqual(sr[0]['ver_vals'],[0.123456789012345])
            self.assertEqual(sr[0]['disc_ords'],[])
            self.assertEqual(sr[1]['flags'],[0])
            tr=json.loads((spool/'FRT_search_text'/'00000.json').read_text())
            self.assertEqual(tr[0]['vals'],[])
            self.assertEqual(tr[1]['ranks'],[])
            # Projection changes must produce a different immutable generation.
            lines(proj/'store-search.jsonl',[{'id':i,'name_rank':i,'search_norm':'不同'} for i in (1,2)])
            other=root/'other';other.mkdir()
            self.assertNotEqual(prepare(src,proj,other)[0],gen)

    def test_gateway_retry_520(self):
        t=RemoteTransport.__new__(RemoteTransport)
        t.endpoint='https://fixture.invalid';t.publishable_key='fixture';t.get_token=Mock(return_value='fixture')
        t.session=Mock()
        failure=SimpleNamespace(ok=False,status_code=520,headers={},text='gateway')
        success=SimpleNamespace(ok=True,json=lambda:{'status':'received'})
        t.session.post.side_effect=[failure,success]
        with patch('time.sleep') as sleep:
            self.assertEqual(t.call('chunk','g',{'table':'FRT_search_store','chunk':73}),{'status':'received'})
        self.assertEqual(t.session.post.call_count,2)
        self.assertEqual(t.session.post.call_args_list[0].kwargs['data'],t.session.post.call_args_list[1].kwargs['data'])
        sleep.assert_called_once_with(1)

    def test_invalid_upload_not_retried(self):
        t=RemoteTransport.__new__(RemoteTransport)
        t.endpoint='https://fixture.invalid';t.publishable_key='fixture';t.get_token=Mock(return_value='fixture')
        t.session=Mock()
        t.session.post.return_value=SimpleNamespace(ok=False,status_code=400,headers={},text='invalid chunk')
        with self.assertRaisesRegex(ValueError,'HTTP 400'):
            t.call('chunk','g',{})
        self.assertEqual(t.session.post.call_count,1)

    def test_rpc_chunk_limits(self):
        from publish import validate_upload_chunk
        validate_upload_chunk('test',0,'[{}]')
        with self.assertRaisesRegex(ValueError,'raw limit'):
            validate_upload_chunk('test',0,'['+'a'*3_999_999+']')
        with self.assertRaisesRegex(ValueError,'envelope limit'):
            validate_upload_chunk('test',0,json.dumps([chr(92)*1_550_000]))

    def test_workflow_gates_upload(self):
        workflow=(Path(__file__).resolve().parents[2]/".github/workflows/crawl.yml").read_text()
        self.assertEqual(workflow.count("name: frt-sql-staging"),1)
        self.assertNotIn("name: frt-db16-state",workflow)
        self.assertLess(workflow.index("--prepare-only"),workflow.index("name: frt-sql-staging"))
        self.assertLess(workflow.index("name: frt-sql-staging"),workflow.index("--publish-staging"))
        self.assertIn("if-no-files-found: error",workflow[workflow.index("name: frt-sql-staging"):workflow.index("--publish-staging")])

if __name__=="__main__":unittest.main()
