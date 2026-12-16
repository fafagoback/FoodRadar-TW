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
    def test_dispatch_returns_on_queued_run_without_waiting(self):
        queued={"databaseId":123,"status":"queued"}
        with patch.object(h,"REPO","fafagoback/FoodRadar-TW"),patch.dict("os.environ",{"GITHUB_REF_NAME":"main"}),patch.object(h,"runs",side_effect=[[],[queued]]) as runs,patch.object(h,"gh") as gh,patch.object(h.time,"sleep") as sleep:
            self.assertEqual(h.dispatch("pages.yml","10.1-02",{"source_run_id":"10"}),"123")
            self.assertEqual(runs.call_count,2)
            gh.assert_called_once_with("workflow","run","pages.yml","--ref","main","-f","handoff_id=10.1-02","-f","source_run_id=10")
            sleep.assert_not_called()
    def test_existing_run_does_not_dispatch_again(self):
        with patch.object(h,"REPO","fafagoback/FoodRadar-TW"),patch.dict("os.environ",{"GITHUB_REF_NAME":"main"}),patch.object(h,"runs",return_value=[{"databaseId":123,"status":"in_progress"}]),patch.object(h,"gh") as gh:
            self.assertEqual(h.dispatch("pages.yml","10.1-02",{}),"123")
            gh.assert_not_called()
    def test_missing_run_is_not_reported_as_success(self):
        with patch.object(h,"REPO","fafagoback/FoodRadar-TW"),patch.dict("os.environ",{"GITHUB_REF_NAME":"main"}),patch.object(h,"runs",return_value=[]),patch.object(h,"gh"),patch.object(h.time,"sleep") as sleep:
            with self.assertRaises(TimeoutError):h.dispatch("pages.yml","10.1-02",{},timeout=0)
            sleep.assert_not_called()
    def test_01_only_dispatches_pages(self):
        with patch.dict("os.environ",{"GITHUB_RUN_ID":"10","GITHUB_RUN_NUMBER":"391","GITHUB_RUN_ATTEMPT":"1","CRAWL_AFTER_RECOVERY":"true"}),patch.object(h,"dispatch") as dispatch:
            h.complete()
            dispatch.assert_called_once_with("pages.yml","10.1-02",{"source_run_id":"10","source_run_number":"391","handoff_label":"01 #391（第1次）","chain_cleanup":"true","crawl_after_recovery":"true"})
    def test_02_dispatches_03_with_original_key(self):
        with patch.dict("os.environ",{"GITHUB_RUN_ID":"20","GITHUB_RUN_NUMBER":"201","SOURCE_RUN_ID":"10","PAGE_HANDOFF_ID":"10.1-02","PAGE_HANDOFF_LABEL":"01 #391（第1次）","CRAWL_AFTER_RECOVERY":"true"}),patch.object(h,"dispatch") as dispatch:
            h.cleanup()
            dispatch.assert_called_once_with("fr-retention.yml","10.1-03",{"source_run_id":"20","source_run_number":"201","handoff_label":"01 #391（第1次）","parent_crawl_run_id":"10","dry_run":"false","crawl_after_recovery":"true"})
    def test_readable_handoff_and_legacy_titles_match_exactly(self):
        import json
        titles=["FRT 02｜#201｜承接 01 #391（第1次）","FRT 02｜#202｜承接 01 #391（第2次）","FRT 02｜#203｜交接 10.1-02","FRT 03｜#99｜承接 02 #201｜原始 01 #391（第1次）"]
        for index,workflow in ((0,"pages.yml"),(2,"pages.yml"),(3,"fr-retention.yml")):
            rows=[{"databaseId":index,"displayTitle":titles[index]},{"databaseId":1,"displayTitle":titles[1]}]
            with patch.object(h,"gh",return_value=json.dumps(rows)):
                self.assertEqual(h.runs(workflow,"10.1-02" if index!=3 else "10.1-03","01 #391（第1次）"),[rows[0]])
    def test_02_standalone_dispatches_03_with_02_identity(self):
        with patch.dict("os.environ",{"GITHUB_RUN_ID":"20","GITHUB_RUN_NUMBER":"201","GITHUB_RUN_ATTEMPT":"2","SOURCE_RUN_ID":"10","PAGE_HANDOFF_ID":"","CRAWL_AFTER_RECOVERY":"false"}),patch.object(h,"dispatch") as dispatch:
            h.cleanup()
            dispatch.assert_called_once_with("fr-retention.yml","20.2-03",{"source_run_id":"20","source_run_number":"201","handoff_label":"02 #201（第2次）","parent_crawl_run_id":"10","dry_run":"false","crawl_after_recovery":"false"})
if __name__=="__main__":unittest.main()
