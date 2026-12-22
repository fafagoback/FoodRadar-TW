"""Exercise actual DB16 output and commit history without SQL or network."""
import json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/p) for p in ("frt/sql-serving","frt/cf-static","frt/tests","src","src/fr_db")]
from test_helpers import fixture,merge_verified
import history_checkpoint as h
import state_recovery as r

class HistoryCheckpointTests(unittest.TestCase):
    def test_real_verified_state_saved_before_sql(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            artifacts,registry,plan,_=fixture(root)
            verified=root/"verified"
            merge_verified(artifacts,registry,verified,plan,workers=2)
            files={}
            class API:
                def repo_info(self,**kwargs):return type("Info",(),{"sha":str(len(files))})()
                def file_exists(self,repo,path,**kwargs):return path in files
            api=API()
            def upload(api,repo,path,source):
                files[path]=source.read_bytes()
            def read(api,repo,path,rev):return files.get(path)
            def write(api,repo,path,value,rev,clear_pending=False):
                self.assertEqual(rev,str(len(files)))
                files[path]=value
            with patch.object(h,"upload_verified",upload),patch.object(r,"read",read),patch.object(r,"write",write),patch.object(r,"active_version",create=True,side_effect=AssertionError("SB must not be consulted")):
                receipt=h.persist(verified,plan,api)
                self.assertEqual(receipt["batch_id"],plan["batch_id"])
                self.assertEqual(files[r.COMPUTED],receipt)
                self.assertEqual(json.loads((verified/"history-commit.json").read_text()),receipt)
                self.assertEqual(h.persist(verified,plan,api),receipt)
                self.assertNotIn(r.STATE,files)
                self.assertNotIn(r.PENDING,files)
                # Invalid pack length cannot be promoted even on retry.
                with (verified/"state/stores.pack.zst").open("ab") as out:out.write(b"x")
                with self.assertRaisesRegex(ValueError,"pack size"):h.persist(verified,plan,api)

    def test_rebuild_db_reuses_committed_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            artifacts,registry,plan,_=fixture(root)
            verified=root/"verified"
            merge_verified(artifacts,registry,verified,plan,workers=2)
            prior={
                "format":"frt-incremental-state-v1",
                "batch_id":plan["batch_id"],
                "batches":[],
                "retention_days":60,
                "state":{
                    "pack":{"path":f"State/versions/{plan['batch_id']}/old/stores.pack.zst","sha256":"a"*64,"bytes":123},
                    "index":{"path":f"State/versions/{plan['batch_id']}/old/stores.index.json.zst","sha256":"b"*64,"bytes":45},
                },
            }
            files={r.STATE:{**prior,"db":{"backend":"cf-static","batch":plan["batch_id"]}},
                   r.COMPUTED:prior,
                   prior["state"]["pack"]["path"]:b"old-pack",
                   prior["state"]["index"]["path"]:b"old-index"}
            uploads=[]
            class API:
                def repo_info(self,**kwargs):return type("Info",(),{"sha":str(len(files))})()
                def file_exists(self,repo,path,**kwargs):return path in files
            api=API()
            def upload(api,repo,path,source):
                uploads.append(path);files[path]=source.read_bytes()
            def read(api,repo,path,rev):return files.get(path)
            def write(api,repo,path,value,rev,clear_pending=False):
                files[path]=value
            rebuild_plan={**plan,"selected_batches":[],"previous":prior}
            with patch.object(h,"upload_verified",upload),patch.object(r,"read",read),patch.object(r,"write",write):
                receipt=h.persist(verified,rebuild_plan,api)
                self.assertEqual(receipt,prior)
                self.assertEqual(uploads,[])
                # A normal crawl with selected_batches must still reject same-batch checksum mismatch.
                with self.assertRaisesRegex(ValueError,"Conflicting historical State|Same-batch State checksum mismatch"):
                    h.persist(verified,{**plan,"previous":prior},api)
if __name__=="__main__":unittest.main()
