"""History checkpoint is independent of SB activation and survives cleanup."""
import sys,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"sql-serving"))
import state_recovery as r
from cleanup import selection

def state(batch,letter):
    return {"format":"frt-incremental-state-v1","batch_id":batch,"batches":[],"retention_days":60,
            "state":{k:{"path":f"State/versions/{batch}/1/{k}.zst","sha256":letter*64,"bytes":1} for k in ("pack","index")}}
class IndependentStateTest(unittest.TestCase):
    def setUp(self):
        self.old=state("20261209063000","a")
        self.old["db"]={"backend":"supabase","batch":self.old["batch_id"]}
        self.new=state("20261209183000","b")
        self.api=self
        self.files={r.STATE:self.old,**{v["path"]:True for s in (self.old,self.new) for v in s["state"].values()}}
        self.rev=0
        def read(api,repo,path,rev):return self.files.get(path)
        def write(api,repo,path,value,rev,clear_pending=False):
            self.assertEqual(rev,str(self.rev));self.files[path]=value;self.rev+=1
        for n,f in (("read",read),("write",write)):
            p=patch.object(r,n,f);p.start();self.addCleanup(p.stop)
    def repo_info(self,**kwargs):return type("Info",(),{"sha":str(self.rev)})()
    def file_exists(self,repo,path,**kwargs):return path in self.files
    def test_commit_without_sb(self):
        with patch.object(r,"active_version",side_effect=AssertionError("SB must not be called")):
            r.commit_computed(self.api,"repo",self.new,self.old)
            self.assertEqual(r.latest_history(self.api,"repo"),self.new)
        self.assertEqual(self.files[r.STATE],self.old)
        self.assertNotIn(r.PENDING,self.files)
    def test_retry_and_no_rollback(self):
        r.commit_computed(self.api,"repo",self.new,self.old)
        r.commit_computed(self.api,"repo",self.new,self.old)
        self.assertEqual(r.commit_computed(self.api,"repo",self.old,allow_older=True),self.new)
        self.assertEqual(self.rev,1)
        with self.assertRaises(ValueError):r.commit_computed(self.api,"repo",self.old)
    def test_cleanup_retains_unpublished_state(self):
        r.commit_computed(self.api,"repo",self.new,self.old)
        paths=set(self.files)|{"State/versions/20261201000000/1/pack.zst"}
        self.assertEqual(selection(paths,self.old,computed=self.new),["State/versions/20261201000000/1/pack.zst"])
    def test_missing_file_does_not_promote(self):
        del self.files[self.new["state"]["pack"]["path"]]
        with self.assertRaises(ValueError):r.commit_computed(self.api,"repo",self.new,self.old)
        self.assertNotIn(r.COMPUTED,self.files)
    def test_stale_plan_cannot_replace_newer_history(self):
        r.commit_computed(self.api,"repo",self.new,self.old)
        later=state("20261210063000","c")
        self.files.update({v["path"]:True for v in later["state"].values()})
        with self.assertRaises(ValueError):r.commit_computed(self.api,"repo",later,self.old)
        self.assertEqual(r.latest_history(self.api,"repo"),self.new)
if __name__=="__main__":unittest.main()
