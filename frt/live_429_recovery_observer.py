"""Observe actual FRT API's *natural* 429 while running at an existing production cadence.

Does not induce a third-party rate limit, change the production crawler or change
egress IP on denial. A 429 event is required to produce any cooldown finding.
"""
import datetime as dt
import email.utils
import json
import os
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
PHASE = ROOT / "experiment-results.json"
REPORT = ROOT / "live-429-observation.json"
UTC = dt.timezone.utc
BASELINE_RPS = 5  # 0.20s/request; within existing 0.18--0.30s interval
MAX_PHASES = 10
MIN_COOLDOWN_S = 90
RECOVERY_RPS = 1


def run_phase(rate, label, not_before=None):
    PHASE.unlink(missing_ok=True)
    env = {**os.environ, "FRT_PHASE_RATE": str(rate)}
    if not_before is not None:
        env["FRT_NOT_BEFORE_MONOTONIC"] = repr(not_before)
    else:
        env.pop("FRT_NOT_BEFORE_MONOTONIC", None)
    rc = subprocess.run(
        [sys.executable, str(ROOT / "frt/catalog_speed_experiment.py")],
        env=env, check=False,
    ).returncode
    if not PHASE.is_file():
        raise RuntimeError("Real API phase emitted no measurements: " + label)
    dest = ROOT / ("429-evidence-" + label + ".json")
    PHASE.rename(dest)
    data = json.loads(dest.read_text())
    return rc, data


def cooldown_gate(event, origin):
    event_mono = origin + event["response_t"]
    gate = event_mono + MIN_COOLDOWN_S
    retry_after = event.get("retry_after")
    if retry_after is None or retry_after == "":
        return gate
    try:
        seconds = float(retry_after)
    except (ValueError, TypeError):
        try:
            date = email.utils.parsedate_to_datetime(retry_after)
            if date.tzinfo is None:
                date = date.replace(tzinfo=UTC)
            calendar_wait = (date - dt.datetime.now(UTC)).total_seconds()
            return max(gate, time.monotonic() + max(0, calendar_wait))
        except (ValueError, TypeError, OverflowError):
            return gate
    return max(gate, event_mono + max(0.0, seconds))


def main():
    report = {
        "mode": "normal_production_cadence_natural_429",
        "produced_429_deliberately": False,
        "production_crawler_modified": False,
        "threads": 8,
        "baseline_rps": BASELINE_RPS,
        "maximum_minutes": MAX_PHASES,
        "windows": [],
        "observed_429": None,
        "cooldown_s": None,
        "actual_silent_gap_s": None,
        "first_success_utc": None,
        "result": "not_yet_run",
        "new_api_observations": True,
        "minimum_cooldown_proven": False,
    }
    try:
        for i in range(1, MAX_PHASES + 1):
            rc, data = run_phase(BASELINE_RPS, "normal-%02d" % i)
            events = data.get("events", [])
            report["windows"].append({
                "index": i,
                "sent": len(events),
                "success": sum(e.get("code") == "200" for e in events),
                "http_or_app_429": sum(str(e.get("code")) == "429" for e in events),
                "other": sum(str(e.get("code")) not in ("200", "429") for e in events),
                "reason": data.get("stop_reason"),
            })
            if any(str(e.get("code")) in ("401", "403") for e in events):
                report["result"] = "stopped_on_access_denial"
                break
            if rc != 0 or data.get("stop_reason") == "three_consecutive_service_or_transport_errors":
                report["result"] = "stopped_on_non429_error"
                break
            throttled = [e for e in events if str(e.get("code")) == "429"]
            if not throttled:
                continue
            last = max(throttled, key=lambda e: e["response_t"])
            origin = float(data["clock_origin_monotonic"])
            last_429_mono = origin + last["response_t"]
            report["observed_429"] = {
                "timestamp_utc": last.get("utc_ended"),
                "endpoint": last.get("endpoint"),
                "type": last.get("code"),
                "retry_after": last.get("retry_after"),
                "request_rate_rps": BASELINE_RPS,
                "window": i,
            }
            gate = cooldown_gate(last, origin)
            report["planned_silent_interval_s"] = round(gate - last_429_mono, 3)
            if gate - last_429_mono > 300:
                report["result"] = "retry_after_exceeds_5min_test_budget"
                break
            # Child loads data before the barrier; preparation does not extend
            # the configured silence. All actual gaps are measured separately.
            rc, recovery = run_phase(RECOVERY_RPS, "recovery", not_before=gate)
            recovered = recovery.get("events", [])
            if recovered:
                first = min(recovered, key=lambda e: e["t"])
                report["next_request_utc"] = first.get("utc_started")
                report["actual_silent_gap_s"] = round(
                    recovery["clock_origin_monotonic"] + first["t"] - last_429_mono, 3
                )
            successful = [e for e in recovered if e.get("code") == "200"]
            first_success = min(successful, key=lambda e: e["response_t"]) if successful else None
            if first_success:
                report["first_success_utc"] = first_success.get("utc_ended")
                report["first_success_after_429_s"] = round(
                    recovery["clock_origin_monotonic"] + first_success["response_t"] - last_429_mono, 3
                )
            report["recovery_requests"] = len(recovered)
            report["recovery_successes"] = len(successful)
            report["recovery_429"] = sum(str(e.get("code")) == "429" for e in recovered)
            report["recovery_other"] = (
                len(recovered) - len(successful) - report["recovery_429"]
            )
            report["result"] = (
                "recovered_at_this_gap_not_shortest_ever"
                if rc == 0 and len(recovered) and len(successful) == len(recovered)
                else "recovery_not_confirmed"
            )
            break
        else:
            report["result"] = "no_natural_429_at_normal_cadence"
    finally:
        REPORT.write_text(json.dumps(report, indent=2, ensure_ascii=False))
        print("LIVE_NATURAL_429_RESULT=" + json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
