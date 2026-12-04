"""FRT-only direct PostgreSQL pool transport. No HTTP/Edge fallback."""
from __future__ import annotations
import os, random, threading, time

# Reuse one transaction-pool connection per Python process, not per crawler thread.
_lock = threading.RLock()
_conn = None

def _connect():
    global _conn
    import psycopg
    if _conn is None or _conn.closed:
        dsn = os.environ.get("FRT_POOL_DATABASE_URL")
        if not dsn:
            raise RuntimeError("Missing FRT_POOL_DATABASE_URL GitHub Secret")
        _conn = psycopg.connect(dsn, autocommit=True, prepare_threshold=None,
                                connect_timeout=10, sslmode="verify-full",
                                sslrootcert="system", application_name="frt-pool")
        if _conn.info.user.split(".")[0] != "frt_pool_runner":
            _conn.close()
            _conn = None
            raise RuntimeError("FRT requires dedicated frt_pool_runner credentials")
    return _conn

def _discard():
    global _conn
    if _conn is not None:
        try:
            _conn.close()
        finally:
            _conn = None

def _identity():
    if os.environ.get("GITHUB_REPOSITORY") != "fafagoback/FoodRadar-TW":
        raise RuntimeError("FRT pool repository mismatch")
    if os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise RuntimeError("FRT pool production requires main")
    run = os.environ["GITHUB_RUN_ID"]
    attempt = int(os.environ.get("GITHUB_RUN_ATTEMPT", "1"))
    event = os.environ["GITHUB_EVENT_NAME"]
    if not run.isdecimal() or attempt < 1 or event not in (
            "push", "schedule", "workflow_dispatch", "workflow_run"):
        raise RuntimeError("Invalid FRT workflow identity")
    return run, attempt, event

class DirectPoolClient:
    """Adapter preserving the existing queue operation and JSON result contract."""
    def __init__(self, endpoint, audience, *, label, session=None,
                 timeout=20, send_json=True):
        profiles = {
            "foodradar-tw:task-pool": "crawl",
            "foodradar:db-pool": "db",
            "foodradar-tw:task-pool-clear": "clear",
        }
        if audience not in profiles or session is not None:
            raise ValueError("Invalid direct pool transport profile")
        self.phase = profiles[audience]
        self.label = label
        self.timeout = timeout
        self.lock = _lock
        self.http = None
        self.token = None
        self.token_until = 0
        self.calls = self.rate_limits = 0
        self.retry_seconds = self.http_seconds = 0.0

    def get_token(self):
        raise RuntimeError("OIDC HTTP transport is disabled for the FRT pool")

    def _query(self, params):
        from psycopg.types.json import Jsonb
        with _connect().cursor() as cur:
            cur.execute(
                "SELECT frt_pool_api.command(%s,%s,%s,%s,%s,%s)",
                (*params[:-1], Jsonb(params[-1])),
            )
            return cur.fetchone()[0]

    def post(self, op, args, *, sleep_fn=time.sleep, rand_fn=random.random):
        import psycopg
        run, attempt, event = _identity()
        params = (self.phase, run, attempt, event, op, dict(args))
        with self.lock:
            for i in range(5):
                start = time.monotonic()
                self.calls += 1
                try:
                    return self._query(params)
                except psycopg.Error as exc:
                    state = exc.sqlstate
                    retryable = (
                        state in ("40001", "40P01", "55P03", "57014", "53300")
                        or (state and state.startswith("08"))
                        or isinstance(exc, psycopg.OperationalError) and not state
                    )
                    # Never log DSNs, database exception details or credentials.
                    if not retryable:
                        raise RuntimeError(f"{self.label} {op}: SQLSTATE {state or 'unknown'}") from None
                    _discard()
                    if i == 4:
                        raise RuntimeError(f"{self.label} {op}: PostgreSQL retries exhausted") from None
                finally:
                    self.http_seconds += time.monotonic() - start
                delay = min(20, 2 ** i) + rand_fn()
                self.retry_seconds += delay
                sleep_fn(delay)

def clear_pools():
    run, attempt, _ = _identity()
    if attempt != 1:
        raise RuntimeError("Rerun must preserve the original task pools")
    reply = DirectPoolClient("", "foodradar-tw:task-pool-clear",
                             label="FRT reset", timeout=30).post("clear", {})
    if reply != {"cleared": True, "run_id": run, "run_attempt": attempt}:
        raise RuntimeError("Unexpected FRT clear confirmation")
    return reply
