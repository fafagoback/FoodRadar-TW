"""Run real reader SQL against isolated PostgreSQL; never connect to Supabase."""
import os,subprocess,sys,time,uuid
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
S=ROOT/"frt/sql-serving"
sys.path.insert(0,str(S))
from sql_native_codec import encode,decode
from sql_native_adaptive import rewrite,verify,selftest
selftest()

G="20261203183000_"+"b"*16
B=G[:14]
O={"a":25.033,"b":121.5654,"r":5,"kind":"discounts","sort":"rating_desc","page":1,"pageSize":1,"city":"","category":"","promoType":"","minDiscount":30,"minSavings":0,"priceLo":None,"priceHi":None,"newOnly":True,"words":[]}
import json
def j(value):return "'"+json.dumps(value,ensure_ascii=False).replace("'","''")+"'::jsonb"
def hexsql(value):
    raw=encode(value);packed=rewrite(raw);verify(raw,packed)
    assert decode(raw)==decode(packed)
    return "decode('"+packed.hex()+"','hex')"
def times(days):return [[str(i),day+"T12:00:00+08:00"] for i,day in enumerate(days)]
missing=["2026-11-26","2026-11-27","2026-11-28","2026-11-29","2026-11-30","2026-12-02","2026-12-03"]
complete=missing+["2026-12-01"]
header=[[],[1,0,1,5,"a","url"],[2,1,1,8,"b","url"]]
tables=["relational_meta","relational_stores","relational_prices","dictionary","relational_frontend_index","delivery_scope","search_store","search_text","search_time"]
sql=["CREATE ROLE anon NOLOGIN; CREATE ROLE authenticated NOLOGIN; CREATE ROLE service_role NOLOGIN;"]
sql += [(S/f).read_text() for f in ("schema.sql","search.sql","sql-native-codec.sql","sql-native-reader.sql","read-rpc.sql")]
for t in tables:sql.append(f'CREATE TABLE frt_catalog."FRT_test_{t}" PARTITION OF frt_catalog."FRT_{t}" DEFAULT;')
sql.append(f"""
UPDATE frt_catalog."FRT_release" SET generation='{G}',batch='{B}',sha256='{"b"*64}';
INSERT INTO frt_catalog."FRT_relational_meta" VALUES ('{G}','sql_reader_format','"native-indexed-v2"');
INSERT INTO frt_catalog."FRT_relational_stores" VALUES
 ('{G}',1,decode('00000000000000000000000000000001','hex'),'A','Taipei','',25.033,121.5654,5,20,1,1,'a',1,1,1,0,1,0,1,50,false,NULL,NULL,NULL,NULL),
 ('{G}',2,decode('00000000000000000000000000000002','hex'),'B','Taipei','',25.034,121.5654,4,10,1,2,'b',1,1,1,0,1,0,1,40,false,NULL,NULL,NULL,NULL);
INSERT INTO frt_catalog."FRT_relational_prices" VALUES ('{G}',1,10000,5000,1,''),('{G}',2,10000,6000,1,'');
INSERT INTO frt_catalog."FRT_search_store" VALUES
 ('{G}',1,ARRAY[1],ARRAY[1]::smallint[],ARRAY[1]::smallint[],ARRAY[131]::smallint[],ARRAY[0],ARRAY[50.0],ARRAY[50.0],ARRAY[]::integer[],ARRAY[]::double precision[],ARRAY[1]::smallint[],ARRAY[1]::smallint[]),
 ('{G}',2,ARRAY[2],ARRAY[1]::smallint[],ARRAY[2]::smallint[],ARRAY[131]::smallint[],ARRAY[0],ARRAY[40.0],ARRAY[40.0],ARRAY[]::integer[],ARRAY[]::double precision[],ARRAY[1]::smallint[],ARRAY[1]::smallint[]);
INSERT INTO frt_catalog."FRT_search_text" VALUES
 ('{G}',0,0,ARRAY[]::text[],ARRAY['','商品a','商品b'],ARRAY[0,1,2]),
 ('{G}',1,0,ARRAY['','分類'],ARRAY['','分類'],ARRAY[]::integer[]);
INSERT INTO frt_catalog."FRT_dictionary" VALUES
 ('{G}','__metadata',{hexsql([])}),
 ('{G}','__crawl_batches',{hexsql(times(missing))}),
 ('{G}','__tokens',{hexsql({"ts":["2026-12-01","2026-12-02"]})});
INSERT INTO frt_catalog."FRT_relational_frontend_index" VALUES ('{G}','h:0',{hexsql(header)});
DO $test$ DECLARE v jsonb; q jsonb:={j(O)}; BEGIN
 v:=frt_catalog.native_stores_page('{G}',q,'{B}');
 IF (v->>'total')::int<>2 OR (v->'rows'->0->>'store_id')::int<>1 THEN RAISE EXCEPTION 'rating pagination mismatch %',v; END IF;
 v:=frt_catalog.native_stores_page('{G}',q||'{{"sort":"items_desc"}}','{B}');
 IF (v->'rows'->0->>'store_id')::int<>2 THEN RAISE EXCEPTION 'item sort mismatch %',v; END IF;
 v:=frt_catalog.native_stores_page('{G}',q||'{{"sort":"new_desc"}}','{B}');
 IF (v->'rows'->0->>'store_id')::int<>2 THEN RAISE EXCEPTION 'date sort mismatch %',v; END IF;
 v:=frt_catalog.search_products('{G}',q||'{{"sort":"discount_desc"}}');
 IF (v->>'total')::int<>2 OR jsonb_array_length(v->'selected')<>1 THEN RAISE EXCEPTION 'normal search mismatch %',v; END IF;
 v:=frt_catalog.search_products('{G}',q||'{{"sort":"product_name_asc","words":["商品a"],"category":"分類"}}');
 IF (v->>'total')::int<>1 OR (v->'selected'->0->>0)::int<>1 THEN RAISE EXCEPTION 'normalized search text mismatch %',v; END IF;
 v:=frt_catalog.search_products('{G}',q||'{{"words":["a分類"]}}');
 IF (v->>'total')::int<>0 THEN RAISE EXCEPTION 'cross-field false positive %',v; END IF;
 v:=frt_catalog.search_products('{G}',q||'{{"words":["商品a","分類"]}}');
 IF (v->>'total')::int<>1 THEN RAISE EXCEPTION 'separate search terms must match independently %',v; END IF;
 v:=frt_catalog.search_products('{G}',q||'{{"sort":"count_only","countOnly":true}}');
 IF (v->>'total')::int<>2 OR jsonb_array_length(v->'selected')<>0 THEN RAISE EXCEPTION 'count-only mismatch %',v; END IF;
 v:=frt_catalog.native_overview('{G}',q,'{B}')->'meta';
 IF v->'seven_day_history_incomplete' IS DISTINCT FROM 'true'::jsonb OR jsonb_array_length(v->'seven_day_verified_dates')<>6 THEN RAISE EXCEPTION 'missing day not detected %',v; END IF;
 IF frt_catalog.native_find('{G}','00000000-0000-0000-0000-000000000001','1:0') IS DISTINCT FROM ARRAY[1,0] THEN RAISE EXCEPTION 'compact virtual product key lookup failed'; END IF;
END $test$;
UPDATE frt_catalog."FRT_dictionary" SET payload={hexsql(times(complete))} WHERE key='__crawl_batches';
DO $test$ DECLARE v jsonb; BEGIN
 v:=frt_catalog.native_overview('{G}',{j(O)},'{B}')->'meta';
 IF v->'seven_day_history_incomplete' IS DISTINCT FROM 'false'::jsonb OR jsonb_array_length(v->'seven_day_verified_dates')<>7 THEN RAISE EXCEPTION 'complete week not detected %',v; END IF;
END $test$;
-- Exercise SQL decoding of both new adaptive container tags.
DO $codec$ BEGIN
 IF frt_native_codec.j({hexsql(["相同商品描述"]*100)}) IS DISTINCT FROM {j(["相同商品描述"]*100)} THEN
  RAISE EXCEPTION 'adaptive template SQL decoding mismatch';
 END IF;
 IF frt_native_codec.j({hexsql(["x"*i for i in range(1,150)])}) IS DISTINCT FROM {j(["x"*i for i in range(1,150)])} THEN
  RAISE EXCEPTION 'adaptive checkpoint SQL decoding mismatch';
 END IF;
END $codec$;
-- Deliberately remove the second header. Rating page 1 must not decode it.
UPDATE frt_catalog."FRT_relational_frontend_index" SET payload={hexsql(header[:2])} WHERE key='h:0';
DO $test$ DECLARE v jsonb; BEGIN
 v:=frt_catalog.native_stores_page('{G}',{j(O)},'{B}');
 IF (v->>'total')::int<>2 OR (v->'rows'->0->>'store_id')::int<>1 THEN RAISE EXCEPTION 'off-page card was decoded %',v; END IF;
END $test$;
-- Add isolated scope cases after all existing card and product tests.
INSERT INTO frt_catalog."FRT_relational_stores"
 SELECT generation,3,decode('00000000000000000000000000000003','hex'),'遠距1',city,locality,25.15,121.5654,rating,review_count,active,3,'remote1',products,current_count,ref_count,promos,new_stores,new_products,deals,max_savings,false,NULL,NULL,NULL,NULL FROM frt_catalog."FRT_relational_stores" WHERE generation='{G}' AND id=1;
INSERT INTO frt_catalog."FRT_relational_stores"
 SELECT generation,4,decode('00000000000000000000000000000004','hex'),'遠距2',city,locality,25.15,121.5654,rating,review_count,active,4,'remote2',products,current_count,ref_count,promos,new_stores,new_products,deals,max_savings,false,NULL,NULL,NULL,NULL FROM frt_catalog."FRT_relational_stores" WHERE generation='{G}' AND id=1;
INSERT INTO frt_catalog."FRT_relational_stores"
 SELECT generation,5,decode('00000000000000000000000000000005','hex'),'遠距3',city,locality,25.15,121.5654,rating,review_count,active,5,'remote3',products,current_count,ref_count,promos,new_stores,new_products,deals,max_savings,false,NULL,NULL,NULL,NULL FROM frt_catalog."FRT_relational_stores" WHERE generation='{G}' AND id=1;
INSERT INTO frt_catalog."FRT_delivery_scope" VALUES
 ('{G}',1,25.023,121.5554,ARRAY[3,3,3,4,5,1]),
 ('{G}',2,25.023,121.5754,ARRAY[4,5,1]),
 ('{G}',3,25.045,121.5654,ARRAY[5,1]),
 ('{G}',4,25.15,121.5654,ARRAY[3,4,5]);
INSERT INTO frt_catalog."FRT_relational_meta" VALUES ('{G}','delivery_triangles','[[1,2,3,25.023,121.5554,25.023,121.5754,25.045,121.5654]]');
DO $scope$ DECLARE ids int[]; BEGIN
 SELECT array_agg(store_id ORDER BY store_id) INTO ids FROM frt_catalog.search_scope('{G}',25.033,121.5654,5);
 IF ids IS DISTINCT FROM ARRAY[1,2,5] THEN RAISE EXCEPTION 'three distinct nearby points expected, got %',ids; END IF;
 IF NOT EXISTS(SELECT 1 FROM frt_catalog.search_scope('{G}',25.033,121.5654,5) WHERE store_id=5 AND outside_radius) THEN RAISE EXCEPTION 'remote evidence flag missing'; END IF;
 SELECT array_agg(store_id ORDER BY store_id) INTO ids FROM frt_catalog.search_scope('{G}',25.033,121.5654,1);
 IF ids IS DISTINCT FROM ARRAY[1,2,5] THEN RAISE EXCEPTION 'radius must not restrict triangle evidence, got %',ids; END IF;
 SELECT array_agg(store_id ORDER BY store_id) INTO ids FROM frt_catalog.search_scope('{G}',25.055,121.5654,5);
 IF ids IS DISTINCT FROM ARRAY[1,2] THEN RAISE EXCEPTION 'outside mesh must use distance only, got %',ids; END IF;
 SELECT array_agg(store_id ORDER BY store_id) INTO ids FROM frt_catalog.search_scope('{G}',25.023,121.5554,5);
 IF ids IS DISTINCT FROM ARRAY[1,2,5] THEN RAISE EXCEPTION 'triangle vertex boundary mismatch, got %',ids; END IF;
 UPDATE frt_catalog."FRT_delivery_scope" SET store_ids=ARRAY[1] WHERE generation='{G}' AND id=3;
 SELECT array_agg(store_id ORDER BY store_id) INTO ids FROM frt_catalog.search_scope('{G}',25.033,121.5654,5);
 IF ids IS DISTINCT FROM ARRAY[1,2] THEN RAISE EXCEPTION 'two votes must not qualify, got %',ids; END IF;
END $scope$;
SELECT 'FRT SQL reader regression PASS';
""")
name="frt-reader-test-"+uuid.uuid4().hex[:12]
connection=["-h","127.0.0.1","-U","postgres"]
try:
    subprocess.run(["docker","run","--rm","-d","--name",name,"-e","POSTGRES_PASSWORD=local-test-only","postgres:17.6-bookworm"],check=True)
    # The image’s init server accepts only Unix sockets; wait for the final TCP server.
    for _ in range(60):
        if subprocess.run(["docker","exec",name,"pg_isready",*connection],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0:break
        time.sleep(1)
    else:raise RuntimeError("Isolated PostgreSQL failed to start")
    subprocess.run(["docker","exec","-i","-e","PGPASSWORD=local-test-only",name,"psql",*connection,"-v","ON_ERROR_STOP=1"],input="\n".join(sql),text=True,check=True)
finally:
    subprocess.run(["docker","rm","-f",name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=False)
