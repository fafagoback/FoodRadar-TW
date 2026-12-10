"""Reproduce exact #372 search_offer IDs in staging order, then audit real Haagen-Dazs rows."""
import pathlib,sys,json,collections,re,unicodedata
from experiment_global_normalization import rows,bits,load_prepared
from experiment_field_normalization import typed_search_arrays,OTHER,keyed,decode
spool=pathlib.Path(sys.argv[1])
gen,manifest=load_prepared(spool)
names={}
dictionary_count=0
# FRT_search_text is a search index, not the canonical display-name dictionary.
# Match the same product_name segments used by native_text in the SQL reader.
for key,payload in keyed(spool,"FRT_dictionary","product_name:"):
    seg=int(key.split(":")[1])
    vals=decode(payload)
    for j,v in enumerate(vals):
        if not isinstance(v,str):continue
        dictionary_count+=1
        folded=unicodedata.normalize("NFKD",v.lower())
        folded="".join(x for x in folded if not unicodedata.combining(x))
        compact=re.sub(r"[^a-z0-9\u4e00-\u9fff]","",folded)
        if re.search(r"haagendaz|hagendaz|哈根[達达]斯|哈根[達达]茲|哈根[達达]兹",compact):
            names[seg*2048+j]=v
assert dictionary_count>0,"canonical product dictionary missing"
print("CANONICAL_NAMES_SCANNED",dictionary_count,flush=True)
print("MATCHED_NAMES",len(names),flush=True)
stores={r["id"]:r["name"] for r in rows(spool,"FRT_relational_stores")}
prices={r["id"]:r for r in rows(spool,"FRT_relational_prices")}
mapping={};offers={};hits=[];total=0;derived_count=0
for r in rows(spool,"FRT_search_store"):
    arr=dict(zip(OTHER,typed_search_arrays(r)))
    for j,(p,d,s,v) in enumerate(zip(arr["price_ids"],arr["discount_pct"],arr["savings"],arr["verified_pct"])):
        q=prices.get(p);calc=(q["original_cents"]-q["effective_cents"])/100 if q else None
        derived=s is not None and calc is not None and bits(s)==bits(calc)
        derived_count+=int(derived)
        key=(p,bits(d),None if derived else bits(s),bits(v),derived)
        idx=mapping.get(key)
        if idx is None:
            idx=len(mapping)+1;mapping[key]=idx
            offers[idx]=dict(id=idx,price_id=p,discount_pct=d,savings_residual=None if derived else s,verified_pct=v,derived=derived)
        name_id=r["name_ids"][j]
        if name_id in names:
            hits.append(dict(store_id=r["store_id"],store_name=stores[r["store_id"]],ordinal=j+1,name_id=name_id,product_name=names[name_id],offer_id=idx,category_id=r["category_ids"][j],flags=r["flags"][j],seen_id=r["seen_ids"][j],first_id=r["first_ids"][j],source_savings=s))
    total+=len(r["name_ids"])
assert (total,len(mapping),derived_count)==(13267891,17149,12732509),(total,len(mapping),derived_count)
def chain(n):
    x=n.lower().replace(" ","")
    if "全聯" in n or "pxmart" in x:return "全聯"
    if "7-eleven" in x or "7eleven" in x or "統一超商" in n or "7-11" in x:return "7-11"
    if "全家" in n or "familymart" in x:return "全家"
    if "萊爾富" in n or "hilife" in x:return "萊爾富"
    return "其他"
def chocolate(n):return bool(re.search("巧克力|chocolate|朱古力|可可",n,re.I))
groups=collections.defaultdict(list)
for h in hits:
    h["chain"]=chain(h["store_name"]);groups[h["name_id"]].append(h)
ranked=sorted(groups.items(),key=lambda kv:(chocolate(names[kv[0]]),len({h["chain"] for h in kv[1]}),len(kv[1])),reverse=True)
selected=[]
for nid,group in ranked[:6]:
    samples=[]
    for ch in ("全聯","7-11","全家","萊爾富","其他"):
        subset=[h for h in group if h["chain"]==ch]
        seen=set()
        for h in subset:
            if h["offer_id"] in seen:continue
            seen.add(h["offer_id"]);samples.append(h)
            if len(seen)>=2:break
        if len(subset)>1 and len(seen)==1:samples.append(subset[1])
    selected.extend(samples)
    print("PRODUCT_GROUP",json.dumps(dict(name_id=nid,product_name=names[nid],stores=len({h["store_id"] for h in group}),chains=dict(collections.Counter(h["chain"] for h in group)),samples=samples),ensure_ascii=False),flush=True)
for oid in sorted({h["offer_id"] for h in selected}):
    o=offers[oid];q=prices[o["price_id"]]
    print("OFFER_ROW",json.dumps(o,ensure_ascii=False),flush=True)
    print("PRICE_ROW",json.dumps({k:q[k] for k in ("id","original_cents","effective_cents","quantity","promotion")},ensure_ascii=False),flush=True)
print("AUDIT_TOTAL",json.dumps(dict(products=total,offer_combinations=len(mapping),exact_formula_savings=derived_count,matched_links=len(hits),matched_names=len(names))),flush=True)
pathlib.Path("haagen-audit.json").write_text(json.dumps(dict(generation=gen,products=total,offers=[offers[i] for i in sorted({h["offer_id"] for h in hits})],prices=[prices[i] for i in sorted({offers[h["offer_id"]]["price_id"] for h in hits})],store_links=hits),ensure_ascii=False))
