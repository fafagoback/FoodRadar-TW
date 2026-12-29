#!/usr/bin/env python3
"""Experiment verdict checker: last non-skipped attempt + verified artifact delivery."""
import json
import os
import re
import subprocess
import time

GENERATIONS = 5


def parse_pages(raw, key):
    items = []
    decoder = json.JSONDecoder()
    text = raw.lstrip()
    while text:
        page, end = decoder.raw_decode(text)
        items.extend(page.get(key, []))
        text = text[end:].lstrip()
    return items


def gh_api_list(path, key):
    raw = subprocess.check_output(
        ["gh", "api", "--paginate", path], text=True, timeout=30
    )
    return parse_pages(raw, key)


def find_final_attempt(jobs, group):
    pattern = re.compile(re.escape(group) + r" / 第 (\d+) 台")
    attempts = {}
    for job in jobs:
        match = pattern.fullmatch(job["name"])
        if not match:
            continue
        gen = int(match[1])
        old = attempts.get(gen)
        rank = lambda row: (int(row.get("run_attempt") or 1), int(row["id"]))
        if old is None or rank(job) > rank(old):
            attempts[gen] = job

    if set(attempts) != set(range(1, GENERATIONS + 1)):
        raise ValueError(f"Attempts incomplete: {sorted(attempts)}")
    if any(
        j["status"] != "completed" or not j.get("conclusion")
        for j in attempts.values()
    ):
        raise ValueError("Attempts not all completed yet")

    for gen in sorted(attempts, reverse=True):
        conclusion = attempts[gen]["conclusion"]
        if conclusion != "skipped":
            return gen, conclusion
    raise ValueError("No attempt actually executed")


def find_delivery_artifact(artifacts, worker, generation):
    expected = f"exp-worker-{worker}-gen-{generation}"
    for art in artifacts:
        if (
            art.get("name") == expected
            and not art.get("expired", False)
            and int(art.get("size_in_bytes") or 0) > 0
        ):
            return art
    return None


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    run_id = os.environ["GITHUB_RUN_ID"]
    group = os.environ["WORKER_GROUP"]
    worker = os.environ["WORKER_ID"]

    gen = None
    conclusion = None
    last_err = None
    for retry in range(4):
        try:
            jobs = gh_api_list(
                f"repos/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page=100",
                "jobs",
            )
            gen, conclusion = find_final_attempt(jobs, group)
            break
        except (ValueError, KeyError, subprocess.SubprocessError) as err:
            last_err = err
            if retry < 3:
                time.sleep(4)

    if gen is None:
        msg = f"工作機 {worker}：無法確認最後有效台次（{last_err}）→ 判定失敗 ❌"
        print(f"::error::{msg}")
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(msg + "\n")
        return 1

    if conclusion != "success":
        msg = f"工作機 {worker}：最後實際執行為 第 {gen} 台（{conclusion}）→ 判定失敗 ❌"
        print(f"::error::{msg}")
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(msg + "\n")
        return 1

    artifact = None
    for retry in range(3):
        artifacts = gh_api_list(
            f"repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100",
            "artifacts",
        )
        artifact = find_delivery_artifact(artifacts, worker, gen)
        if artifact is not None:
            break
        if retry < 2:
            time.sleep(3)

    if artifact is None:
        expected = f"exp-worker-{worker}-gen-{gen}"
        msg = (
            f"工作機 {worker}：最後實際執行為 第 {gen} 台（success），"
            f"但找不到有效交付 Artifact `{expected}` → 判定失敗 ❌"
        )
        print(f"::error::{msg}")
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(msg + "\n")
        return 1

    msg = (
        f"工作機 {worker}：最後實際執行為 第 {gen} 台（success），"
        f"已驗證交付 Artifact `{artifact['name']}`（{artifact['size_in_bytes']} bytes）→ 判定成功 ✅"
    )
    print(msg)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
        fh.write(msg + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
