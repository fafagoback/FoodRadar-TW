-- Static, parameterized SQL. Exact V10 flag, price, date and sorting semantics.
CREATE OR REPLACE FUNCTION frt_catalog.search_products(g text,o jsonb)
RETURNS jsonb LANGUAGE sql STABLE SECURITY INVOKER SET search_path=pg_catalog,frt_catalog SET jit=off AS $frt_search$
WITH opt AS NOT MATERIALIZED (
 SELECT o->>'kind' kind,o->>'sort' sort,o->>'promoType' promo,
 coalesce(o->>'city','') city,coalesce(o->>'category','') category,
 coalesce(o->'words','[]'::jsonb) words,
 coalesce((o->>'minDiscount')::float8,30) min_discount,
 coalesce((o->>'minSavings')::float8,0) min_savings,
 (o->>'priceLo')::bigint price_lo,(o->>'priceHi')::bigint price_hi,
 (o->>'page')::integer page,(o->>'pageSize')::integer page_size,
 coalesce((o->>'countOnly')::boolean,false) count_only,
 (o->>'a')::float8 a,(o->>'b')::float8 b,(o->>'r')::float8 radius,
 (o->>'kind'='discounts' OR o->>'promoType'='實質降價30') drop_only,
 (jsonb_array_length(coalesce(o->'words','[]'::jsonb))>0 OR o->>'sort' IN('name_asc','product_name_asc','product_name_desc')) need_names,
 (jsonb_array_length(coalesce(o->'words','[]'::jsonb))>0 OR coalesce(o->>'category','') NOT IN('','全部')) need_categories
), scoped AS MATERIALIZED (
 SELECT s.* FROM opt x CROSS JOIN LATERAL search_scope(g,x.a,x.b,x.radius) s
), texts AS MATERIALIZED (
 SELECT t.kind,(t.segment*2048+v.ord-1)::integer id,CASE WHEN t.kind=0 THEN '' ELSE v.val END AS val,v.norm,CASE WHEN t.kind=1 THEN 0 ELSE v.rank END AS rank
 FROM frt_catalog."FRT_search_text" t CROSS JOIN opt x
 CROSS JOIN LATERAL unnest(t.vals,t.norms,t.ranks) WITH ORDINALITY v(val,norm,rank,ord)
 WHERE t.generation=g AND ((t.kind=0 AND x.need_names) OR (t.kind=1 AND x.need_categories))
), scoped_stores AS MATERIALIZED (
 SELECT s.*,sc.outside_radius,st.city,st.search_norm,st.rating,st.name_rank
 FROM scoped sc
 JOIN frt_catalog."FRT_search_store" s ON s.generation=g AND s.store_id=sc.store_id
 JOIN frt_catalog."FRT_relational_stores" st ON st.generation=g AND st.id=sc.store_id
 CROSS JOIN opt x
 WHERE x.city IN('','全部') OR strpos(coalesce(st.city,''),x.city)>0
), expanded AS MATERIALIZED (
 SELECT s.store_id,s.outside_radius,s.city,s.search_norm,s.rating,s.name_rank,
  s.name_ids[u.o+1] name_id,s.category_ids[u.o+1]::int category_id,s.price_ids[u.o+1]::int price_id,
  s.flags[u.o+1] flags,u.discount_pct,u.savings,
  CASE WHEN cardinality(s.ver_ords)>0 AND (s.flags[u.o+1]&32)<>0 THEN frt_catalog.sparse_val(s.ver_ords,s.ver_vals,u.o) ELSE 0.0 END verified_pct,
  s.seen_ids[u.o+1]::int seen_id,s.first_ids[u.o+1]::int first_id,(u.o+1)::bigint ord
 FROM scoped_stores s CROSS JOIN opt x
 CROSS JOIN LATERAL unnest(s.disc_ords,s.disc_vals,s.sav_vals) u(o,discount_pct,savings)
 WHERE x.drop_only AND (s.flags[u.o+1]&1)<>0 AND (s.flags[u.o+1]&2)<>0
 AND u.discount_pct>=x.min_discount AND u.savings>=x.min_savings
 UNION ALL
 SELECT s.store_id,s.outside_radius,s.city,s.search_norm,s.rating,s.name_rank,
  u.name_id,u.category_id::int,u.price_id::int,u.flags,
  CASE WHEN cardinality(s.disc_ords)>0 THEN frt_catalog.sparse_val(s.disc_ords,s.disc_vals,(u.ord-1)::int) ELSE 0.0 END discount_pct,
  CASE WHEN cardinality(s.disc_ords)>0 THEN frt_catalog.sparse_val(s.disc_ords,s.sav_vals,(u.ord-1)::int) ELSE 0.0 END savings,
  CASE WHEN cardinality(s.ver_ords)>0 AND (u.flags&32)<>0 THEN frt_catalog.sparse_val(s.ver_ords,s.ver_vals,(u.ord-1)::int) ELSE 0.0 END verified_pct,
  u.seen_id::int,u.first_id::int,u.ord
 FROM scoped_stores s CROSS JOIN opt x
 CROSS JOIN LATERAL unnest(s.name_ids,s.category_ids,s.price_ids,s.flags,s.seen_ids,s.first_ids)
 WITH ORDINALITY u(name_id,category_id,price_id,flags,seen_id,first_id,ord)
 WHERE NOT x.drop_only AND (u.flags&1)<>0
 AND CASE WHEN x.kind='newProducts' THEN (u.flags&16)<>0
          WHEN x.kind='promos' OR (x.kind='global' AND x.sort='promo_only') THEN (u.flags&64)<>0
          ELSE true END
), names AS MATERIALIZED (SELECT id,norm,rank FROM texts WHERE kind=0),
 categories AS MATERIALIZED (SELECT id,val,norm FROM texts WHERE kind=1),
 candidates AS MATERIALIZED (
 SELECT u.store_id,(u.ord-1)::integer ordinal,u.outside_radius,
 u.flags,u.discount_pct,u.savings,u.verified_pct,
 CASE WHEN (u.flags&128)<>0 AND q.effective_cents>0 THEN q.effective_cents END unit,
 CASE WHEN x.drop_only THEN u.discount_pct ELSE greatest(u.discount_pct,CASE WHEN (u.flags&32)<>0 THEN u.verified_pct ELSE 0 END) END discount_sort,
 CASE WHEN x.kind='newProducts' AND NOT x.drop_only THEN f.epoch_ms ELSE t.epoch_ms END date_sort,
 coalesce(u.rating,0) rating,u.name_rank,coalesce(nt.rank,0) product_rank
 FROM expanded u CROSS JOIN opt x
 JOIN frt_catalog."FRT_relational_prices" q ON q.generation=g AND q.id=u.price_id
 LEFT JOIN names nt ON nt.id=u.name_id
 LEFT JOIN categories ct ON ct.id=u.category_id
 LEFT JOIN frt_catalog."FRT_search_time" t ON t.generation=g AND t.id=u.seen_id AND x.sort IN('new_asc','new_desc')
 LEFT JOIN frt_catalog."FRT_search_time" f ON f.generation=g AND f.id=u.first_id AND x.sort IN('new_asc','new_desc')
 WHERE true
 AND (x.category IN('','全部') OR strpos(coalesce(ct.val,''),x.category)>0)
 AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(x.words) w
   WHERE w<>'' AND strpos(coalesce(nt.norm,''),w)=0 AND strpos(coalesce(ct.norm,''),w)=0 AND strpos(coalesce(u.search_norm,''),w)=0)
 AND (CASE WHEN x.drop_only THEN (u.flags&2)<>0 AND u.discount_pct>=x.min_discount AND u.savings>=x.min_savings
           WHEN x.kind='newProducts' THEN (u.flags&16)<>0
           WHEN x.kind='promos' THEN (u.flags&64)<>0 AND CASE
             WHEN x.promo='平台優惠' THEN (u.flags&32)<>0
             WHEN x.promo='買一送一' THEN (u.flags&32)<>0 AND q.promotion~'^買[0-9]+送[0-9]+$'
             WHEN x.promo='折' THEN (u.flags&32)<>0 AND q.promotion='直接折價'
             WHEN x.promo IN('半價','加1元','多入') THEN false ELSE true END
           WHEN x.kind='global' AND x.sort='promo_only' THEN (u.flags&64)<>0
           ELSE true END)
 AND (x.price_lo IS NULL OR ((u.flags&128)<>0 AND q.effective_cents>0 AND q.effective_cents>=x.price_lo AND(x.price_hi IS NULL OR q.effective_cents<x.price_hi)))
), numbered AS (
 SELECT c.*,row_number() OVER(ORDER BY
 CASE WHEN x.sort='price_asc' THEN unit END ASC NULLS LAST,
 CASE WHEN x.sort='price_desc' THEN unit END DESC NULLS LAST,
 CASE WHEN x.sort='discount_asc' THEN discount_sort END ASC NULLS LAST,
 CASE WHEN x.sort='discount_desc' THEN discount_sort END DESC NULLS LAST,
 CASE WHEN x.sort='savings_asc' THEN savings END ASC NULLS LAST,
 CASE WHEN x.sort='savings_desc' THEN savings END DESC NULLS LAST,
 CASE WHEN x.sort='new_asc' THEN date_sort END ASC NULLS LAST,
 CASE WHEN x.sort='new_desc' THEN date_sort END DESC NULLS LAST,
 CASE WHEN x.sort='rating_asc' THEN rating END ASC NULLS LAST,
 CASE WHEN x.sort='rating_desc' THEN rating END DESC NULLS LAST,
 CASE WHEN x.sort='promo_first' THEN (flags&64) END DESC NULLS LAST,
 CASE WHEN x.sort='store_name_asc' THEN name_rank END ASC NULLS LAST,
 CASE WHEN x.sort='store_name_desc' THEN name_rank END DESC NULLS LAST,
 CASE WHEN x.sort IN('name_asc','product_name_asc') THEN product_rank END ASC NULLS LAST,
 CASE WHEN x.sort='product_name_desc' THEN product_rank END DESC NULLS LAST,
 rating DESC,store_id,ordinal) rn
 FROM candidates c CROSS JOIN opt x WHERE NOT x.count_only
), page AS (
 SELECT n.* FROM numbered n CROSS JOIN opt x
 WHERE n.rn>(x.page-1)::bigint*x.page_size AND n.rn<=x.page::bigint*x.page_size
)
SELECT jsonb_build_object('total',(SELECT count(*) FROM candidates),'selected',
 coalesce((SELECT jsonb_agg(jsonb_build_array(store_id,ordinal,outside_radius) ORDER BY rn) FROM page),'[]'::jsonb))
$frt_search$;
REVOKE ALL ON FUNCTION frt_catalog.search_products(text,jsonb) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.search_products(text,jsonb) TO frt_catalog_reader;

-- Historical deal cards can differ even when current menu prices match.
-- Decode only potential duplicates, not the complete product catalogue.
CREATE OR REPLACE FUNCTION frt_catalog.group_deal_price_key(g text,id0 int,ord0 int) RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path=pg_catalog,frt_catalog AS $group$
DECLARE d bytea;c jsonb;
BEGIN
 d:=frt_catalog.native_deal_entry(g,id0,ord0);
 IF d IS NULL THEN RETURN NULL; END IF;
 c:=frt_native_codec.j(frt_native_codec.at(d,2));
 RETURN jsonb_build_array(frt_native_codec.num_dec(c->1),frt_native_codec.num_dec(c->2),
  frt_native_codec.num_dec(c->3),coalesce(nullif((c->>6)::int,0),1));
END $group$;
REVOKE ALL ON FUNCTION frt_catalog.group_deal_price_key(text,int,int) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.group_deal_price_key(text,int,int) TO frt_catalog_reader;

-- Static, parameterized SQL. Exact V10 flag, price, date and sorting semantics.
CREATE OR REPLACE FUNCTION frt_catalog.search_grouped_discounts(g text,o jsonb)
RETURNS jsonb LANGUAGE sql STABLE SECURITY INVOKER SET search_path=pg_catalog,frt_catalog SET jit=off AS $frt_search$
WITH opt AS NOT MATERIALIZED (
 SELECT o->>'kind' kind,o->>'sort' sort,o->>'promoType' promo,
 coalesce(o->>'city','') city,coalesce(o->>'category','') category,
 coalesce(o->'words','[]'::jsonb) words,
 coalesce((o->>'minDiscount')::float8,30) min_discount,
 coalesce((o->>'minSavings')::float8,0) min_savings,
 (o->>'priceLo')::bigint price_lo,(o->>'priceHi')::bigint price_hi,
 (o->>'page')::integer page,(o->>'pageSize')::integer page_size,
 coalesce((o->>'countOnly')::boolean,false) count_only,
 (o->'groupDeals'='true'::jsonb AND o->>'kind'='discounts'
  AND o->>'sort' IN('price_asc','price_desc','discount_asc','discount_desc','savings_asc','savings_desc','store_name_asc','store_name_desc','product_name_asc','product_name_desc','name_asc')
  AND NOT coalesce((o->>'countOnly')::boolean,false)) IS TRUE group_deals,
 (o->>'a')::float8 a,(o->>'b')::float8 b,(o->>'r')::float8 radius,
 (o->>'kind'='discounts' OR o->>'promoType'='實質降價30') drop_only,
 (jsonb_array_length(coalesce(o->'words','[]'::jsonb))>0 OR o->>'sort' IN('name_asc','product_name_asc','product_name_desc')) need_names,
 (jsonb_array_length(coalesce(o->'words','[]'::jsonb))>0 OR coalesce(o->>'category','') NOT IN('','全部')) need_categories
), scoped AS MATERIALIZED (
 SELECT s.* FROM opt x CROSS JOIN LATERAL search_scope(g,x.a,x.b,x.radius) s
), texts AS MATERIALIZED (
 SELECT t.kind,(t.segment*2048+v.ord-1)::integer id,CASE WHEN t.kind=0 THEN '' ELSE v.val END AS val,v.norm,CASE WHEN t.kind=1 THEN 0 ELSE v.rank END AS rank
 FROM frt_catalog."FRT_search_text" t CROSS JOIN opt x
 CROSS JOIN LATERAL unnest(t.vals,t.norms,t.ranks) WITH ORDINALITY v(val,norm,rank,ord)
 WHERE t.generation=g AND ((t.kind=0 AND x.need_names) OR (t.kind=1 AND x.need_categories))
), scoped_stores AS MATERIALIZED (
 SELECT s.*,sc.outside_radius,st.city,st.search_norm,st.rating,st.name_rank
 FROM scoped sc
 JOIN frt_catalog."FRT_search_store" s ON s.generation=g AND s.store_id=sc.store_id
 JOIN frt_catalog."FRT_relational_stores" st ON st.generation=g AND st.id=sc.store_id
 CROSS JOIN opt x
 WHERE x.city IN('','全部') OR strpos(coalesce(st.city,''),x.city)>0
), expanded AS MATERIALIZED (
 SELECT s.store_id,s.outside_radius,s.city,s.search_norm,s.rating,s.name_rank,
  s.name_ids[u.o+1] name_id,s.category_ids[u.o+1]::int category_id,s.price_ids[u.o+1]::int price_id,
  s.flags[u.o+1] flags,u.discount_pct,u.savings,
  CASE WHEN cardinality(s.ver_ords)>0 AND (s.flags[u.o+1]&32)<>0 THEN frt_catalog.sparse_val(s.ver_ords,s.ver_vals,u.o) ELSE 0.0 END verified_pct,
  s.seen_ids[u.o+1]::int seen_id,s.first_ids[u.o+1]::int first_id,(u.o+1)::bigint ord
 FROM scoped_stores s CROSS JOIN opt x
 CROSS JOIN LATERAL unnest(s.disc_ords,s.disc_vals,s.sav_vals) u(o,discount_pct,savings)
 WHERE x.drop_only AND (s.flags[u.o+1]&1)<>0 AND (s.flags[u.o+1]&2)<>0
 AND u.discount_pct>=x.min_discount AND u.savings>=x.min_savings
 UNION ALL
 SELECT s.store_id,s.outside_radius,s.city,s.search_norm,s.rating,s.name_rank,
  u.name_id,u.category_id::int,u.price_id::int,u.flags,
  CASE WHEN cardinality(s.disc_ords)>0 THEN frt_catalog.sparse_val(s.disc_ords,s.disc_vals,(u.ord-1)::int) ELSE 0.0 END discount_pct,
  CASE WHEN cardinality(s.disc_ords)>0 THEN frt_catalog.sparse_val(s.disc_ords,s.sav_vals,(u.ord-1)::int) ELSE 0.0 END savings,
  CASE WHEN cardinality(s.ver_ords)>0 AND (u.flags&32)<>0 THEN frt_catalog.sparse_val(s.ver_ords,s.ver_vals,(u.ord-1)::int) ELSE 0.0 END verified_pct,
  u.seen_id::int,u.first_id::int,u.ord
 FROM scoped_stores s CROSS JOIN opt x
 CROSS JOIN LATERAL unnest(s.name_ids,s.category_ids,s.price_ids,s.flags,s.seen_ids,s.first_ids)
 WITH ORDINALITY u(name_id,category_id,price_id,flags,seen_id,first_id,ord)
 WHERE NOT x.drop_only AND (u.flags&1)<>0
 AND CASE WHEN x.kind='newProducts' THEN (u.flags&16)<>0
          WHEN x.kind='promos' OR (x.kind='global' AND x.sort='promo_only') THEN (u.flags&64)<>0
          ELSE true END
), names AS MATERIALIZED (SELECT id,norm,rank FROM texts WHERE kind=0),
 categories AS MATERIALIZED (SELECT id,val,norm FROM texts WHERE kind=1),
 candidates AS MATERIALIZED (
 SELECT u.store_id,(u.ord-1)::integer ordinal,u.outside_radius,
 u.flags,u.discount_pct,u.savings,u.verified_pct,
 CASE WHEN x.group_deals THEN jsonb_build_array(u.name_id,q.original_cents,q.effective_cents,q.quantity,q.promotion,
  u.flags&96,u.verified_pct,u.discount_pct,u.savings) END AS deal_key,
 CASE WHEN (u.flags&128)<>0 AND q.effective_cents>0 THEN q.effective_cents END unit,
 CASE WHEN x.drop_only THEN u.discount_pct ELSE greatest(u.discount_pct,CASE WHEN (u.flags&32)<>0 THEN u.verified_pct ELSE 0 END) END discount_sort,
 CASE WHEN x.kind='newProducts' AND NOT x.drop_only THEN f.epoch_ms ELSE t.epoch_ms END date_sort,
 coalesce(u.rating,0) rating,u.name_rank,coalesce(nt.rank,0) product_rank
 FROM expanded u CROSS JOIN opt x
 JOIN frt_catalog."FRT_relational_prices" q ON q.generation=g AND q.id=u.price_id
 LEFT JOIN names nt ON nt.id=u.name_id
 LEFT JOIN categories ct ON ct.id=u.category_id
 LEFT JOIN frt_catalog."FRT_search_time" t ON t.generation=g AND t.id=u.seen_id AND x.sort IN('new_asc','new_desc')
 LEFT JOIN frt_catalog."FRT_search_time" f ON f.generation=g AND f.id=u.first_id AND x.sort IN('new_asc','new_desc')
 WHERE true
 AND (x.category IN('','全部') OR strpos(coalesce(ct.val,''),x.category)>0)
 AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(x.words) w
   WHERE w<>'' AND strpos(coalesce(nt.norm,''),w)=0 AND strpos(coalesce(ct.norm,''),w)=0 AND strpos(coalesce(u.search_norm,''),w)=0)
 AND (CASE WHEN x.drop_only THEN (u.flags&2)<>0 AND u.discount_pct>=x.min_discount AND u.savings>=x.min_savings
           WHEN x.kind='newProducts' THEN (u.flags&16)<>0
           WHEN x.kind='promos' THEN (u.flags&64)<>0 AND CASE
             WHEN x.promo='平台優惠' THEN (u.flags&32)<>0
             WHEN x.promo='買一送一' THEN (u.flags&32)<>0 AND q.promotion~'^買[0-9]+送[0-9]+$'
             WHEN x.promo='折' THEN (u.flags&32)<>0 AND q.promotion='直接折價'
             WHEN x.promo IN('半價','加1元','多入') THEN false ELSE true END
           WHEN x.kind='global' AND x.sort='promo_only' THEN (u.flags&64)<>0
           ELSE true END)
 AND (x.price_lo IS NULL OR ((u.flags&128)<>0 AND q.effective_cents>0 AND q.effective_cents>=x.price_lo AND(x.price_hi IS NULL OR q.effective_cents<x.price_hi)))
), potential AS (
 SELECT c.*,count(*) OVER(PARTITION BY deal_key) AS matches
 FROM candidates c CROSS JOIN opt x WHERE x.group_deals
), exact_keys AS MATERIALIZED (
 SELECT p.*,CASE WHEN matches>1 THEN frt_catalog.group_deal_price_key(g,store_id,ordinal) END AS historical_key
 FROM potential p
), keyed AS (
 SELECT e.*,CASE WHEN historical_key IS NOT NULL THEN jsonb_build_array(deal_key,historical_key)
                 ELSE jsonb_build_array(store_id,ordinal) END AS merge_key
 FROM exact_keys e
), store_slots AS (
 -- Retain separate products within a single store even when their labels match.
 SELECT k.*,row_number() OVER(PARTITION BY merge_key,store_id ORDER BY ordinal) AS slot FROM keyed k
), grouped AS (
 SELECT store_id,ordinal,row_number() OVER grp AS representative,
 jsonb_agg(jsonb_build_array(store_id,ordinal,outside_radius)) OVER
  (grp ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING) AS members
 FROM store_slots
 WINDOW grp AS (PARTITION BY merge_key,slot ORDER BY rating DESC,store_id,ordinal)
), sortable AS MATERIALIZED (
 SELECT c.*,NULL::jsonb AS members FROM candidates c CROSS JOIN opt x WHERE NOT x.group_deals
 UNION ALL
 SELECT c.*,gr.members FROM grouped gr JOIN candidates c USING(store_id,ordinal) WHERE gr.representative=1
), numbered AS (
 SELECT c.*,row_number() OVER(ORDER BY
 CASE WHEN x.sort='price_asc' THEN unit END ASC NULLS LAST,
 CASE WHEN x.sort='price_desc' THEN unit END DESC NULLS LAST,
 CASE WHEN x.sort='discount_asc' THEN discount_sort END ASC NULLS LAST,
 CASE WHEN x.sort='discount_desc' THEN discount_sort END DESC NULLS LAST,
 CASE WHEN x.sort='savings_asc' THEN savings END ASC NULLS LAST,
 CASE WHEN x.sort='savings_desc' THEN savings END DESC NULLS LAST,
 CASE WHEN x.sort='new_asc' THEN date_sort END ASC NULLS LAST,
 CASE WHEN x.sort='new_desc' THEN date_sort END DESC NULLS LAST,
 CASE WHEN x.sort='rating_asc' THEN rating END ASC NULLS LAST,
 CASE WHEN x.sort='rating_desc' THEN rating END DESC NULLS LAST,
 CASE WHEN x.sort='promo_first' THEN (flags&64) END DESC NULLS LAST,
 CASE WHEN x.sort='store_name_asc' THEN name_rank END ASC NULLS LAST,
 CASE WHEN x.sort='store_name_desc' THEN name_rank END DESC NULLS LAST,
 CASE WHEN x.sort IN('name_asc','product_name_asc') THEN product_rank END ASC NULLS LAST,
 CASE WHEN x.sort='product_name_desc' THEN product_rank END DESC NULLS LAST,
 rating DESC,store_id,ordinal) rn
 FROM sortable c CROSS JOIN opt x WHERE NOT x.count_only
), page AS (
 SELECT n.* FROM numbered n CROSS JOIN opt x
 WHERE n.rn>(x.page-1)::bigint*x.page_size AND n.rn<=x.page::bigint*x.page_size
)
SELECT jsonb_build_object('total',(SELECT count(*) FROM sortable),'selected',
 coalesce((SELECT jsonb_agg(CASE WHEN jsonb_array_length(members)>1
 THEN jsonb_build_array(store_id,ordinal,outside_radius,members)
 ELSE jsonb_build_array(store_id,ordinal,outside_radius) END ORDER BY rn) FROM page),'[]'::jsonb))
$frt_search$;
REVOKE ALL ON FUNCTION frt_catalog.search_grouped_discounts(text,jsonb) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.search_grouped_discounts(text,jsonb) TO frt_catalog_reader;
