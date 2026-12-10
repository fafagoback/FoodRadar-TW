"""01～03 階段成果報告，僅讀取現有證據；不操作外部服務。"""
import json
import os
import sys
from pathlib import Path

def read(path):
    try:
        value=json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError,TypeError):
        return {}

def status(value):
    return {"success":"成功","failure":"失敗","skipped":"未執行","cancelled":"取消","true":"是","false":"否"}.get(value,"未確認")

def size(value):
    return f"{value/1048576:,.2f} MiB" if isinstance(value,(int,float)) else "未取得"

def count(value):
    return f"{value:,}" if isinstance(value,int) else "未取得"

def main(stage):
    env=os.environ
    job=env.get("REPORT_RESULT","")
    title={"db16":"01｜資料庫彙整與發布","pages":"02｜網站部署","retire":"02｜舊資料庫退役","cleanup":"03｜儲存空間清理"}[stage]
    rows=[("執行結果",status(job))]
    if stage=="db16":
        history=read("data/db16/history-commit.json") or read("data/frt-release/history-ready.json")
        rows.extend([("歷史 State 獨立更新","已完成" if history else "未確認"),("歷史 State 批次",history.get("batch_id","未確認"))])
        report=read("data/frt-release/sql-publish-report.json")
        published=read("data/frt-release/published.json").get("db",{})
        rows.extend([("正式資料批次",published.get("batch","未確認")),("店家數",count(report.get("stores"))),("商品數",count(report.get("products"))),("來源資料大小",size(report.get("source_bytes"))),("正式發布憑證","已產生" if published else "未取得")])
        capacity=read("data/frt-release/sql-capacity-report.json")
        budget=capacity.get("budget") or {}
        rows.extend([("實測資料庫峰值",size(budget.get("project_database_peak_bytes"))),("發布後資料庫容量",size(capacity.get("actual_project_database_after_bytes")))])
    elif stage=="pages":
        v=read("web/version.json")
        rows.extend([("新版資料庫已就緒",status(env.get("REPORT_SQL_READY"))),("網站部署",status(env.get("REPORT_DEPLOY"))),("正式站驗收",status(env.get("REPORT_PRODUCTION"))),("要求同步正式分支",status(env.get("REPORT_PROMOTE"))),("資料批次",v.get("batch","未確認"))])
    elif stage=="cleanup":
        allowed=env.get("REPORT_ALLOWED")
        dry=env.get("REPORT_DRY_RUN")
        rows.extend([("安全檢查允許執行",status(allowed)),("僅預覽",status(dry)),("僅清舊資料庫",status(env.get("REPORT_DB_ONLY")))])
        if allowed=="false":rows.append(("處理結果","依安全檢查跳過清理"))
        elif dry=="true":rows.append(("處理結果","僅盤點，未刪除資料"))
        elif job=="success" and allowed=="true":rows.append(("處理結果","已完成清理；正式資料與保留期間依原規則保護"))
    elif stage=="retire":
        rows.append(("處理結果","依既有條件完成退役檢查及處理" if job=="success" else "請查看該步驟錯誤原因"))
    if job=="failure":rows.append(("注意事項","未完成；保留原始錯誤紀錄，不將失敗當作成功"))
    lines=[f"## {title}","| 項目 | 結果 |","|---|---|"]+[f"| {k} | {str(v).replace('|','／').replace(chr(10),' ')} |" for k,v in rows]
    text="\n".join(lines)+"\n"
    print(text,flush=True)
    if env.get("GITHUB_STEP_SUMMARY"):
        with open(env["GITHUB_STEP_SUMMARY"],"a",encoding="utf-8") as out:out.write(text+"\n")

if __name__=="__main__":
    main(sys.argv[1])
