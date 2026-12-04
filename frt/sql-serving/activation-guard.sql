CREATE OR REPLACE FUNCTION frt_catalog.assert_native_ready(g text) RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog,frt_catalog AS $fn$
DECLARE stage record; sample jsonb; opts jsonb; r jsonb; card jsonb; v jsonb;
BEGIN
 SELECT * INTO STRICT stage FROM frt_catalog."FRT_generation" WHERE generation=g;
 IF (SELECT value::jsonb#>>'{}' FROM frt_catalog."FRT_relational_meta" WHERE generation=g AND key='sql_reader_format') IS DISTINCT FROM 'native-indexed-v2' THEN
  RAISE EXCEPTION 'native SQL source format required';
 END IF;
 sample:=stage.manifest->'cases'->0;
 opts:=jsonb_build_object('a',(sample->>'latitude')::float8,'b',(sample->>'longitude')::float8,'r',(sample->>'radiusKm')::float8,'kind','global','sort','price_asc','promoType','','page',1,'pageSize',1,'words','[]'::jsonb,'city','','category','','minDiscount',30,'minSavings',0,'priceLo',NULL,'priceHi',NULL,'newOnly',false);
 r:=frt_catalog.native_overview(g,opts,stage.batch);
 IF r->'meta' IS NULL THEN RAISE EXCEPTION 'native overview unavailable';END IF;
 r:=frt_catalog.native_products(g,opts);
 IF (r->>'total')::bigint>0 THEN
  card:=r->'rows'->0;
  IF card IS NULL OR card='null'::jsonb THEN RAISE EXCEPTION 'native product unavailable';END IF;
 END IF;
END $fn$;
REVOKE ALL ON FUNCTION frt_catalog.assert_native_ready(text) FROM PUBLIC,anon,authenticated,frt_catalog_reader,service_role;

CREATE OR REPLACE FUNCTION frt_publish_api.dispatch(op text,generation text,payload jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $fn$
DECLARE c jsonb;t text;phase text:='publish';headers jsonb; raw text; h text; n integer; result jsonb;
BEGIN
 headers:=coalesce(current_setting('request.headers',true),'{}')::jsonb;
 t:=headers->>'x-fr-workflow-token';
 c:=frt_publish_api.github_claims(t,'publish');
 IF c IS NULL AND op IN ('capacity','version') THEN
  phase:='stage';c:=frt_publish_api.github_claims(t,'stage');
 END IF;
 IF c IS NULL THEN
  PERFORM set_config('response.status','401',true);RETURN jsonb_build_object('error','invalid_workflow_token');
 END IF;
 IF op IS NULL OR op NOT IN ('capacity','version','begin','status','chunk','validate','finish')
 OR generation IS NULL OR generation !~ '^[0-9]{14}_[0-9a-f]{16}$'
 OR jsonb_typeof(payload) IS DISTINCT FROM 'object' OR octet_length(payload::text)>6000000 THEN
  PERFORM set_config('response.status','400',true);RETURN jsonb_build_object('error','invalid_request');
 END IF;
 IF op IN ('capacity','version') THEN
  IF payload<>'{}'::jsonb THEN RAISE EXCEPTION 'invalid read-only request';END IF;
  IF op='capacity' THEN RETURN frt_publish_api.capacity(); END IF;
  RETURN (SELECT jsonb_build_object('generation',r.generation,'batch',r.batch,'sha256',r.sha256) FROM frt_catalog."FRT_release" r WHERE r.singleton);
 END IF;
 IF phase<>'publish' THEN RAISE EXCEPTION 'write requires main workflow';END IF;
 IF op IN ('begin','chunk','validate','finish') AND headers->>'x-frt-capacity-measured' IS DISTINCT FROM 'v1' THEN
  PERFORM set_config('response.status','409',true);RETURN jsonb_build_object('error','capacity_measurement_required');
 END IF;
 IF op='chunk' THEN
  raw:=payload->>'rows_json';h:=payload->>'sha256';
  IF raw IS NULL OR octet_length(raw)>4000000 OR h IS NULL OR h !~ '^[0-9a-f]{64}$'
   OR encode(sha256(convert_to(raw,'UTF8')),'hex') IS DISTINCT FROM h
  THEN RAISE EXCEPTION 'chunk_sha_mismatch';END IF;
  payload:=(payload-'rows_json')||jsonb_build_object('rows',raw::jsonb);
  IF jsonb_typeof(payload->'rows') IS DISTINCT FROM 'array' OR jsonb_array_length(payload->'rows') NOT BETWEEN 1 AND 2000 THEN
   RAISE EXCEPTION 'invalid_chunk_rows';
  END IF;
 END IF;
 IF op='finish' AND EXISTS(SELECT 1 FROM frt_catalog."FRT_generation" x WHERE x.generation=dispatch.generation AND x.status='staging') THEN
  PERFORM frt_catalog.assert_native_ready(generation);
 END IF;
 RETURN frt_catalog.ingest(op,generation,c->>'run_id',(c->>'run_attempt')::integer,payload);
EXCEPTION WHEN SQLSTATE 'P0001' THEN
 PERFORM set_config('response.status','409',true);RETURN jsonb_build_object('error','publication_rejected','detail',left(SQLERRM,200));
END $fn$;
