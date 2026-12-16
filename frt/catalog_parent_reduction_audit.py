"""Offline FRT request audit: inspect existing immutable Raw manifest and bounded sample of frames."""
import collections, hashlib, json, os, re, statistics
from pathlib import Path
import requests, zstandard as zstd
from huggingface_hub import hf_hub_download, hf_hub_url
ROOT=Path(__file__).resolve().parents[1]
cfg=json.loads((ROOT/"config.json").read_text())
repo=cfg["hf_repo_id"]; token=os.environ.get("HF_TOKEN")
def download(path):
    return Path(hf_hub_download(repo,path,repo_type="dataset",token=token))
folder=cfg["hf_folder"].strip("/")
m=json.loads(download(folder+"/latest.json").read_text())
def records(s):return s.get("catalog_responses") or []
def requests_count(s):return int(s.get("crawl_api_requests") or 0)
def sku_count(s):return int(s.get("catalog_unique_skus") or 0)
stores=[s for s in m["stores"] if s.get("success") and not s.get("inactive")]
multi=[s for s in stores if (s.get("catalog_section_count") or 0)>1]
def aggregate(group):
    counts=collections.Counter(); modes=collections.Counter()
    for s in group:
        r=records(s); reports=s.get("catalog_section_reports") or []
        counts.update(stores=1,requests=requests_count(s),retained_pages=len(r),empty_retained=sum(x.get("item_count")==0 for x in r),sku_count=sku_count(s),item_occurrences=sum(int(x.get("item_count") or 0) for x in r),subdivided_sections=sum(int(x.get("subsections") or 0)>0 for x in reports),partial_stores=int(bool(s.get("catalog_partial"))),deep_boundary_stores=int("deep_offset_boundary" in (s.get("catalog_partial_reasons") or [])),metadata_roster_union=int("metadata_roster_union" in (s.get("catalog_partial_reasons") or [])),whole_store_union=int("whole_store_sku_union" in (s.get("catalog_partial_reasons") or [])))
        modes.update(str(x.get("mode")) for x in reports)
    return {**counts,"modes":dict(modes)}
ordered=sorted(stores,key=requests_count,reverse=True)
top=ordered[:max(1,len(ordered)//20)]
summary={"batch":m.get("batch_id"),"all":aggregate(stores),"multi":aggregate(multi),"top5pct_by_request":aggregate(top),"top10":[{"uuid":s["store_uuid"],"requests":requests_count(s),"skus":sku_count(s),"sections":s.get("catalog_section_count"),"partial":s.get("catalog_partial",False)} for s in ordered[:10]]}
print("AUDIT_SUMMARY="+json.dumps(summary,ensure_ascii=False),flush=True)
out={"summary":summary,"sample":[]}
def save(): (ROOT/"catalog-request-audit.json").write_text(json.dumps(out,ensure_ascii=False,indent=2))
save()
if not m.get("index_path") or not m.get("archive_path"):
    print("FRAME_AUDIT_UNAVAILABLE=no framed index",flush=True);raise SystemExit(0)
index_path=download(m["index_path"])
with index_path.open("rb") as f,zstd.ZstdDecompressor().stream_reader(f) as reader:idx=json.load(reader)
archive=hf_hub_url(repo,m["archive_path"],repo_type="dataset")
session=requests.Session()
if token:session.headers["Authorization"]="Bearer "+token
budget=32*1024*1024
used=0
def get_frame(offset,n):
    global used
    if used+n>budget:raise ValueError("Frame transfer budget")
    with session.get(archive,headers={"Range":f"bytes={offset}-{offset+n-1}","Accept-Encoding":"identity"},stream=True,timeout=45) as r:
        if r.status_code!=206 or not r.headers.get("Content-Range","").startswith(f"bytes {offset}-{offset+n-1}/"):raise ValueError("Archive server did not honor exact Range")
        data=r.raw.read(n+1)
    if len(data)!=n:raise ValueError("Truncated frame")
    used+=n
    return zstd.ZstdDecompressor().decompress(data,max_output_size=64*1024*1024)
def unpack(body):
    d=body.get("data") or {}; p=d.get("pagingInfo") or {}
    items=[]
    for g in d.get("catalog") or []:
        if not isinstance(g,dict):continue
        for item in ((g.get("payload") or {}).get("standardItemsPayload") or {}).get("catalogItems") or []:
            if isinstance(item,dict):
                sku=item.get("uuid") or item.get("itemUuid") or item.get("id")
                if sku:items.append(sku)
    return p,items
# Stratified sample: highest cost, subdivided, high cost without subdivision, partial.
selected=[]
def pick(pool,n):
    for s in pool:
        if s["store_uuid"] not in [x["store_uuid"] for x in selected]:
            selected.append(s);n-=1
            if not n:return
pick(ordered,6)
pick([s for s in ordered if any((r.get("subsections") or 0)>0 for r in s.get("catalog_section_reports",[]))],6)
pick([s for s in ordered if (s.get("catalog_section_count") or 0)>1 and not any((r.get("subsections") or 0)>0 for r in s.get("catalog_section_reports",[]))],6)
pick([s for s in ordered if s.get("catalog_partial")],4)

import sys
sys.path.insert(0,str(ROOT/"src"))
from catalog_complete import _subsections_for, _native_subsections_from_catalog
pattern=re.compile(r"section-(\d+)-(.+?)-sub-(.+?)-page-(\d+)-offset-(\d+)-")
def payload_items(body):
    result={}
    for group in (body.get("data") or {}).get("catalog") or []:
        for item in ((group.get("payload") or {}).get("standardItemsPayload") or {}).get("catalogItems") or []:
            if isinstance(item,dict):
                sku=item.get("uuid") or item.get("itemUuid") or item.get("id")
                if sku:
                    result.setdefault(sku,set()).add(hashlib.sha256(json.dumps(item,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest())
    return {(sku,h) for sku,hs in result.items() for h in hs}
out["parents"]=[]
out["sample"]=[]
for s in selected:
    sid=s["store_uuid"]; members=idx["stores"].get(sid,{})
    frames=collections.defaultdict(list)
    for name,e in members.items():frames[tuple(e[:2])].append((name,e))
    if sum(n for _,n in frames)+used>budget:continue
    retained={r["path"] for r in records(s)}
    data=[];metadata={}
    try:
        for (offset,n),names in sorted(frames.items()):
            frame=get_frame(offset,n)
            for name,e in names:
                raw=frame[e[2]:e[2]+e[3]]
                if hashlib.sha256(raw).hexdigest()!=e[4]:raise ValueError("Raw checksum mismatch")
                if name==s.get("response_path"):
                    metadata=(json.loads(raw).get("data") or {})
                if not name.startswith("catalog/"):continue
                match=pattern.search(name)
                if not match:continue
                try:
                    body=json.loads(raw); p,items=unpack(body)
                except (ValueError,TypeError,AttributeError):continue
                if type(p.get("hasMore")) is not bool:continue
                data.append({"section":match[2],"child":match[3],"offset":int(match[5]),"has_more":p["hasMore"],"items":payload_items(body),"retained":name in retained,"body":body,"collection":"-collection-" in name})
        roots=collections.defaultdict(list)
        for d in data:roots[d["section"]].append(d)
        counts=collections.Counter()
        for parent,ds in roots.items():
            if parent=="None":continue
            ps=[d for d in ds if d["child"]=="none"]
            cs=[d for d in ds if d["child"]!="none" and d["retained"]]
            if not ps or not cs:continue
            first=[d for d in ps if d["offset"]==0]
            rest=[d for d in ps if d["offset"]>0]
            if not first or not rest:continue
            early=set(_subsections_for(metadata,parent))|set(_native_subsections_from_catalog([d["body"] for d in first],parent))
            full=set(_subsections_for(metadata,parent))|set(_native_subsections_from_catalog([d["body"] for d in ps],parent))
            first_items=set().union(*(d["items"] for d in first))
            rest_items=set().union(*(d["items"] for d in rest))
            child_items=set().union(*(d["items"] for d in cs))
            missing=rest_items-(first_items|child_items)
            missing_skus={x[0] for x in rest_items}-{x[0] for x in first_items|child_items}
            # Only count parent pages not used in production; retained ones may carry unique evidence.
            potential=sum(not d["retained"] for d in rest)
            same_roster=bool(metadata and early and early==full)
            eligible=bool(same_roster and not missing and all(not d["retained"] for d in rest))
            row={"store":sid,"section":parent,"partial_store":bool(s.get("catalog_partial")),"parent_pages":len(ps),"child_retained_pages":len(cs),"early_children":len(early),"full_children":len(full),"late_discovered_children":len(full-early),"missing_native_payloads":len(missing),"missing_skus":len(missing_skus),"unretained_rest_pages":potential,"historical_candidate":eligible,"candidate_saved_requests":potential if eligible else 0}
            out["parents"].append(row)
            counts.update(partitions=1,baseline_parent_pages=len(ps),late_children=int(bool(full-early)),native_payload_gap=int(bool(missing)),sku_gap=int(bool(missing_skus)),candidate_partitions=int(eligible),candidate_saved_requests=row["candidate_saved_requests"])
        row={"uuid":sid,"requests":requests_count(s),"sku_count":sku_count(s),**counts}
        out["sample"].append(row)
        print("PARENT_AUDIT_SAMPLE="+json.dumps(row),flush=True);save()
    except Exception as e:
        print("PARENT_AUDIT_ERROR="+json.dumps({"uuid":sid,"type":type(e).__name__,"message":str(e)[:150]}),flush=True)
        continue
totals=collections.Counter()
for row in out["sample"]:
    for k,v in row.items():
        if k!="uuid" and isinstance(v,int):totals[k]+=v
result={"sample_count":len(out["sample"]),"compressed_bytes":used,"live_requests":0,**totals}
out["parent_result"]=result;save()
print("PARENT_AUDIT_RESULT="+json.dumps(result),flush=True)
