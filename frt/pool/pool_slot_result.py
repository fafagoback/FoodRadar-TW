#!/usr/bin/env python3
"""Authoritative worker status: last non-skipped native Actions attempt."""
import json
import os
import re
import subprocess
import time

GENERATIONS = 16


def final_attempt(jobs, group):
    """Ignore skipped jobs and other worker groups; never hide a later failure."""
    pattern = re.compile(re.escape(group) + r" / 第 (\d+) 台")
    attempts = {}
    for job in jobs:
        match = pattern.fullmatch(job["name"])
        if not match:
            continue
        generation = int(match[1])
        if not 1 <= generation <= GENERATIONS:
            raise ValueError(f"Unexpected generation: {generation}")
        old = attempts.get(generation)
        key = lambda row: (int(row.get("run_attempt") or 1), int(row["id"]))
        if old is None or key(job) > key(old):
            attempts[generation] = job

    # Wait for the whole chain to be present in the Jobs API. An incomplete
    # response must not turn an earlier success into a false final success.
    if set(attempts) != set(range(1, GENERATIONS + 1)):
        raise ValueError("Not all replacement attempts are visible yet")
    if any(job["status"] != "completed" or not job.get("conclusion")
           for job in attempts.values()):
        raise ValueError("Replacement attempts are not all terminal")

    for generation in sorted(attempts, reverse=True):
        conclusion = attempts[generation]["conclusion"]
        if conclusion != "skipped":
            return generation, conclusion
    raise ValueError("No attempt actually executed")


def parse_job_pages(raw):
    """Read consecutive JSON objects emitted by gh api --paginate."""
    jobs = []
    decoder = json.JSONDecoder()
    while raw.strip():
        page, end = decoder.raw_decode(raw.lstrip())
        jobs.extend(page["jobs"])
        raw = raw.lstrip()[end:]
    return jobs


def list_jobs():
    repository = os.environ["GITHUB_REPOSITORY"]
    run = os.environ["GITHUB_RUN_ID"]
    # Latest job execution for each name; includes retained jobs on partial reruns.
    path = f"repos/{repository}/actions/runs/{run}/jobs?filter=latest&per_page=100"
    raw = subprocess.check_output(
        ["gh", "api", "--paginate", path], text=True, timeout=30,
    )
    return parse_job_pages(raw)


def main():
    group = os.environ["WORKER_GROUP"]
    for retry in range(3):
        try:
            generation, conclusion = final_attempt(list_jobs(), group)
            break
        except (ValueError, KeyError, subprocess.SubprocessError) as error:
            if retry == 2:
                print(f"::error::無法確認工作機最終結果：{error}")
                return 1
            time.sleep(5)
    message = f"最後實際執行：第 {generation} 台（{conclusion}）。"
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(message + "\n")
    print(message)
    return 0 if conclusion == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
