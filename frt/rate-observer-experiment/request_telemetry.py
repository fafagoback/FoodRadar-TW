"""Opt-in, fail-open, payload-free observation of existing crawl calls.

No requests, sleeps, rate selection, retry or admission changes are made here.
Time is measured at the Python session boundary, not on the remote server.
"""
import atexit
from datetime import timezone
from email.utils import format_datetime, parsedate_to_datetime
import gzip
import itertools
import json
import os
from pathlib import Path
from types import SimpleNamespace
import queue
import re
import threading
import time
import uuid


def _safe_retry_after(value):
    if not isinstance(value, str) or len(value) > 100:
        return None
    # Only emit syntactically valid delta seconds or HTTP dates, not free text.
    if re.fullmatch(r"[0-9]{1,12}", value):
        return value
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is not None and format_datetime(
                date.astimezone(timezone.utc), usegmt=True) == value:
            return value
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _digits(value):
    return value if value and re.fullmatch(r"[0-9]{1,20}", value) else None


class Recorder:
    """Bounded nonblocking producer; one local gzip writer, no stdout/payloads."""
    def __init__(self, directory):
        self.instance = uuid.uuid4().hex
        self.path = Path(directory) / ("frt-rate-" + self.instance + ".jsonl.gz")
        self.identity = {
            "schema": 1, "instance": self.instance,
            "run": _digits(os.getenv("GITHUB_RUN_ID")),
            "run_attempt": _digits(os.getenv("GITHUB_RUN_ATTEMPT")),
            "worker": _digits(os.getenv("FRT_TELEMETRY_WORKER_ID")),
        }
        self.q = queue.Queue(maxsize=8192)
        self.ids = itertools.count(1)
        self.local = threading.local()
        self.dropped = 0
        self.failed = False
        self.closed = False
        self.writer = threading.Thread(target=self._write, daemon=True)
        self.writer.start()

    def emit(self, event, **fields):
        if self.failed or self.closed:
            return
        try:
            self.q.put_nowait({"event": event, **fields})
        except queue.Full:
            # Use only a loss flag for safety; reject incomplete streams.
            self.dropped = 1

    def _write(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(self.path, "xt", encoding="utf-8", compresslevel=1) as out:
                def line(row):
                    out.write(json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n")
                line({"event": "start", **self.identity, "utc_ns": time.time_ns(),
                      "mono_ns": time.monotonic_ns()})
                count = 0
                while True:
                    row = self.q.get()
                    if row is None:
                        break
                    line(row)
                    count += 1
                line({"event": "end", "events": count, "loss": bool(self.dropped)})
        except Exception:
            self.failed = True

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.writer.is_alive():
            try:
                self.q.put(None, timeout=2)
            except queue.Full:
                return
            self.writer.join(timeout=5)


def _open():
    directory = os.getenv("FRT_REQUEST_TELEMETRY_DIR", "")
    if not directory:
        return None
    try:
        recorder = Recorder(directory)
        atexit.register(recorder.close)
        return recorder
    except Exception:
        # Diagnostics must never change crawler eligibility or exceptions.
        return None


TRACE = _open()


def observe_wait(limiter):
    if TRACE is None:
        return limiter.wait()
    pending = time.monotonic_ns()
    result = limiter.wait()
    admitted = time.monotonic_ns()
    TRACE.local.wait = (pending, admitted)
    TRACE.local.request = None
    return result


def observed_post(limiter, endpoint, session, *args, **kwargs):
    if TRACE is None:
        return session.post(*args, **kwargs)
    trace = TRACE
    request_id = next(trace.ids)
    queued, admitted = getattr(trace.local, "wait", (None, None))
    # Thread-local identifiers never reuse store, URL, authorization or cookies.
    trace.local.wait = (None, None)
    trace.local.request = request_id
    trace.local.response = None
    # Read-only diagnostic snapshot, not an admission decision. A concurrent
    # cooldown can change between this snapshot and the transport call.
    pause = getattr(limiter, "pause_until", None)
    interval = getattr(limiter, "current_interval", None)
    sent = time.monotonic_ns()
    try:
        response = session.post(*args, **kwargs)
    except BaseException:
        trace.emit("response", request=request_id, endpoint=endpoint,
                   queue_ns=queued, admitted_ns=admitted, dispatch_ns=sent,
                   response_ns=time.monotonic_ns(), http=None, retry_after=None,
                   transport_error=True, pause_until_s=pause, interval_s=interval)
        raise
    received = time.monotonic_ns()
    trace.local.response = id(response)
    try:
        value = getattr(response, "headers", {}).get("Retry-After")
        trace.emit("response", request=request_id, endpoint=endpoint,
                   queue_ns=queued, admitted_ns=admitted, dispatch_ns=sent,
                   response_ns=received, http=response.status_code,
                   retry_after=_safe_retry_after(value), retry_after_present=value is not None,
                   transport_error=False, pause_until_s=pause, interval_s=interval)
    except Exception:
        trace.dropped = 1
    return response


def observe_json(response, body):
    """Observe the already decoded body only; never decode it a second time."""
    if TRACE is None:
        return
    trace = TRACE
    try:
        if getattr(trace.local, "response", None) != id(response):
            trace.dropped = 1
            return
        status = body.get("status") if isinstance(body, dict) else None
        data = body.get("data") if isinstance(body, dict) else None
        code = str(data.get("code") or "") if isinstance(data, dict) and status == "failure" else ""
        trace.emit("application", request=trace.local.request,
                   mono_ns=time.monotonic_ns(), failure=status == "failure",
                   application_code=code if re.fullmatch(r"[0-9]{3}", code) else None)
    except Exception:
        trace.dropped = 1


def observe_success(limiter):
    """Record the same validated success as the existing limiter; no reclassification."""
    result = limiter.record_success()
    if TRACE is not None:
        TRACE.emit("accepted", request=getattr(TRACE.local, "request", None),
                   mono_ns=time.monotonic_ns())
    return result


def observe_backoff(*, now, until, seconds, interval, server_wait):
    """Report a deadline already installed by the existing limiter."""
    if TRACE is not None:
        TRACE.emit("backoff", request=getattr(TRACE.local, "request", None),
                   decision_ns=int(now * 1_000_000_000),
                   pause_until_ns=int(until * 1_000_000_000),
                   cooldown_s=seconds, interval_s=interval, server_wait_s=server_wait)


def install_transport_observer(limiter, session_class, response_class):
    """Attach from an explicit isolated launcher after normal tiered policy install.

    The original contract-bound files remain byte-identical. Only literal
    store/catalog URL classes are observed; never record URL or other data.
    Wrapping requests is process-local, reversible, and only for this launcher.
    """
    if TRACE is None:
        return lambda: None
    post, decode = session_class.post, response_class.json
    wait, success, backoff = limiter.wait, limiter.record_success, limiter.trigger_backoff
    endpoints = {
        "https://www.ubereats.com/api/getStoreV1": "store",
        "https://www.ubereats.com/api/getCatalogPresentationV2": "catalog",
    }

    def wait_wrapper(*args, **kwargs):
        TRACE.local.wait = (None, None)
        TRACE.local.request = None
        TRACE.local.response = None
        queued = time.monotonic_ns()
        result = wait(*args, **kwargs)
        TRACE.local.wait = (queued, time.monotonic_ns())
        return result

    def post_wrapper(session, *args, **kwargs):
        url = args[0] if args else kwargs.get("url")
        endpoint = endpoints.get(url) if isinstance(url, str) else None
        if endpoint is None or getattr(TRACE.local, "wait", (None, None))[1] is None:
            TRACE.local.wait = (None, None)
            TRACE.local.request = None
            TRACE.local.response = None
            return post(session, *args, **kwargs)
        proxy = SimpleNamespace(post=lambda *a, **k: post(session, *a, **k))
        TRACE.local.json_seen = False
        TRACE.local.accepted = False
        return observed_post(limiter, endpoint, proxy, *args, **kwargs)

    def decode_wrapper(response, *args, **kwargs):
        value = decode(response, *args, **kwargs)
        if (getattr(TRACE.local, "response", None) == id(response)
                and not getattr(TRACE.local, "json_seen", False)):
            TRACE.local.json_seen = True
            observe_json(response, value)
        return value

    def success_wrapper(*args, **kwargs):
        result = success(*args, **kwargs)
        request = getattr(TRACE.local, "request", None)
        if request is not None and not getattr(TRACE.local, "accepted", False):
            TRACE.local.accepted = True
            TRACE.emit("accepted", request=request, mono_ns=time.monotonic_ns())
        return result

    def backoff_wrapper(*args, **kwargs):
        started = time.monotonic_ns()
        result = backoff(*args, **kwargs)
        finished = time.monotonic_ns()
        request = getattr(TRACE.local, "request", None)
        if request is not None:
            # The exact lock-time decision is unmodified and not exposed.
            # This is a post-return snapshot; parallel extension is possible.
            TRACE.emit("backoff_observed", request=request,
                       call_start_ns=started, call_end_ns=finished,
                       pause_until_s=getattr(limiter, "pause_until", None),
                       interval_s=getattr(limiter, "current_interval", None))
        return result

    session_class.post = post_wrapper
    response_class.json = decode_wrapper
    limiter.wait = wait_wrapper
    limiter.record_success = success_wrapper
    limiter.trigger_backoff = backoff_wrapper

    def restore():
        session_class.post = post
        response_class.json = decode
        limiter.wait = wait
        limiter.record_success = success
        limiter.trigger_backoff = backoff
    return restore
