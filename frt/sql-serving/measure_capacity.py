"""Build and measure the exact release in disposable PostgreSQL before any SB write."""
import contextlib,json,os,re,secrets,subprocess,time,statistics,math
from pathlib import Path
ROOT=Path(__file__).resolve().parent
DB_LIMIT=500_000_000
STORAGE_LIMIT=900_000_000
SETTINGS_SQL="""SELECT current_setting('server_version_num') AS version_num,
 current_setting('block_size') AS block_size,current_setting('default_toast_compression') AS toast,
 current_setting('server_encoding') AS encoding,datlocale AS locale,datlocprovider AS provider
 FROM pg_database WHERE datname=current_database()"""
RELATIONS_SQL="""SELECT c.relname,pg_total_relation_size(c.oid) AS bytes FROM pg_class c
 JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='frt_catalog' AND c.relkind='r' ORDER BY c.relname"""
def cmd(*args):
    return subprocess.check_output(args,text=True).strip()
@contextlib.contextmanager
def disposable_postgres(settings):
    import psycopg
    from psycopg.rows import dict_row
    version=str(settings['version_num'])
    if not re.fullmatch(r'17\d{4}',version) or str(settings['block_size'])!='8192' or settings['toast'] not in ('pglz','lz4') or settings['encoding']!='UTF8' or settings['locale']!='en-US' or settings['provider']!='i':
        raise ValueError('Unsupported hosted PostgreSQL environment: '+json.dumps(settings))
    tag=f"postgres:{int(version)//10000}.{int(version)%10000}-bookworm"
    name='frt-capacity-'+secrets.token_hex(8);password=secrets.token_hex(24)
    try:
        subprocess.run(['docker','run','--rm','-d','--name',name,'-p','127.0.0.1::5432',
            '-e','POSTGRES_DB=frt_measure','-e','POSTGRES_USER=frt_measure',
            '-e','POSTGRES_PASSWORD='+password,
            '-e','POSTGRES_INITDB_ARGS=--locale-provider=icu --icu-locale=en-US --locale=en_US.utf8 --encoding=UTF8',
            tag,'-c','default_toast_compression='+settings['toast']],check=True)
        port=int(cmd('docker','port',name,'5432/tcp').rsplit(':',1)[1])
        pg=None
        for i in range(90):
            try:
                pg=psycopg.connect(host='127.0.0.1',port=port,dbname='frt_measure',
                    user='frt_measure',password=password,autocommit=True,row_factory=dict_row,connect_timeout=2)
                break
            except psycopg.OperationalError:time.sleep(1)
        if pg is None:raise RuntimeError('Disposable PostgreSQL did not start')
        with pg:
            actual=pg.execute(SETTINGS_SQL).fetchone()
            if actual!={k:settings[k] for k in actual}:raise ValueError('Local/hosted PostgreSQL settings differ: '+json.dumps(actual))
            pg.execute('CREATE ROLE anon NOLOGIN; CREATE ROLE authenticated NOLOGIN; CREATE ROLE service_role NOLOGIN;')
            for file in ('schema.sql','search.sql','sql-native-codec.sql','sql-native-reader.sql','read-rpc.sql','ingest.sql'):
                sql=(ROOT/file).read_text()
                # Measurement must report even an oversized candidate. Relax only
                # the isolated local DB's capacity guard; the hosted SQL stays unchanged.
                if file=='ingest.sql':
                    if sql.count('500000000')!=3:raise ValueError('Hosted capacity guard changed')
                    sql=sql.replace('500000000','9223372036854775807')
                pg.execute(sql)
            yield pg,actual
    finally:
        subprocess.run(['docker','rm','-f',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=False)
def measure(gen,manifest,spool,settings,publish,*,inline=False):
    from psycopg.types.json import Jsonb
    import hashlib,tempfile
    from publish import raw_chunk_payload
    with tempfile.TemporaryDirectory(prefix='frt-measured-') as tmp:
        out=Path(tmp)
        if inline:
            storage={'bytes':0,'objects':0,'per_table':{}}
        else:
            subprocess.run(['node',str(ROOT/'measure-layout.mjs'),str(spool),str(out),gen],check=True)
            storage=json.loads((out/'storage.json').read_text())
        with disposable_postgres(settings) as (pg,actual):
            def size():return pg.execute('SELECT pg_database_size(current_database()) bytes').fetchone()['bytes']
            for t in ('dictionary','relational_frontend_index','uuid_chunks','shop_chunks','history_chunks'):
                pg.execute(f'ALTER TABLE frt_catalog."FRT_{t}" ALTER COLUMN payload SET COMPRESSION pglz')
            baseline=size();before={r['relname']:r['bytes'] for r in pg.execute(RELATIONS_SQL)}
            peak=baseline
            class MeasurementTransport:
                def call(self,op,g,payload):
                    nonlocal peak
                    payload=dict(payload)
                    if op=='chunk':
                        raw=payload.pop('rows_json')
                        if hashlib.sha256(raw.encode()).hexdigest()!=payload['sha256']:raise ValueError('Measurement chunk hash mismatch')
                        p=out/'rows'/payload['table']/f"{payload['chunk']:05}.json"
                        if inline:
                            arg=Jsonb(raw_chunk_payload(payload,raw),dumps=lambda value:value)
                        else:
                            payload['rows']=json.loads(p.read_text())
                            if len(payload['rows'])!=len(json.loads(raw)):raise ValueError('Measurement row count mismatch')
                            arg=Jsonb(payload)
                    else:arg=Jsonb(payload)
                    if op=='finish':
                        # Exercise the production ingestion inventory and source parity
                        # locally. Hosted publication still switches on the upload receipt.
                        checks=[{'check':'inventory'}]
                        for i in range(len(manifest['cases'])):
                            checks.extend({'check':f'{i}:{kind}','case':i,'kind':kind} for kind in ('geo','global','promos','discounts','newProducts'))
                        for check in checks:
                            v=pg.execute('SELECT frt_catalog.ingest(%s,%s,%s,%s,%s) AS result',('validate',g,'1',1,Jsonb(check))).fetchone()['result']
                            if v.get('status')!='validated':raise ValueError('Local source parity failed: '+str(check))
                        print('FRT_LOCAL_PARITY='+json.dumps({'checks':len(checks),'passed':True}),flush=True)
                    result=pg.execute('SELECT frt_catalog.ingest(%s,%s,%s,%s,%s) AS result',
                                      (op,g,'1',1,arg)).fetchone()['result']
                    peak=max(peak,size())
                    return result
            result=publish(MeasurementTransport(),gen,manifest,spool)
            if result['status']!='active':raise ValueError('Local full import did not validate')
            # Measure the actual public SQL reader on the same built database.
            # All requests execute locally, not against hosted Supabase.
            timings={}
            def rpc(method,args):
                start=time.perf_counter()
                v=pg.execute('SELECT public.frt_catalog_read_rpc(%s,%s,%s) AS v',(method,Jsonb(args),gen)).fetchone()['v']
                if 'data' not in v:raise ValueError('Local RPC failed '+method+': '+str(v))
                timings.setdefault(method,[]).append((time.perf_counter()-start)*1000)
                return v['data']
            pg.execute('ANALYZE')
            for c in manifest['cases']:
                loc={'enabled':True,'latitude':c['latitude'],'longitude':c['longitude'],'radiusKm':c['radiusKm']}
                rpc('overview',[loc])
                rpc('searchStoresPage',[{'location':loc,'sort':'rating_desc','newOnly':False,'page':1,'pageSize':50}])
                q={'location':loc,'kind':'global','sort':'price_asc','page':1,'pageSize':50}
                data=rpc('searchProductsPage',[q])
                if data['total']!=c['products']:raise ValueError('Local RPC product count mismatch')
                for card in data['rows'][:1]:
                    pair=[card['store_uuid'],card['product_uuid']]
                    rpc('packedCurrentProduct',pair);rpc('packedHistory',pair)
                rpc('searchProductsPage',[{**q,'keyword':'雞'}])
            latency={k:{'n':len(v),'p50_ms':round(statistics.median(v),2),'p95_ms':round(sorted(v)[max(0,math.ceil(len(v)*.95)-1)],2)} for k,v in timings.items()}
            print('FRT_LOCAL_RPC_LATENCY='+json.dumps(latency),flush=True)
            final=size()
            relations={r['relname']:r['bytes'] for r in pg.execute(RELATIONS_SQL)}
            per_table={name:bytes for name,bytes in relations.items() if name.endswith('_'+gen)}
            if len(per_table)!=len(manifest['tables']):raise ValueError('Missing measured physical partitions')
            catalog=sum(relations.values())
            return {'generation':gen,'batch':manifest['batch'],'postgres':actual,'validated':True,
                'stores':manifest['stores'],'products':manifest['products'],'rpc_latency':latency,
                'database_bytes':catalog,'database_added_bytes':final-baseline,
                'database_peak_added_bytes':max(peak,final)-baseline,
                'storage_bytes':storage['bytes'],'storage_objects':storage['objects'],
                'combined_bytes':catalog+storage['bytes'],'database_tables':per_table,
                'storage_tables':storage['per_table'],'local_empty_database_bytes':baseline,
                'local_final_database_bytes':final}
def budget(measured,live):
    # Reclaimed non-active partitions are already included in live database size.
    # For Storage use all existing bytes (conservative; no assumed deletion).
    same=live.get('active_generation')==measured['generation']
    db_peak=int(live['project_database_bytes']) if same else (
        int(live['project_database_bytes'])-int(live['replaceable_partition_bytes'])+
        measured['database_peak_added_bytes'])
    storage_peak=int(live['project_storage_bytes'])+(0 if same else measured['storage_bytes'])
    return {'project_database_now_bytes':int(live['project_database_bytes']),
            'replaceable_partition_bytes':int(live['replaceable_partition_bytes']),
            'project_storage_now_bytes':int(live['project_storage_bytes']),
            'project_database_peak_bytes':db_peak,'project_storage_peak_bytes':storage_peak,
            'database_limit_bytes':DB_LIMIT,'storage_limit_bytes':STORAGE_LIMIT,
            'within_budget':db_peak<=DB_LIMIT and storage_peak<=STORAGE_LIMIT,
            'already_active':same}
