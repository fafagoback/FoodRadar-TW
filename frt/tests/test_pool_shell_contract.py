import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("pool_slot_result", ROOT / "frt/pool_slot_result.py")
status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(status)


def jobs(group, results):
    return [
        {"name": f"{group} / 第 {i} 台", "id": i, "run_attempt": 1,
         "status": "completed", "conclusion": results[i-1] if i <= len(results) else "skipped"}
        for i in range(1, 17)
    ]


class PoolShellContract(unittest.TestCase):
    def test_last_native_attempt_for_both_phases_and_recovery(self):
        for group in ("台次明細｜爬蟲工作機 4", "台次明細｜DB 工作機 4",
                      "台次明細｜接手3 DB 工作機 4"):
            for results, expected in [
                (["success"], (1, "success")),
                (["failure", "success"], (2, "success")),
                (["failure", "failure", "success"], (3, "success")),
                (["failure", "failure"], (2, "failure")),
                (["success", "failure"], (2, "failure")),
                (["failure", "cancelled"], (2, "cancelled")),
                (["failure", "timed_out"], (2, "timed_out")),
                (["failure"] * 15 + ["success"], (16, "success")),
            ]:
                with self.subTest(group=group, results=results):
                    unrelated = jobs("台次明細｜DB 工作機 40", ["failure"])
                    self.assertEqual(status.final_attempt(
                        list(reversed(jobs(group, results))) + unrelated, group), expected)

    def test_missing_pending_and_skipped_only_fail_closed(self):
        group = "台次明細｜DB 工作機 4"
        rows = jobs(group, ["success"])
        with self.assertRaises(ValueError):
            status.final_attempt(rows[:-1], group)
        rows[1]["status"] = "in_progress"
        with self.assertRaises(ValueError):
            status.final_attempt(rows, group)
        with self.assertRaises(ValueError):
            status.final_attempt(jobs(group, []), group)

    def test_gh_paginated_output(self):
        first, second = {"jobs": [{"id": 1}]}, {"jobs": [{"id": 2}]}
        for separator in ("", "\n"):
            self.assertEqual(status.parse_job_pages(json.dumps(first) + separator + json.dumps(second)),
                             [{"id": 1}, {"id": 2}])

    def test_rerun_uses_latest_native_conclusion(self):
        group = "台次明細｜DB 工作機 4"
        rows = jobs(group, ["failure", "failure"])
        rows += [{**rows[1], "id": 100, "run_attempt": 2, "conclusion": "success"}]
        self.assertEqual(status.final_attempt(rows, group), (2, "success"))

    def test_all_sixteen_attempts_keep_original_worker_step_and_gate(self):
        import yaml
        jobs = yaml.load((ROOT/".github/workflows/pool-worker.yml").read_text(), Loader=yaml.BaseLoader)["jobs"]
        self.assertEqual(set(jobs), {f"attempt_{i}" for i in range(1, 17)})
        for i in range(1,17):
            j = jobs[f"attempt_{i}"]
            self.assertEqual(j["env"]["FR_RUNNER_POOL_GENERATION"],str(i))
            by_id = {s["id"]:s for s in j["steps"] if "id" in s}
            suffix="first" if i==1 else "retry"
            self.assertIn(f"frt/pool_gate_{suffix}.sh",by_id["gate"]["run"])
            self.assertEqual(by_id["worker"]["uses"],"./.github/actions/fr-pool-worker")
            self.assertNotIn("slot_result", by_id)
            self.assertNotIn("slot_result", j["outputs"])
            if i>1:
                self.assertEqual(j["needs"],f"attempt_{i-1}")

    def test_display_and_coordinator_names_and_isolation(self):
        import yaml
        workflow = yaml.load((ROOT/".github/workflows/crawl.yml").read_text(), Loader=yaml.BaseLoader)["jobs"]
        ids = ("crawl_shard", "crawl_recovery_workers", "crawl_recovery_workers_2",
               "crawl_recovery_workers_3", "db_workers", "db_recovery_workers", "db_recovery_workers_3")
        prefixes = {j.get("env", {}).get("FR_RUNNER_POOL_JOB_PREFIX") for j in workflow.values()}
        for ident in ids:
            detail = workflow[ident]
            result = workflow[ident + "_result"]
            self.assertEqual(detail["name"], "台次明細｜" + result["name"])
            self.assertIn(detail["name"].split("${{")[0], prefixes)
            self.assertEqual(result["steps"][-1]["env"]["WORKER_GROUP"], detail["name"])
            self.assertEqual(result["steps"][-1]["run"], "python3 frt/pool_slot_result.py")
            self.assertEqual(result["continue-on-error"], "true")
            self.assertEqual(result["strategy"]["matrix"], detail["strategy"]["matrix"])
            self.assertTrue(ident in result["needs"])
        for ident, job in workflow.items():
            if ident not in {name + "_result" for name in ids}:
                self.assertFalse(any(name + "_result" in job.get("needs", []) for name in ids))


if __name__ == "__main__":
    unittest.main()
