"""Publish each validated V10 release to the FRT SQL serving database.

The upload uses short-lived GitHub OIDC, a private typed ingestion function,
and immutable generations. No HF writes and no long-lived database credentials.
"""
import argparse, hashlib, json, os, re, sqlite3, sys, tempfile, time
from pathlib import Path
from contextlib import nullcontext

def dump(x):
    return json.dumps(x,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def hashbytes(x):return hashlib.sha256(x).hexdigest()
def hexbyte(v):return '\\x'+bytes(v).hex()
def filehash(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def raw_chunk_payload(payload,raw):
    """Insert already verified JSON array directly into local PostgreSQL JSONB input."""
    if not raw.startswith('[') or not raw.endswith(']'):raise ValueError('Invalid raw chunk array')
    return dump(payload)[:-1]+',\"rows\":'+raw+'}'

def jsonlines(path):
    with path.open(encoding='utf-8') as f:
        for line in f:yield json.loads(line)
SOURCE_COLUMNS={
 'relational_meta':['key','value'],
 'relational_stores':['id','uuid','name','city','locality','lat','lon','rating','review_count','active'],
 'relational_prices':['id','original_cents','effective_cents','quantity','promotion'],
 'dictionary':['key','payload'],'relational_frontend_index':['key','payload'],
 'uuid_chunks':['id','payload'],'shop_chunks':['id','payload'],'history_chunks':['id','payload']}
def native_identity(src):
    m=json.loads((src/'manifest.json').read_text())
    if m['format']!='frt-native-rows-v1' or set(m['tables'])!=set(SOURCE_COLUMNS):raise ValueError('Native manifest inventory')
    h=hashlib.sha256()
    for t,v in sorted(m['tables'].items()):
        p=src/(t+'.jsonl');actual=filehash(p)
        if actual!=v['sha256']:raise ValueError('Native source hash mismatch '+t)
        h.update(t.encode()+b'\0'+bytes.fromhex(actual))
    if h.hexdigest()!=m['sha256']:raise ValueError('Native source identity mismatch')
    return m
def rows_for(src,out,*,serialized=False):
    direct=src.is_dir()
    db=None if direct else sqlite3.connect(src.resolve().as_uri()+'?mode=ro',uri=True)
    try:
        if direct:native_identity(src)
        else:
            db.row_factory=sqlite3.Row
            assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'
            inventory={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if inventory!=set(SOURCE_COLUMNS):raise ValueError(f'Unexpected source inventory {inventory}')
        master={r['id']:r for r in jsonlines(out/'store-search.jsonl')}
        geo=json.loads((out/'geo.json').read_text())
        geo_cols=['id','lat','lon','active','products','current_count','ref_count','promos','new_stores','new_products','deals','max_savings','rating']
        geo_by_id={}
        for raw in geo['geo']:
            if len(raw)!=len(geo_cols):raise ValueError('Geo projection width')
            v=dict(zip(geo_cols,raw));v['active']=bool(v['active'])
            if v['id'] in geo_by_id:raise ValueError('Duplicate geo ID')
            geo_by_id[v['id']]=v
        if set(geo_by_id)!=set(master):raise ValueError('Store and geo ID mismatch')
        seen_stores=set()
        for t,cols in SOURCE_COLUMNS.items():
            if db is not None and [r[1] for r in db.execute(f'PRAGMA table_info({t})')]!=cols:
                raise ValueError('Source schema changed: '+t)
            def source(t=t,cols=cols):
                if serialized and direct and t not in ('relational_stores','relational_meta') and cols==sorted(cols):
                    # Final native rows are canonical JSON; add generation without
                    # decoding/encoding large bytea payloads a second time.
                    with (src/(t+'.jsonl')).open(encoding='utf-8') as f:
                        for line in f:
                            row=line.rstrip('\n')
                            if not row.startswith('{') or not row.endswith('}'):raise ValueError('Invalid canonical SQL row')
                            yield row
                    return
                rows=jsonlines(src/(t+'.jsonl')) if direct else db.execute(f"SELECT * FROM {t} ORDER BY {cols[0]}")
                for row in rows:
                    if set(row.keys())!=set(cols):raise ValueError('Native columns changed '+t)
                    d={k:hexbyte(row[k]) if isinstance(row[k],bytes) else row[k] for k in cols}
                    if t=='relational_stores':
                        s=master[d['id']];d.update(name_rank=s['name_rank'],search_norm=s['search_norm'])
                        if d['id'] in seen_stores:raise ValueError('Duplicate store ID')
                        seen_stores.add(d['id'])
                        q=geo_by_id[d['id']]
                        override=any(d[k]!=q[k] for k in ('lat','lon','rating')) or bool(d['active'])!=q['active']
                        d.update({k:q[k] for k in ('products','current_count','ref_count','promos','new_stores','new_products','deals','max_savings')})
                        d.update(geo_override=override,**{'geo_'+k:q[k] if override else None for k in ('lat','lon','active','rating')})
                    yield d
                if t=='relational_meta':
                    triangles=geo['triangles']
                    points={}
                    for point_id,lat,lon,store_ids in geo['points']:
                        if (type(point_id) is not int or not 0<point_id<=2147483647 or point_id in points
                            or type(lat) not in (int,float) or type(lon) not in (int,float)
                            or not -90<=lat<=90 or not -180<=lon<=180
                            or not isinstance(store_ids,list) or any(type(i) is not int or i not in geo_by_id for i in store_ids)
                            or store_ids!=sorted(set(store_ids))):
                            raise ValueError('Invalid normalized delivery row '+str(point_id))
                        points[point_id]=(lat,lon)
                    if not isinstance(triangles,list) or len(points)!=len(geo['points']):
                        raise ValueError('Invalid delivery triangle inventory')
                    prev=None
                    for tri in triangles:
                        if len(tri)!=9 or tri[:3]!=sorted(set(tri[:3])) or any(tuple(tri[3+2*i:5+2*i])!=points.get(k) for i,k in enumerate(tri[:3])) or (prev is not None and tri[:3]<=prev):
                            raise ValueError('Invalid delivery triangle index')
                        x,y,u,v,w,z=tri[3:]
                        if abs((v-y)*(w-x)-(u-x)*(z-y))<1e-10:
                            raise ValueError('Degenerate delivery triangle')
                        prev=tri[:3]
                    yield {'key':'delivery_triangles','value':dump(triangles)}
            yield 'FRT_'+t,source()
        if seen_stores!=set(geo_by_id):raise ValueError('Store/geo row inventory mismatch')
        yield 'FRT_delivery_scope',(dict(zip(['id','lat','lon','store_ids'],r)) for r in geo['points'])
        cols=['store_id','name_ids','category_ids','price_ids','flags','discount_pct','savings','verified_pct','seen_ids','first_ids']
        def search_rows():
            seen=set();products=0
            for r in jsonlines(out/'search.jsonl'):
                if len(r)!=len(cols) or r[0] not in seen_stores or r[0] in seen:raise ValueError('Invalid search store identity')
                n=len(r[1])
                if any(not isinstance(v,list) or len(v)!=n for v in r[1:]):raise ValueError('Invalid search ordinal count')
                seen.add(r[0]);products+=n
                yield dict(zip(cols,r))
            expected=json.loads((out/'expected.json').read_text())
            if products!=expected['products']:raise ValueError('Search product count mismatch')
        def search_text_rows():
            seen=set()
            for r in jsonlines(out/'search-text.jsonl'):
                k=(r['kind'],r['segment']);n=len(r['norms'])
                if k in seen or k[0] not in (0,1) or n>2048:raise ValueError('Invalid text segment')
                seen.add(k)
                if k[0]==0:
                    if r['vals'] not in ([],['']*n) or len(r['ranks'])!=n:raise ValueError('Invalid name segment')
                    r['vals']=[]
                else:
                    if len(r['vals'])!=n or r['ranks'] not in ([],[0]*n):raise ValueError('Invalid category segment')
                    r['ranks']=[]
                yield r
        yield 'FRT_search_store',search_rows()
        yield 'FRT_search_text',search_text_rows()
        yield 'FRT_search_time',({'id':i,'epoch_ms':v} for i,v in enumerate(json.loads((out/'timestamps.json').read_text())))
    finally:
        if db is not None:db.close()

def validate_upload_chunk(table,chunk,raw):
    data=raw.encode('utf-8')
    if len(data)>4_000_000:raise ValueError(f'SQL chunk exceeds RPC raw limit: {table}/{chunk}')
    envelope=json.dumps({'table':table,'chunk':chunk,'sha256':'a'*64,'rows_json':raw},ensure_ascii=False)
    if len(envelope.encode('utf-8'))>5_990_000:raise ValueError(f'SQL chunk exceeds RPC envelope limit: {table}/{chunk}')

def prepare_identity(src,out):
    if src.is_dir():
        identity=native_identity(src)
        meta={r['key']:json.loads(r['value']) for r in jsonlines(src/'relational_meta.jsonl')}
    else:
        with sqlite3.connect(src.resolve().as_uri()+'?mode=ro',uri=True) as db:
            meta={k:json.loads(v) for k,v in db.execute('SELECT key,value FROM relational_meta')}
        identity={'sha256':filehash(src),'source_bytes':src.stat().st_size}
    expected=json.loads((out/'expected.json').read_text())
    batch=meta['batch']
    identity_hash=hashlib.sha256(b'frt-normalized-indexed-v3\0'+bytes.fromhex(identity['sha256']))
    for name in ('geo.json','store-search.jsonl','search.jsonl','search-text.jsonl','timestamps.json'):
        identity_hash.update(name.encode()+b'\0'+bytes.fromhex(filehash(out/name)))
    sha=identity_hash.hexdigest();gen=batch+'_'+sha[:16]
    assert meta['format']=='foodradar-relational-overlay-v10' and re.fullmatch(r'\d{14}',batch)
    assert expected['stores']==meta['counts']['stores'] and expected['products']==meta['counts']['searchable_links']
    manifest=dict(batch=batch,sha256=sha,source_bytes=identity['source_bytes'],
                  stores=expected['stores'],products=expected['products'],cases=expected['cases'],tables={})
    return gen,manifest

def prepare(src,out,spool):
    gen,manifest=prepare_identity(src,out)
    for table,rows in rows_for(src,out,serialized=True):
        folder=spool/table;folder.mkdir()
        chunk=0;count=0;parts=[];nbytes=2
        def flush():
            nonlocal parts,nbytes,chunk
            if not parts:return
            value='['+','.join(parts)+']'
            validate_upload_chunk(table,chunk,value)
            (folder/f'{chunk:05}.json').write_text(value,encoding='utf-8')
            chunk+=1;parts=[];nbytes=2
        for row in rows:
            if isinstance(row,str):text='{\"generation\":'+dump(gen)+','+row[1:]
            else:text=dump({'generation':gen,**row})
            size=len(text.encode('utf-8'))+1
            if size+1>4_000_000:raise ValueError(f'Oversized independent row in {table}: {size}')
            if parts and (nbytes+size>1_250_000 or len(parts)>=1500):flush()
            parts.append(text);nbytes+=size;count+=1
        flush()
        manifest['tables'][table]={'rows':count,'chunks':chunk,'sha256':[filehash(folder/f'{i:05}.json') for i in range(chunk)]}
        print('FRT_EXPORT',table,count,chunk,flush=True)
    assert manifest['tables']['FRT_relational_stores']['rows']==manifest['stores']
    return gen,manifest

def load_prepared(spool):
    """Read a single COPY bundle or an immutable pre-cutover Artifact."""
    if (spool/'frt-sql.zip').is_file():
        from copy_bundle import load_bundle
        return load_bundle(spool/'frt-sql.zip')
    manifest=json.loads((spool.parent/'manifest.json').read_text())
    batch=manifest['batch'];sha=manifest['sha256']
    if not re.fullmatch(r'\d{14}',batch) or not re.fullmatch(r'[0-9a-f]{64}',sha):
        raise ValueError('Invalid prepared SQL identity')
    tables={'FRT_'+t for t in SOURCE_COLUMNS}|{'FRT_delivery_scope','FRT_search_store','FRT_search_text','FRT_search_time'}
    if set(manifest['tables'])!=tables:raise ValueError('Prepared SQL table inventory mismatch')
    for table,spec in manifest['tables'].items():
        count=spec['chunks']; hashes=spec['sha256']
        if type(count) is not int or count<0 or len(hashes)!=count:
            raise ValueError('Invalid prepared SQL chunk inventory '+table)
        folder=spool/table
        if count==0 and not folder.exists():folder.mkdir()
        if {p.name for p in folder.iterdir()}!={f'{i:05}.json' for i in range(count)}:
            raise ValueError('Prepared SQL chunk inventory mismatch '+table)
        for i,expected in enumerate(hashes):
            if filehash(folder/f'{i:05}.json')!=expected:
                raise ValueError('Prepared SQL chunk checksum mismatch '+table)
    return batch+'_'+sha[:16],manifest

class LocalTransport:
    def __init__(self,runid,attempt):
        import psycopg
        self.pg=psycopg.connect(autocommit=True)
        self.runid=runid;self.attempt=attempt
    def call(self,op,gen,payload):
        from psycopg.types.json import Jsonb
        if op=='chunk':
            raw=payload.pop('rows_json')
            assert hashbytes(raw.encode())==payload['sha256']
            arg=Jsonb(raw_chunk_payload(payload,raw),dumps=lambda value:value)
        else:arg=Jsonb(payload)
        return self.pg.execute('SELECT frt_catalog.ingest(%s,%s,%s,%s,%s)',
             (op,gen,self.runid,self.attempt,arg)).fetchone()[0]

# Publishable key grants no catalog access without a valid GitHub OIDC token.
PUBLISH_RPC_ENDPOINT="https://fanffwnhkxpfhttylntw.supabase.co/rest/v1/rpc/frt_catalog_publish_rpc"
PUBLISHABLE_KEY="sb_publishable_fsrieSLUXlq-_WDpPY9K_w_eO-dN_jT"

class RemoteTransport:
    def __init__(self,endpoint):
        # Existing FRT GitHub OIDC transport; no service-role secret in GitHub.
        import requests
        from urllib.parse import urlencode
        self.endpoint=endpoint.rstrip('/')
        from rotation import config
        allowed={PUBLISH_RPC_ENDPOINT:PUBLISHABLE_KEY}
        for ref,entry in config()["projects"].items():
            if entry["publish_endpoint"]!=f"https://{ref}.supabase.co/rest/v1/rpc/frt_catalog_publish_rpc":
                raise ValueError("Unexpected FRT replica endpoint")
            allowed[entry["publish_endpoint"]]=entry["publishable_key"]
        if self.endpoint not in allowed:
            raise ValueError('Unexpected FRT publish endpoint')
        self.publishable_key=allowed[self.endpoint]
        self.session=requests.Session()
        self.token=None;self.expires=0
        self.urlencode=urlencode
    def get_token(self):
        if self.token and time.monotonic()<self.expires:return self.token
        base=os.environ['ACTIONS_ID_TOKEN_REQUEST_URL']
        url=base+('&' if '?' in base else '?')+self.urlencode({'audience':'foodradar-tw:catalog-publish'})
        r=self.session.get(url,headers={'Authorization':'Bearer '+os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']},timeout=20)
        r.raise_for_status();self.token=r.json()['value'];self.expires=time.monotonic()+150
        return self.token
    def call(self,op,gen,payload):
        import requests
        body=dump({'op':op,'generation':gen,'payload':payload}).encode('utf-8')
        # Retry transient gateway/origin failures (including Cloudflare 520).
        # The immutable chunk SHA and server-side receipts make retries idempotent.
        last='unknown';auth_failures=0
        for attempt in range(7):
            retry_after=0
            try:
                r=self.session.post(self.endpoint,data=body,headers={'apikey':self.publishable_key,'Content-Type':'application/json','X-FR-Workflow-Token':self.get_token(),**({'X-FRT-Capacity-Measured':'v1'} if getattr(self,'capacity_measured',False) else {})},timeout=145)
                if r.ok:return r.json()
                last='HTTP '+str(r.status_code)
                if r.status_code in (401,403):
                    self.token=None;auth_failures+=1
                    if auth_failures>=2:raise ValueError(f'FRT publish authorization failed: {r.status_code}')
                elif r.status_code not in (408,425,429,500,502,503,504,520,521,522,523,524,525,526,529,546):
                    raise ValueError(f'FRT publish {op}: HTTP {r.status_code} {r.text[:300]}')
                else:
                    value=r.headers.get('Retry-After','')
                    if value.isdecimal():retry_after=min(60,int(value))
            except requests.RequestException as e:
                last=type(e).__name__
            if attempt==6:break
            delay=max(retry_after,min(30,2**attempt))
            print(f'FRT_UPLOAD_RETRY op={op} table={payload.get("table","-")} chunk={payload.get("chunk","-")} attempt={attempt+1} reason={last} delay={delay}s',flush=True)
            time.sleep(delay)
        raise RuntimeError(f'FRT publish {op} exhausted retries: {last}; resume the saved SQL Artifact')

def publish(transport,gen,manifest,spool):
    started=time.monotonic()
    begin=transport.call('begin',gen,manifest)
    if begin['status']=='active':
        return {**begin,'already_active':True}
    status=transport.call('status',gen,{})
    received={k:set(v) for k,v in status['received'].items()}
    print('FRT_UPLOAD_RESUME='+dump({'generation':gen,'received_chunks':sum(len(v) for v in received.values()),'expected_chunks':sum(s['chunks'] for s in manifest['tables'].values())}),flush=True)
    for table,spec in manifest['tables'].items():
        for i in range(spec['chunks']):
            if i in received.get(table,set()):continue
            raw=(spool/table/f'{i:05}.json').read_text(encoding='utf-8')
            response=transport.call('chunk',gen,{'table':table,'chunk':i,'sha256':hashbytes(raw.encode('utf-8')),'rows_json':raw})
            if response.get('status')!='received':raise ValueError('Unexpected receipt')
            if i%25==0 or i+1==spec['chunks']:
                print('FRT_UPLOAD',table,i+1,spec['chunks'],flush=True)
    # All upload chunk receipts are complete; finish activates this version.
    # No separate product/search validation RPC calls.
    result=transport.call('finish',gen,{})
    if result.get('status')!='active' or result.get('generation')!=gen:
        raise ValueError('FRT generation did not activate')
    result['elapsed_seconds']=round(time.monotonic()-started,2)
    return result

def main():
    p=argparse.ArgumentParser()
    p.add_argument('source',type=Path);p.add_argument('projection',type=Path)
    p.add_argument('--local',action='store_true');p.add_argument('--endpoint',default=PUBLISH_RPC_ENDPOINT)
    p.add_argument('--measure-only',action='store_true')
    modes=p.add_mutually_exclusive_group()
    modes.add_argument('--prepare-spool',type=Path)
    modes.add_argument('--prepared-spool',type=Path)
    p.add_argument('--capacity-report',type=Path,default=Path('data/frt-release/sql-capacity-report.json'))
    p.add_argument('--run-id',default=os.environ.get('GITHUB_RUN_ID','1'))
    p.add_argument('--attempt',type=int,default=int(os.environ.get('GITHUB_RUN_ATTEMPT','1')))
    a=p.parse_args()
    if not a.local and not a.endpoint:p.error('--endpoint is required for remote publication')
    if a.prepare_spool:
        a.prepare_spool.mkdir(parents=True,exist_ok=False)
        from copy_bundle import write_bundle
        gen,manifest=prepare_identity(a.source,a.projection)
        manifest=write_bundle(a.prepare_spool/'frt-sql.zip',gen,manifest,rows_for(a.source,a.projection))
        print('FRT_SQL_PREPARED='+gen,flush=True)
        return
    context=nullcontext(a.prepared_spool) if a.prepared_spool else tempfile.TemporaryDirectory(prefix='frt-sql-')
    with context as tmp:
        spool=Path(tmp)
        from copy_bundle import write_bundle, legacy_rows, copy_import, connect_target, measure_copy
        bundle=spool/'frt-sql.zip'
        if a.prepared_spool:
            gen,manifest=load_prepared(spool)
        else:
            gen,manifest=prepare_identity(a.source,a.projection)
            manifest=write_bundle(bundle,gen,manifest,rows_for(a.source,a.projection))
        # Convert old saved SQL Artifacts without rebuilding Native or crawling.
        if not bundle.is_file() and not a.local:
            manifest=write_bundle(bundle,gen,manifest,legacy_rows(spool,manifest))
        from rotation import enabled,config,read_route,publication_target,require_candidate,require_ready,switch_after_upload
        route=settings=target=None
        if not a.local and enabled():
            settings=config()
            route=require_ready(settings)
            target=publication_target(route,settings,gen,manifest["sha256"])
            a.endpoint=settings["projects"][target]["publish_endpoint"]
        transport=LocalTransport(a.run_id,a.attempt) if a.local else RemoteTransport(a.endpoint)
        capacity=None
        if not a.local:
            from measure_capacity import budget
            live=transport.call('capacity',gen,{})
            if route is not None:
                require_candidate(route,settings,gen,manifest["sha256"],live)
            if route is None or target is None:
                raise ValueError('Single-bundle publication requires configured dual-catalog rotation')
            capacity=measure_copy(gen,manifest,bundle,live)
            latest=transport.call('capacity',gen,{})
            if any(live[k]!=latest[k] for k in ('version_num','block_size','toast','encoding','locale','provider')):
                raise ValueError('Hosted PostgreSQL environment changed during measurement')
            if route is not None:
                if read_route(settings)!=route:raise ValueError("Route changed before capacity verification")
                require_candidate(route,settings,gen,manifest["sha256"],latest)
            capacity['budget']=budget(capacity,latest)
            a.capacity_report.parent.mkdir(parents=True,exist_ok=True)
            a.capacity_report.write_text(json.dumps(capacity,ensure_ascii=False,indent=2),encoding='utf-8')
            print('FRT_SQL_CAPACITY='+dump(capacity),flush=True)
            if a.measure_only:return
            if not capacity['budget']['within_budget']:
                raise ValueError('Measured release exceeds safe capacity; no SB data uploaded')
            transport.capacity_measured=True
        elif a.measure_only:p.error('--measure-only requires the hosted endpoint for settings')
        if not a.local and os.environ.get("FRT_PENDING_STATE_DRAFT"):
            from state_recovery import stage
            stage(Path(os.environ["FRT_PENDING_STATE_DRAFT"]),gen,manifest)
        if route is not None and not os.environ.get("FRT_PENDING_STATE_DRAFT"):
            raise ValueError("Rotation requires the durable State journal")
        if a.local:
            result=copy_import(transport.pg,gen,manifest,bundle,a.run_id,a.attempt) if bundle.is_file() else publish(transport,gen,manifest,spool)
        elif latest.get('active_generation')==gen:
            result={'status':'active','generation':gen,'already_active':True}
        else:
            # One authenticated PostgreSQL session and transaction; no chunk RPCs.
            with connect_target(target) as pg:
                if read_route(settings)!=route:raise ValueError('Route changed before COPY')
                result=copy_import(pg,gen,manifest,bundle,a.run_id,a.attempt)
        if route is not None:
            confirmed=switch_after_upload(route,settings,target,gen,manifest["sha256"],transport.get_token())
            result["project_ref"]=confirmed["project_ref"]
            result["previous_route"]=route
        if capacity is not None and result.get('db_bytes') is not None:
            capacity['actual_project_database_after_bytes']=int(result['db_bytes'])
            capacity['actual_minus_measured_peak_bytes']=int(result['db_bytes'])-capacity['budget']['project_database_peak_bytes']
            a.capacity_report.write_text(json.dumps(capacity,ensure_ascii=False,indent=2),encoding='utf-8')
            print('FRT_SQL_CAPACITY_ACTUAL='+dump(capacity),flush=True)
        report={'generation':gen,'batch':manifest['batch'],'sha256':manifest['sha256'],
                'source_bytes':manifest['source_bytes'],'stores':manifest['stores'],
                'products':manifest['products'],'tables':manifest['tables'],'result':result,'capacity':capacity}
        (a.projection/'sql-publish-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print('FRT_SQL_PUBLISH='+dump(report),flush=True)
if __name__=='__main__':main()
