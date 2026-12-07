"""DB16 native serving encoder: write FRT PostgreSQL rows, never a website SQLite.

Use the same pinned FR packing primitives and verified per-store worker state.
The local JSONL directory is a transient transport, not another published DB.
"""
import hashlib,json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"src/fr_db"),str(ROOT/"scripts")]
import zstandard as zstd
from compact_web_v10 import (FORMAT,DICT_SEGMENT,PRODUCT_COLUMNS,_build_token_pools,
    _pack_v3_records,geographic_key,build_frontend_blocks,_dictionary,_packed,
    pack_uuids_122,UUID_CHUNK_SIZE,HISTORY_CHUNK_SIZE)
from direct_state import StateCollection, load_serving_source as load_direct_source
from fr_db.compact_web_adapter import load_serving_source

COLUMNS={
 "relational_meta":("key","value"),
 "relational_stores":("id","uuid","name","city","locality","lat","lon","rating","review_count","active"),
 "relational_prices":("id","original_cents","effective_cents","quantity","promotion"),
 "relational_frontend_index":("key","payload"),"dictionary":("key","payload"),
 "uuid_chunks":("id","payload"),"shop_chunks":("id","payload"),"history_chunks":("id","payload")
}
def write_native(directory,tables):
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=False)
    inventory={};identity=hashlib.sha256();logical_bytes=0
    if set(tables)!=set(COLUMNS):raise ValueError("Invalid native table inventory")
    for name,cols in sorted(COLUMNS.items()):
        previous=None;count=0;h=hashlib.sha256()
        with (directory/(name+".jsonl")).open("wb") as f:
            for row in tables[name]:
                if len(row)!=len(cols) or (previous is not None and row[0]<=previous):raise ValueError("Native row key/order mismatch "+name)
                previous=row[0];count+=1
                d={}
                for k,v in zip(cols,row):
                    if isinstance(v,bytes):
                        logical_bytes+=len(v);d[k]="\\x"+v.hex()
                    else:
                        logical_bytes+=len(json.dumps(v,ensure_ascii=False).encode());d[k]=v
                line=(json.dumps(d,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode()
                f.write(line);h.update(line)
        inventory[name]={"rows":count,"sha256":h.hexdigest()}
        identity.update(name.encode()+b"\0"+h.digest())
    result={"format":"frt-native-rows-v1","tables":inventory,"sha256":identity.hexdigest(),"source_bytes":logical_bytes}
    (directory/"manifest.json").write_text(json.dumps(result,sort_keys=True))
    return result

def build_native(collection,directory,roster):
    source,store_rows=(load_direct_source(collection) if isinstance(collection,StateCollection) else load_serving_source(collection))
    enc=zstd.ZstdCompressor(level=22,write_content_size=True)
    pools=_build_token_pools(source)
    chunks,history,sc,hc,shared_uuids,descs,c1,c2,active=_pack_v3_records(source,pools,store_sort_key=geographic_key)
    indexes,searchable=build_frontend_blocks(source,pools,active,sc,hc,enc,roster,roster["source"])
    dictionaries=_dictionary(enc,pools,c1,c2,descs,source)
    uuids=[_packed(enc,pack_uuids_122(shared_uuids[i:i+UUID_CHUNK_SIZE])) for i in range(0,len(shared_uuids),UUID_CHUNK_SIZE)]
    shops=[_packed(enc,c) for c in chunks]
    histories=[_packed(enc,history[i:i+HISTORY_CHUNK_SIZE]) for i in range(0,len(history),HISTORY_CHUNK_SIZE)]
    meta=dict(source.meta_rows);counts=dict(meta["counts"])
    counts.update(prices=len(pools.pid_remap),searchable_links=searchable,frontend_index_bytes=sum(map(len,indexes.values())),
        uuid_chunks=len(uuids),shop_chunks=len(shops),history_chunks=len(histories))
    meta.update(format=FORMAT,inventory_source="compact-web-v10-candidate",inventory_materialized=False,counts=counts,
        dictionary_segment=DICT_SEGMENT,product_columns=list(PRODUCT_COLUMNS),delivery_source=roster["source"])
    tables={
        "relational_meta":((k,json.dumps(v,ensure_ascii=False,sort_keys=True)) for k,v in sorted(meta.items())),
        "relational_stores":sorted(store_rows,key=lambda r:r[0]),
        "relational_prices":((new,*source.price_rows[old]) for old,new in sorted(pools.pid_remap.items(),key=lambda kv:kv[1])),
        "relational_frontend_index":sorted(indexes.items()),"dictionary":sorted(dictionaries.items()),
        "uuid_chunks":enumerate(uuids,1),"shop_chunks":enumerate(shops,1),"history_chunks":enumerate(histories,1)}
    result=write_native(directory,tables)
    for table,key in (("relational_stores","stores"),("relational_prices","prices"),("uuid_chunks","uuid_chunks"),("shop_chunks","shop_chunks"),("history_chunks","history_chunks")):
        if result["tables"][table]["rows"]!=counts[key]:raise ValueError("Native source count mismatch "+table)
    return {**result,"batch":meta["batch"],"counts":counts}
