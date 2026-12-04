-- Deploy only in pool project unapiwajmgqqtdkixaab, NOT website project.
-- A new role has no password until the operator provisions the GitHub Secret.
BEGIN;
CREATE SCHEMA frt_pool_api;
REVOKE ALL ON SCHEMA frt_pool_api FROM PUBLIC, anon, authenticated, service_role;
CREATE ROLE frt_pool_runner NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD NULL;
CREATE ROLE frt_pool_api_owner NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT frt_pool_api_owner TO postgres;
GRANT frt_pool_runner TO postgres;
GRANT USAGE, CREATE ON SCHEMA frt_pool_api TO frt_pool_api_owner;
GRANT USAGE ON SCHEMA public TO frt_pool_api_owner;
GRANT SELECT,INSERT,UPDATE,DELETE,TRUNCATE ON public."FRT_task_pool",public."FRT_db_task_pool" TO frt_pool_api_owner;
GRANT USAGE ON SEQUENCE public.frt_task_pool_id_seq,public.frt_db_task_pool_id_seq TO frt_pool_api_owner;
CREATE POLICY frt_pool_api_owner_only ON public."FRT_task_pool" FOR ALL TO frt_pool_api_owner USING (true) WITH CHECK (true);
CREATE POLICY frt_pool_api_owner_only ON public."FRT_db_task_pool" FOR ALL TO frt_pool_api_owner USING (true) WITH CHECK (true);
GRANT EXECUTE ON FUNCTION public.frt_pool_command(text,integer,text,jsonb),
public.foodradar_clear_both_pools(text,text,integer),
public.foodradar_live_pool_control(text,text,text,integer,text,jsonb),
public.foodradar_db_pool_seed_page(text,text,integer,text,integer,bigint,integer),
public.foodradar_db_pool_sources(text,text,integer),
public.frt_db_pool_retry_failed(text,integer),
public.foodradar_db_pool_requeue(text,text,integer),
public.foodradar_db_pool_heartbeat(text,text,integer,integer),
public.foodradar_db_pool_claim_v2(text,text,integer,integer,text,uuid),
public.foodradar_db_pool_finalize_batch(text,text,integer,integer,text,jsonb),
public.foodradar_db_pool_command(text,text,integer,text,jsonb) TO frt_pool_api_owner;
ALTER ROLE frt_pool_runner SET statement_timeout = '30s';
ALTER ROLE frt_pool_runner SET lock_timeout = '10s';

-- Fixed dispatcher; does not expose arbitrary SQL, FR tables or service_role.
-- Security definer is private; every project argument is hard-coded to FRT.
CREATE FUNCTION frt_pool_api.command(
  phase text, actual_run text, actual_attempt integer, event text, op text, a jsonb
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
  r text := coalesce(a->>'pool_run_id',actual_run);
  n integer := coalesce((a->>'pool_attempt')::integer,actual_attempt);
  cross_run boolean := r<>actual_run;
  resume_run text := a->>'resume_target_run_id';
  worker integer;
BEGIN
  IF phase IS NULL OR phase NOT IN ('crawl','db','clear') OR op IS NULL
     OR actual_run IS NULL OR actual_run !~ '^[0-9]+$'
     OR actual_attempt IS NULL OR actual_attempt<1
     OR event IS NULL OR event NOT IN ('workflow_dispatch','schedule','push','workflow_run')
     OR jsonb_typeof(a) IS DISTINCT FROM 'object'
     OR r IS NULL OR r !~ '^[0-9]+$' OR n IS NULL OR n<1
     OR (NOT cross_run AND n>actual_attempt)
  THEN RAISE EXCEPTION 'invalid FRT pool identity'; END IF;
  IF phase='clear' THEN
    IF op<>'clear' OR actual_attempt<>1 OR cross_run OR n<>actual_attempt
       OR event NOT IN ('workflow_dispatch','schedule','push') OR a<>'{}'::jsonb
    THEN RAISE EXCEPTION 'invalid clear request'; END IF;
    RETURN public.foodradar_clear_both_pools('frt',actual_run,actual_attempt);
  END IF;
  IF phase='crawl' THEN
    IF event NOT IN ('workflow_dispatch','schedule','push')
       OR op NOT IN ('seed','read','exchange','finalize','reset','cleanup','purge','control')
       OR resume_run IS NOT NULL
       OR (cross_run AND NOT (event='workflow_dispatch' AND r::numeric<actual_run::numeric
         AND (op='read' OR (op='control' AND a->>'action'='status'))))
       OR (n<>actual_attempt AND op IN ('purge','cleanup'))
    THEN RAISE EXCEPTION 'invalid crawl operation or identity'; END IF;
    IF op='control' THEN
      RETURN public.foodradar_live_pool_control('frt','crawl',r,n,a->>'action',a);
    END IF;
    RETURN public.frt_pool_command(r,n,op,a);
  END IF;

  IF op NOT IN ('purge','seed','seed_from_crawl','finalize_batch','sources','requeue',
                'retry_failed','claim','heartbeat','local_done','finish','fail','status','results','control')
     OR (cross_run AND NOT (event='workflow_dispatch' AND r::numeric<actual_run::numeric
        AND op IN ('seed','status','results','claim','finalize_batch','requeue','control','sources')))
     OR (op='purge' AND (cross_run OR n<>actual_attempt OR actual_attempt<>1))
  THEN RAISE EXCEPTION 'invalid DB operation or identity'; END IF;
  -- Preserve the existing narrowly scoped historical recovery exception.
  IF resume_run IS NOT NULL THEN
    IF event<>'push' OR resume_run<>'46377612279'
       OR op NOT IN ('finalize_batch','status','results','requeue','claim','fail')
    THEN RAISE EXCEPTION 'invalid historical recovery'; END IF;
    r := resume_run; n := 1;
  END IF;
  IF op='control' THEN
    RETURN public.foodradar_live_pool_control('frt','db',r,n,a->>'action',a);
  ELSIF op='seed_from_crawl' THEN
    IF coalesce(a->>'source_run_id','') !~ '^[0-9]+$'
       OR coalesce((a->>'source_attempt')::integer,1)<1
       OR coalesce((a->>'after_id')::bigint,0)<0
    THEN RAISE EXCEPTION 'invalid seed source'; END IF;
    RETURN public.foodradar_db_pool_seed_page('frt',actual_run,actual_attempt,
      a->>'source_run_id',coalesce((a->>'source_attempt')::integer,1),
      coalesce((a->>'after_id')::bigint,0),1000);
  ELSIF op='sources' THEN
    RETURN public.foodradar_db_pool_sources('frt',r,n);
  ELSIF op='retry_failed' THEN
    RETURN public.frt_db_pool_retry_failed(r,n);
  ELSIF op='requeue' THEN
    RETURN public.foodradar_db_pool_requeue('frt',r,n);
  ELSIF op IN ('heartbeat','claim','finalize_batch') THEN
    worker := (a->>'worker')::integer;
    IF worker IS NULL OR worker NOT BETWEEN 1 AND 15
    THEN RAISE EXCEPTION 'invalid worker'; END IF;
    IF op='heartbeat' THEN
      RETURN public.foodradar_db_pool_heartbeat('frt',actual_run,actual_attempt,worker);
    ELSIF op='claim' THEN
      IF coalesce(a->>'request_id','')='' THEN RAISE EXCEPTION 'claim request_id required'; END IF;
      RETURN public.foodradar_db_pool_claim_v2('frt',r,n,worker,
          coalesce(a->>'preferred_artifact',''),(a->>'request_id')::uuid);
    ELSE
      IF coalesce(a->>'artifact','')='' OR jsonb_typeof(a->'rows') IS DISTINCT FROM 'array'
      THEN RAISE EXCEPTION 'invalid finalize batch'; END IF;
      IF jsonb_array_length(a->'rows')>1000 THEN RAISE EXCEPTION 'batch too large'; END IF;
      RETURN public.foodradar_db_pool_finalize_batch('frt',r,n,worker,a->>'artifact',a->'rows');
    END IF;
  ELSE
    RETURN public.foodradar_db_pool_command('frt',r,n,op,a);
  END IF;
END
$fn$;
REVOKE ALL ON FUNCTION frt_pool_api.command(text,text,integer,text,text,jsonb) FROM PUBLIC, anon, authenticated, service_role;
ALTER FUNCTION frt_pool_api.command(text,text,integer,text,text,jsonb) OWNER TO frt_pool_api_owner;
REVOKE CREATE ON SCHEMA frt_pool_api FROM frt_pool_api_owner;
GRANT USAGE ON SCHEMA frt_pool_api TO frt_pool_runner;
GRANT EXECUTE ON FUNCTION frt_pool_api.command(text,text,integer,text,text,jsonb) TO frt_pool_runner;
DO $verify$
BEGIN
 IF has_function_privilege('anon','frt_pool_api.command(text,text,integer,text,text,jsonb)','EXECUTE')
 OR has_function_privilege('authenticated','frt_pool_api.command(text,text,integer,text,text,jsonb)','EXECUTE')
 OR has_table_privilege('frt_pool_runner','public."FRT_task_pool"','SELECT')
 OR has_table_privilege('frt_pool_api_owner','public."FR_task_pool"','SELECT')
 OR has_table_privilege('frt_pool_api_owner','public."FR_db_task_pool"','SELECT')
 THEN RAISE EXCEPTION 'FRT pool privilege isolation failed'; END IF;
END
$verify$;
COMMIT;
