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
    def test_three_formal_workflows_and_keepalive(self):
        self.assertEqual(sorted(f.name for f in PATH.glob("*.yml")),
                         ["04_keepalive.yml","crawl.yml","fr-retention.yml","pages.yml","web-deploy.yml"])
        self.assertNotIn("push",load("04_keepalive.yml")["on"])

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
        self.assertEqual(steps[2]["run"],"python3 frt/sql-serving/rotation.py")
        self.assertNotIn("fr_clear_task_pool.py",str(steps))
        self.assertNotIn("per_page=100",str(steps))
        self.assertNotIn("force-cancel",str(steps))
        self.assertIn("frt-offline-check",crawl["concurrency"]["group"])
        self.assertIn("github.event_name == 'push'",crawl["concurrency"]["group"])
        self.assertEqual(crawl["concurrency"]["cancel-in-progress"],"${{ inputs.mode == 'verify' }}")
        self.assertIn("config.json",crawl["on"]["push"]["paths"])
        self.assertIn("github.event_name == 'push'",crawl["jobs"]["offline_verify"]["if"])
    def test_failed_recovery_requires_complete_seeded_roster_before_merge(self):
        import json
        from io import StringIO
        from types import SimpleNamespace
        from unittest.mock import patch

        crawl=load("crawl.yml")
        merge=crawl["jobs"]["db_merge"]
        gate=merge["if"][3:-2].strip().replace("&&"," and ").replace("||"," or ").replace("!cancelled()","not cancelled()")
        def allowed(recovery,active="true",*,cancelled=False,event="schedule",mode="",seed="success"):
            needs=SimpleNamespace(
                publication_preflight=SimpleNamespace(result="success"),
                db_plan=SimpleNamespace(result="success",outputs=SimpleNamespace(active="true")),
                db_seed=SimpleNamespace(result=seed),
                db_recovery_plan=SimpleNamespace(result="success",outputs=SimpleNamespace(active=active)),
                db_recovery_workers=SimpleNamespace(result=recovery),
            )
            return eval(gate,{"__builtins__":{}},{"always":lambda:True,"cancelled":lambda:cancelled,
                "github":SimpleNamespace(event_name=event),"inputs":SimpleNamespace(mode=mode),"needs":needs})
        self.assertTrue(allowed("success"))
        self.assertTrue(allowed("failure"))
        self.assertTrue(allowed("skipped","false"))
        self.assertFalse(allowed("skipped"))
        self.assertFalse(allowed("failure",""))
        self.assertFalse(allowed("failure",seed="failure"))
        self.assertFalse(allowed("failure",cancelled=True))
        self.assertTrue(allowed("skipped",event="workflow_dispatch",mode="resume_db16",seed="skipped"))

        steps=merge["steps"]
        i,step=next((i,s) for i,s in enumerate(steps) if "DB16_RESUME_POOL_STATUS" in s.get("run",""))
        self.assertEqual(step["if"],"${{ inputs.mode != 'resume_sql' && inputs.mode != 'resume_native' }}")
        self.assertTrue(all(i<j and "if" not in s for j,s in enumerate(steps)
                            if "frt/sql-serving/direct_db16.py" in s.get("run","") or "frt/sql-serving/release.py" in s.get("run","")))
        code=compile(step["run"].split("\n",1)[1].rsplit("\nPY",1)[0],"db16-ready","exec")
        plan={"source_run_id":"90","pool_run_id":"90","pool_attempt":1,"stores":2,"weights":{"a":1,"b":1}}
        def preflight(status,doc=plan,source="90"):
            modules={"db_task_pool":SimpleNamespace(DBTaskPool=lambda plan:SimpleNamespace(status=lambda:status)),
                     "pool_identity":SimpleNamespace(identity=lambda plan:(plan.get("pool_run_id"),1))}
            env={"GITHUB_RUN_ID":"100","FR_POOL_RESUME_RUN":source}
            with patch.dict("sys.modules",modules), patch.dict("os.environ",env), \
                    patch("builtins.open",return_value=StringIO(json.dumps(doc))), patch("builtins.print"):
                exec(code,{})
        preflight({"completed":2})
        preflight({"completed":2,"pending":0,"running":0})
        preflight({"completed":2},{**plan,"source_run_id":"100","pool_run_id":"100"},source="")
        for bad in ({},{"completed":1,"pending":1},{"completed":2,"local_done":1},
                    {"completed":2,"running":1,"failed":-1},{"completed":2.0},{"completed":2,"unknown":1}):
            with self.subTest(status=bad), self.assertRaises(SystemExit):
                preflight(bad)
        for bad in ({**plan,"pool_run_id":"100"},{**plan,"source_run_id":"100"},{**plan,"pool_attempt":0},
                    {**plan,"stores":3},{**plan,"stores":0,"weights":{}}):
            with self.subTest(plan=bad), self.assertRaises(SystemExit):
                preflight({"completed":2},bad)

    def test_01_real_shared_db_core_and_dynamic_store_pool(self):
        jobs=load("crawl.yml")["jobs"]
        upstream=load("crawl.yml",upstream=True)["jobs"]
        for name in ("raw_index","db_seed","db_workers","db_recovery_plan","db_recovery_workers","db_merge"):
            self.assertIn(name,jobs)
            self.assertIn(name,upstream)
            # Worker jobs share the exact pinned reusable workflow; seed and
            # recovery preparation remain the same upstream steps.
            if name=="db_merge": continue
            if name=="db_recovery_plan":
                self.assertIn("runner_pool.recovery_plan --phase db",str(jobs[name]["steps"]))
                self.assertIn("-w2-seed",str(jobs[name]["steps"]))
                self.assertNotIn("if",next(s for s in jobs[name]["steps"] if s.get("uses")=="actions/upload-artifact@v4"))
                continue
            if name in ("db_workers","db_recovery_workers"):
                self.assertEqual(jobs[name]["with"],upstream[name]["with"])
                self.assertEqual(jobs[name]["strategy"],upstream[name]["strategy"])
                sha=(ROOT/"fr-core-revision.txt").read_text().strip()
                self.assertEqual(jobs[name]["uses"],"fafagoback/FoodRadar/.github/workflows/pool-worker.yml@"+sha)
                continue
            self.assertEqual([step for step in jobs[name]["steps"]
                              if step.get("run")!="python3 frt/bootstrap.py"],
                             upstream[name]["steps"])
        for name in ("db_workers","db_recovery_workers"):
            self.assertEqual(jobs[name]["strategy"]["max-parallel"],"15")
            self.assertEqual([int(n) for n in jobs[name]["strategy"]["matrix"]["index"]],list(range(1,16)))
            self.assertNotIn("frt-input-part-",str(jobs[name]))
            self.assertIn("pool-worker.yml@",jobs[name]["uses"])
            action=(ROOT/".github/actions/fr-pool-worker/action.yml").read_text()
            self.assertIn("fr-db-historical-inputs",action)
            self.assertIn("fr-dynamic-crawl",action)
            reusable=(UPSTREAM/"pool-worker.yml").read_text()
            self.assertIn("python3 frt/bootstrap.py",reusable)
            chain=load("pool-worker.yml",upstream=True)["jobs"]
            for attempt in chain.values():
                self.assertEqual(attempt["continue-on-error"],"${{ github.repository == 'fafagoback/FoodRadar-TW' }}")
                self.assertIn("ATTEMPT_FAILED",next(s for s in attempt["steps"] if s.get("id")=="retry")["env"])
        self.assertIn("src/fr_db/hf_index.py",str(jobs["raw_index"]))
        self.assertIn("src/fr_db/hf_plan.py seed",str(jobs["db_seed"]))
        self.assertIn("frt/sql-serving/direct_db16.py",str(jobs["db_merge"]))
        self.assertIn("frt/sql-serving/download_workers.py",str(jobs["db_merge"]))
        self.assertNotIn("working.sqlite",str(jobs["db_merge"]))
        self.assertIn("--verified-dir data/db16",str(jobs["db_merge"]))
        self.assertIn("frt/sql-serving/release.py",str(jobs["db_merge"]))
        self.assertNotIn("db_publish",jobs)
        self.assertNotIn("db_publish",upstream)
        self.assertEqual(jobs["db_merge"]["concurrency"]["group"],"foodradar-database-publisher")
        self.assertIn("rm -rf -- data/db-artifacts",str(jobs["db_merge"]))
        self.assertNotIn("bulk_input.py",str(jobs))
        self.assertIn("python frt/pipeline_handoff.py complete",str(jobs["final_gate"]))

    def test_01_single_store_owns_all_prices_and_aba(self):
        worker=(ROOT/"src/fr_db"/"db_worker.py").read_text(encoding="utf-8")
        writer=(ROOT/"src/fr_db"/"db_16.py").read_text(encoding="utf-8")
        price=(ROOT/"src/fr_db"/"db_store_result.py").read_text(encoding="utf-8")
        self.assertIn("from db_store_result import compute_store",worker)
        self.assertIn("from compact_direct import CompactCollection",price)
        self.assertIn("state.apply_batch(",price)
        self.assertIn("state.refresh_weekly(",price)
        direct=(ROOT/"frt/sql-serving"/"direct_db16.py").read_text(encoding="utf-8")
        self.assertIn("part.put_shop(*shop)",writer)  # FR legacy compatibility only
        self.assertNotIn("CompactStore(",direct)
        self.assertNotIn("part.put_shop(",direct)
        self.assertNotIn("state.apply_batch(",direct)
        self.assertNotIn("refresh_weekly(",direct)
        self.assertIn("os.pwrite(",direct)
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
        self.assertEqual(set(jobs),{"release","retire_old_catalog"})
        retirement=jobs["retire_old_catalog"]
        self.assertEqual(retirement["needs"],"release")
        self.assertIn("needs.release.result == 'success'",retirement["if"])
        self.assertIn("needs.release.outputs.generation != ''",retirement["if"])
        self.assertIn("inputs.source_run_id != '' || inputs.promote_release == true",retirement["if"])
        self.assertIn("needs.release.outputs.production_verified == 'true'",retirement["if"])
        smoke=next(s for s in jobs["release"]["steps"] if s.get("id")=="production_smoke")
        self.assertIn("github.event_name == 'workflow_dispatch'",smoke["if"])
        self.assertIn("unset EXPECTED_COMMIT",smoke["run"])
        self.assertIn("PROMOTE_RELEASE",smoke["env"])
        self.assertIn("github.event_name == 'workflow_dispatch'",retirement["if"])
        self.assertNotIn("schedule",load("crawl.yml")["on"])
        self.assertIn("retire_live.py",str(retirement["steps"]))
        self.assertIn("actions/deploy-pages@v4",str(jobs["release"]))
        self.assertIn("pages_live_smoke.cjs",str(jobs))
        self.assertIn("python3 frt/pipeline_handoff.py cleanup",str(jobs["retire_old_catalog"]))
        self.assertNotIn("src/fr_db/prepare_release.py",str(pages))
        self.assertNotIn("src/fr_db/hf_cleanup.py",str(pages))
        crawl=load("crawl.yml")
        self.assertNotIn("src/fr_db/prepare_release.py",str(crawl["jobs"]["db_merge"]))
        self.assertNotIn("src/fr_db/publish_release.py",str(crawl["jobs"]["db_merge"]))
        self.assertIn("frt/sql-serving/release.py",str(crawl["jobs"]["db_merge"]))
        self.assertIn("python frt/pipeline_handoff.py complete",str(crawl["jobs"]["final_gate"]))
        self.assertIn("frt/sql-serving/cleanup.py",str(load("fr-retention.yml")))
        builder=(ROOT/"src/fr_db"/"prepare_release.py").read_text(encoding="utf-8")
        self.assertNotIn("prune_price_history(state)",builder)
        self.assertNotIn("prune_expired_entities(state)",builder)
        self.assertIn("build_serving_db(state,serving)",builder)

    def test_cleanup_allows_only_the_finished_writers_parent_handoff(self):
        import importlib.util
        from unittest.mock import patch
        spec=importlib.util.spec_from_file_location("cleanup_artifacts",ROOT/"scripts"/"cleanup_artifacts.py")
        cleanup=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cleanup)
        gate=load("crawl.yml")["jobs"]["final_gate"]
        step=next(s["name"] for s in gate["steps"] if "FRT_HANDOFF" in s["name"])
        parent={"id":123,"head_branch":"main","event":"workflow_dispatch","status":"in_progress"}
        jobs=[
            {"name":"DB 16｜驗收、合併、直接發布 SB","status":"completed","conclusion":"success"},
            {"name":"arbitrary display title","status":"in_progress","steps":[{"name":step,"status":"in_progress"}]},
            {"name":"writer","status":"completed","conclusion":"failure"},
        ]
        with patch.dict("os.environ",{"FR_CLEANUP_PARENT_RUN":"123","GITHUB_REPOSITORY":"fafagoback/FoodRadar-TW"}), patch.object(cleanup,"jobs_for",return_value=jobs):
            self.assertTrue(cleanup.parent_waits_for_cleanup(parent))
            self.assertFalse(cleanup.parent_waits_for_cleanup(dict(parent,id=124)))
            jobs[2]["status"]="in_progress"
            self.assertFalse(cleanup.parent_waits_for_cleanup(parent))
            jobs[2]["status"]="completed"
            jobs[0]["conclusion"]="failure"
            self.assertFalse(cleanup.parent_waits_for_cleanup(parent))
            jobs[0]["conclusion"]="success"
            jobs[1]["steps"][0]["status"]="completed"
            self.assertFalse(cleanup.parent_waits_for_cleanup(parent))
            jobs[1]["steps"][0].update(name="本 Run SQL 驗證及發布成功才進行 Pages",status="in_progress")
            self.assertTrue(cleanup.parent_waits_for_cleanup(parent))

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
