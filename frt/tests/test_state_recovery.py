"""No live network: failure between SB activation and HF pointer commit."""
import importlib.util,sys,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"frt/sql-serving"))
import state_recovery as recovery

def state(batch, suffix):
    sha=suffix*64
    return {"batch_id":batch,"db":{"batch":batch,"generation":batch+"_"+sha[:16],"sha256":sha},"state":{"pack":{"path":"pack-"+batch},"index":{"path":"index-"+batch}}}
class API:
    def __init__(self,files):
        self.files=files
        self.rev=0
        self.fail=False
    def file_exists(self,repo,path,**kwargs):
        return path in self.files
    def repo_info(self,**kwargs):
        return type("Info",(),{"sha":str(self.rev)})()
class StateRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.old=state("20261203063000","a");self.new=state("20261203183000","b")
        self.api=API({recovery.STATE:self.old,recovery.PENDING:{"prior":self.old,"receipt":self.new},
            **{x["path"]:True for x in self.new["state"].values()}})
        self.calls=[]
        def read(api,repo,path,rev):return api.files.get(path)
        def write(api,repo,path,value,rev,clear_pending=False):
            if api.fail:raise OSError("simulated HF write failure")
            self.assertEqual(rev,str(api.rev))
            self.calls.append(path)
            api.files[path]=value
            if clear_pending:api.files.pop(recovery.PENDING)
            api.rev+=1
        for name,fn in (("read",read),("write",write)):
            p=patch.object(recovery,name,fn);p.start();self.addCleanup(p.stop)
    def test_failed_hf_commit_recovers_before_next_plan(self):
        self.api.fail=True
        with self.assertRaises(OSError):recovery.recover(self.api,"repo",self.new["db"])
        self.assertEqual(self.api.files[recovery.STATE],self.old)
        self.api.fail=False
        self.assertEqual(recovery.recover(self.api,"repo",self.new["db"]),self.new)
        self.assertNotIn(recovery.PENDING,self.api.files)
        self.assertEqual(recovery.recover(self.api,"repo",self.new["db"]),self.new)
        self.assertEqual(len(self.calls),1)
    def test_db16_receipt_json_roundtrip_with_batch_tuples(self):
        draft={**self.new,"batches":[("20261203183000","2026-12-03T18:30:00+08:00",1,2,0,0)]}
        persisted=recovery.canonical_receipt(draft)
        self.assertNotEqual(draft,persisted)
        self.api.files[recovery.PENDING]["receipt"]=persisted
        self.assertEqual(recovery.recover(self.api,"repo",self.new["db"]),recovery.canonical_receipt(draft))
        self.assertEqual(recovery.recover(self.api,"repo",self.new["db"]),persisted)
        self.assertNotEqual(recovery.canonical_receipt({**draft,"batches":[]}),persisted)
    def test_unactivated_pending_is_not_committed(self):
        self.assertEqual(recovery.recover(self.api,"repo",self.old["db"]),self.old)
        self.assertFalse(self.calls)
    def test_wrong_generation_fails_closed(self):
        with self.assertRaises(ValueError):recovery.recover(self.api,"repo",state("20261204183000","c")["db"])
        self.assertFalse(self.calls)
    def test_missing_state_pack_fails_closed(self):
        del self.api.files[self.new["state"]["pack"]["path"]]
        with self.assertRaises(ValueError):recovery.recover(self.api,"repo",self.new["db"])
        self.assertFalse(self.calls)
if __name__=="__main__":unittest.main()
