"""Read-only production DB16 client acceptance; no new release, no uploads."""
import sys,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"sql-serving"))
from publish import RemoteTransport,PUBLISH_RPC_ENDPOINT
g="20990101000000_0000000000000000"
t=RemoteTransport(PUBLISH_RPC_ENDPOINT)
a=t.call("capacity",g,{})
v=t.call("version",g,{})
assert v["generation"]==a["active_generation"]
assert a["version_num"]=="170006"
assert int(a["project_database_bytes"])>0
# Deliberately omit the capacity receipt. The gate must stop before any write.
try:
    t.call("begin",g,{})
except ValueError as e:
    assert "HTTP 409" in str(e) and "capacity_measurement_required" in str(e)
else:
    raise AssertionError("Capacity gate did not reject")
# A bad hash is rejected before calling ingest; this cannot allocate a stage.
t.capacity_measured=True
try:
    t.call("chunk",g,{"rows_json":"[]","sha256":"0"*64})
except ValueError as e:
    assert "HTTP 409" in str(e) and "chunk_sha_mismatch" in str(e)
else:
    raise AssertionError("Bad hash accepted")
assert t.call("version",g,{})==v
print("FRT_PUBLISH_RPC_MAIN=passed",flush=True)
print("FRT_PUBLISH_RPC_MAIN_CAPACITY="+json.dumps(a),flush=True)
