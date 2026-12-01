"""Recover only uncommitted/failed FRT store tasks after worker artifact upload.

Bounded retry protects the same store from duplicate submissions and never
replays Raw globally or drops completed work.
"""
from __future__ import annotations
import json
import os
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from db_task_pool import DBTaskPool


def recover(pool):
    restarted=0
    for _ in range(1000):
        result=pool.requeue()
        restarted+=int(result["requeued"])
        if int(result["remaining"])==0:
            break
    else:
        raise RuntimeError("DB pool has more than 500,000 uncommitted store tasks")
    failed=pool.command("retry_failed")
    retried=int(failed["retried"])
    permanent=int(failed["remaining_failed"])
    if permanent:
        raise RuntimeError(f"{permanent} store tasks exhausted three tries; need Raw fix")
    status=pool.status()
    active=restarted+retried>0 or int(status.get("pending",0))>0
    if destination:=os.environ.get("GITHUB_OUTPUT"):
        with Path(destination).open("a",encoding="utf-8") as output:
            output.write("active="+("true" if active else "false")+"\n")
    result={"requeued_uncommitted":restarted,"retried_failed":retried,
            "remaining_permanent_errors":permanent,
            "recovery_work_needed":active,"status":status}
    print("FRT_DB_TASK_RECOVERY="+json.dumps(result,ensure_ascii=False),flush=True)
    return result


if __name__=="__main__":
    recover(DBTaskPool())
