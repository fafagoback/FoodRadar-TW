"""FRT contractual verification: FR remains the unique price/ABA source."""
import unittest
from pathlib import Path
import yaml

ROOT=Path(__file__).resolve().parents[1]
PATH=ROOT/".github"/"workflows"
UPSTREAM=ROOT/"frt"/".upstream-workflows"

def load(filename,upstream=False):
    return yaml.load(((UPSTREAM if upstream else PATH)/filename).read_text(encoding="utf-8"),
                     Loader=yaml.BaseLoader)

class WorkflowParity(unittest.TestCase):
    def test_exactly_three_formal_workflows(self):
        self.assertEqual(sorted(f.name for f in PATH.glob("*.yml")),
                         ["build-db.yml","crawl.yml","pages.yml"])

    def test_01_15_crawlers_and_16_raw_archive_retained(self):
        crawl=load("crawl.yml")
        upstream=load("crawl.yml",upstream=True)
        self.assertIn("crawl_shard",crawl["jobs"])
        self.assertIn("ingest",crawl["jobs"])
        self.assertIn("discovery_plan",crawl["jobs"])
        self.assertIn("national_discovery_workers",crawl["jobs"])
        self.assertEqual(crawl["jobs"]["crawl_shard"]["strategy"]["matrix"],
                         upstream["jobs"]["crawl_shard"]["strategy"]["matrix"])
        self.assertIn("fr-db-source",str(crawl["jobs"]["ingest"]))
        self.assertIn("python src/stream_ingest.py",str(crawl["jobs"]["ingest"]))
        self.assertNotIn("db_workers",crawl["jobs"])

    def test_02_is_real_hf_history_index_and_15_plus_1_db(self):
        second=load("build-db.yml")
        crawl=load("crawl.yml")
        self.assertEqual(second["on"]["workflow_run"]["workflows"],[crawl["name"]])
        jobs=second["jobs"]
        self.assertEqual(set(jobs),{"db_plan","raw_index","db_seed","db_workers",
            "db_recovery_plan","db_recovery_workers","db_merge","final_gate"})
        self.assertEqual([int(n) for n in jobs["db_workers"]["strategy"]["matrix"]["index"]],
                         list(range(1,16)))
        self.assertEqual(jobs["db_workers"]["strategy"]["max-parallel"],"15")
        self.assertEqual(jobs["db_recovery_workers"]["strategy"]["max-parallel"],"15")
        self.assertIn("python frt/hf_index.py",str(jobs["raw_index"]))
        self.assertIn("python frt/hf_plan.py seed",str(jobs["db_seed"]))
        self.assertIn("python frt/db_worker.py worker",str(jobs["db_workers"]))
        self.assertIn("python frt/db_worker.py finalize",str(jobs["db_workers"]))
        self.assertIn("python frt/recover_db.py",str(jobs["db_recovery_plan"]))
        self.assertIn("python frt/db_16.py",str(jobs["db_merge"]))
        self.assertIn("frt-single-sqlite",str(jobs["db_merge"]))
        self.assertIn("gh workflow run pages.yml",str(jobs["final_gate"]))
        self.assertNotIn("db_stage_merge.py",str(second))
        self.assertNotIn("db_stage_worker.py worker",str(second))
        self.assertNotIn("DB 17",str(second))
        self.assertNotIn("resume_finalizers",jobs)
        self.assertNotIn("FR_DB_RESUME_RUN",str(second))
        self.assertNotIn("--activate",str(second))
        self.assertNotIn("frt/build_serving_db.py",str(jobs["db_merge"]))

    def test_02_single_store_owns_all_prices_and_aba(self):
        worker=(ROOT/"frt"/"db_worker.py").read_text(encoding="utf-8")
        writer=(ROOT/"frt"/"db_16.py").read_text(encoding="utf-8")
        price=(ROOT/"frt"/"db_store_result.py").read_text(encoding="utf-8")
        self.assertIn("from db_store_result import compute_store",worker)
        self.assertIn("from compact_direct import CompactCollection",price)
        self.assertIn("state.apply_batch(",price)
        self.assertIn("state.refresh_weekly(",price)
        self.assertIn("part.put_shop(*shop)",writer)
        self.assertNotIn("state.apply_batch(",writer)
        self.assertNotIn("decode_store_task",writer)
        self.assertNotIn("refresh_weekly(",writer)
        self.assertIn("DBTaskPool().finalize_batch(",worker)
        self.assertIn("actions/upload-artifact@v4",str(load("build-db.yml")["jobs"]["db_workers"]))

    def test_03_only_does_retention_compress_publish_and_post_deploy_cleanup(self):
        pages=load("pages.yml")
        jobs=pages["jobs"]
        self.assertEqual(set(jobs),{"publish","release","smoke","cleanup"})
        self.assertIn("frt/prepare_release.py",str(jobs["publish"]))
        self.assertIn("frt/publish_release.py",str(jobs["publish"]))
        self.assertIn("frt-single-sqlite",str(jobs["publish"]))
        self.assertEqual(jobs["cleanup"]["needs"],["publish","release","smoke"])
        self.assertIn("frt/hf_cleanup.py",str(jobs["cleanup"]))
        self.assertIn("pages_live_smoke.cjs",str(jobs["smoke"]))
        self.assertIn("frt-pages-live-screenshots",str(jobs["smoke"]))
        self.assertIn("actions/deploy-pages@v4",str(jobs["release"]))
        builder=(ROOT/"frt"/"prepare_release.py").read_text(encoding="utf-8")
        self.assertIn("prune_price_history(state)",builder)
        self.assertIn("prune_expired_entities(state)",builder)
        self.assertIn("build_serving_db(state,serving)",builder)
        self.assertNotIn("capacity_limit",builder)

    def test_incremental_state_is_not_second_sqlite(self):
        pack=(ROOT/"frt"/"state_pack.py").read_text(encoding="utf-8")
        self.assertIn("zstd.ZstdCompressor",pack)
        self.assertIn("load_shop(",pack)
        self.assertIn("index[sid]",pack)
        self.assertNotIn("State/current/working.db",pack)
        self.assertIn('receipt["state"]', (ROOT/"frt"/"publish_release.py").read_text(encoding="utf-8"))
        cleanup=(ROOT/"frt"/"hf_cleanup.py").read_text(encoding="utf-8")
        self.assertIn("timedelta(days=60)",cleanup)
        self.assertIn("FRT_HF_VERIFIED_ONE_LIVE_DB",cleanup)

if __name__=="__main__":
    unittest.main()
