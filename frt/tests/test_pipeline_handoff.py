"""Offline handoff regression: recovery uses the existing fenced entrypoint, not Pages."""
import sys,unittest,types
from pathlib import Path
from unittest.mock import patch,Mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pipeline_handoff as h
class HandoffTests(unittest.TestCase):
    def test_recovery_does_not_wait_for_pages(self):
        route={"generation":"20261208120000_"+"a"*16,"sha256":"a"*64}
        settings={}
        rotation=types.SimpleNamespace(enabled=lambda:True,config=lambda:settings,
            read_route=Mock(return_value=route),choose_target=lambda *_:"inactive",
            read_replica=Mock(return_value={}),retirement_plan=Mock(side_effect=[{"old":"verified"},None]),
            require_ready=Mock())
        recovery=types.SimpleNamespace(recover_ready_candidate=Mock(),CFG={"hf_repo_id":"fixture"},HfApi=Mock())
        with patch.dict(sys.modules,{"rotation":rotation,"state_recovery":recovery}),patch.dict("os.environ",{"HF_TOKEN":"fixture"}),patch.object(h,"dispatch",side_effect=AssertionError("Pages must not gate recovery")),patch.object(h.subprocess,"run") as run:
            h.prepare()
        self.assertEqual(run.call_count,1)
        args,kw=run.call_args
        self.assertTrue(args[0][-1].endswith("/retire_live.py"))
        self.assertEqual(kw["env"]["EXPECTED_GENERATION"],route["generation"])
        self.assertEqual(kw["env"]["EXPECTED_SHA256"],route["sha256"])
        self.assertTrue(kw["check"])
if __name__=="__main__":unittest.main()
