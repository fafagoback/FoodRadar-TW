"""Request observation prototype tests. Zero network; mock session responses."""
import ast
import gzip
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import request_telemetry as t


class Limiter:
    pause_until = 0.0
    current_interval = 0.25

    def __init__(self):
        self.waits = self.successes = 0

    def wait(self):
        self.waits += 1
        return "waited"

    def record_success(self):
        self.successes += 1
        return "accepted"


class Response:
    def __init__(self, status=200, retry_after=None):
        self.status_code = status
        self.headers = {}
        if retry_after is not None:
            self.headers["Retry-After"] = retry_after
        self.headers["Cookie"] = "SECRET-HEADER"

    def json(self):
        raise AssertionError("telemetry must not parse a response again")


class Session:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def post(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.error:
            raise self.error
        return self.response


class TestObservation(unittest.TestCase):
    def test_disabled_passthrough(self):
        limiter = Limiter()
        response = Response()
        session = Session(response)
        with patch.object(t, "TRACE", None):
            self.assertEqual(t.observe_wait(limiter), "waited")
            self.assertIs(t.observed_post(limiter, "store", session, "url", json={"secret": "value"}), response)
            t.observe_json(response, {})
            self.assertEqual(t.observe_success(limiter), "accepted")
        self.assertEqual(limiter.waits, 1)
        self.assertEqual(limiter.successes, 1)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0], (("url",), {"json":{"secret":"value"}}))

    def test_recorded_cooldown_pair_and_privacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = t.Recorder(tmp)
            limiter = Limiter()
            with patch.object(t, "TRACE", trace):
                t.observe_wait(limiter)
                session = Session(Response(200, "60"))
                response = t.observed_post(limiter, "catalog", session, "SECRET-URL",
                                           json={"storeUuid":"SECRET-ID"},
                                           headers={"Authorization":"SECRET-TOKEN"})
                t.observe_json(response, {"status":"failure","data":{"code":"429","message":"SECRET-BODY"}})
                t.observe_backoff(now=100.0, until=160.0, seconds=60,
                                  interval=.25, server_wait=60)
                t.observe_wait(limiter)
                t.observed_post(limiter, "catalog", Session(Response()), "u")
                self.assertEqual(t.observe_success(limiter), "accepted")
                t.observe_wait(limiter)
                bad = Session(Response(429, "SECRET-HEADER"))
                t.observed_post(limiter, "catalog", bad, "u")
                exc = TimeoutError("SECRET-EXCEPTION")
                t.observe_wait(limiter)
                with self.assertRaises(TimeoutError) as caught:
                    t.observed_post(limiter, "catalog", Session(error=exc), "u")
                self.assertIs(caught.exception, exc)
            trace.close()
            with gzip.open(trace.path, "rt") as f:
                raw = f.read()
            self.assertNotIn("SECRET", raw)
            rows = list(map(json.loads, raw.splitlines()))
            self.assertEqual(rows[-1]["event"], "end")
            self.assertFalse(rows[-1]["loss"])
            response, app, backoff, response2, success, response3, transport = rows[1:-1]
            self.assertEqual(response["http"], 200)
            self.assertEqual(response["retry_after"], "60")
            self.assertEqual(app["application_code"], "429")
            self.assertEqual(response["request"], app["request"])
            self.assertEqual(backoff["request"], response["request"])
            self.assertEqual(backoff["pause_until_ns"], 160000000000)
            self.assertEqual(success["request"], response2["request"])
            self.assertIsNone(response3["retry_after"])
            self.assertTrue(response3["retry_after_present"])
            self.assertTrue(transport["transport_error"])
            self.assertLessEqual(response["queue_ns"], response["admitted_ns"])
            self.assertLessEqual(response["admitted_ns"], response["dispatch_ns"])
            self.assertLessEqual(response["dispatch_ns"], response["response_ns"])
            self.assertEqual(limiter.waits, 4)
            self.assertEqual(limiter.successes, 1)

    def test_many_threads_only_one_call_and_unique_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = t.Recorder(tmp)
            lock = threading.Lock()
            output = []
            def job():
                limiter = Limiter()
                session = Session(Response())
                for _ in range(20):
                    t.observe_wait(limiter)
                    response = t.observed_post(limiter, "catalog", session, "u")
                    t.observe_json(response, {"status":"success"})
                    t.observe_success(limiter)
                with lock:
                    output.append((limiter.waits, len(session.calls), limiter.successes))
            with patch.object(t, "TRACE", trace):
                threads = [threading.Thread(target=job) for _ in range(8)]
                for th in threads: th.start()
                for th in threads: th.join()
            trace.close()
            with gzip.open(trace.path, "rt") as f:
                rows = list(map(json.loads, f))
            self.assertFalse(rows[-1]["loss"])
            self.assertEqual(output, [(20,20,20)]*8)
            counts = {e: {r["request"] for r in rows if r["event"]==e}
                      for e in ("response","application","accepted")}
            self.assertEqual(len(counts["response"]), 160)
            self.assertEqual(counts["response"], counts["application"])
            self.assertEqual(counts["application"], counts["accepted"])

    def test_writer_failure_does_not_stop_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)/"file"
            directory.write_text("cannot mkdir over a file")
            trace=t.Recorder(directory)
            trace.writer.join(timeout=2)
            self.assertTrue(trace.failed)
            with patch.object(t, "TRACE", trace):
                limiter=Limiter()
                response=Response()
                session=Session(response)
                t.observe_wait(limiter)
                self.assertIs(t.observed_post(limiter,"store",session,"u"),response)
                t.observe_success(limiter)
                self.assertEqual(len(session.calls),1)
            trace.close()

    def test_retry_after_format(self):
        self.assertEqual(t._safe_retry_after("60"), "60")
        self.assertEqual(t._safe_retry_after("Thu, 24 Dec 2026 08:00:00 GMT"),
                         "Thu, 24 Dec 2026 08:00:00 GMT")
        for value in ("-1", "0.5", "1234567890123", "60 secret", None, "bad", "1\n"):
            self.assertIsNone(t._safe_retry_after(value))

    def test_actual_launcher_transport_wraps_only_existing_calls(self):
        class MockResponse(Response):
            def __init__(self, status, body):
                super().__init__(status, "60")
                self.body = body
                self.decodes = 0
            def json(self):
                self.decodes += 1
                return self.body

        class MockLimiter(Limiter):
            def trigger_backoff(self, cooldown, reason):
                self.pause_until = 160.0
                return "paused"

        with tempfile.TemporaryDirectory() as tmp:
            trace = t.Recorder(tmp)
            limiter = MockLimiter()
            with patch.object(t, "TRACE", trace):
                restore = t.install_transport_observer(limiter, Session, MockResponse)
                try:
                    limiter.wait()
                    body={"status":"failure","data":{"code":429,"message":"SECRET"}}
                    response=MockResponse(200,body)
                    session=Session(response)
                    self.assertIs(session.post("https://www.ubereats.com/api/getCatalogPresentationV2",json={"id":"SECRET"}),response)
                    self.assertIs(response.json(),body)
                    self.assertIs(response.json(),body)
                    self.assertEqual(response.decodes,2)
                    self.assertEqual(limiter.trigger_backoff(60,"SECRET"),"paused")
                    limiter.wait()
                    ok=MockResponse(200,{"status":"success"})
                    self.assertIs(Session(ok).post(url="https://www.ubereats.com/api/getStoreV1"),ok)
                    ok.json()
                    limiter.record_success()
                    limiter.wait()
                    excluded=MockResponse(200,{})
                    Session(excluded).post("https://example.invalid/other")
                    excluded.json()
                    self.assertEqual(len(session.calls),1)
                    self.assertEqual(limiter.waits,3)
                    self.assertEqual(limiter.successes,1)
                finally:
                    restore()
            trace.close()
            with gzip.open(trace.path,"rt") as f:
                raw=f.read()
            self.assertNotIn("SECRET",raw)
            rows=list(map(json.loads,raw.splitlines()))
            self.assertEqual([r["event"] for r in rows],
                             ["start","response","application","backoff_observed",
                              "response","application","accepted","end"])
            self.assertFalse(rows[-1]["loss"])
            self.assertEqual(rows[3]["pause_until_s"],160)
            self.assertEqual(rows[1]["request"],rows[2]["request"])
            self.assertEqual(rows[1]["request"],rows[3]["request"])
            self.assertEqual(rows[4]["request"],rows[6]["request"])


if __name__ == "__main__":
    unittest.main()
