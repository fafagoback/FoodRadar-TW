"""Bounded page-size experiment, real discovered stores; no production writes."""
import collections, json, os, pathlib, sys, time, hashlib
import requests, zstandard as zstd
from huggingface_hub import hf_hub_download
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from menu_core import global_limiter, attach_delivery_location
from catalog_complete import _catalog_entries, _section_ids, CATALOG_API
global_limiter.stop_on_access_rejection=True
TOTAL=0
CAP=140
class Stop(Exception):pass
HEADERS={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Safari/537.36","Accept":"*/*","Accept-Language":"zh-TW,zh;q=0.9,en-US;q=0.8","x-csrf-token":"x","Content-Type":"application/json"}
def post(session,url,payload):
    global TOTAL
    if TOTAL>=CAP:raise Stop("Request budget exhausted")
    global_limiter.wait()
    TOTAL+=1
    response=session.post(url,json=payload,headers=HEADERS,timeout=30)
    try:b=response.json()
    except ValueError:b={}
    code=str((b.get("data") or {}).get("code") or "") if b.get("status")=="failure" and isinstance(b.get("data"),dict) else ""
    if response.status_code in (401,403,429) or code in ("401","403","429"):
        raise Stop("Upstream refusal or rate limit; stopped")
    if response.status_code!=200 or b.get("status")=="failure":
        raise ValueError(f"HTTP {response.status_code}, native {code}")
    global_limiter.record_success()
    return b
def inventory(groups):
    result=set()
    for g in groups:
        for item in ((g.get("payload") or {}).get("standardItemsPayload") or {}).get("catalogItems") or []:
            sku=item.get("uuid") or item.get("itemUuid") or item.get("id")
            if sku:
                result.add((sku,hashlib.sha256(json.dumps(item,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()))
    return result
def page(session,sid,section,offset,field=None,size=None):
    payload={"sortAndFilters":None,"storeFilters":{"storeUuid":sid,"sectionUuids":[section],"subsectionUuids":None},"pagingInfo":{"enabled":True,"offset":offset},"source":"NV_L2_CATALOG"}
    if field:
        if field.startswith("paging."):payload["pagingInfo"][field.split(".")[1]]=size
        else:payload[field]=size
    data,groups=_catalog_entries(post(session,CATALOG_API,payload))
    return data["pagingInfo"],inventory(groups)
def scan(session,sid,section,first,field=None,size=None):
    p,items=first; all_items=set(items); seen={0}; pages=1
    while p["hasMore"]:
        offset=p.get("offset")
        if type(offset) is not int or offset in seen or offset>=1000 or pages>=15:
            return all_items,pages,False
        seen.add(offset)
        p,items=page(session,sid,section,offset,field,size)
        all_items.update(items);pages+=1
    return all_items,pages,True
def rows(obj):return list(obj.values()) if isinstance(obj,dict) else (obj or [])
cfg=json.loads((ROOT/"config.json").read_text())
roster_path=next((ROOT/"experiment-roster").rglob("worker-roster.json.zst"))
with roster_path.open("rb") as f,zstd.ZstdDecompressor().stream_reader(f) as reader:roster=json.load(reader)
real={s["store_uuid"]:s for s in rows(roster["stores"]) if s.get("store_uuid") and s.get("discovered_points")}
manifest=json.loads(pathlib.Path(hf_hub_download(cfg["hf_repo_id"],cfg["hf_folder"].strip("/")+"/latest.json",repo_type="dataset",token=os.environ.get("HF_TOKEN"))).read_text())
candidates=[]
for s in rows(manifest.get("stores")):
    sid=s.get("store_uuid")
    if sid not in real or not s.get("success") or s.get("inactive"):continue
    for r in s.get("catalog_section_reports") or []:
        if r.get("mode")=="section" and 3<=int(r.get("pages") or 0)<=8 and r.get("section_uuid"):
            candidates.append((sid,r["section_uuid"],int(s.get("crawl_api_requests") or 0),r["pages"]))
candidates.sort(key=lambda v:(-v[2],-v[3],v[0]))
picked=[];seen_names=set()
for c in candidates:
    name=real[c[0]].get("name") or ""
    # prioritize diverse high-request stores
    chain=next((k for k in ("萬家福","大全聯","全聯","屈臣氏","統一超商","全家") if k in name),name.split(" ")[0])
    if chain in seen_names:continue
    seen_names.add(chain);picked.append(c)
    if len(picked)>=4:break
print("PAGE_SAMPLE="+json.dumps({"candidates":len(candidates),"picked":len(picked)},ensure_ascii=False),flush=True)
output=[]
def save():
    (ROOT/"page-size-results.json").write_text(json.dumps({"rows":output,"requests":TOTAL},ensure_ascii=False,indent=2))
try:
    for sid,section,cost,old_pages in picked:
        if TOTAL>=CAP-15:break
        with requests.Session() as session:
            store=real[sid];name=store.get("name")
            if not attach_delivery_location(session,store):continue
            try:
                native=post(session,"https://www.ubereats.com/api/getStoreV1",{"storeUuid":sid,"sfNuggetCount":24}).get("data") or {}
                if section not in _section_ids(native):
                    print("PAGE_SAMPLE_SKIP="+json.dumps({"name":name,"reason":"historical section absent"},ensure_ascii=False),flush=True);continue
                first=page(session,sid,section,0)
                base,bpages,complete=scan(session,sid,section,first)
                if not complete or not base:
                    print("PAGE_SAMPLE_SKIP="+json.dumps({"name":name,"reason":"baseline incomplete","pages":bpages},ensure_ascii=False),flush=True);continue
                for field in ["paging.pageSize","paging.limit","paging.count","pageSize"]:
                    for size in (50,100):
                        if TOTAL>=CAP-10:break
                        before=TOTAL;start=time.monotonic()
                        row={"name":name,"store":sid,"section":section,"historical_store_requests":cost,"parameter":field,"size":size,"baseline_first_native_items":len(first[1]),"baseline_next_offset":first[0].get("offset"),"baseline_pages":bpages,"baseline_skus":len({x[0] for x in base})}
                        try:
                            candidate=page(session,sid,section,0,field,size)
                            row.update(candidate_first_native_items=len(candidate[1]),candidate_next_offset=candidate[0].get("offset"),candidate_has_more=candidate[0]["hasMore"])
                            # Only follow candidates with evidence of a larger page or an earlier terminal response.
                            if len(candidate[1])>len(first[1]) or candidate[0].get("offset")!=first[0].get("offset") or candidate[0]["hasMore"]!=first[0]["hasMore"]:
                                items,pages,done=scan(session,sid,section,candidate,field,size)
                                row.update(candidate_pages=pages,complete=done,missing_skus=len({x[0] for x in base}-{x[0] for x in items}),extra_skus=len({x[0] for x in items}-{x[0] for x in base}),missing_native_items=len(base-items),extra_native_items=len(items-base),candidate_saved_pages=bpages-pages if done and items==base else 0)
                            else:row["result"]="no_first_page_gain"
                        except (ValueError,requests.RequestException) as e:row["error"]=str(e)[:180]
                        row.update(probe_requests=TOTAL-before,seconds=round(time.monotonic()-start,3))
                        output.append(row);save();print("PAGE_PROBE="+json.dumps(row,ensure_ascii=False),flush=True)
                repeat=scan(session,sid,section,page(session,sid,section,0))
                print("PAGE_BASELINE_REPEAT="+json.dumps({"name":name,"same_native_items":repeat[0]==base,"complete":repeat[2],"pages":repeat[1]},ensure_ascii=False),flush=True)
            except (ValueError,requests.RequestException) as e:
                print("PAGE_SAMPLE_ERROR="+json.dumps({"name":name,"error":str(e)[:180]},ensure_ascii=False),flush=True)
except Stop as e:print("PAGE_STOP="+str(e),flush=True)
finally:
    save()
    print("PAGE_RESULT="+json.dumps({"variants":len(output),"requests":TOTAL,"equivalent_candidates":sum(x.get("candidate_saved_pages",0)>0 for x in output)},ensure_ascii=False),flush=True)
