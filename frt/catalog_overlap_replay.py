"""Read-only historical replay. No live Uber requests, no production publication."""
import collections, hashlib, json, os, re
from pathlib import Path
import requests, zstandard as zstd
from huggingface_hub import hf_hub_download,hf_hub_url,HfApi
ROOT=Path(__file__).resolve().parents[1]
cfg=json.loads((ROOT/"config.json").read_text())
repo=cfg["hf_repo_id"];token=os.environ.get("HF_TOKEN");folder=cfg["hf_folder"].strip("/")
def download(p):return Path(hf_hub_download(repo,p,repo_type="dataset",token=token))
def manifest(p):return json.loads(download(p).read_text())
current=manifest(folder+"/latest.json")
prior=None
try:
    batches=sorted((x.path for x in HfApi(token=token).list_repo_tree(repo,path_in_repo=folder,repo_type="dataset") if re.fullmatch(r"Raw/\d{14}",x.path) and x.path.split("/")[-1]<current["batch_id"]),reverse=True)
    for b in batches[:3]:
        try:
            v=manifest(b+"/manifest.json")
            if v.get("index_path"):prior=v;break
        except Exception as e:print("PRIOR_LOAD_ERROR",type(e).__name__,flush=True)
except Exception as e:print("PRIOR_LIST_ERROR",type(e).__name__,flush=True)
print("REPLAY_BATCHES="+json.dumps({"current":current.get("batch_id"),"prior":prior.get("batch_id") if prior else None}),flush=True)
session=requests.Session()
if token:session.headers["Authorization"]="Bearer "+token
budget=80*1024*1024;used=0
def index(m):
    with download(m["index_path"]).open("rb") as f,zstd.ZstdDecompressor().stream_reader(f) as reader:return json.load(reader)
ci=index(current);pi=index(prior) if prior else None
old={s["store_uuid"]:s for s in prior["stores"] if s.get("success") and not s.get("inactive")} if prior else {}
def get_frame(m,o,n):
    global used
    if used+n>budget:raise ValueError("transfer budget exceeded")
    with session.get(hf_hub_url(repo,m["archive_path"],repo_type="dataset"),headers={"Range":f"bytes={o}-{o+n-1}","Accept-Encoding":"identity"},stream=True,timeout=45) as r:
        if r.status_code!=206 or not r.headers.get("Content-Range","").startswith(f"bytes {o}-{o+n-1}/"):raise ValueError("Range not honored")
        raw=r.raw.read(n+1)
    if len(raw)!=n:raise ValueError("frame length mismatch")
    used+=n
    return zstd.ZstdDecompressor().decompress(raw,max_output_size=64*1024*1024)
def groups(idx,sid):
    out=collections.defaultdict(list)
    for name,e in idx["stores"].get(sid,{}).items():out[tuple(e[:2])].append((name,e))
    return out
def size(idx,sid):return sum(n for _,n in groups(idx,sid))
def canonical(x):return hashlib.sha256(json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
def items(body):
    result=set()
    for group in (body.get("data") or {}).get("catalog") or []:
        if not isinstance(group,dict):continue
        for item in ((group.get("payload") or {}).get("standardItemsPayload") or {}).get("catalogItems") or []:
            if not isinstance(item,dict):continue
            sid=item.get("uuid") or item.get("itemUuid") or item.get("id")
            if isinstance(sid,str) and sid:result.add((sid,canonical(item)))
    return result
pat=re.compile(r"section-(\d+)-(.+?)-sub-(.+?)-page-(\d+)-offset-(\d+)-")
def snapshot(m,idx,s):
    sid=s["store_uuid"];retained={r["path"] for r in s.get("catalog_responses",[])}
    roots=collections.defaultdict(set);root_pages=collections.Counter();all_pages=collections.defaultdict(list);metadata=None
    for (o,n),names in sorted(groups(idx,sid).items()):
        frame=get_frame(m,o,n)
        for name,e in names:
            raw=frame[e[2]:e[2]+e[3]]
            if hashlib.sha256(raw).hexdigest()!=e[4]:raise ValueError("checksum mismatch")
            if name==s.get("response_path"):
                metadata=json.loads(raw).get("data") or {}
            match=pat.search(name)
            if not name.startswith("catalog/") or not match:continue
            try:
                body=json.loads(raw);p=(body.get("data") or {}).get("pagingInfo") or {}
                if body.get("status")=="failure" or type(p.get("hasMore")) is not bool:continue
                sig=items(body)
            except (ValueError,TypeError,AttributeError):continue
            root,child=match[2],match[3]
            all_pages[root].append((child,int(match[5]),sig,name in retained))
            if name in retained:
                roots[root].update(sig);root_pages[root]+=1
    if metadata is None:metadata={}
    roster={}
    for entries in (metadata.get("aisles") or {}).values():
        if isinstance(entries,list):
            for e in entries:
                if isinstance(e,dict) and e.get("catalogSectionUUID"):roster[e["catalogSectionUUID"]]=set()
    for root in roster:
        candidates=[e for e in metadata.get("sections") or [] if isinstance(e,dict) and e.get("uuid")==root]
        for entries in (metadata.get("aisles") or {}).values():
            if isinstance(entries,list):candidates.extend(e for e in entries if isinstance(e,dict) and e.get("catalogSectionUUID")==root)
        v=(metadata.get("catalogSectionsMap") or {}).get(root)
        if isinstance(v,dict):candidates.append(v)
        elif isinstance(v,list):candidates.extend(e for e in v if isinstance(e,dict))
        for e in candidates:
            for val in (e.get("subsectionUuids"),((e.get("payload") or {}).get("standardItemsPayload") or {}).get("subsectionUuids")):
                if isinstance(val,list):roster[root].update(x for x in val if isinstance(x,str) and x!=root)
    union=set().union(*roots.values()) if roots else set()
    def removable(key,remaining,sku_only=False):
        others=set().union(*(roots[x] for x in remaining if x!=key))
        return ({x[0] for x in roots[key]}<={x[0] for x in others}) if sku_only else roots[key]<=others
    def oracle(sku_only=False):
        remaining=set(roots);drop=[]
        for k in sorted(roots,key=lambda k:(-root_pages[k],k)):
            if k=="None" or len(remaining)<2:continue
            if removable(k,remaining,sku_only):remaining.remove(k);drop.append(k)
        return drop
    # Parent pages already observed but discarded after child recovery: measure
    # how many could be omitted if initial V1 has exactly those child UUIDs.
    direct=[]
    for root,pages in all_pages.items():
        if root=="None":continue
        parents=[p for p in pages if p[0]=="none"]
        children=[p for p in pages if p[0]!="none" and p[3]]
        if not parents or not children or not roster.get(root):continue
        child_ids={p[0] for p in children}
        if child_ids!=roster[root]:continue
        ps=set().union(*(p[2] for p in parents));cs=set().union(*(p[2] for p in children))
        if ps and ps<=cs and all(not p[3] for p in parents):
            direct.append((root,len(parents)))
    return {"roots":roots,"pages":root_pages,"union":union,"roster":roster,"direct":direct,"exact_drop":oracle(),"sku_drop":oracle(True),"actual_skus":len({x[0] for x in union})}
def loss(base,keep):
    found=set().union(*(base["roots"][k] for k in keep))
    return {"missing_skus":len({x[0] for x in base["union"]}-{x[0] for x in found}),"missing_native_variants":len(base["union"]-found)}
def count(s):return int(s.get("crawl_api_requests") or 0)
ordered=sorted((s for s in current["stores"] if s.get("success") and not s.get("inactive") and (s.get("catalog_section_count") or 0)>1),key=count,reverse=True)
# Choose high-cost and mid-cost stores with data in both batches where possible.
selected=[]
def pick(pool,n):
    for s in pool:
        sid=s["store_uuid"]
        if sid in [x["store_uuid"] for x in selected] or (prior and sid not in old):continue
        if not size(ci,sid) or (pi and not size(pi,sid)):continue
        selected.append(s);n-=1
        if not n:return
pick(ordered,8)
pick([s for s in ordered if 150<=count(s)<=350],8)
pick([s for s in ordered if 60<=count(s)<150],6)
rows=[]
def save(): (ROOT/"catalog-overlap-replay.json").write_text(json.dumps({"current":current.get("batch_id"),"prior":prior.get("batch_id") if prior else None,"rows":rows},ensure_ascii=False,indent=2))
save()
for s in selected:
    sid=s["store_uuid"]
    if used+size(ci,sid)+(size(pi,sid) if pi else 0)>budget:continue
    try:
        now=snapshot(current,ci,s)
        if now["actual_skus"]!=int(s.get("catalog_unique_skus") or 0):raise ValueError("SKU count mismatch against historical manifest")
        r={"uuid":sid,"requests":count(s),"skus":now["actual_skus"],"partial":bool(s.get("catalog_partial")),"retained_pages":sum(now["pages"].values()),"root_count":len(now["roots"]),"exact_oracle_skip_roots":len(now["exact_drop"]),"exact_oracle_skip_pages":sum(now["pages"][k] for k in now["exact_drop"]),"sku_only_oracle_skip_pages":sum(now["pages"][k] for k in now["sku_drop"]),"sku_only_oracle_loss":loss(now,set(now["roots"])-set(now["sku_drop"])),"direct_child_candidate_parent_pages":sum(n for _,n in now["direct"])}
        if prior:
            before=snapshot(prior,pi,old[sid])
            if set(before["roster"])==set(now["roster"]) and now["roster"]:
                drops=set(before["exact_drop"])&set(now["roots"])
                # This is a held-out replay: decide from previous capture only.
                r["historical_rule"]={"skip_roots":len(drops),"skip_pages":sum(now["pages"][k] for k in drops),**loss(now,set(now["roots"])-drops)}
            else:r["historical_rule"]={"skipped_test":"root roster changed"}
        rows.append(r);print("OVERLAP_REPLAY="+json.dumps(r,ensure_ascii=False),flush=True);save()
    except Exception as e:print("REPLAY_ERROR="+json.dumps({"uuid":sid,"error":str(e)[:200]}),flush=True)
summary={"sample_count":len(rows),"requests":sum(r["requests"] for r in rows),"retained_pages":sum(r["retained_pages"] for r in rows),"exact_oracle_skip_pages":sum(r["exact_oracle_skip_pages"] for r in rows),"sku_only_oracle_skip_pages":sum(r["sku_only_oracle_skip_pages"] for r in rows),"sku_only_lost_native_variants":sum(r["sku_only_oracle_loss"]["missing_native_variants"] for r in rows),"direct_child_candidate_parent_pages":sum(r["direct_child_candidate_parent_pages"] for r in rows),"heldout_tested":sum("skip_pages" in r.get("historical_rule",{}) for r in rows),"heldout_skip_pages":sum(r.get("historical_rule",{}).get("skip_pages",0) for r in rows),"heldout_missing_skus":sum(r.get("historical_rule",{}).get("missing_skus",0) for r in rows),"heldout_missing_native_variants":sum(r.get("historical_rule",{}).get("missing_native_variants",0) for r in rows),"compressed_bytes":used,"live_uber_requests":0}
print("OVERLAP_RESULT="+json.dumps(summary),flush=True)
if not rows:raise SystemExit("No verified sample")
