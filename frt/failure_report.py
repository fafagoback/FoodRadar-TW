"""Diagnostic-only crawl failure report. No store API or database requests."""
import csv
import json
import os
import re
import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data/crawl-failure-report"
FIELDS = ["店家名稱", "店家UUID", "失敗原因", "最後一次店家資料嘗試次數",
          "工作池重試紀錄次數", "最終結果", "來源Run", "店家網址"]

def gh(*args):
    return subprocess.run(["gh", "api", *args], check=True, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=90).stdout

def parse_log(content):
    for line in content.splitlines():
        for prefix in ("FRT_STORE_CAPTURE=", "FR_STORE_CAPTURE=", "POOL_TASK_RETRY="):
            pos = line.find(prefix)
            if pos < 0:
                continue
            try:
                value = json.loads(line[pos + len(prefix):])
            except (ValueError, TypeError):
                continue
            if isinstance(value, dict):
                yield prefix, value

def collect_logs(repo, run):
    errors = []
    events = []
    try:
        lines = gh("--paginate", f"repos/{repo}/actions/runs/{run}/jobs?filter=all&per_page=100",
                   "--jq", ".jobs[] | @json")
        jobs = [json.loads(line) for line in lines.splitlines() if line.strip()]
        jobs = {job["id"]: job for job in jobs if
                re.search(r"爬蟲工作機\s*\d+", job["name"]) and
                job.get("conclusion") not in ("skipped", None)}
    except Exception as exc:
        return [], ["無法取得工作機清單: " + type(exc).__name__], 0
    def read(job):
        try:
            return list(parse_log(gh(f"repos/{repo}/actions/jobs/{job}/logs"))), None
        except Exception as exc:
            return [], f"Job {job}: {type(exc).__name__}"
    with ThreadPoolExecutor(max_workers=3) as executor:
        for found, error in executor.map(read, sorted(jobs)):
            events.extend(found)
            if error:
                errors.append(error)
    return events, errors, len(jobs)

def build_rows(roster, final, events, run, logs_complete):
    reasons = defaultdict(list)
    retries = defaultdict(int)
    observed = {}
    def reason(sid, value):
        if value:
            value = str(value)
            if value not in reasons[sid]:
                reasons[sid].append(value)
    for kind, event in events:
        sid = event.get("store_uuid") or event.get("store")
        if not isinstance(sid, str) or not sid:
            continue
        if kind == "POOL_TASK_RETRY=":
            retries[sid] += 1
            reason(sid, event.get("error") or "工作池重試")
        else:
            observed[sid] = event
            reason(sid, event.get("error") or ("部分商品已抓取：" + ",".join(event.get("catalog_partial_reasons") or []) if event.get("catalog_partial") is True else "店家抓取未完成"))
    for sid, store in final.items():
        if store.get("catalog_partial") is True:
            reason(sid, "部分商品已抓取：" + ",".join(store.get("catalog_partial_reasons") or []))
        elif store.get("success") is not True or store.get("error") or (store.get("metadata_attempts") or 0) > 1:
            reason(sid, store.get("error") or ("店家資料曾重試" if store.get("success") is True else "未通過爬取"))
    rows = []
    for sid in sorted(reasons):
        store = final.get(sid)
        event = observed.get(sid, {})
        info = roster.get(sid, {})
        status = ("未確認（無已核對成果）" if store is None else
                  "部分成功" if store.get("catalog_partial") is True and store.get("success") is True else
                  "重試成功" if store.get("success") is True else "最終失敗")
        attempts = (store.get("metadata_attempts") if store is not None else None)
        if attempts is None and store is not None and store.get("success") is False and "retry_count" in store:
            # Task pool retry_count is not a StoreV1 request count.
            attempts = None
        rows.append(dict(zip(FIELDS, [
            info.get("name") or event.get("name") or "未取得名稱", sid,
            "；".join(reasons[sid]), attempts if attempts is not None else "未確認",
            retries[sid] if logs_complete else f"至少 {retries[sid]}",
            status, run, info.get("store_url") or (store or {}).get("store_url") or event.get("store_url") or ""
        ])))
    return sorted(rows, key=lambda r: ({"最終失敗": 0, "未確認（無已核對成果）": 1, "部分成功": 2, "重試成功": 3}[r["最終結果"]], r["店家UUID"]))

def csv_safe(value):
    # Prevent spreadsheet formula execution from external store names/errors.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    run = os.environ.get("FRT_FAILURE_SOURCE_RUN") or os.environ["GITHUB_RUN_ID"]
    if not run.isdigit():
        raise ValueError("Invalid source run")
    roster_path = ROOT / "data/crawl-failure-roster.json"
    roster = {}
    if roster_path.exists():
        doc = json.loads(roster_path.read_text(encoding="utf-8"))
        if str(doc["run"]) != run:
            raise ValueError("Wrong failure report source run")
        roster = doc["stores"]
    final = {}
    shards = sorted((ROOT / "data/parts").glob("foodradar-raw-shard-*/shard.json"))
    for path in shards:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if str(doc["run_id"]) != run:
            raise ValueError("Wrong shard source run")
        for store in doc["stores"]:
            sid = store["store_uuid"]
            if sid in final:
                raise ValueError("Duplicate finalized store")
            final[sid] = store
    events, errors, job_count = collect_logs(os.environ["GITHUB_REPOSITORY"], run)
    if not job_count:
        errors.append("沒有取得已結束的爬蟲工作機 Log")
    complete = bool(roster) and len(shards) == 15 and set(roster) == set(final)
    rows = build_rows(roster, final, events, run, not errors)
    with (OUT / "failed-stores.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows({k: csv_safe(v) for k, v in row.items()} for row in rows)
    counts = {status: sum(r["最終結果"] == status for r in rows) for status in
              ("最終失敗", "部分成功", "重試成功", "未確認（無已核對成果）")}
    coverage = {"source_run": run, "roster": len(roster), "verified_capture_records": len(final),
                "complete_final_roster": complete, "worker_jobs": job_count,
                "worker_log_errors": errors, "rows": len(rows), "counts": counts}
    (OUT / "coverage.json").write_text(json.dumps(coverage, ensure_ascii=False, indent=2), encoding="utf-8")
    heading = (f"【失敗店家清單】{len(rows):,} 家｜最終失敗 {counts['最終失敗']:,} 家｜"
               f"部分成功 {counts['部分成功']:,} 家｜重試成功 {counts['重試成功']:,} 家｜未確認 {counts['未確認（無已核對成果）']:,} 家")
    coverage_text = ("最終名冊完整" if complete else "最終名冊不完整，清單僅代表已取得紀錄") + \
                    ("；工作機 Log 完整讀取" if not errors else f"；工作機 Log 缺漏 {len(errors)} 項")
    print(heading, flush=True)
    print(coverage_text, flush=True)
    for row in rows:
        print("失敗店家=" + json.dumps(row, ensure_ascii=False), flush=True)
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write("\n### " + heading + "\n\n" + coverage_text + "\n\n")
            stream.write("完整清單：本 Run 的 `frt-failed-stores` Artifact（CSV 與 coverage.json）。\n\n")
            stream.write("嘗試次數為最後一次店家資料（StoreV1）嘗試次數；工作池重試另計，不包含商品分頁內部重試。\n")
    return coverage

if __name__ == "__main__":
    main()
