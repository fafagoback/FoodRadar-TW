"""FRT workflow & zero-DB architecture contract tests."""
import json
import unittest
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def load(filename):
    return yaml.load((WORKFLOWS / filename).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


class WorkflowContractTests(unittest.TestCase):
    def test_project_workflows(self):
        self.assertEqual(
            sorted(f.name for f in WORKFLOWS.glob("*.yml")),
            ["04_keepalive.yml", "crawl.yml", "fr-retention.yml", "frt-analytics-verify.yml", "hf-archive-backup.yml", "pages.yml", "pool-worker.yml"],
        )
        self.assertNotIn("push", load("04_keepalive.yml")["on"])

    def test_config_has_zero_supabase_or_v10_flags(self):
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        self.assertNotIn("sql_serving", cfg)
        self.assertNotIn("v10_reader", cfg)
        self.assertNotIn("serving_format", cfg)

    def test_01_builds_static_shards_directly_without_sql_spool(self):
        crawl = load("crawl.yml")
        modes = crawl["on"]["workflow_dispatch"]["inputs"]["mode"]["options"]
        self.assertEqual(modes, ["crawl", "resume", "replay", "rebuild_db", "resume_db16"])
        merge_str = str(crawl["jobs"]["db_merge"])
        self.assertIn("frt-static-shards", merge_str)
        self.assertIn("--shards-out data/frt-static-shards", merge_str)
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
        self.assertLess(preflight,deploy)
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

    def test_prepare_web_seo_defaults_to_production_without_release_branch(self):
        src = (ROOT / "frt/prepare_web.py").read_text(encoding="utf-8")
        self.assertNotIn('CF_PAGES_BRANCH") == "release"', src)
        self.assertIn('FRT_SEO_PRODUCTION', src)
        pages_src = (WORKFLOWS / "pages.yml").read_text(encoding="utf-8")
        self.assertIn("dist-gh", pages_src)
        self.assertIn('content="noindex, follow"', pages_src)
        client_src = (ROOT / "web/frt-static-client.js").read_text(encoding="utf-8")
        self.assertIn("https://discount-data.monsterport.com/", client_src)


if __name__ == "__main__":
    unittest.main()
