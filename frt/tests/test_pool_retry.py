import importlib.util
from pathlib import Path
import unittest
p=Path(__file__).resolve().parents[1]/"pool_retry.py"
spec=importlib.util.spec_from_file_location("pool_retry",p)
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class RetryPolicy(unittest.TestCase):
    def test_exact_marker_and_no_retry_after_publication(self):
        a=[{"name":"frt-pool-retry-1-db","expired":False}]
        self.assertEqual(m.choose_phase(a,1),"db")
        self.assertIsNone(m.choose_phase(a,2))
        self.assertIsNone(m.choose_phase(a+[{"name":"frt-publish-report"}],1))
        self.assertIsNone(m.choose_phase(a+[{"name":"frt-pool-retry-1-crawl"}],1))
    def test_only_failed_manual_main_and_bounded_attempts(self):
        run={"status":"completed","conclusion":"failure","head_branch":"main","event":"workflow_dispatch","path":".github/workflows/crawl.yml","run_attempt":1}
        self.assertTrue(m.eligible(run,1))
        self.assertFalse(m.eligible({**run,"conclusion":"cancelled"},1))
        self.assertFalse(m.eligible({**run,"event":"push"},1))
        self.assertFalse(m.eligible({**run,"run_attempt":m.MAX_ATTEMPTS},m.MAX_ATTEMPTS))
if __name__=="__main__":unittest.main()
