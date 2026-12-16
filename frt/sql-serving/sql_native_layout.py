"""Native SQL serving layout, keeping compact details but removing duplicate V10 frontend indexes.
Input may be the verified read-only SQLite fixture or DB16 native row directory.
No network or database writes.
"""
import base64,hashlib,json,sqlite3,sys,urllib.parse
from pathlib import Path
from contextlib import nullcontext
import msgpack,zstandard
from sql_native_codec import encode,decode
from sql_native_adaptive import rewrite as adaptive_rewrite, verify as adaptive_verify
from publish import SOURCE_COLUMNS,dump,hexbyte
D=zstandard.ZstdDecompressor()
def unpack(b):return msgpack.unpackb(D.decompress(b),raw=False,strict_map_key=False)
def unpack_raw(b):return msgpack.unpackb(b,raw=False,strict_map_key=False)
def leb(b):
    out=[];x=s=0
    for v in b:
        x|=(v&127)<<s
        if v&128:s+=7
        else:out.append(x);x=s=0
    if s:raise ValueError('truncated leb128')
    return out
def accum(a):
    x=0
    for v in a:x+=v;yield x
def col(c,n):
    k,v=c
    if k==0:return v
    if k==1:return [v]*n
    if k==2:return list(accum(v))
    if k==3:return [(v[i>>3]>>(i&7))&1 for i in range(n)]
    if k==4:
        d,ex=v;out=[d]*n
        for i,x in ex:out[i]=x
        return out
    if k==5:return list(v)
    if k==6:
        d,idx,vals=v;out=[d]*n
        for i,x in zip(accum(leb(idx)),vals):out[i]=x
        return out
    raise ValueError('unknown column '+str(k))
def native_col(c):
    k,v=c
    if k==2:return [0,list(accum(v))]
    if k==4:return [6,[v[0],[x[0] for x in v[1]],[x[1] for x in v[1]]]]
    if k==6:return [6,[v[0],list(accum(leb(v[1]))),v[2]]]
    return c
def utf8_dict(raw,cjk):
    pref,big,lens,suffix=raw;lengths=leb(lens)
    assert len(pref)==len(lengths)
    prev=b'';off=0;bi=0;result=[]
    c1,c2=cjk;pages=(len(c2)+255)//256;base=128+pages
    for p,n in zip(pref,lengths):
        if p==255:p=big[bi];bi+=1
        cur=prev[:p]+suffix[off:off+n];off+=n;prev=cur;i=0;chars=[]
        while i<len(cur):
            b=cur[i]
            if b<128:chars.append(chr(b));i+=1
            elif b<base:chars.append(c2[((b-128)<<8)|cur[i+1]]);i+=2
            elif b<254:chars.append(c1[b-base]);i+=1
            elif b==254:chars.append(chr((cur[i+1]<<8)|cur[i+2]));i+=3
            else:chars.append(chr((cur[i+1]<<16)|(cur[i+2]<<8)|cur[i+3]));i+=4
        text=''.join(chars)
        # JS uses UTF-16; combine any explicit surrogate pairs before UTF-8 encoding.
        text=text.encode('utf-16-le','surrogatepass').decode('utf-16-le')
        result.append(text)
    assert off==len(suffix)
    return result
def uuid_bytes(pack):
    n,tags,bits,ex=pack
    assert len(tags)==n
    result=bytearray();pos=ei=0
    for t in tags:
        if t==2:
            u=bytes(ex[ei]);ei+=1
        else:
            assert t in (0,1)
            start=pos//8;end=(pos+122+7)//8
            v=(int.from_bytes(bits[start:end],'big')>>(end*8-pos-122))&((1<<122)-1)
            pos+=122
            u=(((v>>74)<<80)|((4+t)<<76)|(((v>>62)&0xfff)<<64)|(2<<62)|(v&((1<<62)-1))).to_bytes(16,'big')
        assert len(u)==16;result.extend(u)
    assert ei==len(ex)
    return bytes(result)
STRIP_SHOP_COLS={2:[1,0],14:[1,0],26:[1,-1],27:[1,0],28:[1,0],29:[1,0],30:[1,0],31:[1,0],32:[1,0],38:[1,-1],39:[1,-1],40:[-1],41:[1,0]}
def slim_shop_chunk(chunk):
    _seq,_rep,descs,recs=chunk
    out=[]
    for st,cols,_off in recs:
        c=[b'',[],*cols[2:]]
        for idx,val in STRIP_SHOP_COLS.items():
            if idx<len(c):c[idx]=val
        out.append([st,c,0])
    return [b'',b'',descs,out]
def shop_chunk(raw,cjk):
    seq,rep,descs,recs=raw
    out=[];off=0
    for st,cols in recs:
        c=[cols[0],leb(cols[1])]
        c.extend(v if i==40 else native_col(v) for i,v in enumerate(cols[2:],2))
        out.append([st,c,off])
        off+=sum(x.bit_count() for x in cols[0])
    seq=uuid_bytes(seq);rep=uuid_bytes(rep)
    assert off*16==len(seq)
    return slim_shop_chunk([seq,rep,utf8_dict(descs,cjk),out])
def history_rec(rec):
    if not rec:return []
    masks,ords,nvars,mids,menus,exM,exP,exBuy,exFree,exRaw=rec
    k,v=ords;n=1 if k==1 else len(v)
    ids=col(ords,n);nv=col(nvars,n);total=sum(nv)
    assert ids==sorted(ids) and len(ids)==len(set(ids))
    m=col(menus,total)
    # Keep sparse menu exceptions and column encoding; do not expand every
    # variant into a separate tree. Indices permit binary search at read time.
    one=[i for i,v in enumerate(m) if v==-1]
    two=[i for i,v in enumerate(m) if v==-2]
    three=[i for i,v in enumerate(m) if v==-3]
    combined=sorted(one+two)
    offsets=[0,*accum(nv)]
    assert len(ids)==n and offsets[-1]==total
    return [ids,offsets,native_col(mids),native_col(menus),masks,
            one,two,three,combined,native_col(exM),native_col(exP),
            native_col(exBuy),native_col(exFree),exRaw]
def history_chunk(raw):return [history_rec(x) for x in raw]
def url(rem,name,uuid):
    prefix='https://www.ubereats.com/tw/store/'
    if isinstance(rem,list):
        v=rem[0]
        return None if v is None else '' if v=='' else v[1:] if v.startswith('!') else prefix+v
    return prefix+urllib.parse.quote((name or '') if rem is None else rem,safe="~!*'()")+'/'+base64.urlsafe_b64encode(uuid).decode().rstrip('=')
def read_source(src,*,raw=False):
    if src.is_dir():
        manifest=json.loads((src/'manifest.json').read_text()) if raw else None
        for t,cols in SOURCE_COLUMNS.items():
            binary=raw and 'payload' in cols
            h=hashlib.sha256();offset=0
            with (src/(t+'.jsonl')).open() as f, (
                (src/(t+'.bin')).open('rb') if binary else nullcontext()
            ) as blob:
                rows=[]
                for line in f:
                    d=json.loads(line)
                    for k in ('uuid','payload'):
                        if k not in d:continue
                        if binary and k=='payload':
                            start,size=d[k]
                            if type(start) is not int or type(size) is not int or start!=offset or size<=0:
                                raise ValueError('Invalid binary payload range '+t)
                            value=blob.read(size)
                            if len(value)!=size:raise ValueError('Truncated binary payload '+t)
                            offset+=size;h.update(value);d[k]=value
                        else:d[k]=bytes.fromhex(d[k][2:])
                    rows.append(d)
                if binary and (blob.read(1) or offset!=manifest['tables'][t]['payload_bytes']
                               or h.hexdigest()!=manifest['tables'][t]['payload_sha256']):
                    raise ValueError('Binary payload identity mismatch '+t)
            yield t,rows
    else:
        with sqlite3.connect(src.resolve().as_uri()+'?mode=ro',uri=True) as db:
            db.row_factory=sqlite3.Row
            for t,cols in SOURCE_COLUMNS.items():yield t,[dict(r) for r in db.execute(f'SELECT * FROM {t} ORDER BY {cols[0]}')]
def transform(src,dst):
    manifest=json.loads((src/'manifest.json').read_text()) if src.is_dir() else {}
    raw=manifest.get('format')=='frt-native-transient-msgpack-v1'
    native_details=raw and manifest.get('detail_codec')=='native-indexed-v2'
    direct_search=raw and manifest.get('search_codec')=='sql-store-columns-v1'
    plain_dictionary=raw and manifest.get('dictionary_codec')=='plain-text-msgpack-v1'
    if native_details!=plain_dictionary:raise ValueError('Inconsistent transient SQL codecs')
    decode_payload=unpack_raw if raw else unpack
    tables=dict(read_source(src,raw=raw))
    meta={r['key']:json.loads(r['value']) for r in tables['relational_meta']}
    assert meta['format']=='foodradar-relational-overlay-v10'
    dictionary={r['key']:decode_payload(r['payload']) for r in tables['dictionary']}
    cjk=None if plain_dictionary else dictionary['__cjk']
    index=tables['relational_frontend_index']
    stores={r['id']:r for r in tables['relational_stores']}
    headers={};deals={};direct_deals={};n_products=0;n_deals=0
    mf=next(decode_payload(r['payload']) for r in index if r['key']=='geo_manifest')
    header_keys={x[0] for x in mf['headers']}
    product_keys={x[0] for x in mf['products']}
    for row in index:
        k=row['key']
        if k in header_keys:
            for h in decode_payload(row['payload']):
                h=list(h);id0=h[0];st=stores[id0];h[5]=url(h[5],st['name'],st['uuid'])
                assert id0 not in headers
                headers[id0]=h
        elif direct_search and k.startswith('sql-deal:'):
            sid=int(k.split(':')[1])
            if sid in direct_deals or sid not in stores:raise ValueError('Invalid direct deal store')
            direct_deals[sid]=row['payload']
        elif k in product_keys:
            # The search projection already contains every searchable column.
            # Only the historical-deal date and card are absent from that projection.
            v,n,cols=decode_payload(row['payload']);assert v==10 and len(cols)==13
            ids=col(cols[0],n);ords=col(cols[1],n);flags=col(cols[5],n)
            n_products+=n
            dates=col(cols[11],n);cards=col(cols[12],n)
            for id0,ord0,f,date,card in zip(ids,ords,flags,dates,cards):
                if f&2:
                    assert card is not None
                    deals.setdefault(id0,[]).append([ord0,date,card]);n_deals+=1
    if direct_search:
        if product_keys:raise ValueError('Unexpected legacy search blocks')
        n_products=manifest['search_rows']['products'];n_deals=manifest['search_rows']['deals']
    assert len(headers)==len(stores)==meta['counts']['stores']
    assert n_products==meta['counts']['searchable_links']
    newindex=[]
    for seg in sorted({i//256 for i in headers}):
        hs=[headers.get(seg*256+i) for i in range(256)]
        newindex.append({'key':'h:'+str(seg),'payload':encode(hs)})
    for id0,rows in sorted(deals.items()):
        rows.sort(key=lambda r:r[0])
        assert len({r[0] for r in rows})==len(rows)
        newindex.append({'key':'d:'+str(id0),'payload':encode(rows)})
    if direct_search:
        newindex.extend({'key':'d:'+str(sid),'payload':payload} for sid,payload in sorted(direct_deals.items()))
    tables['relational_frontend_index']=newindex
    # The old compressed V10 index is never published. Report the final index size.
    meta['counts']['frontend_index_bytes']=sum(len(r['payload']) for r in newindex)
    for r in tables['relational_meta']:
        if r['key']=='counts':r['value']=json.dumps(meta['counts'],ensure_ascii=False,sort_keys=True)
    newdict=[]
    for k,v in dictionary.items():
        if k=='__cjk':continue
        if k=='shared_descs':
            vals=v if plain_dictionary else utf8_dict(v,cjk)
            for seg in range(0,len(vals),2048):
                newdict.append({'key':'shared_descs:'+str(seg//2048),'payload':encode(vals[seg:seg+2048])})
            continue
        if not plain_dictionary and k.startswith(('product_name:','category:')):v=utf8_dict(v,cjk)
        newdict.append({'key':k,'payload':encode(v)})
    tables['dictionary']=newdict
    tables['uuid_chunks']=[]
    if not native_details:
        for r in tables['shop_chunks']:r['payload']=encode(shop_chunk(decode_payload(r['payload']),cjk))
        for r in tables['history_chunks']:r['payload']=encode(history_chunk(decode_payload(r['payload'])))
    else:
        for r in tables['shop_chunks']:r['payload']=encode(slim_shop_chunk(decode(r['payload'])))
    tables['relational_meta'].append({'key':'sql_reader_format','value':json.dumps('native-indexed-v2')})
    # Adaptive indexed V3 containers. The full cold-path experiment passed exact
    # scalar/tree equality and existing RPC hashes. Normalize history only inside
    # its own indexed chunks: global pooling increases physical PG capacity.
    # UUID vectors remain exact binary values.
    for t in ('dictionary','relational_frontend_index','shop_chunks','history_chunks'):
        old_bytes=new_bytes=changed=0
        for r in tables[t]:
            old=r['payload'];new=adaptive_rewrite(old);adaptive_verify(old,new)
            old_bytes+=len(old);new_bytes+=len(new);changed+=old!=new
            r['payload']=new
        print('FRT_ADAPTIVE_CODEC='+json.dumps({'table':t,'before':old_bytes,'after':new_bytes,'changed':changed}),flush=True)
    # Record actual final logical frontend-index bytes, not the pre-codec estimate.
    meta['counts']['frontend_index_bytes']=sum(len(r['payload']) for r in tables['relational_frontend_index'])
    for r in tables['relational_meta']:
        if r['key']=='counts':r['value']=json.dumps(meta['counts'],ensure_ascii=False,sort_keys=True)
    tables['relational_meta'].append({'key':'sql_storage_format','value':json.dumps('frt-normalized-indexed-v3')})
    # Bound each immutable upload row to 1.5 MB bytea (3 MB in hex transport).
    # Split the few larger binary trees losslessly; retain deterministic part IDs.
    for t in ('dictionary','relational_frontend_index','shop_chunks','history_chunks'):
        rows=[]
        for r in tables[t]:
            payload=r['payload'];parts=[payload[i:i+1500000] for i in range(0,len(payload),1500000)] or [b'']
            if len(parts)>1:print('FRT_NATIVE_SPLIT',t,len(payload),len(parts),flush=True)
            if t in ('shop_chunks','history_chunks'):
                assert len(parts)<1024
                rows.extend({'id':r['id']*1024+i,'payload':p} for i,p in enumerate(parts))
            else:
                rows.extend({'key':r['key'] if i==0 else r['key']+':part:'+str(i).zfill(4),'payload':p} for i,p in enumerate(parts))
        tables[t]=rows
    dst.mkdir(parents=True,exist_ok=False);identity=hashlib.sha256();spec={};logical=0
    for t,rows in sorted(tables.items()):
        rows.sort(key=lambda r:r[SOURCE_COLUMNS[t][0]])
        h=hashlib.sha256()
        with (dst/(t+'.jsonl')).open('wb') as f:
            for r in rows:
                d={}
                for k in SOURCE_COLUMNS[t]:
                    v=r[k]
                    if isinstance(v,bytes):logical+=len(v);d[k]=hexbyte(v)
                    else:logical+=len(dump(v).encode());d[k]=v
                line=(json.dumps(d,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode()
                h.update(line);f.write(line)
        spec[t]={'rows':len(rows),'sha256':h.hexdigest()};identity.update(t.encode()+b'\0'+h.digest())
    result={'format':'frt-native-rows-v1','tables':spec,'sha256':identity.hexdigest(),'source_bytes':logical}
    (dst/'manifest.json').write_text(json.dumps(result,sort_keys=True))
    print('FRT_NATIVE_LAYOUT='+json.dumps({'stores':len(headers),'products':n_products,'deal_rows':n_deals,'logical_bytes':logical,'tables':{k:v['rows'] for k,v in spec.items()}}),flush=True)
if __name__=='__main__':transform(Path(sys.argv[1]),Path(sys.argv[2]))
