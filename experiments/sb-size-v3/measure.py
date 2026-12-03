"""Compare stronger lossless per-block codecs and remove duplicated geo columns.
All data stays in an ephemeral local PostgreSQL. No HF or SB access.
"""
import hashlib, io, json, lzma, math, os, sqlite3, sys, time
from pathlib import Path
from collections import defaultdict
import brotli
import zstandard as zstd
import psycopg
from psycopg import sql as S

src,out=Path(sys.argv[1]),Path(sys.argv[2])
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
    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='frt_v3' AND c.relkind='r' ORDER BY relname""").fetchall()
    return dict(db_bytes=scalar('SELECT pg_database_size(current_database())'),table_bytes=sum(x[3] for x in rows),
        tables=[dict(name=n,data_bytes=d,index_bytes=i,total_bytes=t) for n,d,i,t in rows])
def digest(h,row):
    for v in row:
        if v is None:b=b'n'
        elif isinstance(v,(bytes,bytearray,memoryview)):b=b'b'+bytes(v)
        elif isinstance(v,int):b=b'i'+str(v).encode()
        elif isinstance(v,float):b=b'f'+v.hex().encode()
        elif isinstance(v,str):b=b's'+v.encode()
        else:raise TypeError(type(v))
        h.update(len(b).to_bytes(8,'big'));h.update(b)
def unz(b):
    with zstd.ZstdDecompressor().stream_reader(io.BytesIO(b)) as stream:return stream.read()
def decode(codec,b):
    if codec==0:return unz(b)
    if codec==1:return lzma.decompress(b)
    if codec==2:return brotli.decompress(b)
    raise ValueError('Unknown codec')
assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'
ptr=json.loads((out/'pointer.json').read_text())
execute('CREATE EXTENSION IF NOT EXISTS postgis')
baseline=scalar('SELECT pg_database_size(current_database())')
report={'source_bytes':src.stat().st_size,'batch':ptr['batch'],'baseline_db_bytes':baseline,'variants':{},'compression':{},'status':'running'}
def save():
    (out/'report-v3.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    print('V3_MEASUREMENT='+json.dumps(report,ensure_ascii=False),flush=True)
def summary():
    lines=['# FRT V3 lossless PostgreSQL sizing','',f"Original SQLite: {mb(report['source_bytes'])} MB; local PG baseline: {mb(baseline)} MB",'',
        '| Variant | Tables + indexes | Whole DB |','|---|---:|---:|']
    for k,v in report['variants'].items():lines.append(f"| {k} | {mb(v['table_bytes'])} MB | {mb(v['db_bytes'])} MB |")
    lines+=['','| Payload table | Original compressed | Best Zstd | Best mixed |','|---|---:|---:|---:|']
    for k,v in report['compression'].items():lines.append(f"| {k} | {mb(v['original'])} MB | {mb(v['zstd'])} MB | {mb(v['mixed'])} MB |")
    lines+=['','All re-encoded payloads verified by decoded byte SHA-256; non-payload values checked by row hash.','Mixed codecs require a new compatible decoder; Zstd-only variant uses existing codec.','Geo projection reuses existing store coordinates where exact; product filtering still needs a decoder or separate SQL projection.','No production changes.']
    md='\n'.join(lines)+'\n';(out/'report-v3.md').write_text(md);print(md,flush=True)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as f:f.write(md)

# Discover source schema and preserve logical row values and lookup keys.
specs=[]
for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
    t=ident(table);info=db.execute('PRAGMA table_info('+t+')').fetchall()
    cols=[x[1] for x in info];pk=[x[1] for x in sorted((x for x in info if x[5]),key=lambda x:x[5])]
    assert pk,table
    types={};ddl=[]
    for _,name,decl,nn,default,pkpos in info:
        c=ident(name);actual={r[0] for r in db.execute('SELECT DISTINCT typeof('+c+') FROM '+t)}-{'null'}
        if actual<={'integer'} and ('INT' in decl.upper() or actual):
            lo,hi=db.execute('SELECT min('+c+'),max('+c+') FROM '+t).fetchone()
            typ='integer' if lo is None or (-2147483648<=lo and hi<=2147483647) else 'bigint'
        elif actual<={'real','integer'} and actual:typ='double precision'
        elif actual=={'blob'} or (not actual and 'BLOB' in decl.upper()):typ='bytea'
        elif actual=={'text'} or not actual:typ='text COLLATE "C"'
        else:raise ValueError(f'Mixed affinity {table}.{name}: {actual}')
        types[name]=typ;ddl.append(c+' '+typ+(' NOT NULL' if nn or pkpos else ''))
    indices=[]
    for _,name,unique,origin,partial in db.execute('PRAGMA index_list('+t+')'):
        if origin=='pk':continue
        assert not partial,name
        keys=[f[2] for f in db.execute('PRAGMA index_info('+ident(name)+')')]
        assert all(k in cols for k in keys),name
        if keys!=pk:indices.append((unique,keys))
    specs.append((table,cols,pk,types,ddl,indices))

# Recompress each independently addressable block, preserving decoded contents.
# Store candidates locally, never store a second copy in the target schema.
cache={}
z19=zstd.ZstdCompressor(level=19,write_content_size=True)
z22=zstd.ZstdCompressor(level=22,write_content_size=True)
for table,cols,pk,types,ddl,indices in specs:
    if 'payload' not in cols or types['payload']!='bytea':continue
    t=ident(table);stats=dict(original=0,zstd=0,mixed=0,blocks=0,decoded=0,codecs={'zstd':0,'xz':0,'brotli':0})
    start=time.perf_counter()
    for row in db.execute('SELECT '+qlist(pk)+',payload FROM '+t+' ORDER BY '+qlist(pk)):
        key=tuple(row[:-1]);original=row[-1];raw=unz(original)
        # Keep original on ties, so a codec change never makes an individual block larger.
        zs=min((original,z19.compress(raw),z22.compress(raw)),key=len)
        candidates=[(0,zs),(1,lzma.compress(raw,preset=6)),(2,brotli.compress(raw,quality=9))]
        codec,best=min(candidates,key=lambda x:len(x[1]))
        assert unz(zs)==raw and decode(codec,best)==raw,(table,key)
        cache[(table,key)]=(zs,codec,best,hashlib.sha256(raw).digest())
        stats['original']+=len(original);stats['zstd']+=len(zs);stats['mixed']+=len(best);stats['decoded']+=len(raw)
        stats['blocks']+=1;stats['codecs'][['zstd','xz','brotli'][codec]]+=1
    stats['seconds']=round(time.perf_counter()-start,2)
    report['compression'][table]=stats;print('CODEC_TABLE',table,stats,flush=True);save()

geo=json.loads((out/'geo.json').read_text())
expected=json.loads((out/'expected.json').read_text())
def make_geo():
    # Use the existing master table instead of duplicating 77,144 rows.
    # If a value differs from the official geo projection, keep only its override.
    master={r[0]:r[1:] for r in execute('SELECT id,lat,lon,active FROM relational_stores')}
    overrides=[]
    for g in geo['geo']:
        if g[0] not in master:raise ValueError('Missing master store')
        m=master[g[0]]
        if (m[0],m[1],bool(m[2]))!=(g[1],g[2],bool(g[3])):overrides.append((g[0],g[1],g[2],bool(g[3])))
    assert len(master)==len(geo['geo'])
    execute("""CREATE TABLE geo_override(id integer PRIMARY KEY,lat double precision,lon double precision,active boolean NOT NULL);
CREATE TABLE delivery_scope(id integer PRIMARY KEY,lat double precision NOT NULL,lon double precision NOT NULL,store_ids integer[] NOT NULL);
CREATE TABLE block_route(key text PRIMARY KEY,kind text NOT NULL,store_ids integer[] NOT NULL,flags smallint NOT NULL);""")
    copy('geo_override',['id','lat','lon','active'],overrides)
    copy('delivery_scope',['id','lat','lon','store_ids'],geo['points'])
    copy('block_route',['key','kind','store_ids','flags'],geo['routes'])
    execute("CREATE INDEX ON relational_stores(lat) WHERE lat IS NOT NULL AND lon IS NOT NULL")
    # Exact same great-circle formula as the production JS; latitude bounding is conservative.
    execute("""CREATE FUNCTION km_distance(a double precision,b double precision,c double precision,d double precision)
RETURNS double precision LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
SELECT 12742*asin(least(1.0,sqrt(power(sin(radians(c-a)/2),2)+cos(radians(a))*cos(radians(c))*power(sin(radians(d-b)/2),2))))
$$;
CREATE FUNCTION search_scope(a double precision,b double precision,r double precision)
RETURNS TABLE(store_id integer,outside_radius boolean) LANGUAGE sql STABLE SECURITY INVOKER AS $$
WITH nearby AS (
 SELECT s.id FROM relational_stores s WHERE s.active::integer<>0
 AND s.lat BETWEEN a-r/110.0 AND a+r/110.0 AND s.lon IS NOT NULL
 AND km_distance(a,b,s.lat,s.lon)<=r
 AND NOT EXISTS(SELECT 1 FROM geo_override x WHERE x.id=s.id)
 UNION ALL SELECT x.id FROM geo_override x WHERE x.active AND km_distance(a,b,x.lat,x.lon)<=r
), observed AS (
 SELECT DISTINCT unnest(store_ids) AS id FROM delivery_scope
 WHERE lat BETWEEN a-r/110.0 AND a+r/110.0 AND km_distance(a,b,lat,lon)<=r
)
SELECT id,false FROM nearby
UNION ALL SELECT o.id,true FROM observed o JOIN relational_stores s ON s.id=o.id
LEFT JOIN geo_override x ON x.id=o.id
WHERE coalesce(x.active,s.active::integer<>0) AND NOT EXISTS(SELECT 1 FROM nearby n WHERE n.id=o.id)
$$;
REVOKE EXECUTE ON FUNCTION search_scope(double precision,double precision,double precision) FROM PUBLIC;
ANALYZE;""")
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
    return {'overrides':len(overrides),'scope_tests':tests}

for variant in ('zstd','mixed'):
    execute('CREATE SCHEMA frt_v3')
    execute('REVOKE ALL ON SCHEMA frt_v3 FROM PUBLIC')
    execute('SET search_path TO frt_v3,public')
    for table,cols,pk,types,ddl,indices in specs:
        t=ident(table);packed='payload' in cols and types['payload']=='bytea'
        mixed=packed and variant=='mixed'
        fields=cols+(['codec'] if mixed else [])
        defs=ddl+(['codec smallint NOT NULL CHECK (codec BETWEEN 0 AND 2)'] if mixed else [])
        execute('CREATE TABLE '+t+' ('+','.join(defs)+',PRIMARY KEY ('+qlist(pk)+'))')
        if packed:execute('ALTER TABLE '+t+' ALTER COLUMN payload SET STORAGE EXTERNAL')
        h1=hashlib.sha256();n=0
        with cur.copy('COPY '+t+' ('+qlist(fields)+') FROM STDIN') as c:
            for row in db.execute('SELECT '+qlist(cols)+' FROM '+t+' ORDER BY '+qlist(pk)):
                row=[float(v) if v is not None and types[k]=='double precision' else v for k,v in zip(cols,row)]
                original=list(row)
                if packed:
                    key=tuple(row[cols.index(k)] for k in pk);zs,codec,best,sha=cache[(table,key)]
                    original[cols.index('payload')]=sha
                    row[cols.index('payload')]=best if mixed else zs
                    if mixed:row.append(codec)
                digest(h1,original);c.write_row(row);n+=1
        for unique,keys in indices:execute('CREATE '+('UNIQUE ' if unique else '')+'INDEX ON '+t+' ('+qlist(keys)+')')
        h2=hashlib.sha256();m=0
        with pg.transaction():
            with pg.cursor(name='verify_'+table) as stream:
                stream.execute('SELECT '+qlist(fields)+' FROM '+t+' ORDER BY '+qlist(pk))
                for row in stream:
                    row=list(row);codec=row.pop() if mixed else 0
                    if packed:row[cols.index('payload')]=hashlib.sha256(decode(codec,row[cols.index('payload')])).digest()
                    digest(h2,row);m+=1
        assert n==m and h1.digest()==h2.digest(),('parity',table,variant)
        print('ROW/PAYLOAD PARITY',variant,table,n,flush=True)
    execute('ANALYZE')
    report['variants'][variant+'_packed']=measure();save()
    result=make_geo()
    report['variants'][variant+'_geo']={**measure(),**result};save()
    execute('DROP SCHEMA frt_v3 CASCADE')
    execute('SET search_path TO public')
report['status']='success';save();summary()
