"""One immutable ZIP with per-table COPY streams; no HTTP upload chunks.

Only the DB16 writer connects to the inactive PostgreSQL replica. The existing
generation begin/finish functions are reused; a single completion receipt per
nonempty table is compatibility metadata, not a transport request.
"""
import hashlib
import json
import math
import os
import re
import time
import zipfile
from pathlib import Path

FORMAT = 'frt-copy-v1'
TABLES = {
    'FRT_relational_meta', 'FRT_relational_stores', 'FRT_relational_prices',
    'FRT_dictionary', 'FRT_relational_frontend_index', 'FRT_uuid_chunks',
    'FRT_shop_chunks', 'FRT_history_chunks', 'FRT_delivery_scope',
    'FRT_search_store', 'FRT_search_text', 'FRT_search_time',
}
DB_LIMIT = 500_000_000

def scalar(value):
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError('Non-finite SQL value')
    if isinstance(value, (str, int, float)):
        return str(value)
    raise ValueError('Unsupported COPY scalar')

def pg_array(values):
    # Quote every element so commas, quotes, braces, backslashes, NULL and
    # empty strings retain their meaning in PostgreSQL array input.
    if any(isinstance(v, list) for v in values):
        raise ValueError('Unexpected nested SQL array')
    return '{'+','.join('NULL' if v is None else '"'+scalar(v).replace('\\','\\\\').replace('"','\\"')+'"' for v in values)+'}'

def csv_field(value):
    if value is None:
        return ''  # unquoted empty = SQL NULL, quoted empty = empty text
    value = pg_array(value) if isinstance(value,list) else scalar(value)
    if '\x00' in value:
        raise ValueError('NUL in COPY value')
    return '"'+value.replace('"','""')+'"'

def csv_row(row, columns):
    if set(row)!=set(columns):
        raise ValueError('COPY row schema changed')
    return (','.join(csv_field(row[k]) for k in columns)+'\n').encode('utf-8')

def write_bundle(path, gen, manifest, tables):
    manifest=dict(manifest,format=FORMAT,tables={})
    tmp=path.with_suffix('.tmp')
    try:
        with zipfile.ZipFile(tmp,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=1,allowZip64=True) as z:
            for table,rows in tables:
                if table not in TABLES or table in manifest['tables']:
                    raise ValueError('Unexpected COPY table')
                cols=None
                count=0
                h=hashlib.sha256()
                with z.open(table+'.csv','w',force_zip64=True) as f:
                    for row in rows:
                        if isinstance(row,str):
                            row=json.loads(row)
                        if 'generation' in row and row['generation']!=gen:
                            raise ValueError('Wrong COPY generation')
                        row={**row,'generation':gen}
                        if cols is None:
                            cols=sorted(row)
                        raw=csv_row(row,cols)
                        f.write(raw)
                        h.update(raw)
                        count+=1
                manifest['tables'][table]={'rows':count,'columns':cols or [],
                    'chunks':int(count>0),'sha256':[h.hexdigest()] if count else []}
            if set(manifest['tables'])!=TABLES:
                raise ValueError('Incomplete COPY table inventory')
            if manifest['tables']['FRT_relational_stores']['rows']!=manifest['stores']:
                raise ValueError('COPY store count mismatch')
            z.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False,separators=(',',':')))
        tmp.replace(path)
        print('FRT_COPY_BUNDLE='+json.dumps({'bytes':path.stat().st_size,'tables':len(TABLES)}),flush=True)
        return manifest
    finally:
        tmp.unlink(missing_ok=True)

def load_bundle(path):
    with zipfile.ZipFile(path) as z:
        names=z.namelist()
        if len(names)!=len(TABLES)+1 or set(names)!={t+'.csv' for t in TABLES}|{'manifest.json'}:
            raise ValueError('Invalid COPY archive inventory')
        m=json.loads(z.read('manifest.json'))
    batch,sha=m['batch'],m['sha256']
    if m.get('format')!=FORMAT or not re.fullmatch(r'\d{14}',batch) or not re.fullmatch(r'[a-f0-9]{64}',sha) or set(m['tables'])!=TABLES:
        raise ValueError('Invalid COPY archive identity')
    for t,s in m['tables'].items():
        n=s['rows'];cols=s['columns']
        if type(n)!=int or n<0 or s['chunks']!=int(n>0) or len(s['sha256'])!=int(n>0):
            raise ValueError('Invalid COPY manifest counts')
        if n and ('generation' not in cols or len(set(cols))!=len(cols) or any(not re.fullmatch(r'[a-z_][a-z_0-9]*',v) for v in cols) or not re.fullmatch(r'[a-f0-9]{64}',s['sha256'][0])):
            raise ValueError('Invalid COPY manifest columns')
        if not n and cols:
            raise ValueError('Empty table has COPY columns')
    return batch+'_'+sha[:16],m

def legacy_rows(spool,manifest):
    # The old immutable Artifact was already SHA-checked by load_prepared.
    for table,spec in manifest['tables'].items():
        def rows(table=table,spec=spec):
            for i in range(spec['chunks']):
                yield from json.loads((spool/table/f'{i:05}.json').read_text(encoding='utf-8'))
        yield table,rows()

def connect_target(ref):
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    names={'fanffwnhkxpfhttylntw':'FRT_SQL_COPY_DSN_DB1',
           'unapiwajmgqqtdkixaab':'FRT_SQL_COPY_DSN_DB2'}
    key=names.get(ref)
    if key is None or not os.environ.get(key):
        raise RuntimeError('Missing PostgreSQL COPY connection secret for target replica')
    try:
        params=conninfo_to_dict(os.environ[key])
        host=params.get('host','')
        user=params.get('user','')
        direct=host==f'db.{ref}.supabase.co' and user=='postgres'
        pooler=host.endswith('.pooler.supabase.com') and user==f'postgres.{ref}' and params.get('port','5432')=='5432'
        if not (direct or pooler) or params.get('dbname','postgres')!='postgres' or any(k in params for k in ('hostaddr','service','options')):
            raise ValueError('Incorrect target connection')
        params.update(sslmode='verify-full',connect_timeout=15,application_name='frt-db16-copy')
        params.setdefault('sslrootcert','system')
        return psycopg.connect(**params,autocommit=True)
    except Exception:
        # Never print a DSN, password or connection exception containing it.
        raise RuntimeError('PostgreSQL COPY connection failed; check target session-pooler secret and TLS') from None

def _value(row,key=None):
    if isinstance(row,dict):
        return row[key] if key is not None else next(iter(row.values()))
    return row[0]

def copy_import(pg,gen,manifest,bundle,runid,attempt,*,limit=DB_LIMIT):
    from psycopg import sql
    from psycopg.types.json import Jsonb
    if load_bundle(bundle)!=(gen,manifest):
        raise ValueError('COPY bundle identity changed')
    started=time.monotonic()
    def ingest(op,payload):
        return _value(pg.execute('SELECT frt_catalog.ingest(%s,%s,%s,%s,%s)',(op,gen,runid,attempt,Jsonb(payload))).fetchone())
    with pg.transaction():
        pg.execute("SET LOCAL statement_timeout = '0'")
        pg.execute("SELECT pg_advisory_xact_lock(hashtextextended('frt-catalog-publication-v1',0))")
        begin=ingest('begin',manifest)
        if begin['status']=='active':
            return {**begin,'already_active':True}
        if begin['status']!='staging':
            raise ValueError('COPY staging did not start')
        status=ingest('status',{})
        if any(status['received'].values()):
            # No partial commits are possible with this publisher. A legacy
            # partially staged release must be retired/recovered before cutover.
            raise ValueError('Conflicting partial legacy publication')
        with zipfile.ZipFile(bundle) as z:
            for table,spec in manifest['tables'].items():
                if not spec['rows']:
                    if z.getinfo(table+'.csv').file_size:
                        raise ValueError('Unexpected data in empty COPY table')
                    continue
                h=hashlib.sha256()
                query=sql.SQL('COPY {} ({}) FROM STDIN WITH (FORMAT CSV)').format(
                    sql.Identifier('frt_catalog',table),
                    sql.SQL(',').join(map(sql.Identifier,spec['columns'])))
                with pg.cursor() as cur, z.open(table+'.csv') as f:
                    with cur.copy(query) as cp:
                        while data:=f.read(1024*1024):
                            h.update(data)
                            cp.write(data)
                    copied=cur.rowcount
                if h.hexdigest()!=spec['sha256'][0] or copied!=spec['rows']:
                    raise ValueError('COPY integrity/count mismatch: '+table)
                # Keep begin/finish and retirement compatibility without
                # transporting or acknowledging hundreds of HTTP packets.
                pg.execute('INSERT INTO frt_catalog."FRT_upload_chunk" VALUES(%s,%s,0,%s,%s)',
                           (gen,table,spec['sha256'][0],copied))
                print('FRT_COPY_TABLE',table,copied,flush=True)
        size=_value(pg.execute('SELECT pg_database_size(current_database())').fetchone())
        if size>limit:
            raise ValueError('COPY would exceed database capacity')
        result=ingest('finish',{})
        if result.get('status')!='active' or result.get('generation')!=gen:
            raise ValueError('COPY generation did not activate')
    result['elapsed_seconds']=round(time.monotonic()-started,2)
    return result

def measure_copy(gen,manifest,bundle,settings):
    from measure_capacity import disposable_postgres,RELATIONS_SQL
    with disposable_postgres(settings) as (pg,actual):
        def size():
            return _value(pg.execute('SELECT pg_database_size(current_database())').fetchone())
        for t in ('dictionary','relational_frontend_index','uuid_chunks','shop_chunks','history_chunks'):
            pg.execute('ALTER TABLE frt_catalog."FRT_'+t+'" ALTER COLUMN payload SET COMPRESSION lz4')
        baseline=size()
        result=copy_import(pg,gen,manifest,bundle,'1',1,limit=2**63-1)
        final=size()
        relations={r['relname']:r['bytes'] for r in pg.execute(RELATIONS_SQL)}
        per_table={n:v for n,v in relations.items() if n.endswith('_'+gen)}
        if len(per_table)!=len(TABLES):
            raise ValueError('Missing COPY physical partitions')
        catalog=sum(relations.values())
        # Same COPY path as hosted release, capacity only: no 31 parity checks
        # or reader latency probes on the daily publication path.
        return {'generation':gen,'batch':manifest['batch'],'postgres':actual,
                'validated':True,'measurement':'copy-capacity-only',
                'stores':manifest['stores'],'products':manifest['products'],
                'database_bytes':catalog,'database_added_bytes':final-baseline,
                'database_peak_added_bytes':max(final,result.get('db_bytes',final))-baseline,
                'storage_bytes':0,'storage_objects':0,'combined_bytes':catalog,
                'database_tables':per_table,'storage_tables':{},
                'local_empty_database_bytes':baseline,'local_final_database_bytes':final}
