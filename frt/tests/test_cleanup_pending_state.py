"""03 never deletes the resumable journal's data files."""
import sys,unittest
from datetime import datetime,timezone
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"sql-serving"))
from cleanup import selection,STATE,PENDING

def state(batch):
    return {"format":"frt-incremental-state-v1","retention_days":60,"batch_id":batch,
      "db":{"backend":"supabase","batch":batch},
      "state":{k:{"path":f"State/versions/{batch}/42/{k}.zst"} for k in ("pack","index")}}

class CleanupPendingTests(unittest.TestCase):
    def setUp(self):
        self.old=state("20261203063000");self.new=state("20261205183000")
        self.pending={"prior":self.old,"receipt":self.new}
        self.paths={STATE,PENDING,*[v["path"] for x in (self.old,self.new) for v in x["state"].values()],
          "DB/old.sqlite","State/versions/20261201063000/1/pack.zst"}
    def test_keeps_current_and_pending_packs(self):
        self.assertEqual(selection(self.paths,self.old,datetime(2026,12,6,tzinfo=timezone.utc),self.pending),
          ["DB/old.sqlite","State/versions/20261201063000/1/pack.zst"])
    def test_refuses_unread_pending_journal(self):
        with self.assertRaisesRegex(ValueError,"must be inspected"):
            selection(self.paths,self.old)
    def test_refuses_missing_pending_pack(self):
        with self.assertRaisesRegex(ValueError,"pending State missing"):
            selection(self.paths-{self.new["state"]["pack"]["path"]},self.old,pending=self.pending)
    def test_refuses_pending_prior_mismatch(self):
        with self.assertRaisesRegex(ValueError,"inconsistent"):
            selection(self.paths,self.old,pending=dict(self.pending,prior=self.new))
    def test_no_pending_keeps_only_active_state(self):
        paths=self.paths-{PENDING,*[v["path"] for v in self.new["state"].values()]}
        self.assertEqual(selection(paths,self.old),["DB/old.sqlite","State/versions/20261201063000/1/pack.zst"])
if __name__=="__main__":unittest.main()
