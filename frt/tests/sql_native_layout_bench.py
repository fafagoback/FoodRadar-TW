"""Exact full import of deduplicated native-indexed format on PostgreSQL 17 only."""
import sys,json,tempfile
from pathlib import Path
from psycopg.types.json import Jsonb
ROOT=Path(__file__).resolve().parents[1]/'sql-serving'
sys.path.insert(0,str(ROOT))
from publish import prepare,publish
from measure_capacity import disposable_postgres,RELATIONS_SQL
from sql_native_layout import transform
settings={"version_num":"170006","block_size":"8192","toast":"pglz","encoding":"UTF8","locale":"en-US","provider":"i"}
with tempfile.TemporaryDirectory(prefix='frt-native-layout-') as tmp:
    tmp=Path(tmp);src=tmp/'native';spool=tmp/'spool';spool.mkdir()
    transform(Path('sizing-input/catalog.db'),src)
    g,m=prepare(src,Path('sizing-output'),spool)
    with disposable_postgres(settings) as (pg,actual):
        # Native TOAST LZ4 only on bytea payloads; all typed projections unchanged.
        for t in ('dictionary','relational_frontend_index','uuid_chunks','shop_chunks','history_chunks'):
            pg.execute(f'ALTER TABLE frt_catalog."FRT_{t}" ALTER COLUMN payload SET COMPRESSION lz4')
        baseline=pg.execute('SELECT pg_database_size(current_database()) n').fetchone()['n'];peak=baseline
        class Local:
            def call(self,op,g,p):
                global peak
                p=dict(p)
                if op=='chunk':
                    raw=p.pop('rows_json')
                    import hashlib
                    assert hashlib.sha256(raw.encode()).hexdigest()==p['sha256']
                    p['rows']=json.loads(raw)
                r=pg.execute('SELECT frt_catalog.ingest(%s,%s,%s,%s,%s) v',(op,g,'1',1,Jsonb(p))).fetchone()['v']
                peak=max(peak,pg.execute('SELECT pg_database_size(current_database()) n').fetchone()['n'])
                return r
        result=publish(Local(),g,m,spool)
        assert result['status']=='active'
        rows=pg.execute(RELATIONS_SQL).fetchall()
        catalog=sum(r['bytes'] for r in rows)
        final=pg.execute('SELECT pg_database_size(current_database()) n').fetchone()['n']
        output={'stores':m['stores'],'products':m['products'],'validated':True,'catalog_bytes':catalog,'added_bytes':final-baseline,'peak_added_bytes':peak-baseline,'peak_against_live':211012755+peak-baseline,'within_450MB':211012755+peak-baseline<=450000000,'tables':{r['relname']:r['bytes'] for r in rows}}
        print('FRT_NATIVE_FULL_LAYOUT_RESULT='+json.dumps(output),flush=True)
