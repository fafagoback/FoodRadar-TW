#!/usr/bin/env python3
"""Local-only reproducible worker frames; produce the canonical *three input files* with real DB16 merge_verified.

The values are synthetic; no network/credentials. Large profiles clone typed rows obtained from
compute_store rather than replaying a crawler or measuring the upstream DB pipeline.
"""
import argparse, base64, csv, hashlib, json, os, sys, tempfile, uuid
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT/p) for p in ("frt/tests","frt/sql-serving","src","src/fr_db","tests","scripts")]
import zstandard as zstd
from db_store_result import compute_store
from direct_db16 import merge_verified
from frt_entity_retention import retain_shop
from frt_serving_preprocess import encode_prepared, prepare_shop, latest_for_plan, scoped_for_plan
from state_pack import encode_shop
from test_packed_updates import document
from verified_prices import quote_from_native_item

NOW=datetime(2026,12,24,6,5,tzinfo=timezone(timedelta(hours=8)))
def bid(t):return t.strftime("%Y%m%d%H%M%S")
def jd(x):return json.dumps(x,ensure_ascii=False,separators=(",",":"),allow_nan=False)
def hd(x):return hashlib.sha256(x).hexdigest()
def uid(role,i): return str(uuid.uuid5(uuid.NAMESPACE_URL,f"urn:frt-test-only:v1:{role}:{i}"))
def profile_rows():
    """Obtain complete typed store/product row templates from official processing."""
    s=uid("template",0); pids=[uid("product",i) for i in range(3)]
    snapshots=[]
    for n,day in enumerate((NOW-timedelta(days=4),NOW-timedelta(days=1),NOW)):
        d=document(s,pids)
        for j,item in enumerate(d["hasMenu"]["hasMenuSection"][0]["hasMenuItem"]):
            cents=10000 if j==0 or n<2 else 5000
            item["offers"]["price"]=cents/100
            raw={"uuid":item["identifier"],"title":item["name"],"price":cents,"catalogItemAnalyticsData":{"promoType":None}}
            if j==2 and n==2:
                raw["catalogItemAnalyticsData"]["promoType"]="BOGO"
                raw["itemPromotion"]={"type":"buyXGetYItemPromotion","buyXGetYItemPromotion":{"buyQuantity":1,"getQuantity":1}}
            item["verified_price"]=quote_from_native_item(raw)
        snapshots.append((bid(day),d,False))
    shop=compute_store(s,snapshots,retention_at=NOW)["shop"]
    return shop[0], [{p["product_uuid"]:p for p in shop[1]}[k] for k in pids]

def make(out, stores, items, history, max_items, *, prepared=False, sparse_middle=False, entropy=0, journey=False, spread_cells=0):
    if spread_cells < 0 or spread_cells>1000: raise ValueError("spread-cells range 0–1000")
    if stores<10 or items<4 or history<3 or history>61 or max_items<items: raise ValueError("stores>=10, items>=4, max-items>=items, history 3..61")
    out.mkdir(parents=True,exist_ok=False); base,templates=profile_rows()
    # Spread observations over full 60 days; add one observation a second too old
    # to exercise upstream retain_shop, never pass unpruned quotes to the builder.
    times=[NOW-timedelta(days=60)+timedelta(seconds=round(i*60*86400/(history-1))) for i in range(history)]
    expired=times[0]-timedelta(seconds=1); inside=NOW-timedelta(hours=23); outside=inside-timedelta(seconds=1)
    all_times=sorted({*times,inside,outside}); batches=[bid(t) for t in all_times]
    ids=[uid("shop",i) for i in range(stores)]
    plan=dict(source_run_id="7000001",stores=stores,weights=dict.fromkeys(ids,1),batch_id=bid(NOW),
              selected_batches=batches,previous=None,retention_at=NOW.isoformat(),staged={bid(NOW):{"scoped":True}})
    roles={ids[i]:v for i,v in enumerate(["ordinary","big","no_geo","inactive","23h_exact","23h_plus_1s","removed_item","other_cell","dense","dense"])}
    expected={"roles":roles,"expect_in":{},"expect_out":{},"state_observations":0,"state_products":0,
              "removed_before_60d":0,"state_stores":stores,"stores":stores,"items":items,"max_items":max_items,"history":history}
    with tempfile.TemporaryDirectory(prefix="worker-",dir=out) as tmp:
        temp=Path(tmp); registry=[]; cache=temp/"frt-db-output-synthetic-00"; cache.mkdir()
        with ((cache/"serving.frames.zst").open("wb") if prepared else nullcontext()) as serving,(cache/"state.frames.zst").open("wb") as frames,(cache/"stores.jsonl.zst").open("wb") as recfile,zstd.ZstdCompressor(level=3).stream_writer(recfile,closefd=False) as records:
            for i,sid in enumerate(ids):
                seen=inside if i==4 else outside if i==5 else NOW
                # Dense group; four quadrants, identical-coord fallback, multi-cell, and exact grid boundary.
                lat,lon=[(25.005,121.505),(25.005,121.535),(25.035,121.505),(25.035,121.535)][i%4]
                if i==7: lat,lon=24.15,120.651
                if i>9 and i%4: lat,lon=25.005,121.505
                if spread_cells and i>=12:
                    # Synthetic coverage: each target gets a distinct 0.04° cell; keep original edge cases.
                    k=(i-12)%spread_cells; lat=22.02+0.04*(k//28); lon=120.02+0.04*(k%28)
                if i==2:lat=lon=None
                if i==0:lat,lon=25.0,121.5
                s={**base,"store_uuid":sid,"name":("臺北 茶2","台北 茶02","臺北 茶10","阿明")[i%4]+f" 分店{i%5}",
                   "address":"合成測試街1號","city":"臺北市","locality":"測試區","latitude":lat,"longitude":lon,
                   "is_open":1,"status":"removed" if i==3 else "active","first_seen":times[0].isoformat(),"last_seen":seen.isoformat(),
                   "review_count":i%11,"rating":[4.6,4.6,4.01,None][i%4],"order_url":(f"https://www.ubereats.com/tw/store/{sid}" if journey else f"https://example.invalid/shop/{sid}")}
                ps=[]; qs=[]; wanted=set()
                n=max_items if i==1 else items
                dropped_idx=sorted(range(n),key=lambda j:uid(f"sku-{i}",j))[n//2] if sparse_middle else 1
                for j in range(n):
                    typ=j%3; p0=templates[typ]; pid=uid(f"sku-{i}",j)
                    # Force sparse ordinals by removing one item inside the sorted product UUID range.
                    dropped=(j==dropped_idx and i==6)
                    sec,sub=uid("section",j%3),uid("subsection",j%5)
                    cw={} if j%7==5 else {"section_uuids":[sec],"subsection_uuids":[sec,sub] if j%2 else [sub]}
                    if j%7==4:cw["is_sold_out"]=True
                    p={**p0,"store_uuid":sid,"product_uuid":pid,"status":"removed" if dropped else "active",
                      "is_open":1,"order_url":s["order_url"],"product_name":("跨格同名雞肉飯" if j==0 else f"商品{j:04} / 茶🥤"),
                      "category":("主食","飲料","優惠組合")[typ],"description":("跨店同敘述"*12 if j%2==0 else f"店{i}品{j}。\n香味 ☕"),
                      "last_seen":(seen-timedelta(days=1) if dropped else seen).isoformat(),"first_seen":times[0].isoformat(),
                      "listing_started_at":times[0].isoformat(),"catalog_web":jd(cw)}
                    if entropy and j%2: p["description"]=base64.b64encode(hashlib.shake_256(pid.encode()).digest(entropy)).decode("ascii")
                    ps.append(p)
                    active=(i not in (2,3,5) and not dropped)
                    if active:wanted.add(pid)
                    if dropped:expected["removed_product_uuid"]=pid
                    active_times=[t for t in times if t<=datetime.fromisoformat(p["last_seen"])]
                    if i in (4,5): active_times=sorted(set(active_times+[seen]))
                    for k,t in enumerate([expired,*active_times]):
                        promo=(typ==2 and t==active_times[-1])
                        cents=5000 if typ and t==active_times[-1] else 10000
                        qs.append([bid(t),sid,pid,t.isoformat(),cents,"SAME_SKU_BXGY" if promo else "NONE",1,int(promo),1+int(promo),cents*(1+int(promo)),cents,""])
                shop,retention=retain_shop((s,ps,qs),NOW)
                assert retention["removed_observations"]==n and all(q[3]>=times[0].isoformat() for q in shop[2])
                expected["removed_before_60d"]+=n;expected["state_products"]+=n;expected["state_observations"]+=len(shop[2])
                if wanted:expected["expect_in"][sid]=len(wanted)
                else:expected["expect_out"][sid]=roles.get(sid,"empty")
                raw,frame=encode_shop(sid,shop)
                record={"store_uuid":sid,"counts":{bid(seen):{"stores":1,"products":n}},"retention":retention,
                        "frame":[frames.tell(),len(frame),hd(raw),hd(frame)]}
                if serving is not None:
                    side=encode_prepared(prepare_shop(shop,latest_for_plan(plan),hd(raw),scoped=scoped_for_plan(plan)))
                    record["serving"]=[serving.tell(),len(side),hd(side)]
                    serving.write(side)
                line=(jd(record)+"\n").encode();frames.write(frame);records.write(line)
                registry.append({"status":"completed","store_uuid":sid,"result":{"artifact":cache.name,"sha256":hd(line)}})
        merge_verified(temp,registry,out/"verified",plan,workers=1)
    # The Rust API takes only three required State files, not optional caches made by merge.
    state=out/"state";state.mkdir()
    for name in ("stores.pack.zst","stores.index.json.zst","verified.json.zst"):
        os.link(out/"verified"/"state"/name,state/name)
    if prepared:
        (out/"verified"/"state").rename(out/"prepared-state")
    import shutil
    shutil.rmtree(out/"verified") # Only temporary synthetic row cache and DB16 preparation metrics.
    source=dict(batch_id=bid(NOW),source_run_id=plan["source_run_id"],source_sha="a"*40,
                discovery_sha256="b"*64,raw_receipt_sha256="c"*64)
    points=[]
    with (ROOT/json.loads((ROOT/"config.json").read_text())['scan_points_csv']).open(encoding="utf8") as f:
        for ix,r in enumerate(csv.DictReader(f)):
            members=sorted(ids[j] for j in range(stores) if j%7==ix%7) if ix%50==0 else []
            if journey and r["id"] in ("100074","100094","100095"):
                # A real triangle from pinned scan CSV + project.mjs. Three-vertex intersection includes one distant store.
                members=sorted(set(members)|{ids[7],ids[0]})
            points.append([r["id"],float(r["latitude"]),float(r["longitude"]),members])
    if journey:expected["remote_journey"]={"triangle_vertex_ids":[100074,100094,100095],"lat":24.99971261,"lon":121.50966361333333,"remote_store_uuid":ids[7],"local_store_uuid":ids[0]}
    roster=dict(format="delivery-roster-v1",source=source,points=points)
    roster["sha256"]=hd(json.dumps(roster,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode())
    for name,val in (("plan",plan),("roster",roster),("expect",expected)):
        (out/(name+".json")).write_text(jd(val),encoding="utf8")
    print(jd({k:v for k,v in expected.items() if k not in ("roles","expect_in","expect_out")}))
if __name__=="__main__":
    a=argparse.ArgumentParser();a.add_argument("out",type=Path);a.add_argument("--stores",type=int,default=12);a.add_argument("--items",type=int,default=12);a.add_argument("--history",type=int,default=10);a.add_argument("--max-items",type=int,default=128)
    a.add_argument("--prepared",action="store_true",help="Also keep authentic worker serving frames + DB16 disk-permitting row-cache; same three State files hardlinked into cold/sidecar views")
    a.add_argument("--sparse-middle",action="store_true",help="Place the removed product in the middle of UUID ordinal order")
    a.add_argument("--entropy",type=int,default=0,help="Deterministic raw entropy bytes per odd product description for split stress; never use this profile for production speed extrapolation")
    a.add_argument("--journey",action="store_true",help="Synthetic commerce URLs and three-way delivery scopes for offline client journeys (do not fetch external sites)")
    a.add_argument("--spread-cells",type=int,default=0,help="Additional distinct geographic cells assigned to shops after the first 12")
    x=a.parse_args();make(x.out,x.stores,x.items,x.history,x.max_items,prepared=x.prepared,sparse_middle=x.sparse_middle,entropy=x.entropy,journey=x.journey,spread_cells=x.spread_cells)
