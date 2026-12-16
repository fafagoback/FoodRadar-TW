"""Exercise actual DB16 output and commit history without SQL or network."""
import json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from test_direct_db16 import fixture,merge_verified
import history_checkpoint as h
import state_recovery as r

class HistoryCheckpointTests(unittest.TestCase):
    def test_real_verified_state_saved_before_sql(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            plan,registry=fixture(root/"artifacts")
            verified=root/"verified"
            merge_verified(root/"artifacts",registry,verified,plan,workers=2)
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
if __name__=="__main__":unittest.main()
