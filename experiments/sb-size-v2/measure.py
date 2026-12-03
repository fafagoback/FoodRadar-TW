"""Lossless V10 PostgreSQL packing and optional compact SQL search projection."""
import hashlib, json, math, sqlite3, sys, time
from pathlib import Path
import psycopg
from psycopg import sql as S

src, out = Path(sys.argv[1]), Path(sys.argv[2])
db = sqlite3.connect(src.resolve().as_uri()+"?mode=ro", uri=True)
pg = psycopg.connect(autocommit=True)
cur = pg.cursor()
def execute(q, args=None):
    return cur.execute(q,args)
def scalar(q,args=None):
    return execute(q,args).fetchone()[0]
def ident(s):
    return S.Identifier(s).as_string(pg)
def qlist(names):
    return ",".join(map(ident,names))
def mb(n):
    return round(n/1000000,2)
def digest_row(h,row):
    for x in row:
        if isinstance(x,(bytes,bytearray,memoryview)):
            data=b'b'+bytes(x)
        elif x is None: data=b'n'
        elif isinstance(x,str): data=b's'+x.encode()
        elif isinstance(x,int): data=b'i'+str(x).encode()
        elif isinstance(x,float): data=b'f'+x.hex().encode()
        else: raise TypeError(type(x))
        h.update(len(data).to_bytes(8,'big'));h.update(data)
def measure():
    rows=execute("""SELECT relname,pg_table_size(c.oid),pg_indexes_size(c.oid),pg_total_relation_size(c.oid)
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='frt_v2' AND c.relkind='r' ORDER BY relname""").fetchall()
    return {'db_bytes':scalar('SELECT pg_database_size(current_database())'),
            'table_bytes':sum(r[3] for r in rows),
            'tables':[dict(name=n,data_bytes=d,index_bytes=i,total_bytes=t) for n,d,i,t in rows]}
def save():
    (out/'report-v2.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    print(json.dumps({k:v for k,v in report.items() if k!='source_tables' and k!='tests'},ensure_ascii=False),flush=True)
def copy_rows(table,cols,rows):
    with cur.copy('COPY '+ident(table)+' ('+qlist(cols)+') FROM STDIN') as c:
        for r in rows: c.write_row(r)

execute('CREATE EXTENSION IF NOT EXISTS postgis')
baseline=scalar('SELECT pg_database_size(current_database())')
execute('CREATE SCHEMA frt_v2')
execute('REVOKE ALL ON SCHEMA frt_v2 FROM PUBLIC')
execute('SET search_path TO frt_v2,public')
execute("SET default_toast_compression='pglz'")
assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'
pointer=json.loads((out/'pointer.json').read_text())
source_tables=[]
report={'source_bytes':src.stat().st_size,'batch':pointer['batch'],'baseline_db_bytes':baseline,'source_tables':source_tables,
        'note':'Exact payload and table values preserved. SQL projection is an additive optional index; no production changes.'}
# Keep original SQLite logical rows and exact compressed BLOB bytes. No expanded product/detail/history rows.
for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
    t=ident(table)
    info=db.execute('PRAGMA table_info('+t+')').fetchall()
    cols=[x[1] for x in info]
    pk=[x[1] for x in sorted((x for x in info if x[5]),key=lambda x:x[5])]
    if not pk: raise ValueError('Source table lacks explicit primary key: '+table)
    kinds={}
    ddl=[]
    for _,name,decl,nn,default,pkpos in info:
        # Resolve actual SQLite affinity, allowing NULL and integer/real mixtures.
        cname=ident(name)
        actual={r[0] for r in db.execute('SELECT DISTINCT typeof('+cname+') FROM '+t)}-{'null'}
        if actual<= {'integer'} and ('INT' in decl.upper() or actual):
            mn,mx=db.execute('SELECT min('+cname+'),max('+cname+') FROM '+t).fetchone()
            typ='integer' if mn is None or (-2147483648<=mn and mx<=2147483647) else 'bigint'
        elif actual<= {'real','integer'} and actual: typ='double precision'
        elif actual=={'blob'} or (not actual and 'BLOB' in decl.upper()):typ='bytea'
        elif actual=={'text'} or not actual:typ='text COLLATE "C"'
        else:raise ValueError(f'Mixed affinity {table}.{name}: {actual}')
        kinds[name]=typ
        ddl.append(cname+' '+typ+(' NOT NULL' if nn or pkpos else ''))
    execute('CREATE TABLE '+t+' ('+','.join(ddl)+',PRIMARY KEY ('+qlist(pk)+'))')
    order=qlist(pk)
    source_hash=hashlib.sha256();count=0
    def rows():
        nonlocal_dummy=None
        for row in db.execute('SELECT '+qlist(cols)+' FROM '+t+' ORDER BY '+order):
            row=tuple(float(v) if v is not None and kinds[n]=='double precision' else v for n,v in zip(cols,row))
            yield row
    with cur.copy('COPY '+t+' ('+qlist(cols)+') FROM STDIN') as c:
        for row in rows():
            digest_row(source_hash,row);count+=1;c.write_row(row)
    # Preserve all simple source lookup indexes. Names need not match SQLite.
    for idx in db.execute('PRAGMA index_list('+t+')').fetchall():
        _,name,unique,origin,partial=idx
        if origin=='pk':continue
        if partial:raise ValueError('Unexpected partial SQLite index '+name)
        fields=db.execute('PRAGMA index_info('+ident(name)+')').fetchall()
        keys=[f[2] for f in fields]
        if any(k not in cols for k in keys):raise ValueError('Unsupported expression index '+name)
        if keys==pk:continue
        execute('CREATE '+('UNIQUE ' if unique else '')+'INDEX ON '+t+' ('+qlist(keys)+')')
    target_hash=hashlib.sha256();copied=0
    with pg.transaction():
        with pg.cursor(name='verify_'+table) as stream:
            stream.execute('SELECT '+qlist(cols)+' FROM '+t+' ORDER BY '+order)
            for row in stream:
                digest_row(target_hash,row);copied+=1
    if count!=copied or source_hash.digest()!=target_hash.digest():raise ValueError('Content parity failed '+table)
    source_tables.append({'table':table,'rows':count,'sha256':source_hash.hexdigest(),'types':kinds})
    print('BYTE/ROW PARITY',table,count,flush=True)
execute('ANALYZE')
report['packed_exact']=measure()
save()

# Geo projection follows production V10 scope precisely, including observed outside-radius stores.
data=json.loads((out/'geo.json').read_text())
execute("""CREATE TABLE geo_scope (id integer PRIMARY KEY, lat double precision, lon double precision, active boolean NOT NULL);
CREATE TABLE delivery_scope (id integer PRIMARY KEY, lat double precision NOT NULL, lon double precision NOT NULL, store_ids integer[] NOT NULL);
CREATE TABLE block_route (key text PRIMARY KEY, kind text NOT NULL, store_ids integer[] NOT NULL, flags smallint NOT NULL);
CREATE INDEX ON geo_scope USING gist ((ST_SetSRID(ST_MakePoint(lon,lat),4326)::geography)) WHERE active AND lat IS NOT NULL AND lon IS NOT NULL;
CREATE INDEX ON delivery_scope USING gist ((ST_SetSRID(ST_MakePoint(lon,lat),4326)::geography));""")
copy_rows('geo_scope',['id','lat','lon','active'],((g[0],g[1],g[2],bool(g[3])) for g in data['geo']))
copy_rows('delivery_scope',['id','lat','lon','store_ids'],data['points'])
copy_rows('block_route',['key','kind','store_ids','flags'],data['routes'])
execute("""CREATE FUNCTION km_distance(a double precision,b double precision,c double precision,d double precision)
RETURNS double precision LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
SELECT 12742*asin(least(1.0,sqrt(power(sin(radians(c-a)/2),2)+cos(radians(a))*cos(radians(c))*power(sin(radians(d-b)/2),2))))
$$;
CREATE FUNCTION search_scope(a double precision,b double precision,r double precision)
RETURNS TABLE(store_id integer, outside_radius boolean)
LANGUAGE sql STABLE SECURITY INVOKER AS $$
WITH nearby AS (
 SELECT id FROM geo_scope WHERE active AND lat IS NOT NULL AND lon IS NOT NULL
 AND ST_DWithin(ST_SetSRID(ST_MakePoint(lon,lat),4326)::geography, ST_SetSRID(ST_MakePoint(b,a),4326)::geography,r*1010+10,false)
 AND km_distance(a,b,lat,lon)<=r
), observed AS (
 SELECT DISTINCT unnest(store_ids) AS id FROM delivery_scope
 WHERE ST_DWithin(ST_SetSRID(ST_MakePoint(lon,lat),4326)::geography,ST_SetSRID(ST_MakePoint(b,a),4326)::geography,r*1010+10,false)
 AND km_distance(a,b,lat,lon)<=r
)
SELECT id,false FROM nearby
UNION ALL
SELECT o.id,true FROM observed o JOIN geo_scope g ON g.id=o.id AND g.active
WHERE NOT EXISTS(SELECT 1 FROM nearby n WHERE n.id=o.id)
$$;
REVOKE EXECUTE ON FUNCTION search_scope(double precision,double precision,double precision) FROM PUBLIC;
ANALYZE;""")
expected=json.loads((out/'expected.json').read_text())
tests=[]
for case in expected['cases']:
    loc=(case['latitude'],case['longitude'],case['radiusKm'])
    start=time.perf_counter()
    rows=execute('SELECT store_id,outside_radius FROM search_scope(%s,%s,%s) ORDER BY store_id',loc).fetchall()
    ms=(time.perf_counter()-start)*1000
    assert [r[0] for r in rows if not r[1]]==case['nearby'], ('nearby',loc)
    assert [r[0] for r in rows if r[1]]==case['observed'], ('observed',loc)
    ids=[r[0] for r in rows]
    keys=execute("SELECT key FROM block_route WHERE kind='product' AND store_ids && %s::integer[]",(ids,)).fetchall()
    tests.append({'location':loc,'nearby':len(case['nearby']),'outside':len(case['observed']),'scope_ms':round(ms,2),'product_blocks':len(keys)})
report['packed_with_geo']=measure()
report['tests']=tests
save()

# Optional SQL-native search projection: one row per store, not one per product.
# All original packed tables remain, so the complete source is still recoverable.
execute("""CREATE TABLE search_store (
 store_id integer PRIMARY KEY, name_ids integer[] NOT NULL, category_ids integer[] NOT NULL,
 price_ids smallint[] NOT NULL, flags smallint[] NOT NULL, discount_pct double precision[] NOT NULL,
 savings double precision[] NOT NULL, verified_pct double precision[] NOT NULL,
 seen_ids integer[] NOT NULL, first_ids integer[] NOT NULL);
CREATE TABLE search_text (kind smallint NOT NULL,id integer NOT NULL,value text,PRIMARY KEY(kind,id));
CREATE TABLE search_time (id integer PRIMARY KEY,value text);
""")
def search_rows():
    with (out/'search.jsonl').open() as f:
        for line in f:
            row=json.loads(line)
            # JSON numbers may deserialize as int or float; psycopg arrays require homogeneous Python types.
            for i in (5,6,7):
                row[i]=[None if v is None else float(v) for v in row[i]]
            for i in (1,2,3,4,8,9):
                if any(v is not None and (not isinstance(v,int) or isinstance(v,bool)) for v in row[i]):
                    raise ValueError(f'Invalid integer array: store={row[0]} column={i}')
            yield row
copy_rows('search_store',['store_id','name_ids','category_ids','price_ids','flags','discount_pct','savings','verified_pct','seen_ids','first_ids'],search_rows())
def names():
    with (out/'names.jsonl').open() as f:
        for line in f:
            kind,i,v=json.loads(line);yield (0 if kind=='product_name' else 1,i,v)
copy_rows('search_text',['kind','id','value'],names())
copy_rows('search_time',['id','value'],enumerate(json.loads((out/'timestamps.json').read_text())))
actual=scalar('SELECT sum(cardinality(name_ids)) FROM search_store')
assert actual==expected['products'],('SQL projection count',actual)
assert not scalar("""SELECT count(*) FROM search_store WHERE
cardinality(name_ids)<>cardinality(category_ids) OR cardinality(name_ids)<>cardinality(price_ids)
OR cardinality(name_ids)<>cardinality(flags) OR cardinality(name_ids)<>cardinality(discount_pct)
OR cardinality(name_ids)<>cardinality(savings) OR cardinality(name_ids)<>cardinality(verified_pct)
OR cardinality(name_ids)<>cardinality(seen_ids) OR cardinality(name_ids)<>cardinality(first_ids)""")
execute('ANALYZE')
# Record actual hybrid size even if a later query parity assertion fails.
report['hybrid_sql']=measure()
report['searchable_products']=actual
save()
base_query="""WITH scoped AS (SELECT * FROM search_scope(%s,%s,%s)),
p AS (SELECT s.store_id,u.ord-1 AS ordinal,u.name_id,u.category_id,u.price_id,u.flags,
 u.discount_pct,u.savings,u.verified_pct,u.seen_id,u.first_id
 FROM scoped a JOIN search_store s ON s.store_id=a.store_id
 CROSS JOIN LATERAL unnest(s.name_ids,s.category_ids,s.price_ids,s.flags,s.discount_pct,s.savings,s.verified_pct,s.seen_ids,s.first_ids)
 WITH ORDINALITY AS u(name_id,category_id,price_id,flags,discount_pct,savings,verified_pct,seen_id,first_id,ord)
 WHERE (u.flags&1)<>0) """
for case,test in zip(expected['cases'],tests):
    loc=tuple(test['location']);start=time.perf_counter()
    counts=execute(base_query+"""SELECT count(*),count(*) FILTER(WHERE (flags&64)<>0),
 count(*) FILTER(WHERE (flags&2)<>0 AND discount_pct>=30),count(*) FILTER(WHERE (flags&16)<>0) FROM p""",loc).fetchone()
    assert list(counts)==[case[k] for k in ['products','promos','deals','newProducts']],('product counts',loc,counts)
    test['count_ms']=round((time.perf_counter()-start)*1000,2)
    start=time.perf_counter()
    top=execute(base_query+"""SELECT p.store_id,p.ordinal,CASE WHEN (p.flags&128)<>0 AND q.effective_cents>0 THEN q.effective_cents ELSE NULL END AS unit
 FROM p JOIN relational_prices q ON q.id=p.price_id JOIN relational_stores s ON s.id=p.store_id
 ORDER BY unit ASC NULLS LAST,COALESCE(s.rating,0) DESC,p.store_id,p.ordinal LIMIT 50""",loc).fetchall()
    assert [list(r) for r in top]==case['priceTop'],('price top parity',loc,top[:3],case['priceTop'][:3])
    test['price_top_ms']=round((time.perf_counter()-start)*1000,2);test['products']=counts[0];test['promos']=counts[1]
    print('SCOPE/COUNT/PRICE PARITY',test,flush=True)
report['hybrid_sql']=measure()
report['searchable_products']=actual
report['tests']=tests
report['status']='success'
save()
lines=['# FRT V2 compact PostgreSQL measurement','',f"Source: {mb(report['source_bytes'])} MB; PostgreSQL baseline: {mb(baseline)} MB",'',
       '| Variant | FRT tables + indexes | Total database | Growth over baseline |','|---|---:|---:|---:|']
for key in ('packed_exact','packed_with_geo','hybrid_sql'):
    m=report[key]
    lines.append(f"| {key} | {mb(m['table_bytes'])} MB | {mb(m['db_bytes'])} MB | {mb(m['db_bytes']-baseline)} MB |")
lines+=['','All original SQLite rows and compressed payloads verified by SHA-256.','SQL scope, counts and top-50 unit-price sorting checked against V10 decoder at six locations.','Packed only does not perform product filtering inside SQL; hybrid adds compact SQL arrays.','No HF, Supabase, production or schedule writes.']
md='\n'.join(lines)+'\n'
(out/'report-v2.md').write_text(md);print(md,flush=True)
import os
if os.getenv('GITHUB_STEP_SUMMARY'):
    with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as f:f.write(md)
