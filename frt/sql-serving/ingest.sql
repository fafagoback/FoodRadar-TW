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
