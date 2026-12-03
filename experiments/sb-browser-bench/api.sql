-- Disposable benchmark only. No public Supabase or production schema changes.
CREATE ROLE frt_bench_reader NOLOGIN;
CREATE SCHEMA frt_bench;
REVOKE ALL ON SCHEMA frt_bench FROM PUBLIC;
GRANT USAGE ON SCHEMA frt_bench,frt_v2 TO frt_bench_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA frt_v2 TO frt_bench_reader;
GRANT EXECUTE ON FUNCTION frt_v2.search_scope(double precision,double precision,double precision) TO frt_bench_reader;
CREATE FUNCTION frt_bench.read_catalog(q text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY INVOKER SET search_path TO frt_v2,public AS $$
DECLARE result jsonb;
BEGIN
-- Only the fixed production reader's SELECT forms. This RPC never leaves the runner.
IF length(q)>50000 OR q !~ '^(SELECT key,payload FROM (dictionary|relational_frontend_index) WHERE key IN [(]''[A-Za-z0-9_:]+''(,''[A-Za-z0-9_:]+'')*[)]|SELECT key,payload FROM dictionary WHERE key NOT IN [(]''[A-Za-z0-9_:]+''(,''[A-Za-z0-9_:]+'')*[)]|SELECT payload FROM dictionary WHERE key=''shared_descs''|SELECT id,original_cents,effective_cents,quantity,promotion FROM relational_prices|SELECT id,uuid,name,city,locality,lat,lon,rating,review_count,active FROM relational_stores WHERE id IN [(][0-9]+(,[0-9]+)*[)]|SELECT id,payload FROM (shop_chunks|uuid_chunks|history_chunks) WHERE id IN [(][0-9]+(,[0-9]+)*[)])$'
THEN RAISE EXCEPTION 'Unsupported benchmark reader query'; END IF;
EXECUTE 'SELECT coalesce(jsonb_agg(to_jsonb(x)),''[]''::jsonb) FROM ('||q||') x' INTO result;
RETURN result;
END $$;
CREATE FUNCTION frt_bench.scope(a double precision,b double precision,r double precision)
RETURNS jsonb LANGUAGE sql STABLE SECURITY INVOKER SET search_path TO frt_v2,public AS $$
SELECT jsonb_build_object('nearby',coalesce(jsonb_agg(store_id ORDER BY store_id) FILTER(WHERE NOT outside_radius),'[]'::jsonb),
'observed',coalesce(jsonb_agg(store_id ORDER BY store_id) FILTER(WHERE outside_radius),'[]'::jsonb))
FROM search_scope(a,b,r) WHERE r BETWEEN 0.1 AND 5
$$;
CREATE FUNCTION frt_bench.top_page(a double precision,b double precision,r double precision,descending boolean)
RETURNS jsonb LANGUAGE sql STABLE SECURITY INVOKER SET search_path TO frt_v2,public AS $$
WITH scoped AS (SELECT * FROM search_scope(a,b,r) WHERE r BETWEEN 0.1 AND 5),
p AS MATERIALIZED (
SELECT s.store_id,u.ord-1 AS ordinal,sc.outside_radius,
CASE WHEN (u.flags&128)<>0 AND q.effective_cents>0 THEN q.effective_cents ELSE NULL END AS unit,
coalesce(st.rating,0) AS rating
FROM scoped sc JOIN search_store s ON s.store_id=sc.store_id
CROSS JOIN LATERAL unnest(s.price_ids,s.flags) WITH ORDINALITY AS u(price_id,flags,ord)
JOIN relational_prices q ON q.id=u.price_id JOIN relational_stores st ON st.id=s.store_id
WHERE (u.flags&1)<>0
), top AS (
SELECT * FROM p ORDER BY CASE WHEN NOT descending THEN unit END ASC NULLS LAST,
CASE WHEN descending THEN unit END DESC NULLS LAST,rating DESC,store_id,ordinal LIMIT 50
)
SELECT jsonb_build_object('total',(SELECT count(*) FROM p),'selected',coalesce(
(SELECT jsonb_agg(jsonb_build_array(store_id,ordinal,outside_radius) ORDER BY
CASE WHEN NOT descending THEN unit END ASC NULLS LAST,CASE WHEN descending THEN unit END DESC NULLS LAST,rating DESC,store_id,ordinal) FROM top),'[]'::jsonb))
$$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA frt_bench FROM PUBLIC;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA frt_bench TO frt_bench_reader;
