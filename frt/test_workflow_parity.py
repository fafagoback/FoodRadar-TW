"""FRT standalone workflow & zero-DB architecture contract tests."""
import json
import unittest
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def load(filename):
    return yaml.load((WORKFLOWS / filename).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


class WorkflowContractTests(unittest.TestCase):
    def test_project_workflows_are_standalone(self):
        self.assertEqual(
            sorted(f.name for f in WORKFLOWS.glob("*.yml")),
            ["04_keepalive.yml", "crawl.yml", "fr-retention.yml", "pages.yml", "pool-worker.yml"],
        )
        self.assertNotIn("push", load("04_keepalive.yml")["on"])
        for wf in WORKFLOWS.glob("*.yml"):
            text = wf.read_text(encoding="utf-8")
            self.assertNotIn("bootstrap.py", text, f"{wf.name} must not invoke removed bootstrap.py")
            self.assertNotIn("FoodRadar.git", text, f"{wf.name} must not fetch external FoodRadar repo")

    def test_config_is_standalone_and_has_zero_supabase_or_fr_shas(self):
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        for forbidden in ("sql_serving", "v10_reader", "serving_format", "fr_core_sha", "fr_web_sha", "fr_reader_sha"):
            self.assertNotIn(forbidden, cfg)
        self.assertEqual(cfg["crawl_rate"]["initial_req_s"], 8)

    def test_01_builds_static_shards_directly_without_sql_spool(self):
        crawl = load("crawl.yml")
        modes = crawl["on"]["workflow_dispatch"]["inputs"]["mode"]["options"]
        self.assertEqual(modes, ["crawl", "resume", "replay", "rebuild_db", "resume_db16"])
        merge_str = str(crawl["jobs"]["db_merge"])
        self.assertIn("frt-static-shards", merge_str)
        self.assertIn("--shards-out data/frt-static-shards", merge_str)
        self.assertIn("--delivery-cache data/verified-delivery.json", merge_str)
        self.assertNotIn("frt-sql-staging", merge_str)
        self.assertNotIn("frt-native-checkpoint", merge_str)
        self.assertNotIn("resume_sql", str(crawl))
        self.assertNotIn("supabase", str(crawl).lower())

    def test_02_deploys_decoupled_data_and_web_sites_and_commits_state_after_smoke(self):
        pages = load("pages.yml")
        data_steps = pages["jobs"]["deploy_data"]["steps"]
        web_steps = pages["jobs"]["deploy_web"]["steps"]
        text = str(pages)
        self.assertIn("frt-static-shards", text)
        self.assertIn("monsterport-discount-data", text)
        self.assertIn("monsterport-discount-static", text)
        self.assertIn("frt/cf-static/finalize_site.py", text)
        self.assertIn("frt/cf-static/commit_live_state.py", text)
        self.assertNotIn("frt-sql-staging", text)
        smoke_idx = next(i for i, s in enumerate(data_steps) if s.get("id") == "data_smoke")
        preflight = next(i for i, s in enumerate(data_steps) if "--check-only" in s.get("run", ""))
        deploy = next(i for i, s in enumerate(data_steps) if "wrangler@3 pages deploy" in s.get("run", ""))
        self.assertLess(preflight, deploy)
        commit_idx = next(i for i, s in enumerate(data_steps) if "commit_live_state.py" in s.get("run", "") and "--check-only" not in s["run"])
        self.assertLess(smoke_idx, commit_idx, "HF State/current must only be committed after live data-site verification")
        self.assertGreater(len(web_steps), 5)

    def test_03_cleanup_protects_static_shards_without_supabase(self):
        retention = load("fr-retention.yml")
        self.assertIn("frt/sql-serving/cleanup.py", str(retention))
        cleanup_src = (ROOT / "frt/sql-serving/cleanup.py").read_text(encoding="utf-8")
        self.assertNotIn("sb_publishable", cleanup_src)
        self.assertNotIn('"supabase"', cleanup_src)
        self.assertIn("discount-data.monsterport.com", cleanup_src)

    def test_build_shards_headers_have_cors_and_do_not_conflict_with_latest_json(self):
        src = (ROOT / "frt/cf-static/build_shards.py").read_text(encoding="utf-8")
        self.assertIn("Access-Control-Allow-Origin: *", src)
        self.assertIn("/data/:gen/*", src)
        self.assertNotIn('"/data/*\\n', src)

    def test_standalone_web_assets_exist(self):
        self.assertTrue((ROOT / "web/index.html").is_file())
        self.assertTrue((ROOT / "web/monster-share-v1.png").is_file())
        self.assertTrue((ROOT / "web/robots.txt").is_file())
        self.assertTrue((ROOT / "web/sitemap.xml").is_file())
        pages_src = (WORKFLOWS / "pages.yml").read_text(encoding="utf-8")
        self.assertIn("dist-gh", pages_src)
        self.assertIn('content="noindex, follow"', pages_src)
        client_src = (ROOT / "frt/cf-static/static-catalog-client.js").read_text(encoding="utf-8")
        self.assertIn("https://discount-data.monsterport.com/", client_src)


if __name__ == "__main__":
    unittest.main()
