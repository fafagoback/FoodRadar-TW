"""DB16 transient shard projection, with an offline native-codec compatibility path.

Use the same pinned FR packing primitives and verified worker State. The CF
path uses fast per-chunk MessagePack instead of the retired SQL detail codec.
Small index sidecars remain for the pinned Node geometry/ranking projection.
"""
import base64,hashlib,json,sys,uuid
from contextlib import nullcontext
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"src/fr_db"),str(ROOT/"scripts")]
import zstandard as zstd
import msgpack
import time
from compact_web_v10 import (FORMAT,DICT_SEGMENT,PRODUCT_COLUMNS,_build_token_pools,
    _pack_v3_records,geographic_key,build_frontend_blocks,_dictionary,_packed,
    pack_uuids_122,UUID_CHUNK_SIZE,HISTORY_CHUNK_SIZE)
from direct_state import StateCollection, load_serving_source as load_direct_source
from fr_db.compact_web_adapter import load_serving_source
from sql_native_codec import encode
from compact_web_v2_codecs import num_dec


def _leb(b):
    out = []; x = s = 0
    for v in b:
        x |= (v & 127) << s
        if v & 128: s += 7
        else: out.append(x); x = s = 0
    if s: raise ValueError("truncated leb128")
    return out


def _accum(a):
    x = 0
    for v in a:
        x += v
        yield x


def _col(c, n):
    k, v = c
    if k == 0: return v
    if k == 1: return [v] * n
    if k == 2: return list(_accum(v))
    if k == 3: return [(v[i >> 3] >> (i & 7)) & 1 for i in range(n)]
    if k == 4:
        d, ex = v; out = [d] * n
        for i, x in ex: out[i] = x
        return out
    if k == 5: return list(v)
    if k == 6:
        d, idx, vals = v; out = [d] * n
        for i, x in zip(_accum(_leb(idx)), vals): out[i] = x
        return out
    raise ValueError("unknown column " + str(k))


def _native_col(c):
    k, v = c
    if k == 2: return [0, list(_accum(v))]
    if k == 4: return [6, [v[0], [x[0] for x in v[1]], [x[1] for x in v[1]]]]
    if k == 6: return [6, [v[0], list(_accum(_leb(v[1]))), v[2]]]
    return c


def _utf8_dict(raw, cjk):
    pref, big, lens, suffix = raw; lengths = _leb(lens)
    assert len(pref) == len(lengths)
    prev = b""; off = 0; bi = 0; result = []
    c1, c2 = cjk; pages = (len(c2) + 255) // 256; base = 128 + pages
    for p, n in zip(pref, lengths):
        if p == 255: p = big[bi]; bi += 1
        cur = prev[:p] + suffix[off:off + n]; off += n; prev = cur; i = 0; chars = []
        while i < len(cur):
            b = cur[i]
            if b < 128: chars.append(chr(b)); i += 1
            elif b < base: chars.append(c2[((b - 128) << 8) | cur[i + 1]]); i += 2
            elif b < 254: chars.append(c1[b - base]); i += 1
            elif b == 254: chars.append(chr((cur[i + 1] << 8) | cur[i + 2])); i += 3
            else: chars.append(chr((cur[i + 1] << 16) | (cur[i + 2] << 8) | cur[i + 3])); i += 4
        text = "".join(chars)
        text = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le")
        result.append(text)
    assert off == len(suffix)
    return result


_STRIP_SHOP_COLS = {2: [1, 0], 14: [1, 0], 26: [1, -1], 27: [1, 0], 28: [1, 0], 29: [1, 0], 30: [1, 0], 31: [1, 0], 32: [1, 0], 38: [1, -1], 39: [1, -1], 40: [-1], 41: [1, 0]}


def shop_chunk(raw, cjk, *, plain_descs=False):
    _seq, _rep, descs, recs = raw
    out = []
    for st, cols in recs:
        c = [b"", []]
        c.extend(v if i == 40 else _native_col(v) for i, v in enumerate(cols[2:], 2))
        for idx, val in _STRIP_SHOP_COLS.items():
            if idx < len(c): c[idx] = val
        out.append([st, c, 0])
    return [b"", b"", [plain_text(s) for s in descs] if plain_descs else _utf8_dict(descs, cjk), out]


def _history_rec(rec):
    if not rec: return []
    masks, ords, nvars, mids, menus, exM, exP, exBuy, exFree, exRaw = rec
    k, v = ords; n = 1 if k == 1 else len(v)
    ids = _col(ords, n); nv = _col(nvars, n); total = sum(nv)
    assert ids == sorted(ids) and len(ids) == len(set(ids))
    m = _col(menus, total)
    one = [i for i, v in enumerate(m) if v == -1]
    two = [i for i, v in enumerate(m) if v == -2]
    three = [i for i, v in enumerate(m) if v == -3]
    combined = sorted(one + two)
    offsets = [0, *_accum(nv)]
    assert len(ids) == n and offsets[-1] == total
    return [ids, offsets, _native_col(mids), _native_col(menus), masks,
            one, two, three, combined, _native_col(exM), _native_col(exP),
            _native_col(exBuy), _native_col(exFree), exRaw]


def history_chunk(raw):
    return [_history_rec(x) for x in raw]


def search_number(encoded):
    value=num_dec(encoded) or 0
    # Match JSON.stringify of the old JS projection, including integer numbers.
    return int(value) if value==int(value) else value


class SqlStoreWriter:
    """Consume canonical product rows once, in store/ordinal order."""
    def __init__(self, path, *, detail_encoder=encode):
        self.detail_encoder=detail_encoder
        self.payloads={};self.directory=[];self.sid=None;self.rows=[];self.deals=[]
        self.products=0;self.deal_count=0;self.out=path.open('wb')
        self.hash=hashlib.sha256();self.bytes=0
    def add(self,group,row):
        sid,ordinal=row[:2]
        if self.sid!=sid:
            self.flush();self.sid=sid
        if ordinal!=len(self.rows):raise ValueError('Noncontiguous SQL product ordinal')
        self.rows.append([*row[2:6],search_number(row[6]),search_number(row[7]),
                          search_number(row[10]),*row[8:10]])
        if row[5]&2:
            if row[12] is None:raise ValueError('Missing deal card')
            self.deals.append([ordinal,row[11],row[12]])
    def flush(self):
        if not self.rows:return
        data=(json.dumps([self.sid,*map(list,zip(*self.rows))],ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n').encode()
        self.out.write(data);self.hash.update(data);self.bytes+=len(data)
        self.products+=len(self.rows);self.rows.clear()
        if self.deals:
            self.payloads['sql-deal:'+str(self.sid)]=self.detail_encoder(self.deals)
            self.deal_count+=len(self.deals);self.deals.clear()
    def finish(self):
        self.flush();self.out.close()

COLUMNS={
 "relational_meta":("key","value"),
 "relational_stores":("id","uuid","name","city","locality","lat","lon","rating","review_count","active"),
 "relational_prices":("id","original_cents","effective_cents","quantity","promotion"),
 "relational_frontend_index":("key","payload"),"dictionary":("key","payload"),
 "uuid_chunks":("id","payload"),"shop_chunks":("id","payload"),"history_chunks":("id","payload")
}
TRANSIENT_FORMAT = 'frt-native-transient-msgpack-v1'

class RawMessagePack:
    """The pinned encoder already serialized the value; never compress temporary blocks."""
    def compress(self, data):
        return data


def write_native(directory,tables,*,raw_payloads=False,native_details=False,search_writer=None,detail_codec="native-indexed-v2"):
    directory=Path(directory)
    if search_writer is None:directory.mkdir(parents=True,exist_ok=False)
    inventory={};identity=hashlib.sha256();logical_bytes=0
    if set(tables)!=set(COLUMNS):raise ValueError("Invalid native table inventory")
    for name,cols in sorted(COLUMNS.items()):
        previous=None;count=0;h=hashlib.sha256()
        binary = raw_payloads and 'payload' in cols
        blob_hash=hashlib.sha256();offset=0
        with (directory/(name+".jsonl")).open("wb") as f, (
            (directory/(name+".bin")).open('wb') if binary else nullcontext()
        ) as blob:
            for row in tables[name]:
                if len(row)!=len(cols) or (previous is not None and row[0]<=previous):raise ValueError("Native row key/order mismatch "+name)
                previous=row[0];count+=1
                d={}
                for k,v in zip(cols,row):
                    if binary and k=='payload':
                        if not isinstance(v,bytes):raise ValueError('Expected MessagePack bytes')
                        d[k]=[offset,len(v)];offset+=len(v);logical_bytes+=len(v)
                        blob.write(v);blob_hash.update(v)
                    elif isinstance(v,bytes):
                        logical_bytes+=len(v);d[k]="\\x"+v.hex()
                    else:
                        logical_bytes+=len(json.dumps(v,ensure_ascii=False).encode());d[k]=v
                line=(json.dumps(d,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode()
                f.write(line);h.update(line)
        inventory[name]={"rows":count,"sha256":h.hexdigest()}
        identity.update(name.encode()+b"\0"+h.digest())
        if binary:
            inventory[name].update(payload_bytes=offset,payload_sha256=blob_hash.hexdigest())
            identity.update(blob_hash.digest())
    result={"format":TRANSIENT_FORMAT if raw_payloads else "frt-native-rows-v1","tables":inventory,"sha256":identity.hexdigest(),"source_bytes":logical_bytes}
    if native_details:
        result['detail_codec']=detail_codec
        result['dictionary_codec']='plain-text-msgpack-v1'
    if search_writer is not None:
        result['search_codec']='sql-store-columns-v1'
        result['search_rows']={'bytes':search_writer.bytes,'sha256':search_writer.hash.hexdigest(),'products':search_writer.products,'deals':search_writer.deal_count}
    (directory/"manifest.json").write_text(json.dumps(result,sort_keys=True))
    return result

def plain_text(s):
    # Preserve the original CJK decoder's Unicode scalar normalization.
    return s.encode('utf-16-le','surrogatepass').decode('utf-16-le')


def direct_dictionary(enc,pools,descs,source):
    result={'__tokens':_packed(enc,{k:getattr(pools,'sorted_'+k) for k in
                 ('ts','ptype','ev','pdir','avail','npromo','clabel')}),
            'shared_descs':_packed(enc,[plain_text(s) for s in descs])}
    for key,strings in (('product_name',pools.sorted_names),('category',pools.sorted_cats)):
        for start in range(0,len(strings),DICT_SEGMENT):
            result[f'{key}:{start//DICT_SEGMENT:06d}']=_packed(enc,[plain_text(s) for s in strings[start:start+DICT_SEGMENT]])
    for key in ('__crawl_batches','__batch_keys','__metadata'):
        result[key]=_packed(enc,source.dicts[key])
    return result


def direct_uuids(values):
    if any(not isinstance(v,(bytes,bytearray,memoryview)) or len(v)!=16 for v in values):
        raise ValueError('Invalid shared UUID')
    return b''.join(values)


def static_column(values, *, allow_split_ex=False):
    # Transient columns are immediately decoded by build_shards. Avoid serializing
    # several candidate compression formats per column just to pick a winner.
    if not values:
        return [0, values]
    first = values[0]
    if type(first) in (int, str, bytes, type(None)):
        if all(type(v) is type(first) and v == first for v in values):
            return [1, first]
        if len(values) > 12 and values.count(first) * 8 >= len(values) * 7:
            return [4, [first, [[i,v] for i,v in enumerate(values)
                                if type(v) is not type(first) or v != first]]]
    if all(type(v) is int and 0 <= v <= 255 for v in values):
        return [5, bytes(values)]
    return [0, values]


def _uuid_bytes(value):
    if isinstance(value, (bytes, bytearray, memoryview)) and len(value) == 16:
        return bytes(value)
    if isinstance(value, str):
        try:
            return uuid.UUID(value).bytes
        except ValueError:
            return None
    return None


def _uuid_str(value):
    raw = _uuid_bytes(value)
    return str(uuid.UUID(bytes=raw)) if raw is not None else None


def _uuid_b64(value):
    raw = _uuid_bytes(value)
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") if raw is not None else None


def _pick_link_uuids(sec_values, sub_values):
    secs = [u for u in (_uuid_str(v) for v in (sec_values if isinstance(sec_values, list) else [])) if u]
    subs = [u for u in (_uuid_str(v) for v in (sub_values if isinstance(sub_values, list) else [])) if u]
    if not secs or not subs:
        return None, None
    sec, sub = secs[0], subs[0]
    if sub == sec and len(secs) == 1:
        sub = next((u for u in subs if u != sec), sub)
    return sec, sub


def _write_item_links(path, source, active):
    with path.open("wb") as out:
        for _, _, _, s, rows in active:
            if not rows:
                continue
            sid = int(s[0])
            raw_id = source.store_rows[sid]
            _, prows = source.raw_stores[raw_id]
            uuids = []
            umap = {}
            entries = []
            for ord0, p in enumerate(rows):
                r = prows[int(p[0])]
                item_b64 = _uuid_b64(source.get_p(r, "product_uuid"))
                if not item_b64:
                    continue
                cw = source.get_p(r, "catalog_web") or {}
                if isinstance(cw, str):
                    try:
                        cw = json.loads(cw)
                    except ValueError:
                        cw = {}
                if not isinstance(cw, dict):
                    continue
                sec, sub = _pick_link_uuids(cw.get("section_uuids"), cw.get("subsection_uuids"))
                if not sec or not sub:
                    continue
                si = umap.get(sec)
                if si is None:
                    si = len(uuids); umap[sec] = si; uuids.append(sec)
                sbi = umap.get(sub)
                if sbi is None:
                    sbi = len(uuids); umap[sub] = sbi; uuids.append(sub)
                entries.append([ord0, item_b64, si, sbi])
            if entries:
                out.write((json.dumps([sid, uuids, entries], ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))


def build_native(collection,directory,roster,*,legacy_compressed=False,static=False,direct_static=False):
    if direct_static and not static:
        raise ValueError("Direct static codec requires static mode")
    # MessagePack is only a local transient, not the public gzip format.
    # Retain the previous native codec for parity and rollback.
    detail_encoder = (lambda value: msgpack.packb(value, use_bin_type=True)) if direct_static else encode
    start = time.monotonic()
    timings = {}
    if static and legacy_compressed:
        raise ValueError("Static projection requires the direct codec")
    source,store_rows=(load_direct_source(collection,static_only=direct_static) if isinstance(collection,StateCollection) else load_serving_source(collection))
    enc=zstd.ZstdCompressor(level=22,write_content_size=True) if legacy_compressed else RawMessagePack()
    timings["source_load"] = time.monotonic()-start
    start = time.monotonic()
    pools=_build_token_pools(source)
    timings["token_pools"] = time.monotonic()-start
    start = time.monotonic()
    chunks,history,sc,hc,shared_uuids,descs,c1,c2,active=_pack_v3_records(source,pools,store_sort_key=geographic_key, static_columns=static_column if static else None)
    timings["pack_records"] = time.monotonic()-start
    start = time.monotonic()
    search_writer=None
    if legacy_compressed:
        indexes,searchable=build_frontend_blocks(source,pools,active,sc,hc,enc,roster,roster["source"])
    else:
        directory=Path(directory);directory.mkdir(parents=True,exist_ok=False)
        _write_item_links(directory/'item-links.jsonl', source, active)
        search_writer=SqlStoreWriter(directory/'search.jsonl', detail_encoder=detail_encoder)
        try:
            indexes,searchable=build_frontend_blocks(source,pools,active,sc,hc,enc,roster,roster["source"],
                                                     writer_factory=lambda _:search_writer)
        finally:
            search_writer.out.close()
        if search_writer.products!=searchable:raise ValueError('Direct search count mismatch')
    timings["search_links"] = time.monotonic()-start
    start = time.monotonic()
    if legacy_compressed:
        dictionaries=_dictionary(enc,pools,c1,c2,descs,source)
        uuids=[_packed(enc,pack_uuids_122(shared_uuids[i:i+UUID_CHUNK_SIZE])) for i in range(0,len(shared_uuids),UUID_CHUNK_SIZE)]
        shops=[_packed(enc,c) for c in chunks]
        histories=[_packed(enc,history[i:i+HISTORY_CHUNK_SIZE]) for i in range(0,len(history),HISTORY_CHUNK_SIZE)]
    else:
        # Detail/history chunks are only consumed by Python; the static path
        # does not need the legacy indexable SQL tree codec.
        dictionaries=direct_dictionary(enc,pools,descs,source)
        uuids=[direct_uuids(shared_uuids[i:i+UUID_CHUNK_SIZE]) for i in range(0,len(shared_uuids),UUID_CHUNK_SIZE)]
        # Consume each detail chunk once. The direct MessagePack payload is
        # immediately written by write_native, not held alongside all raw chunks.
        if direct_static:
            def shop_frames():
                for i in range(len(chunks)):
                    c = chunks[i]
                    chunks[i] = None
                    yield detail_encoder(shop_chunk(c,(c1,c2),plain_descs=True))
            def history_frames():
                for i in range(0,len(history),HISTORY_CHUNK_SIZE):
                    group = history[i:i+HISTORY_CHUNK_SIZE]
                    history[i:i+HISTORY_CHUNK_SIZE] = [None] * len(group)
                    yield detail_encoder(history_chunk(group))
            shops, histories = shop_frames(), history_frames()
        else:
            shops=[detail_encoder(shop_chunk(c,(c1,c2),plain_descs=static)) for c in chunks]
            histories=[detail_encoder(history_chunk(history[i:i+HISTORY_CHUNK_SIZE])) for i in range(0,len(history),HISTORY_CHUNK_SIZE)]
    meta=dict(source.meta_rows);counts=dict(meta["counts"])
    counts.update(prices=len(pools.pid_remap),searchable_links=searchable,frontend_index_bytes=sum(map(len,indexes.values())),
        uuid_chunks=len(uuids),shop_chunks=len(chunks),history_chunks=(len(history)+HISTORY_CHUNK_SIZE-1)//HISTORY_CHUNK_SIZE)
    meta.update(format=FORMAT,inventory_source="compact-web-v10-candidate",inventory_materialized=False,counts=counts,
        dictionary_segment=DICT_SEGMENT,product_columns=list(PRODUCT_COLUMNS),delivery_source=roster["source"])
    tables={
        "relational_meta":((k,json.dumps(v,ensure_ascii=False,sort_keys=True)) for k,v in sorted(meta.items())),
        "relational_stores":sorted(store_rows,key=lambda r:r[0]),
        "relational_prices":((new,*source.price_rows[old]) for old,new in sorted(pools.pid_remap.items(),key=lambda kv:kv[1])),
        "relational_frontend_index":sorted(indexes.items()),"dictionary":sorted(dictionaries.items()),
        "uuid_chunks":enumerate(uuids,1),"shop_chunks":enumerate(shops,1),"history_chunks":enumerate(histories,1)}
    timings["detail_encode"] = time.monotonic()-start
    start = time.monotonic()
    result=write_native(directory,tables,raw_payloads=not legacy_compressed,native_details=not legacy_compressed,search_writer=search_writer,
                        detail_codec="direct-msgpack-v1" if direct_static else "native-indexed-v2")
    timings["intermediate_write"] = time.monotonic()-start
    if static:
        print("FRT_NATIVE_STAGE_SECONDS="+json.dumps(timings),flush=True)
    for table,key in (("relational_stores","stores"),("relational_prices","prices"),("uuid_chunks","uuid_chunks"),("shop_chunks","shop_chunks"),("history_chunks","history_chunks")):
        if result["tables"][table]["rows"]!=counts[key]:raise ValueError("Native source count mismatch "+table)
    return {**result,"batch":meta["batch"],"counts":counts}
