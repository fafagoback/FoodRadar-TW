"""Validate actual immutable Feed roster before expensive DB16 operations."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "src/fr_db")]
from fr_db.serving_delivery import delivery_for_plan


def check_delivery(roster):
    points = [p[:3] for p in roster["points"]]
    subprocess.run(
        ["node", str(ROOT / "frt/sql-serving/seed_mesh.mjs"), "--roster-stdin"],
        input=json.dumps(points, allow_nan=False),
        text=True,
        check=True,
    )
    return roster


def verified_delivery(plan, cache_path=None):
    if cache_path is not None:
        cp = Path(cache_path)
        if cp.is_file():
            cached = json.loads(cp.read_text(encoding="utf-8"))
            if (
                cached.get("batch_id") == plan.get("batch_id")
                and cached.get("source_run_id") == plan.get("source_run_id")
                and isinstance(cached.get("roster"), dict)
            ):
                return cached["roster"]
    return check_delivery(delivery_for_plan(plan))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("plan", type=Path)
    p.add_argument("--output", type=Path, default=None, help="Save verified roster for reuse by release.py")
    a = p.parse_args()
    plan = json.loads(a.plan.read_text(encoding="utf-8"))
    roster = verified_delivery(plan)
    if a.output is not None:
        a.output.parent.mkdir(parents=True, exist_ok=True)
        a.output.write_text(
            json.dumps(
                {
                    "batch_id": plan.get("batch_id"),
                    "source_run_id": plan.get("source_run_id"),
                    "roster": roster,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
