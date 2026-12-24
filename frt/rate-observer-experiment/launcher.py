"""Explicit isolated launcher. Not imported by official crawler/workflows.

Use ONLY for a separately authorized normal workload, never as a probe.
Requires an opt-in telemetry directory; no extra calls, retries or speed settings.
"""
import os
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
import request_telemetry


def main():
    if not os.getenv("FRT_REQUEST_TELEMETRY_DIR"):
        raise SystemExit("Set FRT_REQUEST_TELEMETRY_DIR to a private temporary directory.")
    if len(sys.argv) < 2:
        raise SystemExit("Usage: python launcher.py <existing worker script> [existing args...]")
    script = Path(sys.argv[1]).resolve(strict=True)
    if not script.is_relative_to(ROOT / "src"):
        raise SystemExit("Only existing source scripts in this checkout are allowed.")
    import requests
    import crawl_rate_policy
    original_install = crawl_rate_policy.install
    restore = None

    def install(*args, **kwargs):
        nonlocal restore
        policy = original_install(*args, **kwargs)
        if restore is None:
            restore = request_telemetry.install_transport_observer(
                policy.limiter, requests.sessions.Session, requests.models.Response)
        return policy

    crawl_rate_policy.install = install
    sys.argv = [str(script), *sys.argv[2:]]
    try:
        runpy.run_path(str(script), run_name="__main__")
    finally:
        crawl_rate_policy.install = original_install
        if restore is not None:
            restore()


if __name__ == "__main__":
    main()
