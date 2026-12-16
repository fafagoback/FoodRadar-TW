"""Audit actual FRT GitHub Actions logs; never send requests to Uber Eats."""
import csv
import datetime as dt
import json
import pathlib
import re

ROOT = pathlib.Path("429-audit")
SOURCES = {
    "production_worker_20261212": ROOT / "production_worker_20261212.log",
    "rate_test_20261214": ROOT / "rate_test_20261214.log",
}
STAMP = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[.][0-9]+Z)")
EVENTS = ("API_RATE_LIMIT=", "RAMP_STOP=", "RAMP_RESULT=", "SEARCH_COOLDOWN=", "SEARCH_PHASE=", "SEARCH_RESULT=", "LIVE_CRAWL_WORKER_END=")


def parse_timestamp(line):
    match = STAMP.match(line)
    if not match:
        return None
    return dt.datetime.fromisoformat(match.group(1).replace("Z", "+00:00"))


def analyze(name, path):
    rows = []
    fields = {k: [] for k in EVENTS}
    for line in path.read_text(errors="replace").splitlines():
        stamp = parse_timestamp(line)
        if stamp is None:
            continue
        for tag in EVENTS:
            if tag not in line:
                continue
            try:
                payload = json.loads(line.split(tag, 1)[1].strip())
            except json.JSONDecodeError:
                continue
            fields[tag].append((stamp, payload))
            if tag == "API_RATE_LIMIT=":
                rows.append({
                    "source": name,
                    "last_429_utc": stamp.isoformat(),
                    "timestamp": stamp,
                    "type": payload.get("reason"),
                    "configured_cooldown_s": payload.get("cooldown_seconds"),
                    "throttle_event_number": payload.get("throttle_events"),
                    "next_429_gap_s": None,
                    "next_429_within_2s_after_wait": False,
                })
    rows.sort(key=lambda r: r["timestamp"])
    for current, nxt in zip(rows, rows[1:]):
        elapsed = round((nxt["timestamp"] - current["timestamp"]).total_seconds(), 3)
        current["next_429_gap_s"] = elapsed
        configured = current["configured_cooldown_s"]
        current["next_429_within_2s_after_wait"] = (
            configured is not None and configured <= elapsed <= configured + 2
        )

    by_wait = {}
    for row in rows:
        key = str(row["configured_cooldown_s"])
        item = by_wait.setdefault(key, {"events": 0, "next_429_near_wait_end": 0})
        item["events"] += 1
        item["next_429_near_wait_end"] += int(row["next_429_within_2s_after_wait"])

    worker = fields["LIVE_CRAWL_WORKER_END="][-1][1] if fields["LIVE_CRAWL_WORKER_END="] else {}
    phases = []
    for stamp, phase in fields["SEARCH_PHASE="]:
        phases.append({
            "logged_at_utc": stamp.isoformat(),
            "target_req_s": phase.get("target_req_s"),
            "sent": phase.get("sent"),
            "statuses": phase.get("statuses"),
            "outcome": phase.get("outcome"),
        })
    for _, overall in fields["SEARCH_RESULT="]:
        for phase in overall.get("phases", []):
            if any(p["target_req_s"] == phase.get("target_req_s") for p in phases):
                continue
            phases.append({
                "logged_at_utc": None,
                "target_req_s": phase.get("target_req_s"),
                "sent": phase.get("sent"),
                "statuses": phase.get("statuses"),
                "outcome": phase.get("outcome"),
            })
    stops = [
        {"logged_at_utc": stamp.isoformat(), "reason": item.get("reason"), "first_refusal": item.get("first_refusal")}
        for stamp, item in fields["RAMP_STOP="]
    ]
    return rows, {
        "source": name,
        "log_lines": sum(1 for _ in path.open(errors="replace")),
        "application_429_logged": sum("application 429" in str(r["type"]).lower() for r in rows),
        "http_429_logged": sum("http 429" in str(r["type"]).lower() for r in rows),
        "total_429_logged": len(rows),
        "configured_wait_summary": by_wait,
        "api_summary_if_available": worker.get("api"),
        "stops": stops,
        "phases": phases,
        "cooldown_annotations": [
            {"logged_at_utc": stamp.isoformat(), **item}
            for stamp, item in fields["SEARCH_COOLDOWN="]
        ],
        "first_success_after_last_429_utc": None,
        "first_success_unavailable_reason": (
            "Historical logs contain aggregated success counts, not individual response timestamps."
        ),
    }


def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    all_rows = []
    reports = []
    for name, path in SOURCES.items():
        if not path.exists() or not path.stat().st_size:
            raise RuntimeError("Required genuine GitHub job log missing: " + str(path))
        rows, report = analyze(name, path)
        all_rows.extend(rows)
        reports.append(report)
    if not any(r["total_429_logged"] for r in reports):
        raise RuntimeError("Expected authentic historical application 429 entries not found")
    if not any(r["stops"] for r in reports):
        raise RuntimeError("Expected authentic experimental 429 not found")
    with (ROOT / "historical_429_intervals.csv").open("w", newline="") as out:
        w = csv.DictWriter(out, fieldnames=[
            "source", "last_429_utc", "type", "configured_cooldown_s",
            "throttle_event_number", "next_429_gap_s", "next_429_within_2s_after_wait"
        ])
        w.writeheader()
        for row in all_rows:
            w.writerow({k: v for k, v in row.items() if k != "timestamp"})
    output = {
        "evidence_kind": "analysis_of_actual_historical_api_logs_NOT_new_live_API_test",
        "new_third_party_api_requests": 0,
        "verified_shortest_cooldown_s": None,
        "sources": reports,
        "limitations": [
            "Intervals between logged 429 incidents are not exact first-success times.",
            "No new production API request was sent in this workflow.",
            "A successful later window is not proof of a globally sufficient cooldown.",
        ],
    }
    (ROOT / "historical_429_audit.json").write_text(
        json.dumps(output, indent=2, ensure_ascii=False)
    )
    for summary in reports:
        print("HISTORICAL_429_AUDIT=" + json.dumps(summary, ensure_ascii=False), flush=True)
    print("AUDIT_RESULT=" + json.dumps({
        "third_party_requests": 0,
        "recorded_app_429": sum(r["application_429_logged"] for r in reports),
        "recorded_http_429": sum(r["http_429_logged"] for r in reports),
        "unique_sources": len(reports),
        "shortest_cooldown_verified": False
    }), flush=True)


if __name__ == "__main__":
    main()
