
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
 IF method='version' THEN data:=jsonb_build_object('generation',g,'batch',ptr.batch,'sha256',ptr.sha256,'reader_format','native-indexed-v2','discount_snapshot_page_size',500);
 ELSIF method IN ('packedCurrentProduct','packedHistory') THEN
  IF jsonb_array_length(args)<>2 OR coalesce(args->>0,'') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' OR (coalesce(args->>1,'') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' AND coalesce(args->>1,'') !~ '^[0-9]+:[0-9]+$') THEN RAISE EXCEPTION 'invalid_uuid';END IF;
  data:=frt_catalog.native_current_or_history(g,lower(args->>0),lower(args->>1),method='packedHistory');
 ELSE
  v:=args->0;loc:=CASE WHEN method IN ('overview','metadata','fastSummary') THEN v ELSE v->'location' END;
  a:=(loc->>'latitude')::float8;b:=(loc->>'longitude')::float8;r:=(loc->>'radiusKm')::float8;
  IF loc->'enabled' IS DISTINCT FROM 'true'::jsonb OR a IS NULL OR b IS NULL OR r IS NULL OR NOT(a BETWEEN -90 AND 90 AND b BETWEEN -180 AND 180 AND r BETWEEN .1 AND 5) THEN RAISE EXCEPTION 'invalid_location';END IF;
  kind0:=CASE WHEN method='discountCount' THEN 'discounts' ELSE coalesce(v->>'kind','global') END;
  sort0:=coalesce(v->>'sort',CASE WHEN method='searchStoresPage' THEN 'rating_desc' WHEN kind0='discounts' THEN 'discount_desc' WHEN kind0='newProducts' THEN 'new_desc' ELSE 'price_asc' END);
  p:=coalesce((v->>'page')::int,1);n:=coalesce((v->>'pageSize')::int,50);
  kw:=coalesce(v->>'keyword','');pr:=coalesce(v->>'priceRange','');
  IF kind0 NOT IN ('global','discounts','promos','newProducts') OR p NOT BETWEEN 1 AND 120000 OR n NOT BETWEEN 1 AND (CASE WHEN method='searchProductsPage' AND kind0='discounts' AND v->'discountSnapshot'='true'::jsonb AND v->'groupDeals'='true'::jsonb AND sort0='discount_desc' AND v->'expandGroup' IS DISTINCT FROM 'true'::jsonb THEN 500 ELSE 50 END) OR length(kw)>150 OR length(coalesce(v->>'city',''))>80 OR length(coalesce(v->>'category',''))>80 OR length(coalesce(v->>'promoType',''))>30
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
 EXECUTE format('ALTER TABLE frt_catalog.%I ALTER COLUMN payload SET COMPRESSION pglz',t);
 END LOOP;
END $$;
NOTIFY pgrst,'reload schema';
