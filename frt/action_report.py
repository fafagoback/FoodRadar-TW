"""01～03 階段成果報告，僅讀取現有證據；不操作外部服務。"""
import json
import os
import sys
import subprocess
from datetime import datetime, timezone
from pathlib import Path


def read(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def status(value):
    return {"success": "成功", "failure": "失敗", "skipped": "未執行", "cancelled": "取消", "true": "是", "false": "否"}.get(value, "未確認")


def size(value):
    return f"{value / 1048576:,.2f} MiB" if isinstance(value, (int, float)) else "未取得"


def count(value):
    return f"{value:,}" if isinstance(value, int) else "未取得"


def pipeline_times(run_id, deployment_id):
    if not run_id.isdecimal() or not deployment_id.isdecimal():
        raise ValueError("Invalid source run")
    def stamp(value):
        return datetime.fromisoformat(value.replace("Z","+00:00"))
    def gh(path):
        return json.loads(subprocess.check_output(["gh","api","repos/"+os.environ["GITHUB_REPOSITORY"]+
                                                  "/actions/runs/"+path], timeout=60))
    started = stamp(gh(run_id)["created_at"])
    deployed = stamp(gh(deployment_id)["created_at"])
    end = datetime.now(timezone.utc)
    jobs = []
    page = 1
    while True:
        batch = gh(f"{run_id}/jobs?per_page=100&page={page}")
        jobs.extend(batch["jobs"])
        if not batch["jobs"] or len(jobs) >= batch["total_count"]:
            break
        page += 1
    jobs = [j for j in jobs if j.get("conclusion") in ("success","failure") and j.get("completed_at")]
    rows = []
    def duration(label, a, b):
        rows.append((label, f"{(b-a).total_seconds()/60:.2f} 分鐘"))
    for label, names in [
        ("全台探索", ("全台掃描點位分工","店家探索工作機")),
        ("去重與建池", ("全台店家去重",)),
        ("商品爬取", ("爬蟲 工作池中央伺服器",)),
        ("RAW 彙整及上傳", ("16｜核對",)),
        ("DB 規劃及工作池", ("00｜核對 HF Raw","DB 工作池中央伺服器","DB 工作池｜核對")),
        ("DB16 驗證及分片", ("DB 16｜",))]:
        matches = [j for j in jobs if any(n in j["name"] for n in names)]
        if matches:
            duration(label,min(stamp(j["started_at"]) for j in matches),
                     max(stamp(j["completed_at"]) for j in matches))
    duration("網站部署至驗收",deployed,end)
    duration("本次 01 啟動至網站驗收",started,end)
    return rows


def main(stage):
    env = os.environ
    job = env.get("REPORT_RESULT", "")
    title = {"db16": "01｜靜態分片彙整與產出", "pages": "02｜雙站靜態部署", "cleanup": "03｜儲存空間清理"}[stage]
    rows = [("執行結果", status(job))]
    if stage == "pages" and env.get("SOURCE_RUN_ID"):
        v = read("dist-data/data/latest.json")
        rows.extend([("資料批次",v.get("batch","未確認")),("靜態版本",v.get("generation","未確認"))])
        rows.extend(pipeline_times(env["SOURCE_RUN_ID"],env["GITHUB_RUN_ID"]))
    elif stage == "db16":
        history = read("data/db16/history-commit.json")
        rows.extend([
            ("歷史 State 獨立更新", "已完成" if history else "未確認"),
            ("歷史 State 批次", history.get("batch_id", "未確認")),
        ])
        report = read("data/frt-release/static-release-report.json")
        published = read("data/frt-release/published.json").get("db", {})
        rows.extend([
            ("正式資料批次", published.get("batch", "未確認")),
            ("有效店家數", count(report.get("stores"))),
            ("有效商品數", count(report.get("products"))),
            ("地理分片格數", count(report.get("cells"))),
            ("靜態分片總大小", size(report.get("total_bytes"))),
        ])
        if "cell_bytes" in report:
            rows.extend([
                ("地理分片（Cells）", size(report.get("cell_bytes"))),
                ("商品連結（Links）", size(report.get("link_bytes"))),
                ("價格歷史（Hist）", size(report.get("hist_bytes"))),
                ("單檔最大體積", size(report.get("max_file_bytes"))),
            ])
        rows.append(("正式發布憑證", "已產生" if published else "未取得"))
    elif stage == "pages":
        v = read("dist-cf/version.json")
        rows.extend([
            ("資料批次", v.get("batch", "未確認")),
            ("靜態版本", v.get("version", "未確認")),
            ("儲存架構", v.get("storage", "未確認")),
        ])
    elif stage == "cleanup":
        allowed = env.get("REPORT_ALLOWED")
        dry = env.get("REPORT_DRY_RUN")
        rows.extend([
            ("安全檢查允許執行", status(allowed)),
            ("僅預覽", status(dry)),
            ("僅清舊 DB/", status(env.get("REPORT_DB_ONLY"))),
        ])
        if allowed == "false":
            rows.append(("處理結果", "依安全檢查跳過清理"))
        elif dry == "true":
            rows.append(("處理結果", "僅盤點，未刪除資料"))
        elif job == "success" and allowed == "true":
            rows.append(("處理結果", "已完成清理；現行靜態分片與歷史保留期間依原規則保護"))
    if job == "failure":
        rows.append(("注意事項", "未完成；保留原始錯誤紀錄，不將失敗當作成功"))
    lines = [f"## {title}", "| 項目 | 結果 |", "|---|---|"] + [
        f"| {k} | {str(v).replace('|', '／').replace(chr(10), ' ')} |" for k, v in rows
    ]
    text = "\n".join(lines) + "\n"
    print(text, flush=True)
    if env.get("GITHUB_STEP_SUMMARY"):
        with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            out.write(text + "\n")


if __name__ == "__main__":
    main(sys.argv[1])
