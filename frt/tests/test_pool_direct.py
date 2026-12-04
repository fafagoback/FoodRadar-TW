import os, sys, unittest
from pathlib import Path
from unittest.mock import patch, Mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pool_direct import DirectPoolClient, _identity

ENV = dict(GITHUB_REPOSITORY="fafagoback/FoodRadar-TW",
           GITHUB_REF="refs/heads/main", GITHUB_RUN_ID="123456",
           GITHUB_RUN_ATTEMPT="1", GITHUB_EVENT_NAME="workflow_dispatch")

class DirectPoolTests(unittest.TestCase):
    def test_crawl_exchange_keeps_request_and_leases(self):
        c = DirectPoolClient("", "foodradar-tw:task-pool", label="crawl")
        args = dict(worker=1, slots=1, owner="123-a", request_id="fixed",
                    finished=[{"task_key":"s","token":"t"}])
        with patch.dict(os.environ, ENV, clear=True), patch.object(c, "_query", return_value={"claimed":[]}) as q:
            self.assertEqual(c.post("exchange",args),{"claimed":[]})
        self.assertEqual(q.call_args.args[0],("crawl","123456",1,"workflow_dispatch","exchange",args))
        self.assertIsNone(c.http)
        self.assertEqual(c.calls,1)

    def test_db_route_and_resume_identity(self):
        c = DirectPoolClient("", "foodradar:db-pool", label="db")
        args = dict(pool_run_id="123455",pool_attempt=1,worker=1,request_id="fixed")
        with patch.dict(os.environ, ENV, clear=True), patch.object(c,"_query",return_value={"claimed":None}) as q:
            c.post("claim",args)
        self.assertEqual(q.call_args.args[0],("db","123456",1,"workflow_dispatch","claim",args))

    def test_identity_and_auth_fail_closed(self):
        with patch.dict(os.environ,{**ENV,"GITHUB_REF":"refs/heads/feature"},clear=True):
            with self.assertRaisesRegex(RuntimeError,"requires main"):
                _identity()
        with self.assertRaises(ValueError):
            DirectPoolClient("","foodradar:task-pool",label="FR")
        c=DirectPoolClient("","foodradar:db-pool",label="db")
        with self.assertRaisesRegex(RuntimeError,"disabled"):
            c.get_token()

    def test_transient_retry_keeps_original_request(self):
        import psycopg
        c=DirectPoolClient("","foodradar:db-pool",label="db")
        args={"request_id":"same","worker":1}
        sleeper=Mock()
        with patch.dict(os.environ,ENV,clear=True), patch.object(c,"_query",side_effect=[psycopg.OperationalError(),{"claimed":None}]) as q:
            self.assertEqual(c.post("claim",args,sleep_fn=sleeper,rand_fn=lambda:0),{"claimed":None})
        self.assertEqual(q.call_args_list[0],q.call_args_list[1])
        self.assertEqual(c.calls,2)
        sleeper.assert_called_once_with(1)

if __name__=="__main__":
    unittest.main()
