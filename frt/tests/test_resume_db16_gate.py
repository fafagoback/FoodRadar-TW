"""Regression: a DB16-only run has no plan job and must still deploy."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[2]


class ResumeDB16Gate(unittest.TestCase):
    def run_gate(self, publish, crawl="false", mode="resume_db16"):
        workflow = yaml.load((ROOT / ".github/workflows/crawl.yml").read_text(), Loader=yaml.BaseLoader)
        command = next(s["run"] for s in workflow["jobs"]["final_gate"]["steps"] if "run" in s)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            gh = root / "gh"
            gh.write_text('#!/bin/bash\nprintf "%s\\n" "$*" >> "$GH_CALLS"\n')
            gh.chmod(0o755)
            python = root / "python"
            python.write_text('#!/bin/bash\nprintf "%s\\n" "$*" >> "$GH_CALLS"\n')
            python.chmod(0o755)
            calls = root / "calls"
            env = {**os.environ, "PATH": str(root) + ":" + os.environ["PATH"],
                   "RUN_MODE": mode, "PLAN": "skipped", "ACTIVE": "",
                   "PUBLISH": publish, "DISCOVERY": "skipped", "RECOVERY_PLAN": "skipped",
                   "INGEST": "skipped", "DB_WORKERS": "skipped", "DB_RECOVERY_WORKERS": "skipped",
                   "CRAWL_AFTER_RECOVERY": crawl, "GITHUB_REF_NAME": "main",
                   "GITHUB_REPOSITORY": "example/repo", "GITHUB_RUN_ID": "123",
                   "GITHUB_STEP_SUMMARY": str(root / "summary"), "GH_CALLS": str(calls)}
            result = subprocess.run(["bash", "-c", command], env=env, capture_output=True, text=True)
            return result.returncode, calls.read_text().splitlines() if calls.exists() else []

    def test_success_skipped_plan_deploys(self):
        code, calls = self.run_gate("success")
        self.assertEqual(code, 0)
        self.assertEqual(calls, ["frt/pipeline_handoff.py complete"])

    def test_resume_sql_success_deploys_without_db_plan(self):
        self.assertEqual(self.run_gate("success",mode="resume_sql"),(0,["frt/pipeline_handoff.py complete"]))

    def test_resume_native_success_deploys_without_db_plan(self):
        self.assertEqual(self.run_gate('success',mode='resume_native'),(0,['frt/pipeline_handoff.py complete']))
        self.assertEqual(self.run_gate('failure',mode='resume_native'),(1,[]))

    def test_resume_sql_failure_does_not_deploy(self):
        self.assertEqual(self.run_gate("failure",mode="resume_sql"),(1,[]))

    def test_success_explicit_crawl(self):
        code, calls = self.run_gate("success", "true")
        self.assertEqual(code, 0)
        # 01 only hands off to 02; the requested fresh crawl starts after 03.
        self.assertEqual(calls, ["frt/pipeline_handoff.py complete"])
        handoff = (ROOT / "frt/pipeline_handoff.py").read_text()
        self.assertIn('"crawl_after_recovery":os.environ.get("CRAWL_AFTER_RECOVERY","false")', handoff)
        retention = (ROOT / ".github/workflows/fr-retention.yml").read_text()
        self.assertIn("inputs.crawl_after_recovery == true", retention)
        self.assertIn("mode=crawl", retention)

    def test_failed_publish_never_dispatches(self):
        self.assertEqual(self.run_gate("failure", "true"), (1, []))

    def test_normal_crawl_still_requires_plan(self):
        self.assertEqual(self.run_gate("success", "true", "crawl"), (1, []))


if __name__ == "__main__":
    unittest.main()
