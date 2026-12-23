import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class PoolShellContract(unittest.TestCase):
    def test_slot_requires_final_receipt(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            output = folder / "out"
            receipt = folder / "frt-crawl-slot-result"
            cases = [
                ("failure", "success", "true", "uploaded", "failed"),
                ("success", "skipped", "false", None, "no_work"),
                ("success", "success", "true", None, "failed"),
                ("success", "success", "true", "uploaded", "uploaded"),
                ("success", "success", "true", "no_work", "no_work"),
            ]
            for status, worker, gate, value, expected in cases:
                output.unlink(missing_ok=True)
                receipt.unlink(missing_ok=True)
                if value is not None:
                    receipt.write_text(value+"\n")
                subprocess.run(["bash","-eo","pipefail",str(ROOT/"frt/pool_slot_result.sh")],
                    env={**os.environ,"ATTEMPT_STATUS":status,"WORKER_OUTCOME":worker,"GATE_ACTIVE":gate,
                         "RUNNER_TEMP":temp,"GITHUB_OUTPUT":str(output)},check=True)
                self.assertEqual(output.read_text().strip(),"result="+expected)

    def test_all_sixteen_attempts_keep_original_worker_step_and_gate(self):
        import yaml
        jobs = yaml.load((ROOT/".github/workflows/pool-worker.yml").read_text(), Loader=yaml.BaseLoader)["jobs"]
        for i in range(1,17):
            j = jobs[f"attempt_{i}"]
            self.assertEqual(j["env"]["FR_RUNNER_POOL_GENERATION"],str(i))
            by_id = {s["id"]:s for s in j["steps"] if "id" in s}
            suffix="first" if i==1 else "retry"
            self.assertIn(f"frt/pool_gate_{suffix}.sh",by_id["gate"]["run"])
            self.assertEqual(by_id["worker"]["uses"],"./.github/actions/fr-pool-worker")
            self.assertIn("frt/pool_slot_result.sh",by_id["slot_result"]["run"])
            self.assertIn("steps.slot_result.outputs.result",j["outputs"]["slot_result"])
            if i>1:
                self.assertEqual(j["needs"],f"attempt_{i-1}")
