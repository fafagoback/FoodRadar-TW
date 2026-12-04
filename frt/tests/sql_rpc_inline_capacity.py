"""Measure exact retained baseline locally, with no calls to production publisher."""
import sys,tempfile,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"sql-serving"))
from publish import prepare,publish
from measure_capacity import measure,budget
settings={"version_num":"170006","block_size":"8192","toast":"pglz","encoding":"UTF8","locale":"en-US","provider":"i","project_database_bytes":210906259,"replaceable_partition_bytes":0,"project_storage_bytes":0,"active_generation":"20261203013838_6b5ba0cced5aad47"}
with tempfile.TemporaryDirectory(prefix="frt-inline-bench-") as tmp:
    spool=Path(tmp)
    gen,manifest=prepare(Path("sizing-input/catalog.db"),Path("sizing-output"),spool)
    result=measure(gen,manifest,spool,settings,publish,inline=True)
    # Always calculate double-generation peak, even if the exact source happens to match.
    peak=budget(result,{**settings,"active_generation":"benchmark-not-active"})
    assert result["validated"] and result["products"]==5089452 and result["stores"]==77144
    print("FRT_INLINE_EXACT_CAPACITY="+json.dumps({"measurement":result,"replacement_budget":peak}),flush=True)
