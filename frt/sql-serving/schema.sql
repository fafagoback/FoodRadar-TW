-- FRT website SQL-serving store. All tables (including physical partitions)
-- are FRT_-prefixed and live in an isolated private schema.
-- This migration does not touch existing applications, task pools, or HF.
CREATE SCHEMA IF NOT EXISTS frt_catalog;
REVOKE ALL ON SCHEMA frt_catalog FROM PUBLIC,anon,authenticated;
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_release"(
 singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
 generation text, batch text, sha256 text, updated_at timestamptz NOT NULL DEFAULT now());
INSERT INTO frt_catalog."FRT_release"(singleton) VALUES(true) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_generation"(
 generation text PRIMARY KEY CHECK(generation ~ '^[0-9]{14}_[0-9a-f]{16}$'),
 batch text NOT NULL,sha256 text NOT NULL,run_id text NOT NULL,run_attempt integer NOT NULL,
 status text NOT NULL CHECK(status IN('staging','active','retired')),
 manifest jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_upload_chunk"(
 generation text NOT NULL,table_name text NOT NULL,chunk_no integer NOT NULL,
 sha256 text NOT NULL, row_count integer NOT NULL, PRIMARY KEY(generation,table_name,chunk_no));
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_relational_meta"(
 generation text NOT NULL,key text COLLATE "C" NOT NULL,value text NOT NULL,PRIMARY KEY(generation,key))
 PARTITION BY LIST(generation);
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_relational_stores"(
 generation text NOT NULL,id integer NOT NULL,uuid bytea NOT NULL,name text,city text,locality text,
 lat double precision,lon double precision,rating double precision,review_count integer,active integer NOT NULL,
 name_rank integer NOT NULL,search_norm text COMPRESSION lz4 NOT NULL,
 products integer NOT NULL,current_count integer NOT NULL,ref_count integer NOT NULL,promos integer NOT NULL,
 new_stores integer NOT NULL,new_products integer NOT NULL,deals integer NOT NULL,max_savings double precision NOT NULL,
 geo_override boolean NOT NULL,geo_lat double precision,geo_lon double precision,geo_active boolean,geo_rating double precision,
 CHECK((geo_override AND geo_active IS NOT NULL) OR (NOT geo_override AND geo_lat IS NULL AND geo_lon IS NULL AND geo_active IS NULL AND geo_rating IS NULL)),
 PRIMARY KEY(generation,id))
 PARTITION BY LIST(generation);
CREATE INDEX IF NOT EXISTS "FRT_stores_v3_geo_idx" ON frt_catalog."FRT_relational_stores"(generation,(CASE WHEN geo_override THEN geo_lat ELSE lat END)) WHERE (CASE WHEN geo_override THEN geo_active ELSE active<>0 END);
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_relational_prices"(
 generation text NOT NULL,id integer NOT NULL,original_cents bigint NOT NULL,effective_cents bigint NOT NULL,
 quantity integer NOT NULL,promotion text NOT NULL,PRIMARY KEY(generation,id))
 PARTITION BY LIST(generation);
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_dictionary"(
 generation text NOT NULL,key text COLLATE "C" NOT NULL,payload bytea NOT NULL,PRIMARY KEY(generation,key))
 PARTITION BY LIST(generation);
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_relational_frontend_index"(
 generation text NOT NULL,key text COLLATE "C" NOT NULL,payload bytea NOT NULL,PRIMARY KEY(generation,key))
 PARTITION BY LIST(generation);
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_uuid_chunks"(
 generation text NOT NULL,id integer NOT NULL,payload bytea NOT NULL,PRIMARY KEY(generation,id))
 PARTITION BY LIST(generation);
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_shop_chunks"(
 generation text NOT NULL,id integer NOT NULL,payload bytea NOT NULL,PRIMARY KEY(generation,id))
 PARTITION BY LIST(generation);
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_history_chunks"(
 generation text NOT NULL,id integer NOT NULL,payload bytea NOT NULL,PRIMARY KEY(generation,id))
 PARTITION BY LIST(generation);
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_delivery_scope"(
 generation text NOT NULL,id integer NOT NULL,lat double precision NOT NULL,lon double precision NOT NULL,
 store_ids integer[] NOT NULL,PRIMARY KEY(generation,id)) PARTITION BY LIST(generation);
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_search_store"(
 generation text NOT NULL,store_id integer NOT NULL,name_ids integer[] COMPRESSION pglz NOT NULL,category_ids smallint[] COMPRESSION pglz NOT NULL,
 price_ids smallint[] COMPRESSION pglz NOT NULL,flags smallint[] COMPRESSION pglz NOT NULL,
 disc_ords integer[] COMPRESSION pglz NOT NULL,disc_vals double precision[] COMPRESSION pglz NOT NULL,sav_vals double precision[] COMPRESSION pglz NOT NULL,
 ver_ords integer[] COMPRESSION pglz NOT NULL,ver_vals double precision[] COMPRESSION pglz NOT NULL,
 seen_ids smallint[] COMPRESSION pglz NOT NULL,first_ids smallint[] COMPRESSION pglz NOT NULL,PRIMARY KEY(generation,store_id)) PARTITION BY LIST(generation);
CREATE OR REPLACE FUNCTION frt_catalog.sparse_val(ords integer[],vals double precision[],ord integer)
RETURNS double precision LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SECURITY INVOKER SET search_path=pg_catalog AS $$
DECLARE lo int:=1; hi int:=coalesce(array_length(ords,1),0); mid int; v int;
BEGIN
 WHILE lo<=hi LOOP
  mid:=(lo+hi)/2; v:=ords[mid];
  IF v=ord THEN RETURN vals[mid]; ELSIF v<ord THEN lo:=mid+1; ELSE hi:=mid-1; END IF;
 END LOOP;
 RETURN 0.0;
END $$;
-- A dictionary segment is one row, instead of 350,000 separate SQL tuples.
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_search_text"(
 generation text NOT NULL,kind smallint NOT NULL,segment integer NOT NULL,
 vals text[] COMPRESSION pglz NOT NULL,norms text[] COMPRESSION pglz NOT NULL,ranks integer[] COMPRESSION pglz NOT NULL,
 PRIMARY KEY(generation,kind,segment)) PARTITION BY LIST(generation);
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_search_time"(
 generation text NOT NULL,id integer NOT NULL,epoch_ms bigint,PRIMARY KEY(generation,id)) PARTITION BY LIST(generation);
-- Explicit read-only role, private data API, defense-in-depth RLS.
DO $$
BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='frt_catalog_reader') THEN CREATE ROLE frt_catalog_reader NOLOGIN; END IF;
 EXECUTE 'GRANT frt_catalog_reader TO '||quote_ident(current_user);
END $$;
GRANT USAGE ON SCHEMA frt_catalog TO frt_catalog_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA frt_catalog TO frt_catalog_reader;
DO $$
DECLARE t record;
BEGIN
 FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='frt_catalog' AND c.relkind IN('r','p') LOOP
  EXECUTE format('ALTER TABLE frt_catalog.%I ENABLE ROW LEVEL SECURITY',t.relname);
  IF NOT EXISTS(SELECT 1 FROM pg_policies WHERE schemaname='frt_catalog' AND tablename=t.relname AND policyname='frt_read_only') THEN
   EXECUTE format('CREATE POLICY frt_read_only ON frt_catalog.%I FOR SELECT TO frt_catalog_reader USING (true)',t.relname);
  END IF;
 END LOOP;
END $$;
CREATE OR REPLACE FUNCTION frt_catalog.km_distance(a double precision,b double precision,c double precision,d double precision)
RETURNS double precision LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE SECURITY INVOKER SET search_path=pg_catalog AS $$
 SELECT 12742*asin(least(1.0,sqrt(power(sin(radians(c-a)/2),2)+cos(radians(a))*cos(radians(c))*power(sin(radians(d-b)/2),2))))
$$;
CREATE OR REPLACE FUNCTION frt_catalog.search_scope(g text,a double precision,b double precision,r double precision)
RETURNS TABLE(store_id integer,outside_radius boolean)
LANGUAGE sql STABLE SECURITY INVOKER SET search_path=pg_catalog,frt_catalog AS $$
WITH nearby AS (
 SELECT id FROM frt_catalog."FRT_relational_stores" WHERE generation=g AND (CASE WHEN geo_override THEN geo_active ELSE active<>0 END)
 AND r BETWEEN 0.1 AND 5 AND (CASE WHEN geo_override THEN geo_lat ELSE lat END) BETWEEN a-r/110.0 AND a+r/110.0
 AND km_distance(a,b,CASE WHEN geo_override THEN geo_lat ELSE lat END,CASE WHEN geo_override THEN geo_lon ELSE lon END)<=r
), mesh AS MATERIALIZED (
 SELECT t,(t->>0)::int i,(t->>1)::int j,(t->>2)::int k,
 (t->>3)::float8 x,(t->>4)::float8 y,(t->>5)::float8 u,(t->>6)::float8 v,(t->>7)::float8 w,(t->>8)::float8 z
 FROM frt_catalog."FRT_relational_meta" m
 CROSS JOIN LATERAL jsonb_array_elements(m.value::jsonb) AS e(t)
 WHERE m.generation=g AND m.key='delivery_triangles'
), containing AS MATERIALIZED (
 SELECT i,j,k FROM mesh
 CROSS JOIN LATERAL (SELECT (v-y)*(a-x)-(u-x)*(b-y) c1,(z-v)*(a-u)-(w-u)*(b-v) c2,(y-z)*(a-w)-(x-w)*(b-z) c3) c
 WHERE r BETWEEN 0.1 AND 5 AND a BETWEEN least(x,u,w)-1e-10 AND greatest(x,u,w)+1e-10
 AND b BETWEEN least(y,v,z)-1e-10 AND greatest(y,v,z)+1e-10
 AND ((c1>=-1e-10 AND c2>=-1e-10 AND c3>=-1e-10) OR (c1<=1e-10 AND c2<=1e-10 AND c3<=1e-10))
 ORDER BY i,j,k LIMIT 1
), observed AS (
 SELECT u.store_id AS id FROM containing c
 JOIN frt_catalog."FRT_delivery_scope" p ON p.generation=g AND p.id IN (c.i,c.j,c.k)
 CROSS JOIN LATERAL unnest(p.store_ids) AS u(store_id)
 GROUP BY u.store_id HAVING count(DISTINCT p.id)=3
)
SELECT id,false FROM nearby UNION ALL
SELECT o.id,true FROM observed o JOIN frt_catalog."FRT_relational_stores" s ON s.generation=g AND s.id=o.id AND (CASE WHEN s.geo_override THEN s.geo_active ELSE s.active<>0 END)
WHERE NOT EXISTS(SELECT 1 FROM nearby n WHERE n.id=o.id)
$$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA frt_catalog FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA frt_catalog TO frt_catalog_reader;
