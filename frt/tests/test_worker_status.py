"""Regression coverage for native attempt failures and durable final status."""
import ast
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MARKER = "動態工作機（失敗時自動替補）"


class WorkerStatusTests(unittest.TestCase):
    def test_central_sees_native_failures_before_and_after_retry(self):
        source = ROOT / "src/runner_pool/service.py"
        if not source.exists():
            self.skipTest("Run frt/bootstrap.py before testing the pinned core")
        self.assertIsNotNone(shutil.which("jq"), "jq is required for the real Jobs API filter")
        fn = next(n for n in ast.parse(source.read_text()).body
                  if isinstance(n, ast.FunctionDef) and n.name == "replacement_jobs")
        queries = [n.value for n in ast.walk(fn)
                   if isinstance(n, ast.Constant) and isinstance(n.value, str)
                   and n.value.startswith(".jobs[]")]
        self.assertEqual(len(queries), 1)
        def job(name, status, conclusion, step_status, step_conclusion, step_name=MARKER):
            return dict(name=name, status=status, conclusion=conclusion,
                        steps=[dict(name=step_name, status=step_status, conclusion=step_conclusion)])
        jobs = [job("waiting for retry", "in_progress", None, "completed", "failure"),
                job("tolerated job failure", "completed", "success", "completed", "failure"),
                job("successful replacement", "completed", "success", "completed", "skipped"),
                job("still working", "in_progress", None, "pending", None),
                job("real failure", "completed", "failure", "completed", "failure", "worker"),
                job("runner timeout", "completed", "timed_out", "completed", "skipped")]
        result = subprocess.check_output(["jq", "-r", queries[0]],
                                         input=json.dumps({"jobs": jobs}), text=True)
        self.assertEqual([line.split("\t") for line in result.splitlines()], [
            ["waiting for retry", "completed", "failure"],
            ["tolerated job failure", "completed", "failure"],
            ["successful replacement", "completed", "success"],
            ["still working", "in_progress", ""],
            ["real failure", "completed", "failure"],
            ["runner timeout", "completed", "timed_out"],
        ])

    def test_core_success_requires_durable_worker_completion(self):
        crawl = ROOT / "src/live_crawl_worker.py"
        db = ROOT / "src/fr_db/live_db_worker.py"
        if not crawl.exists() or not db.exists():
            self.skipTest("Run frt/bootstrap.py before testing the pinned core")
        self.assertIn('raise RuntimeError("Artifact upload not durable")', crawl.read_text())
        self.assertIn("queue._rpc_client.complete_worker()", crawl.read_text())
        self.assertIn('raise RuntimeError("DB Artifact upload not durable")', db.read_text())
        self.assertIn("pool._rpc_client.complete_worker()", db.read_text())
        self.assertNotIn("FR_INTERNAL_ATTEMPT_FAILED", (ROOT/"src/runner_pool/service.py").read_text())


if __name__ == "__main__":
    unittest.main()
