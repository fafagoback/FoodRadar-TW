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
    return json.loads(subprocess.check_output(["gh", "api", f"repos/{repo}/actions/{path}"]))


def recent():
    return api("workflows/crawl.yml/runs?branch=main&per_page=30")["workflow_runs"]


def due(now, hours, runs):
    for slot, hour in hours.items():
        when = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if not timedelta(minutes=20) <= now-when < timedelta(hours=3):
            continue
        for run in runs:
            created = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
            if created >= when-timedelta(minutes=25) and "資料爬取與更新" in run["display_title"]:
                return None
        return slot
    return None


def backup():
    hours = json.loads(Path("config.json").read_bytes())["crawl_hours_tw"]
    slot = due(datetime.now(TW), hours, recent())
    if slot:
        subprocess.run(["gh", "workflow", "run", "crawl.yml", "--ref", "main",
                        "-f", "mode=crawl", "-f", "slot="+slot], check=True)
    print("Fallback dispatch:", slot or "not required")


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
    while True:
        earlier = [r for r in recent() if r["id"] < current and r["status"] == "in_progress"]
        if not earlier or (len(earlier) == 1 and tail_only(earlier[0]["id"])):
            return
        print("Waiting for earlier workers", [r["id"] for r in earlier], flush=True)
        time.sleep(60)


if __name__ == "__main__":
    {"backup":backup, "capacity":capacity}[sys.argv[1]]()
