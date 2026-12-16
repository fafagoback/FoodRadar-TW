"""Read-only historical replay. No live Uber requests, no production publication."""
import collections, hashlib, json, os, re, sys, html
from pathlib import Path
import requests, zstandard as zstd
from huggingface_hub import hf_hub_download,hf_hub_url,HfApi
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from verified_prices import quote_from_native_item
from catalog_web_fields import web_catalog_fields
from menu_core import convert_api_data_to_schema
from catalog_complete import merge_catalog_pages
cfg=json.loads((ROOT/"config.json").read_text())
repo=cfg["hf_repo_id"];token=os.environ.get("HF_TOKEN");folder=cfg["hf_folder"].strip("/")
def download(p):return Path(hf_hub_download(repo,p,repo_type="dataset",token=token))
def manifest(p):return json.loads(download(p).read_text())
current=manifest(folder+"/20261214093631/manifest.json")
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
def quote_fields(q):
    return {k:v for k,v in (q or {}).items() if k!="source_hash"}
def product_web(w):
    return {k:v for k,v in (w or {}).items() if k not in ("section_uuid","subsection_uuid")}
def native_projection(item):
    try:price=f"{round(float(item.get('price') or 0)/100,2):.2f}"
    except (ValueError,TypeError):price="0.00"
    return {"name":str(item.get("title") or "").strip(),"description":item.get("itemDescription") or "","price":price,"quote":quote_fields(quote_from_native_item(item)),"web":product_web(web_catalog_fields(item))}
def items(body):
    result=set()
    for group in (body.get("data") or {}).get("catalog") or []:
        if not isinstance(group,dict):continue
        for item in ((group.get("payload") or {}).get("standardItemsPayload") or {}).get("catalogItems") or []:
            if not isinstance(item,dict):continue
            sid=item.get("uuid") or item.get("itemUuid") or item.get("id")
            if isinstance(sid,str) and sid:result.add((sid,canonical(native_projection(item))))
    return result
pat=re.compile(r"section-(\d+)-(.+?)-sub-(.+?)-page-(\d+)-offset-(\d+)-")
def snapshot(m,idx,s):
    sid=s["store_uuid"];retained={r["path"] for r in s.get("catalog_responses",[])}
    roots=collections.defaultdict(set);root_pages=collections.Counter();all_pages=collections.defaultdict(list);metadata=None;page_map={};page_roots={}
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
                roots[root].update(sig);root_pages[root]+=1;page_map[name]=body;page_roots[name]=root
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
    return {"metadata":metadata,"page_map":page_map,"page_roots":page_roots,"page_order":[r["path"] for r in s.get("catalog_responses",[]) if r["path"] in page_map],"store_url":s["store_url"],"roots":roots,"pages":root_pages,"union":union,"roster":roster,"direct":direct,"exact_drop":oracle(),"sku_drop":oracle(True),"actual_skus":len({x[0] for x in union})}
def loss(base,keep):
    found=set().union(*(base["roots"][k] for k in keep))
    return {"missing_skus":len({x[0] for x in base["union"]}-{x[0] for x in found}),"missing_native_variants":len(base["union"]-found)}
def actual_view(base,drop):
    pages=[base["page_map"][p] for p in base["page_order"] if base["page_roots"][p] not in drop]
    native=merge_catalog_pages(base["metadata"],pages) if pages else base["metadata"]
    doc=convert_api_data_to_schema(native,base["store_url"])
    out={};cats=collections.defaultdict(set)
    for sec in doc.get("hasMenu",{}).get("hasMenuSection",[]):
        for it in sec.get("hasMenuItem",[]):
            sid=it.get("identifier")
            if not sid:
                sid="fallback:"+canonical([it.get("name"),it.get("description")])
            w=it.get("catalog_web") or {}
            cats[sid].update((key,w[key]) for key in ("section_uuid","subsection_uuid") if w.get(key))
            if sid not in out:
                out[sid]={"name":html.unescape(str(it.get("name") or "")).strip(),"description":it.get("description") or "","offers":it.get("offers"),"quote":quote_fields(it.get("verified_price")),"primary_category":sec.get("name"),"web":{},"image_url":w.get("image_url")}
            for k,v in product_web(w).items():
                if k!="image_url" and v is not None:out[sid]["web"].setdefault(k,v)
    return out,cats
def compare_view(base,drop):
    a,ac=actual_view(base,set());b,bc=actual_view(base,drop)
    common=a.keys()&b.keys()
    return {"missing_skus":len(a.keys()-b.keys()),"extra_skus":len(b.keys()-a.keys()),"price_or_promo_changed":sum(a[k]["offers"]!=b[k]["offers"] or a[k]["quote"]!=b[k]["quote"] for k in common),"name_or_description_changed":sum((a[k]["name"],a[k]["description"])!=(b[k]["name"],b[k]["description"]) for k in common),"other_web_fields_changed":sum((a[k]["web"],a[k]["image_url"])!=(b[k]["web"],b[k]["image_url"]) for k in common),"primary_category_changed":sum(a[k]["primary_category"]!=b[k]["primary_category"] for k in common),"category_membership_changed":sum(ac[k]!=bc[k] for k in common)}
# Version-signal falsification: compare candidates against observed full projected
# products and category membership, not merely counts. No live API requests.
def version_fields(obj, prefix="", depth=0):
    out={}
    if depth>6 or not isinstance(obj,dict):return out
    for k,v in obj.items():
        p=f"{prefix}.{k}" if prefix else k
        if isinstance(v,dict):
            # Avoid walking per-SKU maps or arbitrary UUID-keyed dictionaries.
            if not re.fullmatch(r"[0-9a-fA-F-]{32,36}",str(k)):
                out.update(version_fields(v,p,depth+1))
        elif isinstance(v,(str,int,float)) and not isinstance(v,bool) and re.search(r"version|revision|etag|checksum|last.?modif|updated.?at|update.?time|catalog.?hash|item.?count|total.?count|last.?update",str(k),re.I):
            out[p]=canonical(v)
    return out

def first_page_fingerprints(snap):
    out=collections.defaultdict(set)
    for name,body in snap["page_map"].items():
        m=pat.search(name)
        if m and int(m[5])==0:
            out[m[2]].update(items(body))
    return out

def version_replay(before,now,prior_partial,current_partial):
    # Partial captures cannot establish absence of differences; report separately.
    changed=before["roots"]!=now["roots"]
    a,b=version_fields(before["metadata"]),version_fields(now["metadata"])
    fields={k:{"same":a[k]==b[k],"catalog_changed":changed} for k in sorted(a.keys()&b.keys())}
    first_a,first_b=first_page_fingerprints(before),first_page_fingerprints(now)
    same_first=changed_first=missed=potential_pages=0
    for root in before["roots"].keys()&now["roots"].keys()&first_a.keys()&first_b.keys():
        if first_a[root]==first_b[root]:
            same_first+=1
            missed+=before["roots"][root]!=now["roots"][root]
            potential_pages+=max(0,now["pages"][root]-1)
        else:changed_first+=1
    return {"partial":bool(prior_partial or current_partial),"catalog_changed":changed,
            "metadata_identical":canonical(before["metadata"])==canonical(now["metadata"]),
            "roster_identical":before["roster"]==now["roster"],
            "fields":fields,"same_first_page_roots":same_first,"changed_first_page_roots":changed_first,
            "same_first_but_changed_roots":missed,"hypothetical_first_page_saved":potential_pages}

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
def save(): (ROOT/"catalog-projection-replay.json").write_text(json.dumps({"current":current.get("batch_id"),"prior":prior.get("batch_id") if prior else None,"rows":rows},ensure_ascii=False,indent=2))
save()
for s in selected:
    sid=s["store_uuid"]
    if used+size(ci,sid)+(size(pi,sid) if pi else 0)>budget:continue
    try:
        now=snapshot(current,ci,s)
        if now["actual_skus"]!=int(s.get("catalog_unique_skus") or 0):raise ValueError("SKU count mismatch against historical manifest")
        r={"uuid":sid,"requests":count(s),"skus":now["actual_skus"],"partial":bool(s.get("catalog_partial")),"retained_pages":sum(now["pages"].values()),"root_count":len(now["roots"]),"exact_oracle_skip_roots":len(now["exact_drop"]),"exact_oracle_skip_pages":sum(now["pages"][k] for k in now["exact_drop"]),"sku_only_oracle_skip_pages":sum(now["pages"][k] for k in now["sku_drop"]),"sku_only_oracle_loss":loss(now,set(now["roots"])-set(now["sku_drop"])),"direct_child_candidate_parent_pages":sum(n for _,n in now["direct"])}
        r["projected_oracle_view"]=compare_view(now,set(now["exact_drop"]))
        r["sku_oracle_view"]=compare_view(now,set(now["sku_drop"]))
        if prior:
            before=snapshot(prior,pi,old[sid])
            r["version_replay"]=version_replay(before,now,old[sid].get("catalog_partial"),s.get("catalog_partial"))
            print("VERSION_REPLAY="+json.dumps(r["version_replay"],ensure_ascii=False),flush=True)
            if set(before["roster"])==set(now["roster"]) and now["roster"]:
                drops=set(before["exact_drop"])&set(now["roots"])
                # This is a held-out replay: decide from previous capture only.
                r["historical_rule"]={"skip_roots":len(drops),"skip_pages":sum(now["pages"][k] for k in drops),**compare_view(now,drops)}
                sku_drops=set(before["sku_drop"])&set(now["roots"])
                r["historical_sku_rule"]={"skip_roots":len(sku_drops),"skip_pages":sum(now["pages"][k] for k in sku_drops),**compare_view(now,sku_drops)}
            else:r["historical_rule"]={"skipped_test":"root roster changed"}
        rows.append(r);print("PROJECTION_REPLAY="+json.dumps(r,ensure_ascii=False),flush=True);save()
    except Exception as e:print("REPLAY_ERROR="+json.dumps({"uuid":sid,"error":str(e)[:200]}),flush=True)
summary={"sample_count":len(rows),"requests":sum(r["requests"] for r in rows),"retained_pages":sum(r["retained_pages"] for r in rows),"exact_oracle_skip_pages":sum(r["exact_oracle_skip_pages"] for r in rows),"sku_only_oracle_skip_pages":sum(r["sku_only_oracle_skip_pages"] for r in rows),"sku_only_lost_native_variants":sum(r["sku_only_oracle_loss"]["missing_native_variants"] for r in rows),"direct_child_candidate_parent_pages":sum(r["direct_child_candidate_parent_pages"] for r in rows),"heldout_tested":sum("skip_pages" in r.get("historical_rule",{}) for r in rows),"heldout_skip_pages":sum(r.get("historical_rule",{}).get("skip_pages",0) for r in rows),"heldout_missing_skus":sum(r.get("historical_rule",{}).get("missing_skus",0) for r in rows),"heldout_missing_native_variants":sum(r.get("historical_rule",{}).get("missing_native_variants",0) for r in rows),"compressed_bytes":used,"live_uber_requests":0}
for kind in ("projected_oracle_view","sku_oracle_view","historical_rule","historical_sku_rule"):
    summary[kind]={k:sum(r.get(kind,{}).get(k,0) for r in rows) for k in ("skip_roots","skip_pages","missing_skus","extra_skus","price_or_promo_changed","name_or_description_changed","other_web_fields_changed","primary_category_changed","category_membership_changed")}
version_stats=collections.defaultdict(collections.Counter)
version_totals=collections.Counter()
for row in rows:
    v=row.get("version_replay")
    if not v:continue
    version_totals.update(pairs=1,partial_pairs=int(v["partial"]),changed_pairs=int(v["catalog_changed"]),
        identical_metadata_changed=int(v["metadata_identical"] and v["catalog_changed"]),
        identical_roster_changed=int(v["roster_identical"] and v["catalog_changed"]),
        same_first_page_roots=v["same_first_page_roots"],
        same_first_but_changed_roots=v["same_first_but_changed_roots"],
        hypothetical_first_page_saved=v["hypothetical_first_page_saved"])
    for k,f in v["fields"].items():
        version_stats[k].update(pairs=1,changed_pairs=int(f["catalog_changed"]),same=int(f["same"]),
            false_unchanged=int(f["same"] and f["catalog_changed"]),
            changed_when_catalog_unchanged=int(not f["same"] and not f["catalog_changed"]))
summary["version_replay"]={"totals":dict(version_totals),"fields":{k:dict(v) for k,v in version_stats.items()},
    "note":"historical falsification only; zero counterexamples is not a guarantee"}
print("VERSION_RESULT="+json.dumps(summary["version_replay"]),flush=True)
print("PROJECTION_RESULT="+json.dumps(summary),flush=True)
if not rows:raise SystemExit("No verified sample")
