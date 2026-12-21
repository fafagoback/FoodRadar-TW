"""Taipei dispatch fallback and capacity check for overlapping DB16 runs."""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

TW = timezone(timedelta(hours=8))


def api(path):
    repo = os.environ["GITHUB_REPOSITORY"]
    for attempt in range(4):
        try:
            return json.loads(subprocess.check_output(["gh", "api", f"repos/{repo}/actions/{path}"], timeout=60))
        except (subprocess.SubprocessError, OSError, ValueError):
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def recent():
    return api("workflows/crawl.yml/runs?branch=main&per_page=50")["workflow_runs"]


def due(now, hours, runs, preferred=None):
    labels = {"morning": "早上一般店家", "noon": "中午大型店家", "evening": "晚間一般店家"}
    for slot, hour in hours.items():
        if preferred and slot != preferred:
            continue
        when = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if not timedelta(0) <= now-when < timedelta(hours=3):
            continue
        for run in runs:
            if run.get("conclusion") in ("failure", "cancelled", "timed_out"):
                continue
            created = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00")).astimezone(TW)
            title = run["display_title"]
            if not when-timedelta(minutes=25) <= created <= now or "資料爬取與更新" not in title:
                continue
            named = next((s for s, label in labels.items() if "｜"+label+"｜" in title), None)
            inferred = min(hours, key=lambda s: abs(created.hour*60+created.minute-hours[s]*60))
            if (named or inferred) == slot:
                return None
        return slot
    return None


def backup():
    hours = json.loads(Path("config.json").read_bytes())["crawl_hours_tw"]
    preferred = os.getenv("FRT_DISPATCH_SLOT") or None
    slot = due(datetime.now(TW), hours, recent(), preferred)
    if slot:
        subprocess.run(["gh", "workflow", "run", "crawl.yml", "--ref", "main",
                        "-f", "mode=crawl", "-f", "slot="+slot], check=True)
    print("Scheduled dispatch:", slot or "not required")


def tail_only(run_id):
    page = 1
    while True:
        jobs = api(f"runs/{run_id}/jobs?per_page=100&page={page}")
        if any(j["status"] == "in_progress" and j["name"].startswith("DB 16｜")
               for j in jobs["jobs"]):
            return True
        if page*100 >= jobs["total_count"]:
            return False
        page += 1


def capacity():
    # Runner-intensive phases stay exclusive. Ingest and DB16 also share
    # the existing publisher concurrency group across both workflow lanes.
    current = int(os.environ["GITHUB_RUN_ID"])
    active_statuses = {"in_progress", "queued", "waiting", "pending"}
    while True:
        try:
            earlier = [r for r in recent() if r["id"] < current and r["status"] in active_statuses]
            if not earlier or (len(earlier) == 1 and earlier[0]["status"] == "in_progress" and tail_only(earlier[0]["id"])):
                return
            print("Waiting for earlier workers", [r["id"] for r in earlier], flush=True)
        except (subprocess.SubprocessError, OSError, ValueError) as exc:
            print("Capacity check transient error, retrying:", exc, flush=True)
        time.sleep(60)


if __name__ == "__main__":
    {"backup":backup, "capacity":capacity}[sys.argv[1]]()
