-- One-time direct replacement. Existing Raw/State and all other projects are untouched.
-- Run as owner with publication lock; transaction must be atomic.
BEGIN;
SELECT pg_advisory_xact_lock(hashtextextended('frt-catalog-publication-v1',0));
DO $guard$
BEGIN
 IF EXISTS(SELECT 1 FROM frt_catalog."FRT_generation" WHERE status='staging') THEN RAISE EXCEPTION 'FRT publication is staging';END IF;
 IF EXISTS(SELECT 1 FROM frt_catalog."FRT_relational_stores" s FULL JOIN frt_catalog."FRT_geo_scope" g USING(generation,id) WHERE s.id IS NULL OR g.id IS NULL) THEN RAISE EXCEPTION 'Store/geo ID mismatch';END IF;
END $guard$;
ALTER TABLE frt_catalog."FRT_relational_stores" RENAME TO "FRT_stores_legacy_v2";
DO $rename$
DECLARE t record;
BEGIN
 FOR t IN SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid=i.inhrelid WHERE i.inhparent='frt_catalog."FRT_stores_legacy_v2"'::regclass LOOP
  EXECUTE format('ALTER TABLE frt_catalog.%I RENAME TO %I',t.relname,replace(t.relname,'FRT_relational_stores_','FRT_stores_old_'));
 END LOOP;
END $rename$;
CREATE TABLE IF NOT EXISTS frt_catalog."FRT_relational_stores"(
 generation text NOT NULL,id integer NOT NULL,uuid bytea NOT NULL,name text,city text,locality text,
 lat double precision,lon double precision,rating double precision,review_count integer,active integer NOT NULL,
 name_rank integer NOT NULL,search_norm text COMPRESSION lz4 NOT NULL,
 products integer NOT NULL,current_count integer NOT NULL,ref_count integer NOT NULL,promos integer NOT NULL,
 new_stores integer NOT NULL,new_products integer NOT NULL,deals integer NOT NULL,max_savings double precision NOT NULL,
 geo_override boolean NOT NULL,geo_lat double precision,geo_lon double precision,geo_active boolean,geo_rating double precision,
 CHECK((geo_override AND geo_active IS NOT NULL) OR (NOT geo_override AND geo_lat IS NULL AND geo_lon IS NULL AND geo_active IS NULL AND geo_rating IS NULL)),
 PRIMARY KEY(generation,id),UNIQUE(generation,uuid))
 PARTITION BY LIST(generation);
CREATE INDEX IF NOT EXISTS "FRT_stores_v3_geo_idx" ON frt_catalog."FRT_relational_stores"(generation,(CASE WHEN geo_override THEN geo_lat ELSE lat END)) WHERE (CASE WHEN geo_override THEN geo_active ELSE active<>0 END);

DO $parts$
DECLARE v record;
BEGIN
 FOR v IN SELECT DISTINCT generation FROM frt_catalog."FRT_stores_legacy_v2" LOOP
  EXECUTE format('CREATE TABLE frt_catalog.%I PARTITION OF frt_catalog."FRT_relational_stores" FOR VALUES IN (%L)','FRT_relational_stores_'||v.generation,v.generation);
  EXECUTE format('ALTER TABLE frt_catalog.%I SET (toast_tuple_target=512)','FRT_relational_stores_'||v.generation);
  EXECUTE format('ALTER TABLE frt_catalog.%I ENABLE ROW LEVEL SECURITY','FRT_relational_stores_'||v.generation);
 END LOOP;
END $parts$;
INSERT INTO frt_catalog."FRT_relational_stores"
SELECT s.*,g.products,g.current_count,g.ref_count,g.promos,g.new_stores,g.new_products,g.deals,g.max_savings,
 x.diff,CASE WHEN x.diff THEN g.lat END,CASE WHEN x.diff THEN g.lon END,CASE WHEN x.diff THEN g.active END,CASE WHEN x.diff THEN g.rating END
FROM frt_catalog."FRT_stores_legacy_v2" s JOIN frt_catalog."FRT_geo_scope" g USING(generation,id)
CROSS JOIN LATERAL (SELECT s.lat IS DISTINCT FROM g.lat OR s.lon IS DISTINCT FROM g.lon OR s.rating IS DISTINCT FROM g.rating OR (s.active<>0) IS DISTINCT FROM g.active AS diff) x;
DO $verify$
BEGIN
 IF EXISTS(SELECT 1 FROM frt_catalog."FRT_stores_legacy_v2" s FULL JOIN frt_catalog."FRT_relational_stores" n USING(generation,id)
 WHERE s.id IS NULL OR n.id IS NULL OR ROW(s.uuid,s.name,s.city,s.locality,s.lat,s.lon,s.rating,s.review_count,s.active,s.name_rank,s.search_norm)
 IS DISTINCT FROM ROW(n.uuid,n.name,n.city,n.locality,n.lat,n.lon,n.rating,n.review_count,n.active,n.name_rank,n.search_norm))
 THEN RAISE EXCEPTION 'Store data mismatch';END IF;
 IF EXISTS(SELECT 1 FROM frt_catalog."FRT_geo_scope" g FULL JOIN frt_catalog."FRT_relational_stores" n USING(generation,id)
 WHERE g.id IS NULL OR n.id IS NULL OR ROW(g.lat,g.lon,g.active,g.products,g.current_count,g.ref_count,g.promos,g.new_stores,g.new_products,g.deals,g.max_savings,g.rating)
 IS DISTINCT FROM ROW(CASE WHEN n.geo_override THEN n.geo_lat ELSE n.lat END,CASE WHEN n.geo_override THEN n.geo_lon ELSE n.lon END,CASE WHEN n.geo_override THEN n.geo_active ELSE n.active<>0 END,n.products,n.current_count,n.ref_count,n.promos,n.new_stores,n.new_products,n.deals,n.max_savings,CASE WHEN n.geo_override THEN n.geo_rating ELSE n.rating END))
 THEN RAISE EXCEPTION 'Geo data mismatch';END IF;
END $verify$;
ALTER TABLE frt_catalog."FRT_relational_stores" ENABLE ROW LEVEL SECURITY;
CREATE POLICY frt_read_only ON frt_catalog."FRT_relational_stores" FOR SELECT TO frt_catalog_reader USING(true);
REVOKE ALL ON frt_catalog."FRT_relational_stores" FROM PUBLIC,anon,authenticated;
GRANT SELECT ON frt_catalog."FRT_relational_stores" TO frt_catalog_reader;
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


CREATE OR REPLACE FUNCTION frt_catalog.native_overview(g text,o jsonb,batch0 text) RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path=pg_catalog,frt_catalog AS $fn$
DECLARE c record;m jsonb;times jsonb;latest text;baseline text;days jsonb;
BEGIN
 SELECT count(*)::int stores,coalesce(sum(s.products),0)::int products,
 coalesce(sum(s.current_count),0)::int current_count,coalesce(sum(s.ref_count),0)::int ref_count,
 coalesce(sum(s.promos),0)::int promos,coalesce(sum(s.new_stores),0)::int new_stores,
 coalesce(sum(s.new_products),0)::int new_products,coalesce(sum(s.deals),0)::int deals,
 coalesce(max(s.max_savings),0) max_savings,count(*) FILTER(WHERE sc.outside_radius)::int remote
 INTO c FROM frt_catalog.search_scope(g,(o->>'a')::float8,(o->>'b')::float8,(o->>'r')::float8) sc
 JOIN frt_catalog."FRT_relational_stores" s ON s.generation=g AND s.id=sc.store_id;
 SELECT coalesce(jsonb_object_agg(x->>0,x->1),'{}'::jsonb) INTO m FROM jsonb_array_elements(frt_native_codec.j(frt_catalog.native_dict(g,'__metadata'))) x;
 times:=frt_native_codec.j(frt_catalog.native_dict(g,'__crawl_batches'));
 SELECT max((x->>1) COLLATE "C"),min((x->>1) COLLATE "C") INTO latest,baseline FROM jsonb_array_elements(times) x WHERE coalesce(x->>1,'')<>'';
 IF latest IS NULL THEN RAISE EXCEPTION 'missing_batch_times';END IF;
 SELECT coalesce(jsonb_agg(d0 ORDER BY d0),'[]'::jsonb) INTO days FROM (
  SELECT DISTINCT left(x->>1,10) AS d0 FROM jsonb_array_elements(times) x
  WHERE coalesce(x->>1,'')<>'' AND left(x->>1,10)::date BETWEEN left(latest,10)::date-6 AND left(latest,10)::date
 ) q;
 RETURN jsonb_build_object('meta',m||jsonb_build_object('application','FoodRadar','latest_batch',batch0,'latest_processed_at',latest,'baseline_processed_at',baseline,'seven_day_verified_dates',days,'seven_day_history_incomplete',jsonb_array_length(days)<7,
 'source_counts',jsonb_build_object('stores',c.stores,'products',c.products),'published_searchable_products',c.products,'published_searchable_stores',c.stores,'active_products',c.products,'current_verified_products',c.current_count,'active_comparable_products',c.ref_count,'seven_day_reference_products',c.ref_count,'active_platform_promotions',c.promos,'remote_observed_stores',c.remote,'delivery_observation_batch',batch0),
 'summary',jsonb_build_object('stores',c.new_stores,'newProducts',c.new_products,'promotions',c.promos,'maxSavings',c.max_savings,'deals',c.deals));
END $fn$;
CREATE OR REPLACE FUNCTION frt_catalog.native_stores_page(g text,o jsonb,batch0 text) RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path=pg_catalog,frt_catalog AS $fn$
DECLARE result jsonb;tokens bytea:=frt_catalog.native_dict(g,'__tokens');p int:=(o->>'page')::int;n int:=(o->>'pageSize')::int;sort0 text:=o->>'sort';
BEGIN
 WITH chosen AS MATERIALIZED (
 SELECT s.id,s.name_rank,coalesce(s.rating,0) rating,coalesce(s.review_count,0) reviews,sc.outside_radius,
 CASE WHEN sort0 IN ('new_asc','new_desc','items_asc','items_desc') THEN frt_catalog.native_header(g,s.id) END header
 FROM frt_catalog.search_scope(g,(o->>'a')::float8,(o->>'b')::float8,(o->>'r')::float8) sc
 JOIN frt_catalog."FRT_relational_stores" s ON s.generation=g AND s.id=sc.store_id
 WHERE (NOT coalesce((o->>'newOnly')::boolean,true) OR s.new_stores>0) AND coalesce(s.name,'')<>''
 AND (coalesce(o->>'city','') IN ('','全部') OR strpos(coalesce(s.city,''),o->>'city')>0)
 AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(o->'words') w WHERE strpos(s.search_norm,w)=0)
 ), numbered AS (
 SELECT *,row_number() OVER(ORDER BY
 CASE WHEN sort0 IN ('name_asc','store_name_asc') THEN name_rank END ASC,
 CASE WHEN sort0='store_name_desc' THEN name_rank END DESC,
 CASE WHEN sort0='new_asc' THEN frt_catalog.native_token(tokens,'ts',(header->>1)::int) END ASC NULLS LAST,
 CASE WHEN sort0='new_desc' THEN frt_catalog.native_token(tokens,'ts',(header->>1)::int) END DESC NULLS LAST,
 CASE WHEN sort0='items_asc' THEN (header->>3)::int END ASC,
 CASE WHEN sort0='items_desc' THEN (header->>3)::int END DESC,
 CASE WHEN sort0='reviews_asc' THEN reviews END ASC,
 CASE WHEN sort0='reviews_desc' THEN reviews END DESC,
 CASE WHEN sort0='rating_asc' THEN rating END ASC,
 CASE WHEN sort0='rating_desc' THEN rating END DESC,
 CASE WHEN sort0 IN ('rating_asc','rating_desc') THEN reviews END DESC,id) rn FROM chosen
 )
 SELECT jsonb_build_object('total',(SELECT count(*) FROM chosen),'rows',coalesce(jsonb_agg(frt_catalog.native_evidence(frt_catalog.native_store(g,id,tokens),o,outside_radius,batch0) ORDER BY rn),'[]'::jsonb),'hasNext',p::bigint*n<(SELECT count(*) FROM chosen))
 INTO result FROM numbered WHERE rn>(p-1)::bigint*n AND rn<=p::bigint*n;
 RETURN result;
END $fn$;
CREATE SCHEMA IF NOT EXISTS frt_read_api;
REVOKE ALL ON SCHEMA frt_read_api FROM PUBLIC,anon,authenticated,service_role;
CREATE OR REPLACE FUNCTION frt_read_api.dispatch(method text,args jsonb,generation text DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET statement_timeout='40s' AS $fn$
DECLARE ptr record;g text;v jsonb;loc jsonb;o jsonb;data jsonb;kind0 text;sort0 text;p int;n int;a float8;b float8;r float8;kw text;pr text;lo bigint;hi bigint;
BEGIN
 IF method IS NULL OR method NOT IN ('version','overview','metadata','fastSummary','searchProductsPage','searchStoresPage','discountCount','packedCurrentProduct','packedHistory')
 OR jsonb_typeof(args) IS DISTINCT FROM 'array' OR jsonb_array_length(args)>2 OR octet_length(args::text)>10000 THEN RAISE EXCEPTION 'invalid_method';END IF;
 SELECT x.generation,x.batch,x.sha256 INTO STRICT ptr FROM frt_catalog."FRT_release" x WHERE singleton;
 g:=ptr.generation;
 IF (SELECT value::jsonb#>>'{}' FROM frt_catalog."FRT_relational_meta" x WHERE x.generation=g AND key='sql_reader_format') IS DISTINCT FROM 'native-indexed-v2'
 THEN RETURN jsonb_build_object('error','catalog_not_ready');END IF;
 IF generation IS NOT NULL AND generation<>g THEN RETURN jsonb_build_object('error','catalog_version_changed','generation',g,'batch',ptr.batch);END IF;
 IF method='version' THEN data:=jsonb_build_object('generation',g,'batch',ptr.batch,'sha256',ptr.sha256,'reader_format','native-indexed-v2');
 ELSIF method IN ('packedCurrentProduct','packedHistory') THEN
  IF jsonb_array_length(args)<>2 OR coalesce(args->>0,'') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' OR coalesce(args->>1,'') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN RAISE EXCEPTION 'invalid_uuid';END IF;
  data:=frt_catalog.native_current_or_history(g,lower(args->>0),lower(args->>1),method='packedHistory');
 ELSE
  v:=args->0;loc:=CASE WHEN method IN ('overview','metadata','fastSummary') THEN v ELSE v->'location' END;
  a:=(loc->>'latitude')::float8;b:=(loc->>'longitude')::float8;r:=(loc->>'radiusKm')::float8;
  IF loc->'enabled' IS DISTINCT FROM 'true'::jsonb OR a IS NULL OR b IS NULL OR r IS NULL OR NOT(a BETWEEN -90 AND 90 AND b BETWEEN -180 AND 180 AND r BETWEEN .1 AND 5) THEN RAISE EXCEPTION 'invalid_location';END IF;
  kind0:=CASE WHEN method='discountCount' THEN 'discounts' ELSE coalesce(v->>'kind','global') END;
  sort0:=coalesce(v->>'sort',CASE WHEN method='searchStoresPage' THEN 'rating_desc' WHEN kind0='discounts' THEN 'discount_desc' WHEN kind0='newProducts' THEN 'new_desc' ELSE 'price_asc' END);
  p:=coalesce((v->>'page')::int,1);n:=coalesce((v->>'pageSize')::int,50);
  kw:=coalesce(v->>'keyword','');pr:=coalesce(v->>'priceRange','');
  IF kind0 NOT IN ('global','discounts','promos','newProducts') OR p NOT BETWEEN 1 AND 120000 OR n NOT BETWEEN 1 AND 50 OR length(kw)>150 OR length(coalesce(v->>'city',''))>80 OR length(coalesce(v->>'category',''))>80 OR length(coalesce(v->>'promoType',''))>30
  OR sort0 NOT IN ('price_asc','price_desc','discount_asc','discount_desc','savings_asc','savings_desc','rating_asc','rating_desc','new_asc','new_desc','promo_first','promo_only','name_asc','store_name_asc','store_name_desc','product_name_asc','product_name_desc','items_asc','items_desc','reviews_asc','reviews_desc') THEN RAISE EXCEPTION 'invalid_filter';END IF;
  IF kind0 IN ('global','newProducts') AND pr IN ('0-100','100-200','200-500','500-') THEN lo:=split_part(pr,'-',1)::bigint*100;hi:=nullif(split_part(pr,'-',2),'')::bigint*100;END IF;
  o:=jsonb_build_object('a',a,'b',b,'r',r,'kind',kind0,'sort',sort0,'page',p,'pageSize',n,'city',coalesce(v->>'city',''),'category',coalesce(v->>'category',''),'promoType',coalesce(v->>'promoType',''),'minDiscount',coalesce(nullif((v->>'minDiscount')::float8,0),30),'minSavings',coalesce((v->>'minSavings')::float8,0),'priceLo',lo,'priceHi',hi,'newOnly',coalesce((v->>'newOnly')::boolean,true),
  'groupDeals',method='searchProductsPage' AND kind0='discounts' AND v->'groupDeals'='true'::jsonb,
  'expandGroup',method='searchProductsPage' AND kind0='discounts' AND n=1 AND v->'groupDeals'='true'::jsonb AND v->'expandGroup'='true'::jsonb,
  'words',CASE WHEN trim(kw)='' THEN '[]'::jsonb ELSE to_jsonb(regexp_split_to_array(lower(normalize(trim(kw),NFKC)),'\s+')) END);
  IF (o->>'minDiscount')::float8 NOT BETWEEN 0 AND 100 OR (o->>'minSavings')::float8 NOT BETWEEN 0 AND 100000000 THEN RAISE EXCEPTION 'invalid_discount';END IF;
  IF method IN ('overview','metadata','fastSummary') THEN data:=frt_catalog.native_overview(g,o,ptr.batch);IF method='metadata' THEN data:=data->'meta';ELSIF method='fastSummary' THEN data:=data->'summary';END IF;
  ELSIF method='discountCount' THEN data:=frt_catalog.search_products(g,o||'{"countOnly":true,"sort":"count_only"}'::jsonb)->'total';
  ELSIF method='searchStoresPage' THEN data:=frt_catalog.native_stores_page(g,o,ptr.batch);
  ELSE data:=frt_catalog.native_products(g,o);END IF;
 END IF;
 RETURN jsonb_build_object('generation',g,'batch',ptr.batch,'data',data);
END $fn$;
GRANT USAGE ON SCHEMA frt_native_codec TO frt_catalog_reader;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA frt_native_codec TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_overview(text,jsonb,text),frt_catalog.native_stores_page(text,jsonb,text) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_overview(text,jsonb,text),frt_catalog.native_stores_page(text,jsonb,text) TO frt_catalog_reader;
GRANT USAGE,CREATE ON SCHEMA frt_read_api TO frt_catalog_reader;
ALTER FUNCTION frt_read_api.dispatch(text,jsonb,text) OWNER TO frt_catalog_reader;
REVOKE CREATE ON SCHEMA frt_read_api FROM frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_read_api.dispatch(text,jsonb,text) FROM PUBLIC,anon,authenticated,service_role;
GRANT USAGE ON SCHEMA frt_read_api TO anon;
GRANT EXECUTE ON FUNCTION frt_read_api.dispatch(text,jsonb,text) TO anon;
CREATE OR REPLACE FUNCTION public.frt_catalog_read_rpc(method text,args jsonb,generation text DEFAULT NULL)
RETURNS jsonb LANGUAGE sql STABLE SECURITY INVOKER SET search_path=pg_catalog SET statement_timeout='40s'
AS $$ SELECT frt_read_api.dispatch(method,args,generation) $$;
REVOKE ALL ON FUNCTION public.frt_catalog_read_rpc(text,jsonb,text) FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION public.frt_catalog_read_rpc(text,jsonb,text) TO anon;
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['FRT_dictionary','FRT_relational_frontend_index','FRT_uuid_chunks','FRT_shop_chunks','FRT_history_chunks'] LOOP
 EXECUTE format('ALTER TABLE frt_catalog.%I ALTER COLUMN payload SET COMPRESSION lz4',t);
 END LOOP;
END $$;
NOTIFY pgrst,'reload schema';

CREATE TABLE IF NOT EXISTS frt_catalog."FRT_validation"(
 generation text NOT NULL REFERENCES frt_catalog."FRT_generation"(generation) ON DELETE CASCADE,
 check_key text NOT NULL, PRIMARY KEY(generation,check_key));
ALTER TABLE frt_catalog."FRT_validation" ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON frt_catalog."FRT_validation" FROM PUBLIC,anon,authenticated,frt_catalog_reader;
-- OIDC-gated publisher calls this private function as the database owner.
-- Only FRT_ serving partitions are created/dropped. Existing projects' tables
-- and FRT task pools are never touched.
CREATE OR REPLACE FUNCTION frt_catalog.ingest(op text,g text,runid text,attempt integer,p jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog,frt_catalog AS $$
DECLARE
 tables text[]:=ARRAY['FRT_relational_meta','FRT_relational_stores','FRT_relational_prices','FRT_dictionary','FRT_relational_frontend_index',
 'FRT_uuid_chunks','FRT_shop_chunks','FRT_history_chunks','FRT_delivery_scope','FRT_search_store','FRT_search_text','FRT_search_time'];
 t text; oldgen text; activegen text; activebatch text; stage record; rec record; part text; batchid text; h text;
 n integer; cnt bigint; chunks bigint; rows_expected bigint; chunks_expected bigint; received bigint;
 sample jsonb; opts jsonb; result jsonb; expected_ids jsonb; actual_ids jsonb;
 radius float8; a float8; b float8; nearby jsonb; observed jsonb;
 dbsize bigint; newbytes bigint; validation_key text; case_no integer; check_kind text;
BEGIN
 IF g !~ '^[0-9]{14}_[0-9a-f]{16}$' OR runid !~ '^[0-9]+$' OR attempt<1 THEN RAISE EXCEPTION 'invalid publication identity'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('frt-catalog-publication-v1',0));
 SELECT generation,batch INTO activegen,activebatch FROM "FRT_release" WHERE singleton;
 IF op='begin' THEN
  batchid:=p->>'batch';h:=p->>'sha256';
  IF batchid !~ '^[0-9]{14}$' OR h !~ '^[0-9a-f]{64}$' OR g<>batchid||'_'||left(h,16) THEN RAISE EXCEPTION 'invalid source identity'; END IF;
  IF activegen=g THEN RETURN jsonb_build_object('status','active','generation',g); END IF;
  IF activebatch IS NOT NULL AND batchid<activebatch THEN RAISE EXCEPTION 'older batch cannot overwrite active data'; END IF;
  IF (SELECT count(*) FROM jsonb_object_keys(p->'tables'))<>cardinality(tables) THEN RAISE EXCEPTION 'invalid table inventory'; END IF;
  FOREACH t IN ARRAY tables LOOP
   IF NOT (p->'tables' ? t) OR (p->'tables'->t->>'rows')::bigint<0 OR (p->'tables'->t->>'chunks')::bigint<0 OR jsonb_array_length(p->'tables'->t->'sha256')<>(p->'tables'->t->>'chunks')::integer THEN RAISE EXCEPTION 'invalid manifest table %',t; END IF;
  END LOOP;
  SELECT * INTO stage FROM "FRT_generation" WHERE generation=g;
  IF FOUND THEN
   IF stage.status<>'staging' OR stage.manifest<>p OR stage.run_id::numeric>runid::numeric
      OR (stage.run_id=runid AND stage.run_attempt>attempt) THEN RAISE EXCEPTION 'stale or conflicting stage'; END IF;
   UPDATE "FRT_generation" SET run_id=runid,run_attempt=attempt WHERE generation=g;
   RETURN jsonb_build_object('status','staging','generation',g);
  END IF;
  -- Remove only generations which are not active, before allocating a new copy.
  FOR oldgen IN SELECT generation FROM "FRT_generation" WHERE generation IS DISTINCT FROM activegen LOOP
   FOREACH t IN ARRAY tables LOOP
    part:=t||'_'||oldgen; EXECUTE format('DROP TABLE IF EXISTS frt_catalog.%I',part);
   END LOOP;
   DELETE FROM "FRT_upload_chunk" WHERE generation=oldgen;
   DELETE FROM "FRT_generation" WHERE generation=oldgen;
  END LOOP;
  dbsize:=pg_database_size(current_database());
  -- The packed binary payloads now live in private Supabase Storage. Native
  -- source bytes include them, so the previous 3x estimate rejects valid runs.
  -- Keep the actual 500MB hard guard after every chunk and before activation.
  IF dbsize>=500000000 THEN RAISE EXCEPTION 'insufficient actual staging capacity: current=%',dbsize; END IF;
  INSERT INTO "FRT_generation"(generation,batch,sha256,run_id,run_attempt,status,manifest)
   VALUES(g,batchid,h,runid,attempt,'staging',p);
  FOREACH t IN ARRAY tables LOOP
   part:=t||'_'||g;
   EXECUTE format('CREATE TABLE frt_catalog.%I PARTITION OF frt_catalog.%I FOR VALUES IN (%L)',part,t,g);
   EXECUTE format('ALTER TABLE frt_catalog.%I ENABLE ROW LEVEL SECURITY',part);
   IF t IN ('FRT_search_store','FRT_search_text','FRT_relational_stores') THEN
    EXECUTE format('ALTER TABLE frt_catalog.%I SET (toast_tuple_target=512)',part);
   END IF;
  END LOOP;
  RETURN jsonb_build_object('status','staging','generation',g,'db_bytes',dbsize);
 END IF;
 SELECT * INTO stage FROM "FRT_generation" WHERE generation=g;
 IF NOT FOUND OR stage.run_id<>runid OR stage.run_attempt<>attempt THEN RAISE EXCEPTION 'publication identity mismatch'; END IF;
 IF op='status' THEN
  RETURN jsonb_build_object('status',stage.status,'generation',g,'db_bytes',pg_database_size(current_database()),
   'received',coalesce((SELECT jsonb_object_agg(table_name,nums) FROM
     (SELECT table_name,jsonb_agg(chunk_no ORDER BY chunk_no) nums FROM "FRT_upload_chunk" WHERE generation=g GROUP BY table_name) q),'{}'::jsonb));
 END IF;
 IF stage.status='active' AND op='finish' THEN RETURN jsonb_build_object('status','active','generation',g); END IF;
 IF stage.status<>'staging' OR activegen=g THEN RAISE EXCEPTION 'generation is immutable'; END IF;
 IF op='chunk' THEN
  t:=p->>'table';n:=(p->>'chunk')::integer;h:=p->>'sha256';
  IF NOT (t=ANY(tables)) OR h !~ '^[0-9a-f]{64}$' OR n<0 OR n>=(stage.manifest->'tables'->t->>'chunks')::bigint THEN RAISE EXCEPTION 'invalid chunk identity'; END IF;
  IF h IS DISTINCT FROM (stage.manifest->'tables'->t->'sha256'->>n) THEN RAISE EXCEPTION 'chunk not in source manifest'; END IF;
  cnt:=jsonb_array_length(p->'rows');
  IF cnt<1 OR cnt>2000 OR EXISTS(SELECT 1 FROM jsonb_array_elements(p->'rows') x WHERE x->>'generation' IS DISTINCT FROM g) THEN RAISE EXCEPTION 'invalid chunk rows'; END IF;
  SELECT * INTO rec FROM "FRT_upload_chunk" WHERE generation=g AND table_name=t AND chunk_no=n;
  IF FOUND THEN
   IF rec.sha256<>h OR rec.row_count<>cnt THEN RAISE EXCEPTION 'conflicting retry'; END IF;
   RETURN jsonb_build_object('status','received','rows',cnt);
  END IF;
  EXECUTE format('INSERT INTO frt_catalog.%I SELECT * FROM jsonb_populate_recordset(NULL::frt_catalog.%I,$1)',t,t) USING p->'rows';
  GET DIAGNOSTICS received=ROW_COUNT;
  IF received<>cnt THEN RAISE EXCEPTION 'insert count mismatch'; END IF;
  INSERT INTO "FRT_upload_chunk" VALUES(g,t,n,h,cnt);
  IF pg_database_size(current_database())>500000000 THEN RAISE EXCEPTION 'FRT serving capacity guard'; END IF;
  RETURN jsonb_build_object('status','received','rows',cnt);
 END IF;
 IF op='validate' THEN
 IF EXISTS(SELECT 1 FROM "FRT_validation" v WHERE v.generation=g AND v.check_key=p->>'check') THEN RETURN jsonb_build_object('status','validated','check',p->>'check'); END IF;
 -- Full count/receipt/ordinal checks before switching the single active pointer.
 IF p->>'check'='inventory' THEN
 FOREACH t IN ARRAY tables LOOP
  rows_expected:=(stage.manifest->'tables'->t->>'rows')::bigint;
  chunks_expected:=(stage.manifest->'tables'->t->>'chunks')::bigint;
  SELECT count(*),coalesce(sum(row_count),0) INTO chunks,cnt FROM "FRT_upload_chunk" WHERE generation=g AND table_name=t;
  IF chunks<>chunks_expected OR cnt<>rows_expected THEN RAISE EXCEPTION 'incomplete upload: %',t; END IF;
  EXECUTE format('SELECT count(*) FROM frt_catalog.%I WHERE generation=$1',t) INTO cnt USING g;
  IF cnt<>rows_expected THEN RAISE EXCEPTION 'stored row count mismatch: %',t; END IF;
 END LOOP;
 IF (SELECT value::jsonb#>>'{}' FROM "FRT_relational_meta" WHERE generation=g AND key='batch')<>stage.batch THEN RAISE EXCEPTION 'source batch mismatch'; END IF;
 SELECT coalesce(sum(cardinality(name_ids)),0) INTO cnt FROM "FRT_search_store" WHERE generation=g;
 IF cnt<>(stage.manifest->>'products')::bigint THEN RAISE EXCEPTION 'product count mismatch'; END IF;
 IF EXISTS(SELECT 1 FROM "FRT_search_store" WHERE generation=g AND
 (cardinality(name_ids)<>cardinality(category_ids) OR cardinality(name_ids)<>cardinality(price_ids) OR
 cardinality(name_ids)<>cardinality(flags) OR cardinality(name_ids)<>cardinality(discount_pct) OR
 cardinality(name_ids)<>cardinality(savings) OR cardinality(name_ids)<>cardinality(verified_pct) OR
 cardinality(name_ids)<>cardinality(seen_ids) OR cardinality(name_ids)<>cardinality(first_ids))) THEN RAISE EXCEPTION 'projection ordinal mismatch'; END IF;
 INSERT INTO "FRT_validation" VALUES(g,'inventory') ON CONFLICT DO NOTHING;
 RETURN jsonb_build_object('status','validated','check','inventory');
 END IF;

 IF NOT EXISTS(SELECT 1 FROM "FRT_validation" v WHERE v.generation=g AND v.check_key='inventory') THEN RAISE EXCEPTION 'inventory not validated'; END IF;
 case_no:=(p->>'case')::integer;check_kind:=p->>'kind';validation_key:=case_no::text||':'||check_kind;
 IF case_no IS NULL OR case_no<0 OR case_no>=jsonb_array_length(stage.manifest->'cases') OR check_kind NOT IN('geo','global','promos','discounts','newProducts') OR p->>'check' IS DISTINCT FROM validation_key THEN RAISE EXCEPTION 'invalid validation case'; END IF;
 sample:=stage.manifest->'cases'->case_no;
 a:=(sample->>'latitude')::float8;b:=(sample->>'longitude')::float8;radius:=(sample->>'radiusKm')::float8;
 IF check_kind='geo' THEN
  SELECT coalesce(jsonb_agg(store_id ORDER BY store_id) FILTER(WHERE NOT outside_radius),'[]'::jsonb),
   coalesce(jsonb_agg(store_id ORDER BY store_id) FILTER(WHERE outside_radius),'[]'::jsonb)
   INTO nearby,observed FROM search_scope(g,a,b,radius);
  IF nearby<>sample->'nearby' OR observed<>sample->'observed' THEN RAISE EXCEPTION 'source geographic parity mismatch'; END IF;
 ELSE
  opts:=jsonb_build_object('a',a,'b',b,'r',radius,'kind',check_kind,'sort',CASE WHEN check_kind='discounts' THEN 'discount_desc' WHEN check_kind='newProducts' THEN 'new_desc' ELSE 'price_asc' END,'promoType','','page',1,'pageSize',50);
  result:=search_products(g,opts);
  IF check_kind='global' THEN
   SELECT coalesce(jsonb_agg(jsonb_build_array(v->0,v->1) ORDER BY ord),'[]'::jsonb) INTO actual_ids FROM jsonb_array_elements(result->'selected') WITH ORDINALITY q(v,ord);
   SELECT coalesce(jsonb_agg(jsonb_build_array(v->0,v->1) ORDER BY ord),'[]'::jsonb) INTO expected_ids FROM jsonb_array_elements(sample->'priceTop') WITH ORDINALITY q(v,ord);
   IF result->'total'<>sample->'products' OR actual_ids<>expected_ids THEN RAISE EXCEPTION 'source price-sort parity mismatch'; END IF;
  ELSIF result->'total' IS DISTINCT FROM sample->(CASE WHEN check_kind='discounts' THEN 'deals' ELSE check_kind END) THEN RAISE EXCEPTION 'source % parity mismatch',check_kind;
  END IF;
 END IF;
 INSERT INTO "FRT_validation" VALUES(g,validation_key) ON CONFLICT DO NOTHING;
 RETURN jsonb_build_object('status','validated','check',validation_key);
 END IF;
 IF op<>'finish' THEN RAISE EXCEPTION 'unsupported publication operation'; END IF;
 -- Publishing begins immediately after every expected chunk has a receipt.
 -- Only upload completion is checked, not geographic/product/search parity.
 FOREACH t IN ARRAY tables LOOP
  rows_expected:=(stage.manifest->'tables'->t->>'rows')::bigint;
  chunks_expected:=(stage.manifest->'tables'->t->>'chunks')::bigint;
  SELECT count(*),coalesce(sum(row_count),0) INTO chunks,received
  FROM "FRT_upload_chunk" WHERE generation=g AND table_name=t;
  IF chunks<>chunks_expected OR received<>rows_expected THEN
   RAISE EXCEPTION 'upload not complete: %',t;
  END IF;
 END LOOP;
 IF (SELECT jsonb_typeof(value::jsonb) FROM "FRT_relational_meta" WHERE generation=g AND key='delivery_triangles') IS DISTINCT FROM 'array' THEN
  RAISE EXCEPTION 'delivery triangle index missing or invalid';
 END IF;
 cnt:=(stage.manifest->>'products')::bigint;
 IF pg_database_size(current_database())>500000000 THEN RAISE EXCEPTION 'FRT serving capacity guard'; END IF;
 UPDATE "FRT_generation" SET status='retired' WHERE generation=activegen;
 UPDATE "FRT_generation" SET status='active' WHERE generation=g;
 UPDATE "FRT_release" SET generation=g,batch=stage.batch,sha256=stage.sha256,updated_at=now() WHERE singleton;
 RETURN jsonb_build_object('status','active','generation',g,'db_bytes',pg_database_size(current_database()),'products',cnt);
END $$;
REVOKE ALL ON FUNCTION frt_catalog.ingest(text,text,text,integer,jsonb) FROM PUBLIC,anon,authenticated,frt_catalog_reader;

-- Private, explicitly called post-cutover cleanup. Never deletes active or staging versions.
-- Invoke only after both website origins pass their new-generation RPC browser smoke.
CREATE OR REPLACE FUNCTION frt_catalog.retire_verified_catalog(expected_generation text,expected_sha text)
RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog,frt_catalog AS $fn$
DECLARE active record;old record;part record;removed text[]:='{}';before_bytes bigint;
BEGIN
 IF expected_generation IS NULL OR expected_sha IS NULL
 OR expected_generation !~ '^[0-9]{14}_[a-f0-9]{16}$' OR expected_sha !~ '^[0-9a-f]{64}$'
 THEN RAISE EXCEPTION 'invalid verified release identity';END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('frt-catalog-publication-v1',0));
 SELECT * INTO STRICT active FROM frt_catalog."FRT_release" WHERE singleton;
 IF active.generation IS DISTINCT FROM expected_generation OR active.sha256 IS DISTINCT FROM expected_sha
 THEN RAISE EXCEPTION 'active release changed; stop cleanup';END IF;
 IF NOT EXISTS(SELECT 1 FROM frt_catalog."FRT_generation" g WHERE g.generation=expected_generation AND g.status='active')
 OR NOT EXISTS(SELECT 1 FROM frt_catalog."FRT_validation" v WHERE v.generation=expected_generation AND v.check_key='inventory')
 THEN RAISE EXCEPTION 'active release has no validation receipt';END IF;
 IF (SELECT value::jsonb#>>'{}' FROM frt_catalog."FRT_relational_meta" WHERE generation=expected_generation AND key='sql_reader_format') IS DISTINCT FROM 'native-indexed-v2'
 THEN RAISE EXCEPTION 'new SQL format is not active';END IF;
 IF EXISTS(SELECT 1 FROM frt_catalog."FRT_generation" WHERE status='staging')
 THEN RAISE EXCEPTION 'publication still staging; stop cleanup';END IF;
 before_bytes:=pg_database_size(current_database());
 FOR old IN SELECT generation FROM frt_catalog."FRT_generation" WHERE status='retired' AND generation<>expected_generation LOOP
  -- Check actual inheritance; do not accept arbitrary caller-provided relation names.
  FOR part IN SELECT child.relname FROM pg_inherits i JOIN pg_class child ON child.oid=i.inhrelid
       JOIN pg_namespace cn ON cn.oid=child.relnamespace JOIN pg_class par ON par.oid=i.inhparent
       JOIN pg_namespace pn ON pn.oid=par.relnamespace
       WHERE cn.nspname='frt_catalog' AND pn.nspname='frt_catalog' AND child.relname=par.relname||'_'||old.generation
       AND par.relname=ANY(ARRAY['FRT_relational_meta','FRT_relational_stores','FRT_relational_prices','FRT_dictionary','FRT_relational_frontend_index',
 'FRT_uuid_chunks','FRT_shop_chunks','FRT_history_chunks','FRT_delivery_scope','FRT_search_store','FRT_search_text','FRT_search_time'])
  LOOP EXECUTE format('DROP TABLE frt_catalog.%I',part.relname);END LOOP;
  DELETE FROM frt_catalog."FRT_upload_chunk" WHERE generation=old.generation;
  DELETE FROM frt_catalog."FRT_generation" WHERE generation=old.generation AND status='retired';
  removed:=array_append(removed,old.generation);
 END LOOP;
 RETURN jsonb_build_object('active_generation',active.generation,'retired_generations_removed',to_jsonb(removed),
 'before_bytes',before_bytes,'after_bytes',pg_database_size(current_database()));
END $fn$;
REVOKE ALL ON FUNCTION frt_catalog.retire_verified_catalog(text,text) FROM PUBLIC,anon,authenticated,frt_catalog_reader,service_role;

-- Rebuild only when future generations are uploaded. Existing data is untouched.
DO $compress$ DECLARE c text;BEGIN
 FOREACH c IN ARRAY ARRAY['name_ids','category_ids','price_ids','flags','discount_pct','savings','verified_pct','seen_ids','first_ids'] LOOP
  EXECUTE format('ALTER TABLE frt_catalog."FRT_search_store" ALTER COLUMN %I SET COMPRESSION pglz',c);
 END LOOP;
 FOREACH c IN ARRAY ARRAY['vals','norms','ranks'] LOOP
  EXECUTE format('ALTER TABLE frt_catalog."FRT_search_text" ALTER COLUMN %I SET COMPRESSION pglz',c);
 END LOOP;
END $compress$;
DROP TABLE frt_catalog."FRT_stores_legacy_v2";
DROP TABLE frt_catalog."FRT_geo_scope";
NOTIFY pgrst,'reload schema';
COMMIT;
