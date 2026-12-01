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
        self.assertIn("discovery_plan",crawl["jobs"])
        self.assertIn("national_discovery_workers",crawl["jobs"])
        self.assertEqual(crawl["jobs"]["crawl_shard"]["strategy"]["matrix"],
                         upstream["jobs"]["crawl_shard"]["strategy"]["matrix"])
        self.assertIn("fr-db-source",str(crawl["jobs"]["ingest"]))
        self.assertIn("python src/stream_ingest.py",str(crawl["jobs"]["ingest"]))
        self.assertIn("db_workers",crawl["jobs"])

    def test_01_is_real_hf_history_index_and_15_plus_1_db(self):
        crawl=load("crawl.yml")
        jobs=crawl["jobs"]
        self.assertTrue({"db_plan","raw_index","db_seed","db_workers",
            "db_recovery_plan","db_recovery_workers","db_merge","final_gate"}.issubset(jobs))
        self.assertEqual([int(n) for n in jobs["db_workers"]["strategy"]["matrix"]["index"]],
                         list(range(1,16)))
        self.assertEqual(jobs["db_workers"]["strategy"]["max-parallel"],"15")
        self.assertEqual(jobs["db_recovery_workers"]["strategy"]["max-parallel"],"15")
        self.assertIn("python frt/bulk_input.py partition",str(jobs["raw_index"]))
        self.assertNotIn("db_pack",jobs)
        self.assertEqual(jobs["db_workers"]["needs"],["db_seed"])
        self.assertEqual(jobs["db_recovery_plan"]["needs"],["db_seed","db_workers"])
        for name in ("raw_index","db_seed","db_workers","db_recovery_workers"):
            self.assertIn("always()",jobs[name]["if"])
        for name in ("db_workers","db_recovery_workers"):
            steps=jobs[name]["steps"]
            downloads=[s["with"] for s in steps if s.get("uses")=="actions/download-artifact@v4"]
            self.assertEqual(len(downloads),2)
            self.assertEqual(downloads[0]["name"],"frt-db-seeded-plan")
            self.assertEqual(downloads[0]["path"],"data/frt-input")
            self.assertEqual(downloads[1]["pattern"],"${{ steps.input_package.outputs.pattern }}")
            self.assertEqual(downloads[1]["path"],"data/frt-input")
            self.assertEqual(downloads[1]["merge-multiple"],"false")
            self.assertIn("frt-input-part-",str(steps))
            self.assertIn("python frt/bulk_input.py check",str(steps))
            self.assertFalse(any(s.get("uses")=="actions/upload-artifact@v4"
                                 and s["with"].get("path","").startswith("data/frt-input")
                                 for s in steps))
        self.assertIn("python frt/hf_plan.py seed",str(jobs["db_seed"]))
        self.assertIn("python frt/db_worker.py worker",str(jobs["db_workers"]))
        self.assertIn("python frt/db_worker.py finalize",str(jobs["db_workers"]))
        self.assertIn("python frt/recover_db.py",str(jobs["db_recovery_plan"]))
        self.assertIn("python frt/db_16.py",str(jobs["db_merge"]))
        self.assertNotIn("db_publish",jobs)
        self.assertNotIn("frt-single-sqlite",str(crawl))
        self.assertTrue(jobs["db_merge"]["name"].startswith("DB 16｜"))
        self.assertEqual(jobs["db_merge"]["concurrency"]["group"],"foodradar-database-publisher")
        self.assertIn("!cancelled()",jobs["db_merge"]["if"])
        self.assertIn("needs.db_plan.outputs.active == 'true'",jobs["db_merge"]["if"])
        self.assertEqual(jobs["final_gate"]["needs"],["db_plan","db_merge"])
        self.assertEqual(jobs["final_gate"]["steps"][0]["env"]["PUBLISH"],"${{ needs.db_merge.result }}")
        commands="\n".join(step.get("run","") for step in jobs["db_merge"]["steps"])
        for command in ("python frt/db_16.py","rm -rf -- data/db-artifacts",
                        "python frt/prepare_release.py","python frt/publish_release.py"):
            self.assertEqual(commands.count(command),1)
        positions=[commands.index(command) for command in (
            "python frt/db_16.py","rm -rf -- data/db-artifacts",
            "python frt/prepare_release.py","python frt/publish_release.py")]
        self.assertEqual(positions,sorted(positions))
        self.assertIn("--working-db data/db16/working.sqlite",commands)
        self.assertIn("--plan data/frt-db-plan.json",commands)
        self.assertIn("frt-publish-report",str(jobs["db_merge"]))
        upstream=load("crawl.yml",upstream=True)["jobs"]
        self.assertNotIn("db_publish",upstream)
        upstream_commands="\n".join(step.get("run","") for step in upstream["db_merge"]["steps"])
        self.assertIn("db_stage_merge.py",upstream_commands)
        self.assertIn("publish_relational_overlay_v9.py",upstream_commands)
        self.assertIn("gh workflow run pages.yml",str(jobs["final_gate"]))
        self.assertNotIn("db_stage_merge.py",str(crawl))
        self.assertNotIn("db_stage_worker.py worker",str(crawl))
        self.assertNotIn("DB 17",str(crawl))
        self.assertNotIn("resume_finalizers",jobs)
        self.assertNotIn("FR_DB_RESUME_RUN",str(crawl))
        self.assertNotIn("--activate",str(crawl))
        self.assertNotIn("frt/build_serving_db.py",str(jobs["db_merge"]))

    def test_01_single_store_owns_all_prices_and_aba(self):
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
        self.assertIn("actions/upload-artifact@v4",str(load("crawl.yml")["jobs"]["db_workers"]))

    def test_02_pages_only_and_03_cleanup_only(self):
        pages=load("pages.yml")
        jobs=pages["jobs"]
        self.assertEqual(set(jobs),{"release","smoke","final_gate"})
        self.assertIn("actions/deploy-pages@v4",str(jobs["release"]))
        self.assertIn("pages_live_smoke.cjs",str(jobs["smoke"]))
        self.assertIn("gh workflow run fr-retention.yml",str(jobs["final_gate"]))
        self.assertNotIn("frt/prepare_release.py",str(pages))
        self.assertNotIn("frt/hf_cleanup.py",str(pages))
        crawl=load("crawl.yml")
        self.assertIn("frt/prepare_release.py",str(crawl["jobs"]["db_merge"]))
        self.assertIn("frt/publish_release.py",str(crawl["jobs"]["db_merge"]))
        self.assertIn("gh workflow run pages.yml",str(crawl["jobs"]["final_gate"]))
        self.assertIn("frt/hf_cleanup.py",str(load("fr-retention.yml")))
        builder=(ROOT/"frt"/"prepare_release.py").read_text(encoding="utf-8")
        self.assertIn("prune_price_history(state)",builder)
        self.assertIn("prune_expired_entities(state)",builder)
        self.assertIn("build_serving_db(state,serving)",builder)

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
