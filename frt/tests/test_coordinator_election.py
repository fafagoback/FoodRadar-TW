"""Unit and workflow-wiring tests for pure-GitHub coordinator NAT election & gate."""
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "frt"))

import elect_coordinator as ec


class FakeArtifactStore:
    """Thread-safe immutable artifact store mimicking @actions/artifact v4."""

    def __init__(self):
        self.lock = threading.Lock()
        self.items = {}

    def list(self):
        with self.lock:
            return set(self.items.keys())

    def upload(self, name, filename, payload):
        with self.lock:
            if name in self.items:
                return False
            self.items[name] = (filename, payload)
            return True


class CoordinatorElectionTests(unittest.TestCase):
    def setUp(self):
        self._old_env = dict(os.environ)
        self._tmp = tempfile.TemporaryDirectory()
        self.out_path = Path(self._tmp.name) / "github_output.txt"
        os.environ["GITHUB_OUTPUT"] = str(self.out_path)
        os.environ["GITHUB_RUN_ATTEMPT"] = "1"

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._old_env)
        self._tmp.cleanup()

    def _outputs(self):
        if not self.out_path.exists():
            return {}
        res = {}
        for line in self.out_path.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                res[k] = v
        return res

    def test_concurrent_cone_nat_candidates_elect_strictly_one_winner(self):
        store = FakeArtifactStore()
        results = []
        barrier = threading.Barrier(5)

        def worker(cid):
            barrier.wait()
            won = ec.elect(
                "crawl",
                0,
                cid,
                total=15,
                stun_fn=lambda _port: (1, 3),
                list_fn=store.list,
                upload_fn=store.upload,
            )
            results.append((cid, won))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(1, 6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        winners = [cid for cid, won in results if won]
        self.assertEqual(len(winners), 1, f"Expected strictly 1 winner, got {winners}")
        self.assertIn("fr-runner-pool-crawl-a1-w0-leader", store.list())
        self.assertNotIn("fr-runner-pool-crawl-a1-w0-drain", store.list())

    def test_late_candidate_skips_stun_when_leader_already_exists(self):
        store = FakeArtifactStore()
        store.upload("fr-runner-pool-db-a1-w2-leader", "leader.json", {"candidate": 1})
        stun_called = []

        won = ec.elect(
            "db",
            2,
            9,
            total=15,
            stun_fn=lambda _port: (stun_called.append(True) or (1, 3)),
            list_fn=store.list,
            upload_fn=store.upload,
        )
        self.assertFalse(won)
        self.assertEqual(stun_called, [])
        self.assertEqual(self._outputs().get("won"), "false")

    def test_all_15_symmetric_nat_candidates_trigger_drain_on_final_failure(self):
        store = FakeArtifactStore()
        for cid in range(1, 15):
            won = ec.elect(
                "crawl",
                1,
                cid,
                total=15,
                stun_fn=lambda _port: (3, 3),
                list_fn=store.list,
                upload_fn=store.upload,
            )
            self.assertFalse(won)
            self.assertNotIn("fr-runner-pool-crawl-a1-w1-drain", store.list())

        won = ec.elect(
            "crawl",
            1,
            15,
            total=15,
            stun_fn=lambda _port: (2, 2),
            list_fn=store.list,
            upload_fn=store.upload,
        )
        self.assertFalse(won)
        self.assertIn("fr-runner-pool-crawl-a1-w1-drain", store.list())

    def test_gate_releases_workers_when_signal_0_appears(self):
        store = FakeArtifactStore()
        calls = {"n": 0}

        def list_fn():
            calls["n"] += 1
            if calls["n"] >= 3:
                store.upload("fr-runner-pool-crawl-a1-w0-signal-0", "endpoint.json", {})
            return store.list()

        ready = ec.gate(
            "crawl",
            0,
            timeout_seconds=30,
            poll_interval=0,
            list_fn=list_fn,
            completed_fn=lambda _p, _w: False,
            sleep_fn=lambda _s: None,
        )
        self.assertTrue(ready)
        self.assertEqual(self._outputs().get("ready"), "true")

    def test_gate_skips_workers_immediately_on_drain(self):
        store = FakeArtifactStore()
        store.upload("fr-runner-pool-db-a1-w0-drain", "drain.json", {})

        ready = ec.gate(
            "db",
            0,
            timeout_seconds=30,
            poll_interval=0,
            list_fn=store.list,
            completed_fn=lambda _p, _w: False,
            sleep_fn=lambda _s: None,
        )
        self.assertFalse(ready)
        self.assertEqual(self._outputs().get("ready"), "false")

    def test_gate_skips_workers_when_all_coordinators_completed_without_signal(self):
        store = FakeArtifactStore()
        clock = {"t": 0.0}

        def now_fn():
            clock["t"] += 11.0
            return clock["t"]

        ready = ec.gate(
            "crawl",
            2,
            timeout_seconds=300,
            poll_interval=0,
            list_fn=store.list,
            completed_fn=lambda _p, _w: True,
            sleep_fn=lambda _s: None,
            now_fn=now_fn,
        )
        self.assertFalse(ready)
        self.assertEqual(self._outputs().get("ready"), "false")

    def test_workflow_wiring_covers_all_crawl_and_db_waves(self):
        crawl_yml = (ROOT / ".github/workflows/crawl.yml").read_text(encoding="utf-8")
        self.assertEqual(crawl_yml.count("phase: elect-coordinator"), 7)
        self.assertEqual(crawl_yml.count("phase: coordinator-gate"), 7)
        self.assertEqual(crawl_yml.count("candidate: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]"), 7)
        self.assertIn("needs.db_coordinator_gate.outputs.ready == 'false'", crawl_yml)
        self.assertIn("needs.db_recovery_coordinator_gate.outputs.ready == 'false'", crawl_yml)

        worker_yml = (ROOT / ".github/workflows/pool-worker.yml").read_text(encoding="utf-8")
        self.assertEqual(worker_yml.count("id: nat_precheck"), 16)
        self.assertEqual(worker_yml.count("id: nat_fail"), 16)
        self.assertEqual(worker_yml.count('select(.name | startswith('), 15)


if __name__ == "__main__":
    unittest.main()
