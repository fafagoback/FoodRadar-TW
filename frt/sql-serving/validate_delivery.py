"""Validate actual immutable Feed roster before expensive DB16 operations."""
import json,subprocess,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"src/fr_db")]
from fr_db.serving_delivery import delivery_for_plan

def check_delivery(roster):
    points=[p[:3] for p in roster["points"]]
    subprocess.run(["node",str(ROOT/"frt/sql-serving/seed_mesh.mjs"),"--roster-stdin"],
                   input=json.dumps(points,allow_nan=False),text=True,check=True)
    return roster

def verified_delivery(plan):
    return check_delivery(delivery_for_plan(plan))

if __name__=="__main__":
    verified_delivery(json.loads(Path(sys.argv[1]).read_text()))
