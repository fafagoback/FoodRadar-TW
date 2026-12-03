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
                         ["crawl.yml","fr-retention.yml","pages.yml"])

    def test_01_15_crawlers_and_16_raw_archive_retained(self):
        crawl=load("crawl.yml")
        upstream=load("crawl.yml",upstream=True)
        self.assertIn("crawl_shard",crawl["jobs"])
        self.assertIn("ingest",crawl["jobs"])
        self.assertNotIn("plan_recovery",crawl["jobs"])
        self.assertNotIn("recover_shard",crawl["jobs"])
        self.assertNotIn("FOODRADAR_SECTION_THREADS",str(crawl["jobs"]["crawl_shard"]))
        self.assertNotIn("unittest",str(crawl["jobs"]["discovery_plan"]))
        self.assertIn("discovery_plan",crawl["jobs"])
        self.assertIn("national_discovery_workers",crawl["jobs"])
        self.assertEqual(crawl["jobs"]["crawl_shard"]["strategy"]["matrix"],
                         upstream["jobs"]["crawl_shard"]["strategy"]["matrix"])
        self.assertIn("fr-db-source",str(crawl["jobs"]["ingest"]))
        self.assertIn("python src/stream_ingest.py",str(crawl["jobs"]["ingest"]))
        self.assertIn("db_workers",crawl["jobs"])

    def test_fresh_crawl_starts_without_old_run_scan(self):
        crawl=load("crawl.yml")
        steps=crawl["jobs"]["discovery_plan"]["steps"]
        self.assertEqual(steps[0]["uses"],"actions/checkout@v4")
        self.assertEqual(steps[1]["run"],"python3 frt/bootstrap.py")
        self.assertEqual(steps[2]["run"],"python3 scripts/fr_clear_task_pool.py")
        self.assertEqual(steps[2]["if"],"${{ github.run_attempt == 1 }}")
        self.assertNotIn("per_page=100",str(steps))
        self.assertNotIn("force-cancel",str(steps))
        expected_group = "${{ github.event_name == 'push' && 'frt-offline-check' || 'frt-crawl-pipeline-v3' }}"
        jobs = crawl["jobs"]
        if "v10_perf" in jobs:
            # Candidate-only push runs must not cancel the already-running build.
            expected_group = "${{ github.event_name == 'push' && (github.ref == 'refs/heads/frt-v10-search' && 'frt-v10-perf-check' || 'frt-offline-check') || 'frt-crawl-pipeline-v3' }}"
            self.assertEqual(jobs["v10_perf"]["if"], "${{ github.event_name == 'push' && github.ref == 'refs/heads/frt-v10-search' }}")
        self.assertEqual(crawl["concurrency"]["group"], expected_group)
        self.assertEqual(crawl["concurrency"]["cancel-in-progress"],"${{ github.event_name == 'push' }}")
    def test_01_real_shared_db_core_and_dynamic_store_pool(self):
        jobs=load("crawl.yml")["jobs"]
        upstream=load("crawl.yml",upstream=True)["jobs"]
        for name in ("raw_index","db_seed","db_workers","db_recovery_plan","db_recovery_workers","db_merge"):
            self.assertIn(name,jobs)
            self.assertIn(name,upstream)
            # The only DB workflow difference is bootstrapping the pinned FR source.
            self.assertEqual([step for step in jobs[name]["steps"]
                              if step.get("run")!="python3 frt/bootstrap.py"],
                             upstream[name]["steps"])
        for name in ("db_workers","db_recovery_workers"):
            self.assertEqual(jobs[name]["strategy"]["max-parallel"],"15")
            self.assertEqual([int(n) for n in jobs[name]["strategy"]["matrix"]["index"]],list(range(1,16)))
            self.assertNotIn("frt-input-part-",str(jobs[name]))
            self.assertIn("./.github/actions/fr-dynamic-crawl",str(jobs[name]))
            self.assertIn("fr-db-historical-inputs",str(jobs[name]))
            self.assertTrue(any(s.get("run")=="python3 frt/bootstrap.py" for s in jobs[name]["steps"]))
        self.assertIn("src/fr_db/hf_index.py",str(jobs["raw_index"]))
        self.assertIn("src/fr_db/hf_plan.py seed",str(jobs["db_seed"]))
        self.assertIn("src/fr_db/db_16.py",str(jobs["db_merge"]))
        self.assertIn("src/fr_db/publish_release.py",str(jobs["db_merge"]))
        self.assertNotIn("db_publish",jobs)
        self.assertNotIn("db_publish",upstream)
        self.assertEqual(jobs["db_merge"]["concurrency"]["group"],"foodradar-database-publisher")
        self.assertIn("rm -rf -- data/db-artifacts",str(jobs["db_merge"]))
        self.assertNotIn("bulk_input.py",str(jobs))
        self.assertIn("gh workflow run pages.yml",str(jobs["final_gate"]))

    def test_01_single_store_owns_all_prices_and_aba(self):
        worker=(ROOT/"src/fr_db"/"db_worker.py").read_text(encoding="utf-8")
        writer=(ROOT/"src/fr_db"/"db_16.py").read_text(encoding="utf-8")
        price=(ROOT/"src/fr_db"/"db_store_result.py").read_text(encoding="utf-8")
        self.assertIn("from db_store_result import compute_store",worker)
        self.assertIn("from compact_direct import CompactCollection",price)
        self.assertIn("state.apply_batch(",price)
        self.assertIn("state.refresh_weekly(",price)
        self.assertIn("part.put_shop(*shop)",writer)
        self.assertNotIn("state.apply_batch(",writer)
        self.assertNotIn("decode_store_task",writer)
        self.assertNotIn("refresh_weekly(",writer)
        self.assertIn("DBTaskPool().finalize_batch(",worker)
        live=(ROOT/"src/fr_db/live_db_worker.py").read_text(encoding="utf-8")
        self.assertIn('artifact("upload",name,target)',live)
        self.assertIn("pool.finalize_batch(index,name,records)",live)

    def test_02_pages_only_and_03_cleanup_only(self):
        pages=load("pages.yml")
        jobs=pages["jobs"]
        self.assertEqual(set(jobs),{"release"})
        self.assertIn("actions/deploy-pages@v4",str(jobs["release"]))
        self.assertNotIn("pages_live_smoke.cjs",str(jobs))
        self.assertIn("gh workflow run fr-retention.yml",str(jobs["release"]))
        self.assertNotIn("src/fr_db/prepare_release.py",str(pages))
        self.assertNotIn("src/fr_db/hf_cleanup.py",str(pages))
        crawl=load("crawl.yml")
        self.assertIn("src/fr_db/prepare_release.py",str(crawl["jobs"]["db_merge"]))
        self.assertIn("src/fr_db/publish_release.py",str(crawl["jobs"]["db_merge"]))
        self.assertIn("gh workflow run pages.yml",str(crawl["jobs"]["final_gate"]))
        self.assertIn("src/fr_db/hf_cleanup.py",str(load("fr-retention.yml")))
        builder=(ROOT/"src/fr_db"/"prepare_release.py").read_text(encoding="utf-8")
        self.assertNotIn("prune_price_history(state)",builder)
        self.assertNotIn("prune_expired_entities(state)",builder)
        self.assertIn("build_serving_db(state,serving)",builder)

    def test_incremental_state_is_not_second_sqlite(self):
        pack=(ROOT/"src/fr_db"/"state_pack.py").read_text(encoding="utf-8")
        self.assertIn("zstd.ZstdCompressor",pack)
        self.assertIn("load_shop(",pack)
        self.assertIn("index[sid]",pack)
        self.assertNotIn("State/current/working.db",pack)
        self.assertIn('receipt["state"]', (ROOT/"src/fr_db"/"publish_release.py").read_text(encoding="utf-8"))
        cleanup=(ROOT/"src/fr_db"/"hf_cleanup.py").read_text(encoding="utf-8")
        self.assertIn("timedelta(days=60)",cleanup)
        self.assertIn("FRT_HF_VERIFIED_ONE_LIVE_DB",cleanup)

if __name__=="__main__":
    unittest.main()
