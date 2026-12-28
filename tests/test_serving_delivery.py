import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"src/fr_db"),str(ROOT/"scripts")]
from fr_db import serving_delivery as sd

class ServingDeliveryTests(unittest.TestCase):
    def test_existing_roster_does_not_depend_on_current_grid(self):
        batch="20261207120000"
        identity={"batch_id":batch,"raw_receipt_sha256":"receipt"}
        plan={"batch_id":batch,"delivery_artifact":{"run_id":"123","identity":identity,
              "roster_sha256":"roster","raw_manifest_sha256":"manifest"}}
        for count in (1558,1694,1):
            roster={"points":[[str(i),25,121,[]] for i in range(count)]}
            with patch.object(sd.subprocess,"run") as run, patch.object(sd.Path,"read_text") as read, \
                 patch.object(sd,"digest",side_effect=["roster","receipt"]), \
                 patch.object(sd,"read_roster",return_value=roster), \
                 patch.dict(os.environ,{"GITHUB_REPOSITORY":"example/FoodRadar-TW"}):
                run.return_value.returncode=0
                read.side_effect=[json.dumps({"discovery_points":[]}),json.dumps({"manifest_sha256":"manifest"})]
                self.assertIs(sd.delivery_for_plan(plan),roster)

    def test_expired_roster_uses_capture_coordinates_not_latest_grid(self):
        cfg={"discovery_points":[{"id":"new"}]}
        with patch.dict(os.environ,{"GITHUB_REPOSITORY":"example/FoodRadar-TW"}), \
             patch.object(sd.subprocess,"check_output",side_effect=[
                 '{"scan_points_csv":"old.csv"}',"id,latitude,longitude,county\n7,25,121,台北市\n"]) as get:
            self.assertEqual(sd._raw_source_points(cfg,"a"*40),
                [{"id":"7","latitude":25.0,"longitude":121.0,"county":"台北市"}])
            self.assertIn("ref="+"a"*40,get.call_args.args[0][2])

    def test_bucket_backend_fallback_uses_hf_storage(self):
        import tempfile
        import hf_storage
        batch="20261228092452"
        sha="b"*40
        cfg={
            "hf_repo_id":"hub-google/Foodradar-TW",
            "hf_storage_backend":"bucket",
            "hf_live_bucket_id":"hub-google/foodradar-tw-archive",
            "hf_live_prefix":"live",
            "discovery_points":[{"id":"1","latitude":25.0,"longitude":121.0,"county":"台北市"}],
        }
        plan={"batch_id":batch,"source_run_id":"52202047003"}
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            ix_path=root/"index.json.zst"
            ix_path.write_bytes(b"idx")
            ix_hash=sd.digest(ix_path)
            manifest_json=json.dumps({
                "index_path":f"Raw/{batch}/index.json.zst",
                "index_sha256":ix_hash,
                "archive_path":f"Raw/{batch}/capture.frames.zst",
            })
            manifest_path=root/"manifest.json"
            manifest_path.write_text(manifest_json)
            downloaded=[]
            def fake_download(api,name,*,rev=None,cfg=None,repo_override=None,**kw):
                downloaded.append((name,rev))
                return manifest_path if name.endswith("manifest.json") else ix_path
            fake_roster={"points":[["1",25.0,121.0,[]]]}
            with patch.object(sd.Path,"read_text",side_effect=[json.dumps(cfg),manifest_json]), \
                 patch.object(sd,"HfApi"), \
                 patch.object(hf_storage,"download_file",side_effect=fake_download), \
                 patch.object(hf_storage,"load_storage_config",return_value=cfg), \
                 patch.object(sd,"read_index",return_value={"stores":{}}), \
                 patch.object(sd,"_raw_source_points",return_value=cfg["discovery_points"]), \
                 patch.object(sd,"recover",return_value=fake_roster) as rec, \
                 patch.dict(os.environ,{"GITHUB_REPOSITORY":"fafagoback/FoodRadar-TW","GITHUB_RUN_ID":"52202047003","GITHUB_SHA":sha,"HF_TOKEN":"tok"}):
                out=sd.delivery_for_plan(plan)
            self.assertIs(out,fake_roster)
            self.assertEqual(downloaded,[(f"Raw/{batch}/manifest.json","bucket-live"),(f"Raw/{batch}/index.json.zst","bucket-live")])
            reader=rec.call_args.args[3]
            self.assertEqual(reader.url,f"https://huggingface.co/buckets/hub-google/foodradar-tw-archive/resolve/live/Raw/{batch}/capture.frames.zst")

if __name__=="__main__":
    unittest.main()
