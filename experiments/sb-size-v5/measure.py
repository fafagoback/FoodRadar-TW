"""V5: five independent lossless compression and storage variants.
Uses only the verified GitHub artifact and a disposable local PostgreSQL.
"""
import base64, hashlib, io, json, lzma, os, sqlite3, struct, sys, time
from collections import defaultdict
from pathlib import Path
import brotli
import zstandard as zstd
import msgpack
import psycopg
from psycopg import sql as S

src,out=Path(sys.argv[1]),Path(sys.argv[2])
method=sys.argv[3]
assert method in ('dictionary','xz9','solid16','dedup','geo_arrays'),method
db=sqlite3.connect(src.resolve().as_uri()+'?mode=ro',uri=True)
pg=psycopg.connect(autocommit=True)
cur=pg.cursor()
def execute(q,args=None):return cur.execute(q,args)
def scalar(q,args=None):return execute(q,args).fetchone()[0]
def ident(x):return S.Identifier(x).as_string(pg)
def qlist(x):return ','.join(map(ident,x))
def mb(x):return round(x/1e6,2)
def copy(t,cols,rows):
    with cur.copy('COPY '+ident(t)+' ('+qlist(cols)+') FROM STDIN') as c:
        for r in rows:c.write_row(r)
def measure():
    rows=execute("""SELECT relname,pg_table_size(c.oid),pg_indexes_size(c.oid),pg_total_relation_size(c.oid)
    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='frt_v5' AND c.relkind='r' ORDER BY relname""").fetchall()
    return dict(db_bytes=scalar('SELECT pg_database_size(current_database())'),table_bytes=sum(x[3] for x in rows),
        tables=[dict(name=n,data_bytes=d,index_bytes=i,total_bytes=t) for n,d,i,t in rows])
def pack(v):return msgpack.packb(v,use_bin_type=True)
def unpack(v):return msgpack.unpackb(v,raw=False,strict_map_key=False)
def sha(v):return hashlib.sha256(v).hexdigest()
def unz(b):
    with zstd.ZstdDecompressor().stream_reader(io.BytesIO(b)) as stream:return stream.read()
z=zstd.ZstdCompressor(level=22,write_content_size=True)
dictionaries={}
# Content-defined chunking within independently addressable blocks: duplicates
# are stored once, with references; output exactly reconstructs input bytes.
gear=[int.from_bytes(hashlib.sha256(bytes([i])).digest()[:8],'little') for i in range(256)]
def dedup_pack(raw):
    unique=[]; refs=[]; seen={}; start=0; h=0
    for i,b in enumerate(raw,1):
        h=((h<<1)+gear[b])&0xffffffffffffffff
        n=i-start
        if n>=1024 and ((h&4095)==0 or n>=16384):
            chunk=raw[start:i];start=i;h=0
            if chunk not in seen:seen[chunk]=len(unique);unique.append(chunk)
            refs.append(seen[chunk])
    if start<len(raw):
        chunk=raw[start:]
        if chunk not in seen:seen[chunk]=len(unique);unique.append(chunk)
        refs.append(seen[chunk])
    return pack([unique,refs])
def dedup_unpack(b):
    unique,refs=unpack(b)
    return b''.join(unique[i] for i in refs)
def encode(raw,ti):
    options=[(0,z.compress(raw)),(1,lzma.compress(raw,preset=6)),(2,brotli.compress(raw,quality=9))]
    if method=='xz9':
        options.append((1,lzma.compress(raw,preset=9|lzma.PRESET_EXTREME)))
    if method=='dictionary' and ti in dictionaries:
        opts=zstd.ZstdCompressor(level=22,dict_data=zstd.ZstdCompressionDict(dictionaries[ti]),write_content_size=True)
        options.append((3,opts.compress(raw)))
    if method=='dedup':
        reduced=dedup_pack(raw)
        if len(reduced)<len(raw):
            options.extend([(4,z.compress(reduced)),(5,lzma.compress(reduced,preset=6))])
    return min(options,key=lambda x:len(x[1]))
def decode(codec,b,ti):
    if codec==0:return unz(b)
    if codec==1:return lzma.decompress(b)
    if codec==2:return brotli.decompress(b)
    if codec==3:return zstd.ZstdDecompressor(dict_data=zstd.ZstdCompressionDict(dictionaries[ti])).decompress(b)
    if codec==4:return dedup_unpack(unz(b))
    if codec==5:return dedup_unpack(lzma.decompress(b))
    raise ValueError('unknown codec')
assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'
ptr=json.loads((out/'pointer.json').read_text())
baseline=scalar('SELECT pg_database_size(current_database())')
report={'batch':ptr['batch'],'source_bytes':src.stat().st_size,'baseline_db_bytes':baseline,
        'variants':{},'method':method,'status':'running'}
def save():
    (out/('report-v5-'+method+'.json')).write_text(json.dumps(report,ensure_ascii=False,indent=2))
    print('V5_MEASUREMENT='+json.dumps(report,ensure_ascii=False),flush=True)
geo=json.loads((out/'geo.json').read_text())
expected=json.loads((out/'expected.json').read_text())
specs={}
for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
    info=db.execute('PRAGMA table_info('+ident(table)+')').fetchall()
    cols=[x[1] for x in info];pk=[x[1] for x in sorted((x for x in info if x[5]),key=lambda x:x[5])]
    assert pk,table
    specs[table]=(cols,pk)
assert 'relational_stores' in specs
# Preserve schema/column order and every source value. Compressed payload columns
# are compared at the original decoded-byte level, not the original codec level.
source_rows={}
for table,(cols,pk) in specs.items():
    p=cols.index('payload') if 'payload' in cols else None
    rows=[]
    for row in db.execute('SELECT '+qlist(cols)+' FROM '+ident(table)+' ORDER BY '+qlist(pk)):
        row=list(row)
        if p is not None:
            assert isinstance(row[p],bytes)
            row[p]=unz(row[p])
        rows.append(row)
    source_rows[table]=rows
source_hashes={t:sha(pack(rows)) for t,rows in source_rows.items()}
# Small contiguous groups reduce PG TOAST and row overhead, improve cross-block
# redundancy, but keep a strict uncompressed group cap to bound random reads.
def groups_for(table,rows,max_rows,cap):
    if table=='relational_stores':
        max_rows=512 if max_rows==1 else 1024
    elif 'payload' not in specs[table][0]:
        max_rows=1024
    group=[];size=0
    for row in rows:
        n=len(pack(row))
        if group and (len(group)>=max_rows or size+n>cap):
            yield group;group=[];size=0
        group.append(row);size+=n
    if group:yield group
def column_pack(rows):
    return pack([list(c) for c in zip(*rows)])
def column_unpack(b):
    return [list(r) for r in zip(*unpack(b))]
def build_variant(name,max_rows,cap,geo_mode,cache):
    execute('CREATE SCHEMA frt_v5')
    execute('REVOKE ALL ON SCHEMA frt_v5 FROM PUBLIC')
    execute('SET search_path TO frt_v5,public')
    execute("""CREATE TABLE packed_block (
        table_id smallint NOT NULL,block_id integer NOT NULL,codec smallint NOT NULL,
        payload bytea NOT NULL,PRIMARY KEY(table_id,block_id));
        ALTER TABLE packed_block ALTER COLUMN payload SET STORAGE EXTERNAL;
        CREATE TABLE packed_directory(table_id smallint PRIMARY KEY,source_name text NOT NULL UNIQUE,
        columns text[] NOT NULL,primary_keys text[] NOT NULL,decoded_sha256 text NOT NULL);
        CREATE TABLE block_lookup(table_id smallint NOT NULL,key_text text NOT NULL,block_id integer NOT NULL,
        PRIMARY KEY(table_id,key_text));""")
    execute('CREATE TABLE compression_dictionary(table_id smallint PRIMARY KEY, payload bytea NOT NULL)')
    packed=[];lookup=[];directory=[];stats={};tids={}
    for ti,(table,(cols,pk)) in enumerate(specs.items(),1):
        tids[table]=ti;directory.append((ti,table,cols,pk,source_hashes[table]))
        rows=source_rows[table];keypos=[cols.index(k) for k in pk]
        count=0;comp=0;largest=0;largest_encoded=0;chosen=defaultdict(int)
        groups=list(groups_for(table,rows,max_rows,cap))
        if method=='dictionary':
            # Training samples are bounded, drawn across the whole table.
            samples=[]
            for group in groups:
                raw=column_pack(group)
                stride=max(4096,((len(raw)+65535)//65536)*4096)
                for pos in range(0,len(raw),stride):
                    if len(raw[pos:pos+4096])>=512:samples.append(raw[pos:pos+4096])
            if len(samples)>512:
                samples=[samples[i*len(samples)//512] for i in range(512)]
            if len(samples)>=32 and sum(map(len,samples))>=262144:
                dictionaries[ti]=zstd.train_dictionary(32768,samples).as_bytes()
                execute('INSERT INTO compression_dictionary VALUES (%s,%s)',(ti,dictionaries[ti]))
        for bi,group in enumerate(groups,1):
            raw=column_pack(group);cache_key=(ti,sha(raw))
            if cache_key not in cache:
                cache[cache_key]=encode(raw,ti)
            codec,data=cache[cache_key]
            assert decode(codec,data,ti)==raw,(table,bi)
            chosen[codec]+=1
            packed.append((ti,bi,codec,data));count+=1;comp+=len(data)
            largest=max(largest,len(raw));largest_encoded=max(largest_encoded,len(data))
            # Store integer master lookup per group in a separate compact route;
            # all other source primary keys retain exact point lookup.
            if table=='relational_stores':
                lookup.append((ti,str(group[0][keypos[0]]),bi))
            else:
                for row in group:
                    key=json.dumps([row[k] for k in keypos],separators=(',',':'),ensure_ascii=False)
                    lookup.append((ti,key,bi))
        stats[table]={'rows':len(rows),'blocks':count,'payload_bytes':comp,'max_decoded_block_bytes':largest,
                      'max_encoded_block_bytes':largest_encoded,'codec_counts':dict(chosen),'dictionary_bytes':len(dictionaries.get(ti,b''))}
    copy('packed_block',['table_id','block_id','codec','payload'],packed)
    copy('packed_directory',['table_id','source_name','columns','primary_keys','decoded_sha256'],directory)
    copy('block_lookup',['table_id','key_text','block_id'],lookup)
    # Verify exact decoded contents after reading from PostgreSQL.
    dictionaries.clear()
    dictionaries.update({t:bytes(b) for t,b in execute('SELECT table_id,payload FROM compression_dictionary')})
    for table,ti in tids.items():
        allrows=[]
        for codec,data in execute('SELECT codec,payload FROM packed_block WHERE table_id=%s ORDER BY block_id',(ti,)).fetchall():
            allrows.extend(column_unpack(decode(codec,data,ti)))
        assert sha(pack(allrows))==source_hashes[table],('lossless',table)
        print('LOSSLESS',name,table,len(allrows),flush=True)
    # Ensure block routing works for every non-master key, plus every store ID.
    routing={(t,k):b for t,k,b in execute('SELECT table_id,key_text,block_id FROM block_lookup')}
    assert len(routing)==len(lookup)
    for t,k,b in lookup:assert routing[(t,k)]==b
    store_ti=tids['relational_stores'];cols,pk=specs['relational_stores'];idpos=cols.index('id')
    uuidpos=cols.index('uuid')
    store_to_block={}
    for ti,bi,codec,data in packed:
        if ti!=store_ti:continue
        for row in column_unpack(decode(codec,data,ti)):
            store_to_block[row[idpos]]=bi
    assert len(store_to_block)==len(source_rows['relational_stores'])
    execute('ANALYZE')
    packed_size=measure()
    report['variants'][name+'_packed']={**packed_size,'compression':stats}
    save()
    # Lean SQL geography: no duplicated names, UUID text, ratings or address.
    # UUID is optional in SQL, and preserved inside the lossless master block.
    execute("""CREATE TABLE delivery_scope(id integer PRIMARY KEY,lat double precision NOT NULL,lon double precision NOT NULL,store_ids integer[] NOT NULL);
        CREATE TABLE block_route(key text PRIMARY KEY,kind text NOT NULL,store_ids integer[] NOT NULL,flags smallint NOT NULL);""")
    if method=='geo_arrays':
        # Pack spatial columns by latitude band into PG-native arrays, avoiding
        # one SQL heap tuple and btree entry per store. Values remain exact.
        import math
        bands=defaultdict(list)
        for g in geo['geo']:
            band=math.floor(g[1]*20) if g[1] is not None else -100000
            bands[band].append((g[0],g[1],g[2],bool(g[3]),store_to_block[g[0]]))
        execute("""CREATE TABLE geo_tile(band integer PRIMARY KEY,min_lat double precision,max_lat double precision,
            ids integer[] NOT NULL,lats double precision[] NOT NULL,lons double precision[] NOT NULL,
            active_flags boolean[] NOT NULL,master_blocks integer[] NOT NULL);
            CREATE VIEW geo_store AS SELECT u.id,u.lat,u.lon,u.active,u.master_block
              FROM geo_tile t CROSS JOIN LATERAL unnest(t.ids,t.lats,t.lons,t.active_flags,t.master_blocks)
              AS u(id,lat,lon,active,master_block);""")
        def tiles():
            for band,rows in sorted(bands.items()):
                cols=list(map(list,zip(*rows)));lats=[float(x) for x in cols[1] if x is not None]
                for i in (1,2):cols[i]=[None if x is None else float(x) for x in cols[i]]
                yield (band,min(lats) if lats else None,max(lats) if lats else None,*cols)
        copy('geo_tile',['band','min_lat','max_lat','ids','lats','lons','active_flags','master_blocks'],tiles())
        actual={r[0]:r[1:] for r in execute('SELECT id,lat,lon,active,master_block FROM geo_store')}
        assert actual=={g[0]:(g[1],g[2],bool(g[3]),store_to_block[g[0]]) for g in geo['geo']}
    else:
        execute("""CREATE TABLE geo_store(id integer PRIMARY KEY,lat double precision,lon double precision,
            active boolean NOT NULL,master_block integer NOT NULL);
            CREATE INDEX ON geo_store(lat) WHERE active AND lat IS NOT NULL AND lon IS NOT NULL;""")
        copy('geo_store',['id','lat','lon','active','master_block'],((g[0],g[1],g[2],bool(g[3]),store_to_block[g[0]]) for g in geo['geo']))
    copy('delivery_scope',['id','lat','lon','store_ids'],geo['points'])
    copy('block_route',['key','kind','store_ids','flags'],geo['routes'])
    geo_sql="""CREATE FUNCTION km_distance(a double precision,b double precision,c double precision,d double precision)
    RETURNS double precision LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
    SELECT 12742*asin(least(1.0,sqrt(power(sin(radians(c-a)/2),2)+cos(radians(a))*cos(radians(c))*power(sin(radians(d-b)/2),2)))) $$;
    CREATE FUNCTION search_scope(a double precision,b double precision,r double precision)
    RETURNS TABLE(store_id integer,outside_radius boolean) LANGUAGE sql STABLE SECURITY INVOKER AS $$
    WITH nearby AS (SELECT id FROM geo_store WHERE active AND lat BETWEEN a-r/110.0 AND a+r/110.0
        AND lon IS NOT NULL AND km_distance(a,b,lat,lon)<=r),
    observed AS (SELECT DISTINCT unnest(store_ids) AS id FROM delivery_scope
        WHERE lat BETWEEN a-r/110.0 AND a+r/110.0 AND km_distance(a,b,lat,lon)<=r)
    SELECT id,false FROM nearby UNION ALL SELECT o.id,true FROM observed o JOIN geo_store g ON g.id=o.id AND g.active
        WHERE NOT EXISTS(SELECT 1 FROM nearby n WHERE n.id=o.id) $$;
    REVOKE EXECUTE ON FUNCTION search_scope(double precision,double precision,double precision) FROM PUBLIC;
    ANALYZE;"""
    if method=='geo_arrays':
        geo_sql=geo_sql.replace('SELECT id FROM geo_store WHERE active AND lat BETWEEN a-r/110.0 AND a+r/110.0',
          'SELECT u.id FROM geo_tile t CROSS JOIN LATERAL unnest(t.ids,t.lats,t.lons,t.active_flags) AS u(id,lat,lon,active) WHERE t.min_lat<=a+r/110.0 AND t.max_lat>=a-r/110.0 AND u.active AND u.lat BETWEEN a-r/110.0 AND a+r/110.0')
    execute(geo_sql)
    tests=[]
    for case in expected['cases']:
        loc=(case['latitude'],case['longitude'],case['radiusKm']);start=time.perf_counter()
        rows=execute('SELECT store_id,outside_radius FROM search_scope(%s,%s,%s) ORDER BY store_id',loc).fetchall()
        ms=(time.perf_counter()-start)*1000
        assert [r[0] for r in rows if not r[1]]==case['nearby'],('nearby',loc)
        assert [r[0] for r in rows if r[1]]==case['observed'],('outside',loc)
        ids=[r[0] for r in rows]
        keys=execute("SELECT key FROM block_route WHERE kind='product' AND store_ids && %s::integer[]",(ids,)).fetchall()
        tests.append(dict(location=loc,nearby=len(case['nearby']),outside=len(case['observed']),ms=round(ms,2),product_blocks=len(keys)))
    report['variants'][name+'_geo']={**measure(),'scope_tests':tests}
    save()
    # Optional fast UUID lookup, rather than silently losing that lookup feature.
    execute('CREATE TABLE store_uuid_lookup(uuid uuid PRIMARY KEY,store_id integer NOT NULL)')
    import uuid
    def uid(v):return uuid.UUID(bytes=v) if isinstance(v,bytes) else uuid.UUID(str(v))
    copy('store_uuid_lookup',['uuid','store_id'],((uid(r[uuidpos]),r[idpos]) for r in source_rows['relational_stores']))
    assert scalar('SELECT count(*) FROM store_uuid_lookup')==len(store_to_block)
    execute('ANALYZE')
    report['variants'][name+'_geo_uuid']=measure();save()
    execute('DROP SCHEMA frt_v5 CASCADE')
    execute('SET search_path TO public')

cache={}
sizes={'dictionary':(1,4),'xz9':(1,4),'solid16':(16,8),'dedup':(8,4),'geo_arrays':(4,4)}
n,cap=sizes[method]
build_variant(method,n,cap*1024*1024,'lean',cache)
report['status']='success';save()
lines=['# FRT V5 compression benchmark','',f"Original SQLite: {mb(report['source_bytes'])} MB",'',
       '| Variant | Tables + indexes | Whole database |','|---|---:|---:|']
for k,v in report['variants'].items():lines.append(f"| {k} | {mb(v['table_bytes'])} MB | {mb(v['db_bytes'])} MB |")
lines+=['','All source logical rows and decoded compressed payloads verified by SHA-256.',
        'Grouped variants need a new decoder and may amplify random reads. SQL geography tested at six locations.',
        'Packed variants alone do not provide SQL-native product filtering. No production changes.']
md='\n'.join(lines)+'\n';(out/('report-v5-'+method+'.md')).write_text(md);print(md,flush=True)
if os.getenv('GITHUB_STEP_SUMMARY'):
    with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as f:f.write(md)
