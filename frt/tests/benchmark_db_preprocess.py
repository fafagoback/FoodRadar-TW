"""Use an actual archived worker output; never run a crawler or publish to SB/HF."""
import hashlib
import io
import json
import os
import sys
import time
from pathlib import Path
import zstandard as zstd

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/p) for p in ("frt/sql-serving","src","src/fr_db","scripts")]
from direct_db16 import merge_verified
from direct_state import StateCollection
from frt_serving_preprocess import latest_for_plan, prepare_shop, encode_prepared
from native import build_native
from sql_native_layout import transform
from fr_db.serving_delivery import delivery_for_plan

def sha(x):
    return hashlib.sha256(x).hexdigest()

def report(stage, start, **extra):
    print("REAL_PREPROCESS="+json.dumps({"stage":stage,"seconds":round(time.perf_counter()-start,3),**extra}),flush=True)

def main():
    root=ROOT/"data"/"real-preprocess"
    root.mkdir()
    original=ROOT/"data"/"real-worker"
    plan=json.loads(next((ROOT/"data"/"real-plan").rglob("frt-db-plan.json")).read_text())
    roster=delivery_for_plan(plan)
    with (original/"stores.jsonl.zst").open("rb") as f,zstd.ZstdDecompressor().stream_reader(f) as s:
        records=[json.loads(line) for line in io.TextIOWrapper(s,encoding="utf-8")]
    records=sorted((r for r in records if r.get("frame")),key=lambda r:r["frame"][1])
    n=min(512,len(records))
    if n<1:raise ValueError("No real stores")
    rows=[records[i*len(records)//n] for i in range(n)]
    ids={r["store_uuid"] for r in rows}
    if len(ids)!=n:raise ValueError("Duplicate sampled store")
    plan={**plan,"weights":{sid:plan["weights"][sid] for sid in ids},"stores":n,
          # Only a full original batch is eligible for release-policy accounting.
          "batch_stores":{}}
    artifact="frt-db-output-"+plan["source_run_id"]+"-sample"
    old=root/"baseline-artifacts"/artifact;new=root/"prepared-artifacts"/artifact
    old.mkdir(parents=True);new.mkdir(parents=True)
    baseline,distributed=[],[]
    counts={"products":0,"observations":0,"state_bytes":0,"prepared_bytes":0}
    latest=latest_for_plan(plan);t=time.perf_counter();prep_seconds=0
    with (original/"state.frames.zst").open("rb") as inp, (old/"state.frames.zst").open("wb") as out, (new/"serving.frames.zst").open("wb") as side:
        for row in rows:
            offset,size,rawsha,compressedsha=row["frame"]
            inp.seek(offset);frame=inp.read(size)
            raw=zstd.ZstdDecompressor().decompress(frame)
            if sha(raw)!=rawsha or sha(frame)!=compressedsha:raise ValueError("Original real frame checksum")
            obj=json.loads(raw);shop=obj["shop"];sid=row["store_uuid"]
            if obj["store_uuid"]!=sid:raise ValueError("Cross-store record")
            row["frame"]=[out.tell(),size,rawsha,compressedsha];out.write(frame)
            counts["products"]+=len(shop[1]);counts["observations"]+=len(shop[2]);counts["state_bytes"]+=size
            start=time.perf_counter();payload=encode_prepared(prepare_shop(shop,latest,rawsha));prep_seconds+=time.perf_counter()-start
            candidate={**row,"serving":[side.tell(),len(payload),sha(payload)]}
            side.write(payload);counts["prepared_bytes"]+=len(payload)
            baseline.append(row);distributed.append(candidate)
    os.link(old/"state.frames.zst",new/"state.frames.zst")
    report("worker_prepare",t,stores=n,compute_seconds=round(prep_seconds,3),**counts)
    def registry(folder, records):
        result=[]
        with (folder/"stores.jsonl.zst").open("wb") as f,zstd.ZstdCompressor(level=3).stream_writer(f,closefd=False) as out:
            for row in records:
                data=(json.dumps(row,ensure_ascii=False,separators=(",",":"))+"\n").encode()
                out.write(data);result.append({"store_uuid":row["store_uuid"],"status":"completed",
                    "result":{"artifact":artifact,"sha256":sha(data)}})
        return result
    for label,folder,records in (("baseline",old,baseline),("distributed",new,distributed)):
        reg=registry(folder,records);out=root/label;start=time.perf_counter()
        merge=merge_verified(folder.parent,reg,out,plan,workers=1)
        report(label+"_merge",start,**{k:v for k,v in merge.items() if k in ("verified_tasks","worker_preprocessed_stores","worker_preprocessed_bytes")})
        collection=StateCollection(out/"state",plan)
        start=time.perf_counter()
        try:manifest=build_native(collection,root/(label+"-native"),roster)
        finally:collection.close()
        report(label+"_native",start,counts=manifest["counts"])
        start=time.perf_counter();transform(root/(label+"-native"),root/(label+"-sql"));report(label+"_sql",start)
    for suffix in ("native","sql"):
        a=root/("baseline-"+suffix);b=root/("distributed-"+suffix)
        if {x.name for x in a.iterdir()}!={x.name for x in b.iterdir()}:raise ValueError("Different output inventory")
        for x in a.iterdir():
            with x.open("rb") as f, (b/x.name).open("rb") as g:
                if hashlib.file_digest(f,"sha256").digest()!=hashlib.file_digest(g,"sha256").digest():
                    raise ValueError("Different output: "+x.name)
    print("REAL_PREPROCESS_PARITY=PASS",flush=True)

if __name__=="__main__":main()
