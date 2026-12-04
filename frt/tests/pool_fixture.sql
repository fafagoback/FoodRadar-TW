-- Disposable regression fixture. DDL only, no production task data.
CREATE ROLE anon NOLOGIN;
CREATE ROLE authenticated NOLOGIN;
CREATE ROLE service_role NOLOGIN;
CREATE TABLE public."FRT_task_pool"(
"id" bigint GENERATED ALWAYS AS IDENTITY (SEQUENCE NAME public.frt_task_pool_id_seq) NOT NULL,
"run_id" text NOT NULL,
"run_attempt" integer DEFAULT 1 NOT NULL,
"task_key" text NOT NULL,
"task_type" text NOT NULL,
"parent_id" bigint,
"payload" jsonb DEFAULT '{}'::jsonb NOT NULL,
"priority" integer DEFAULT 0 NOT NULL,
"status" text DEFAULT 'pending'::text NOT NULL,
"worker_id" integer,
"lease_token" uuid,
"lease_expires_at" timestamp with time zone,
"retry_count" integer DEFAULT 0 NOT NULL,
"result" jsonb,
"updated_at" timestamp with time zone DEFAULT now() NOT NULL
);
CREATE TABLE public."FRT_db_task_pool"(
"id" bigint GENERATED ALWAYS AS IDENTITY (SEQUENCE NAME public.frt_db_task_pool_id_seq) NOT NULL,
"run_id" text NOT NULL,
"run_attempt" integer NOT NULL,
"store_uuid" text NOT NULL,
"source" jsonb NOT NULL,
"priority" integer DEFAULT 0 NOT NULL,
"status" text DEFAULT 'pending'::text NOT NULL,
"worker_id" integer,
"lease_token" uuid,
"lease_expires_at" timestamp with time zone,
"retry_count" integer DEFAULT 0 NOT NULL,
"result" jsonb,
"updated_at" timestamp with time zone DEFAULT now() NOT NULL,
"claim_request_id" uuid
);
ALTER TABLE public."FRT_db_task_pool" ADD CONSTRAINT "frt_db_task_pool_pkey" PRIMARY KEY (id);
ALTER TABLE public."FRT_db_task_pool" ADD CONSTRAINT "frt_db_task_pool_run_attempt_check" CHECK ((run_attempt > 0));
ALTER TABLE public."FRT_db_task_pool" ADD CONSTRAINT "frt_db_task_pool_run_id_run_attempt_store_uuid_key" UNIQUE (run_id, run_attempt, store_uuid);
ALTER TABLE public."FRT_db_task_pool" ADD CONSTRAINT "frt_db_task_pool_status_check" CHECK ((status = ANY (ARRAY['pending'::text, 'running'::text, 'local_done'::text, 'completed'::text, 'failed'::text])));
ALTER TABLE public."FRT_task_pool" ADD CONSTRAINT "fr_task_pool_retry_count_check" CHECK ((retry_count >= 0));
ALTER TABLE public."FRT_task_pool" ADD CONSTRAINT "fr_task_pool_run_attempt_check" CHECK ((run_attempt > 0));
ALTER TABLE public."FRT_task_pool" ADD CONSTRAINT "fr_task_pool_run_id_check" CHECK ((run_id ~ '^[0-9]+$'::text));
ALTER TABLE public."FRT_task_pool" ADD CONSTRAINT "fr_task_pool_status_check" CHECK ((status = ANY (ARRAY['pending'::text, 'running'::text, 'split'::text, 'retry'::text, 'local_done'::text, 'completed'::text, 'failed'::text])));
ALTER TABLE public."FRT_task_pool" ADD CONSTRAINT "fr_task_pool_task_type_check" CHECK ((task_type = ANY (ARRAY['store'::text, 'section'::text, 'subsection'::text, 'promo_recheck'::text])));
ALTER TABLE public."FRT_task_pool" ADD CONSTRAINT "fr_task_pool_worker_id_check" CHECK (((worker_id >= 1) AND (worker_id <= 15)));
ALTER TABLE public."FRT_task_pool" ADD CONSTRAINT "frt_task_pool_pkey" PRIMARY KEY (id);
ALTER TABLE public."FRT_task_pool" ADD CONSTRAINT "frt_task_pool_parent_id_fkey" FOREIGN KEY (parent_id) REFERENCES "FRT_task_pool"(id) ON DELETE CASCADE;
ALTER TABLE public."FRT_task_pool" ADD CONSTRAINT "frt_task_pool_run_id_run_attempt_task_key_key" UNIQUE (run_id, run_attempt, task_key);
ALTER TABLE public."FRT_task_pool" ADD CONSTRAINT "frt_task_pool_store_only" CHECK (((task_type = 'store'::text) AND (parent_id IS NULL)));
CREATE INDEX frt_task_pool_run_id_run_attempt_priority_id_idx ON public."FRT_task_pool" USING btree (run_id, run_attempt, priority DESC, id) WHERE (status = ANY (ARRAY['pending'::text, 'retry'::text]));
CREATE INDEX frt_db_pool_worker_lease_idx ON public."FRT_db_task_pool" USING btree (run_id, run_attempt, worker_id, lease_expires_at) WHERE (status = ANY (ARRAY['running'::text, 'local_done'::text]));
CREATE INDEX frt_db_task_pool_lease_idx ON public."FRT_db_task_pool" USING btree (run_id, run_attempt, lease_expires_at) WHERE (status = ANY (ARRAY['running'::text, 'local_done'::text]));
CREATE INDEX frt_task_pool_parent_id_idx ON public."FRT_task_pool" USING btree (parent_id);
CREATE INDEX frt_task_pool_run_id_run_attempt_worker_id_lease_expires_at_idx ON public."FRT_task_pool" USING btree (run_id, run_attempt, worker_id, lease_expires_at) WHERE (status = 'running'::text);
CREATE UNIQUE INDEX frt_db_claim_request_idx ON public."FRT_db_task_pool" USING btree (run_id, run_attempt, claim_request_id) WHERE (claim_request_id IS NOT NULL);
CREATE INDEX frt_db_task_pool_claim_idx ON public."FRT_db_task_pool" USING btree (run_id, run_attempt, status, priority DESC, id);
CREATE INDEX frt_db_pool_artifact_claim_idx ON public."FRT_db_task_pool" USING btree (run_id, run_attempt, ((source ->> 'artifact'::text)), priority DESC, id) WHERE (status = 'pending'::text);
CREATE OR REPLACE FUNCTION public.foodradar_clear_both_pools(p_project text, p_run_id text, p_run_attempt integer)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
BEGIN
  IF p_run_id IS NULL OR p_run_id !~ '^[0-9]+$' OR p_run_attempt IS DISTINCT FROM 1 THEN
    RAISE EXCEPTION 'fresh first-attempt reset required';
  END IF;
  IF p_project = 'fr' THEN
    TRUNCATE TABLE public."FR_task_pool", public."FR_db_task_pool";
  ELSIF p_project = 'frt' THEN
    TRUNCATE TABLE public."FRT_task_pool", public."FRT_db_task_pool";
  ELSE
    RAISE EXCEPTION 'invalid project';
  END IF;
  RETURN jsonb_build_object('cleared',true,'run_id',p_run_id,'run_attempt',p_run_attempt);
END $function$
;
CREATE OR REPLACE FUNCTION public.foodradar_db_pool_claim_v2(p_project text, p_run_id text, p_run_attempt integer, p_worker integer, p_preferred_artifact text, p_request_id uuid)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE tab text; candidate jsonb; outstanding integer; ready integer;
        phase integer; filter_sql text; order_sql text; owner_worker integer; strict_package boolean;
BEGIN
 IF p_project NOT IN ('fr','frt') OR p_run_id !~ '^[0-9]+$'
 OR p_run_attempt IS NULL OR p_run_attempt<1
 OR p_worker IS NULL OR p_worker NOT BETWEEN 1 AND 10000
 OR p_request_id IS NULL THEN
   RAISE EXCEPTION 'invalid DB claim request';
 END IF;
 tab:=CASE p_project WHEN 'fr' THEN 'public."FR_db_task_pool"'
                     ELSE 'public."FRT_db_task_pool"' END;
 strict_package := p_project='frt' AND coalesce(p_preferred_artifact,'') LIKE 'frt-package-%';
 IF strict_package AND p_preferred_artifact <> 'frt-package-'||p_run_id||'-'||lpad(p_worker::text,2,'0') THEN
   RAISE EXCEPTION 'FRT package identity mismatch';
 END IF;
 -- Serialize retries of this specific request, not the 15 workers.
 PERFORM pg_advisory_xact_lock(hashtextextended(
   'foodradar-db-claim-v2:'||p_project||':'||p_run_id||':'||
   p_run_attempt||':'||p_request_id,0));
 EXECUTE format($q$
   SELECT jsonb_build_object(
     'id',id,'store_uuid',store_uuid,'source',source,
     'lease_token',lease_token,'retry_count',retry_count,
     'lease_expires_at',lease_expires_at),worker_id
   FROM %s WHERE run_id=$1 AND run_attempt=$2 AND claim_request_id=$3
 $q$,tab)
 INTO candidate,owner_worker USING p_run_id,p_run_attempt,p_request_id;
 IF candidate IS NOT NULL THEN
   IF owner_worker<>p_worker THEN
     RAISE EXCEPTION 'DB request id is already owned by another worker';
   END IF;
   RETURN jsonb_build_object('claimed',candidate,'drained',false,'reused',true);
 END IF;
 FOR phase IN 1..2 LOOP
   IF phase=1 THEN
     IF coalesce(p_preferred_artifact,'')='' THEN CONTINUE; END IF;
     filter_sql:='status=''pending'' and source->>''artifact''=$4';
     order_sql:='priority desc,id';
   ELSE
     IF strict_package THEN EXIT; END IF;
     filter_sql:='status=''pending''';
     order_sql:='source->>''artifact'',priority desc,id';
   END IF;
   EXECUTE format($q$
      WITH chosen AS (
       SELECT id FROM %s WHERE run_id=$1 AND run_attempt=$2 AND %s
       ORDER BY %s FOR UPDATE SKIP LOCKED LIMIT 1
      ), changed AS (
       UPDATE %s t SET status='running',worker_id=$3,
        claim_request_id=$5,lease_token=gen_random_uuid(),
        retry_count=t.retry_count+1,lease_expires_at=now()+interval '10 minutes',updated_at=now()
       FROM chosen c WHERE t.id=c.id
       RETURNING t.id,t.store_uuid,t.source,t.lease_token,
                 t.retry_count,t.lease_expires_at
      )
      SELECT to_jsonb(changed) FROM changed
   $q$,tab,filter_sql,order_sql,tab)
   INTO candidate USING p_run_id,p_run_attempt,p_worker,p_preferred_artifact,p_request_id;
   IF candidate IS NOT NULL THEN
     RETURN jsonb_build_object('claimed',candidate,'drained',false,'reused',false);
   END IF;
 END LOOP;
 EXECUTE format($q$
   SELECT count(*) FILTER (WHERE status NOT IN ('completed','failed')),
          count(*) FILTER (WHERE status='pending')
   FROM %s WHERE run_id=$1 AND run_attempt=$2
     AND (NOT $3 OR source->>'artifact'=$4)
 $q$,tab) INTO outstanding,ready USING p_run_id,p_run_attempt,strict_package,p_preferred_artifact;
 RETURN jsonb_build_object('claimed',null,'drained',outstanding=0,
                           'outstanding',outstanding,'ready',ready);
END $function$
;
CREATE OR REPLACE FUNCTION public.foodradar_db_pool_command(p_project text, p_run_id text, p_run_attempt integer, p_op text, p_args jsonb DEFAULT '{}'::jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
declare
 tab text;
 rec jsonb;
 response jsonb;
 n integer;
 worker integer;
 exp timestamptz;
 token uuid;
 row_id bigint;
 after_id bigint;
 candidate jsonb;
 batch jsonb;
begin
 if p_project not in ('fr','frt') or p_run_id !~ '^[0-9]+$'
   or p_run_attempt < 1 or p_run_attempt is null then
   raise exception 'invalid DB pool identity';
 end if;
 tab := case p_project when 'fr' then 'public."FR_db_task_pool"' else 'public."FRT_db_task_pool"' end;
 worker:=nullif(p_args->>'worker','')::int;
 if p_op = 'purge' then
   if p_run_attempt<>1 then raise exception 'rerun must retain DB pool'; end if;
   execute format('lock table %s in access exclusive mode',tab);
   execute format('select count(*) from %s where run_id::numeric>$1::numeric or (run_id=$1 and run_attempt>$2)',tab) into n using p_run_id,p_run_attempt;
   if n>0 then raise exception 'newer DB pool exists'; end if;
   execute format('select count(*) from %s',tab) into n;
   execute format('truncate table %s',tab);
   return jsonb_build_object('deleted',n);
 elsif p_op='seed' then
   execute format('lock table %s in share row exclusive mode',tab);
   execute format('select count(*) from %s where run_id<>$1 or run_attempt<>$2',tab) into n using p_run_id,p_run_attempt;
   if n>0 then raise exception 'DB pool belongs to another run; resume must not reseed or mix pools'; end if;
   if jsonb_typeof(p_args->'rows')!='array' or jsonb_array_length(p_args->'rows')>1000 then
     raise exception 'invalid seed batch';
   end if;
   if exists (select 1 from jsonb_array_elements(p_args->'rows') r
              where length(coalesce(r->>'store_uuid','')) not between 1 and 128
                 or coalesce(r->>'source','')='') then
      raise exception 'invalid store row';
   end if;
   execute format($q$
     insert into %s (run_id,run_attempt,store_uuid,source,priority)
     select $1,$2,r->>'store_uuid',r->'source',coalesce((r->>'priority')::int,0)
     from jsonb_array_elements($3) r
     on conflict (run_id,run_attempt,store_uuid) do nothing$q$,tab)
     using p_run_id,p_run_attempt,p_args->'rows';
   get diagnostics n=row_count;
   return jsonb_build_object('inserted',n);
 elsif p_op='claim' then
   if worker not between 1 and 10000 then raise exception 'invalid worker'; end if;
   execute format($q$
     with chosen as (
       select id from %s
       where run_id=$1 and run_attempt=$2
         and status='pending'
       order by (source->>'artifact' = $3) desc, priority desc, id
       for update skip locked limit 1
     ), change as (
       update %s t set status='running',worker_id=$4,lease_token=gen_random_uuid(),
         retry_count=t.retry_count+1,lease_expires_at=null,updated_at=now()
       from chosen c where t.id=c.id
       returning t.id,t.store_uuid,t.source,t.lease_token,t.retry_count,t.lease_expires_at
     ) select to_jsonb(change) from change$q$,tab,tab)
     into candidate using p_run_id,p_run_attempt,coalesce(p_args->>'preferred_artifact',''),worker;
   if candidate is not null then return jsonb_build_object('claimed',candidate,'drained',false); end if;
   execute format('select count(*) from %s where run_id=$1 and run_attempt=$2 and status not in (''completed'',''failed'')',tab)
      into n using p_run_id,p_run_attempt;
   return jsonb_build_object('claimed',null,'drained',n=0,'outstanding',n);
 elsif p_op='heartbeat' then
   raise exception 'DB heartbeat is disabled; claim and finish only';
 elsif p_op in ('local_done','finish','fail') then
   token=(p_args->>'token')::uuid;
   if worker not between 1 and 10000 or token is null then raise exception 'invalid completion identity'; end if;
   if p_op='local_done' then
     execute format('update %s set status=''local_done'',lease_expires_at=null,updated_at=now() where run_id=$1 and run_attempt=$2 and store_uuid=$3 and worker_id=$4 and lease_token=$5 and status in (''running'',''local_done'')',tab)
       using p_run_id,p_run_attempt,p_args->>'store_uuid',worker,token;
   else
     if p_op='finish' and (p_args->'result'->>'artifact') is null then
       raise exception 'durable artifact required for finish';
     end if;
     execute format('update %s set status=$6,result=$7,updated_at=now(),lease_expires_at=null where run_id=$1 and run_attempt=$2 and store_uuid=$3 and worker_id=$4 and lease_token=$5 and status in (''running'',''local_done'')',tab)
       using p_run_id,p_run_attempt,p_args->>'store_uuid',worker,token,
             case when p_op='finish' then 'completed' else 'failed' end,p_args->'result';
   end if;
   get diagnostics n=row_count;
   if n=0 then raise exception 'stale or unowned DB task'; end if;
   return jsonb_build_object('updated',n);
 elsif p_op='status' then
   execute format('select coalesce(jsonb_object_agg(status,n),''{}''::jsonb) from (select status,count(*) n from %s where run_id=$1 and run_attempt=$2 group by status) s',tab)
     into rec using p_run_id,p_run_attempt;
   return rec;
 elsif p_op='results' then
   after_id=coalesce((p_args->>'after_id')::bigint,0);
   execute format('select coalesce(jsonb_agg(to_jsonb(r)),''[]''::jsonb) from (select id,store_uuid,status,result from %s where run_id=$1 and run_attempt=$2 and status in (''completed'',''failed'') and id>$3 order by id limit 1000) r',tab)
     into rec using p_run_id,p_run_attempt,after_id;
   return rec;
 else
   raise exception 'unsupported DB pool operation';
 end if;
end $function$
;
CREATE OR REPLACE FUNCTION public.foodradar_db_pool_finalize_batch(p_project text, p_run_id text, p_run_attempt integer, p_worker integer, p_artifact text, p_rows jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
declare tab text; number_rows int; marked int; matches int; 
begin
 if p_project not in ('fr','frt') or p_run_id !~ '^[0-9]+$' or
    p_run_attempt is null or p_run_attempt<1 or p_worker not between 1 and 10000 or
    length(coalesce(p_artifact,'')) not between 1 and 256 or
    jsonb_typeof(p_rows)!='array' or jsonb_array_length(p_rows)>1000 then
   raise exception 'invalid DB batch finalize request';
 end if;
 number_rows=jsonb_array_length(p_rows);
 if number_rows=0 then return jsonb_build_object('completed',0); end if;
 if (select count(distinct row->>'store_uuid') from jsonb_array_elements(p_rows) row)<>number_rows then
   raise exception 'duplicate store in finalize batch';
 end if;
 tab:=case p_project when 'fr' then 'public."FR_db_task_pool"' else 'public."FRT_db_task_pool"' end;
 perform pg_advisory_xact_lock(
   hashtextextended('foodradar-db-worker:'||p_project||':'||
                    p_run_id||':'||p_run_attempt||':'||p_worker, 0)
 );
 execute format($q$
   update %s t
   set status='completed',
       result=jsonb_build_object('artifact',$4,'sha256',r.row->>'sha256'),
       lease_expires_at=null,updated_at=now()
   from jsonb_array_elements($5) r(row)
   where t.run_id=$1 and t.run_attempt=$2 and t.worker_id=$3
       and t.store_uuid=r.row->>'store_uuid'
       and t.lease_token=(r.row->>'token')::uuid
       and t.status in ('running','local_done')
 $q$,tab)
 using p_run_id,p_run_attempt,p_worker,p_artifact,p_rows;
 get diagnostics marked=row_count;
 execute format($q$
   select count(*) from %s t
   join jsonb_array_elements($5) r(row)
     on t.store_uuid=r.row->>'store_uuid'
   where t.run_id=$1 and t.run_attempt=$2 and t.worker_id=$3
     and t.lease_token=(r.row->>'token')::uuid and t.status='completed'
     and t.result->>'artifact'=$4
     and t.result->>'sha256'=r.row->>'sha256'
 $q$,tab)
 into matches using p_run_id,p_run_attempt,p_worker,p_artifact,p_rows;
 if matches<>number_rows then
   raise exception 'DB batch finalize fencing or artifact checksum mismatch %, %',matches,number_rows;
 end if;
 return jsonb_build_object('completed',matches,'newly_completed',marked);
end $function$
;
CREATE OR REPLACE FUNCTION public.foodradar_db_pool_heartbeat(p_project text, p_run_id text, p_run_attempt integer, p_worker integer)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
declare tab text;n integer;
begin
 if p_project not in ('fr','frt') or p_run_id !~ '^[0-9]+$'
   or p_run_attempt is null or p_run_attempt<1 or p_worker is null or p_worker<1 then
   raise exception 'invalid DB worker heartbeat identity';
 end if;
 tab:=case p_project when 'fr' then 'public."FR_db_task_pool"' else 'public."FRT_db_task_pool"' end;
 perform pg_advisory_xact_lock(
   hashtextextended('foodradar-db-worker:'||p_project||':'||
                    p_run_id||':'||p_run_attempt||':'||p_worker, 0)
 );
 execute format($q$
   update %s
   set lease_expires_at=now()+interval '5 minutes',updated_at=now()
   where run_id=$1 and run_attempt=$2 and worker_id=$3
     and status in ('running','local_done')
     and lease_expires_at>now()
     and lease_expires_at<now()+interval '2 minutes'
 $q$,tab)
 using p_run_id,p_run_attempt,p_worker;
 get diagnostics n=row_count;
 return jsonb_build_object('renewed',n);
end $function$
;
CREATE OR REPLACE FUNCTION public.foodradar_db_pool_requeue(p_project text, p_run_id text, p_run_attempt integer)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
declare tab text; n integer; remaining integer;
begin
 if p_project not in ('fr','frt') or p_run_id !~ '^[0-9]+$'
  or p_run_attempt is null or p_run_attempt<1 then
  raise exception 'invalid DB recovery identity';
 end if;
 tab:=case p_project when 'fr' then 'public."FR_db_task_pool"' else 'public."FRT_db_task_pool"' end;
 execute format($q$
   with limited as (
     select id from %s
     where run_id=$1 and run_attempt=$2 and status in ('running','local_done','failed')
     order by id for update skip locked limit 500
   )
   update %s t set status='pending',worker_id=null,lease_token=null,
      lease_expires_at=null,claim_request_id=null,retry_count=case when t.status='failed' then 0 else t.retry_count end,updated_at=now()
   from limited where t.id=limited.id
 $q$,tab,tab) using p_run_id,p_run_attempt;
 get diagnostics n=row_count;
 execute format($q$
   select count(*) from %s where run_id=$1 and run_attempt=$2
     and status in ('running','local_done','failed')
 $q$,tab) into remaining using p_run_id,p_run_attempt;
 return jsonb_build_object('requeued',n,'remaining',remaining);
end $function$
;
CREATE OR REPLACE FUNCTION public.foodradar_db_pool_seed_page(p_project text, p_run_id text, p_run_attempt integer, p_source_run_id text, p_source_attempt integer, p_after_id bigint DEFAULT 0, p_page_size integer DEFAULT 1000)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
declare
 src text; dest text; expected integer; good integer; versions integer;
 next_id bigint; page_rows integer; inserted_rows integer;
begin
 if p_project not in ('fr','frt') or p_run_id !~ '^[0-9]+$' or p_source_run_id !~ '^[0-9]+$'
  or p_run_attempt is null or p_run_attempt<1 or p_source_attempt is null or p_source_attempt<1
  or p_after_id is null or p_after_id<0 or p_page_size not between 1 and 1000 then
  raise exception 'invalid DB stage source/page identity';
 end if;
 src:=case p_project when 'fr' then 'public."FR_task_pool"' else 'public."FRT_task_pool"' end;
 dest:=case p_project when 'fr' then 'public."FR_db_task_pool"' else 'public."FRT_db_task_pool"' end;
 if p_after_id=0 then
   execute format($q$select count(*),
      count(*) filter (where status='completed' and task_type='store' and
       nullif(result->>'batch_name','') is not null and
       nullif(result->>'artifact_id','') is not null),
      count(distinct payload->>'source_sha')
      from %s where run_id=$1 and run_attempt=$2$q$,src)
     into expected,good,versions using p_source_run_id,p_source_attempt;
   if expected=0 or expected<>good or versions<>1 then
     raise exception 'incomplete or incompatible crawl source: total %, complete %, revisions %',
       expected,good,versions;
   end if;
 end if;
 execute format($q$
   with page as materialized (
      select id,task_key,result,payload,priority,lease_token from %s
       where run_id=$3 and run_attempt=$4 and id>$5
        and status='completed' and task_type='store'
       order by id limit $6
   ), written as (
      insert into %s (run_id,run_attempt,store_uuid,source,priority)
      select $1,$2,task_key,jsonb_build_object(
        'artifact', result->>'batch_name',
        'artifact_id', result->>'artifact_id',
        'source_run_id', $3,'source_attempt',$4,
        'source_sha',payload->>'source_sha',
        'epoch',payload->>'epoch',
        'task_folder',concat('fr-task-',payload->>'epoch','-',task_key,
                             '-',replace(lease_token::text,'-',''))
      ),priority
      from page where true
      on conflict (run_id,run_attempt,store_uuid) do nothing
      returning id
   )
   select (select max(id) from page),
          (select count(*) from page),
          (select count(*) from written)
   $q$,src,dest)
   into next_id,page_rows,inserted_rows
   using p_run_id,p_run_attempt,p_source_run_id,p_source_attempt,p_after_id,p_page_size;
   return jsonb_build_object('next_id',coalesce(next_id,p_after_id),
   'page_rows',page_rows,'inserted',inserted_rows,
   'source_stores',expected,
   'done',page_rows<p_page_size);
end $function$
;
CREATE OR REPLACE FUNCTION public.foodradar_db_pool_sources(p_project text, p_run_id text, p_run_attempt integer)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
declare tab text; source_list jsonb; total bigint; distinct_stores bigint;
begin
 if p_project not in ('fr','frt') or p_run_id !~ '^[0-9]+$'
    or p_run_attempt is null or p_run_attempt<1 then
    raise exception 'invalid pool inventory identity';
 end if;
 tab:=case p_project when 'fr' then 'public."FR_db_task_pool"' else 'public."FRT_db_task_pool"' end;
 execute format($q$
   select count(*),count(distinct store_uuid),
          coalesce(jsonb_agg(distinct source->>'artifact'),'[]'::jsonb)
   from %s where run_id=$1 and run_attempt=$2$q$,tab)
 into total,distinct_stores,source_list using p_run_id,p_run_attempt;
 if total<>distinct_stores then raise exception 'duplicate DB task store identity'; end if;
 return jsonb_build_object('total',total,'artifacts',source_list);
end $function$
;
CREATE OR REPLACE FUNCTION public.foodradar_live_pool_control(p_project text, p_phase text, p_run_id text, p_run_attempt integer, p_action text, p_args jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE tab text; keycol text; w integer; own text; sid text; tok uuid; n integer; result_json jsonb; stale_sql text;
BEGIN
 IF p_project NOT IN ('fr','frt') OR p_phase NOT IN ('crawl','db') OR p_run_id !~ '^[0-9]+$'
    OR p_run_attempt IS NULL OR p_run_attempt<1 OR p_action NOT IN ('status','pulse','retry') THEN
   RAISE EXCEPTION 'invalid live-pool identity/action';
 END IF;
 tab=CASE WHEN p_phase='crawl' AND p_project='fr' THEN 'public."FR_task_pool"'
          WHEN p_phase='crawl' THEN 'public."FRT_task_pool"'
          WHEN p_project='fr' THEN 'public."FR_db_task_pool"' ELSE 'public."FRT_db_task_pool"' END;
 keycol=CASE p_phase WHEN 'crawl' THEN 'task_key' ELSE 'store_uuid' END;
 w=nullif(p_args->>'worker','')::integer;
 own=p_args->>'owner';
 IF p_action IN ('pulse','retry') THEN
   IF w IS NULL OR w NOT BETWEEN 1 AND 15 OR (p_phase='crawl' AND (own IS NULL OR own !~ '^[0-9]+-[a-f0-9]{32}$')) THEN
      RAISE EXCEPTION 'invalid live worker';
   END IF;
 END IF;
 IF p_action='retry' THEN
   sid=p_args->>'store_uuid';tok=(p_args->>'token')::uuid;
   IF sid IS NULL OR tok IS NULL THEN RAISE EXCEPTION 'missing lease identity'; END IF;
   stale_sql=CASE WHEN p_phase='db' THEN ',claim_request_id=null' ELSE '' END;
   EXECUTE format('UPDATE %s SET status=CASE WHEN retry_count>=5 THEN ''failed'' ELSE ''pending'' END,worker_id=null,lease_token=null,lease_expires_at=null,result=jsonb_build_object(''reason'',$6),updated_at=now()%s WHERE run_id=$1 AND run_attempt=$2 AND %I=$3 AND worker_id=$4 AND lease_token=$5 AND status in (''running'',''local_done'') AND ($7 IS NULL OR result->>''owner''=$7)',tab,stale_sql,keycol)
      USING p_run_id,p_run_attempt,sid,w,tok,left(coalesce(p_args->>'reason','retry'),512),CASE WHEN p_phase='crawl' THEN own ELSE NULL END;
   GET DIAGNOSTICS n=ROW_COUNT;
   RETURN jsonb_build_object('released',n);
 ELSIF p_action='pulse' THEN
   -- Renew this worker's unexpired leases, including those waiting for Artifact upload.
   EXECUTE format('UPDATE %s SET lease_expires_at=now()+interval ''10 minutes'',updated_at=now() WHERE run_id=$1 AND run_attempt=$2 AND worker_id=$3 AND status in (''running'',''local_done'') AND lease_expires_at>now() AND lease_expires_at<now()+interval ''5 minutes'' AND ($4 IS NULL OR result->>''owner''=$4)',tab)
      USING p_run_id,p_run_attempt,w,CASE WHEN p_phase='crawl' THEN own ELSE NULL END;
   stale_sql=CASE WHEN p_phase='db' THEN ',claim_request_id=null' ELSE '' END;
   EXECUTE format($q$WITH expired AS (SELECT id FROM %s WHERE run_id=$1 AND run_attempt=$2 AND status in ('running','local_done') AND (lease_expires_at<=now() OR (lease_expires_at IS NULL AND updated_at<now()-interval '10 minutes')) ORDER BY id LIMIT 500 FOR UPDATE SKIP LOCKED)
      UPDATE %s t SET status=CASE WHEN retry_count>=5 THEN 'failed' ELSE 'pending' END,worker_id=null,lease_token=null,lease_expires_at=null,result=jsonb_build_object('reason','expired worker lease'),updated_at=now()%s FROM expired e WHERE t.id=e.id$q$,tab,tab,stale_sql)
      USING p_run_id,p_run_attempt;
 END IF;
 EXECUTE format('SELECT coalesce(jsonb_object_agg(status,n),''{}''::jsonb) FROM (SELECT status,count(*) n FROM %s WHERE run_id=$1 AND run_attempt=$2 GROUP BY status) x',tab)
 INTO result_json USING p_run_id,p_run_attempt;
 RETURN result_json;
END $function$
;
CREATE OR REPLACE FUNCTION public.frt_db_pool_retry_failed(p_run_id text, p_run_attempt integer)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE retried integer; remaining_failed integer;
BEGIN
 IF p_run_id !~ '^[0-9]+$' OR p_run_attempt IS NULL OR p_run_attempt < 1 THEN
   RAISE EXCEPTION 'Invalid FRT DB resume identity';
 END IF;
 UPDATE public."FRT_db_task_pool"
 SET status='pending', worker_id=NULL, lease_token=NULL,
     lease_expires_at=NULL, claim_request_id=NULL,
     result=NULL, updated_at=now()
 WHERE run_id=p_run_id AND run_attempt=p_run_attempt
   AND status='failed' AND retry_count < 3;
 GET DIAGNOSTICS retried=ROW_COUNT;
 SELECT count(*) INTO remaining_failed
 FROM public."FRT_db_task_pool"
 WHERE run_id=p_run_id AND run_attempt=p_run_attempt AND status='failed';
 RETURN jsonb_build_object('retried',retried,'remaining_failed',remaining_failed);
END $function$
;
CREATE OR REPLACE FUNCTION public.frt_pool_command(p_run_id text, p_run_attempt integer, p_op text, p_args jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO ''
AS $function$
declare n integer; slots integer; w integer; own text; request_id text; finished jsonb; claimed jsonb; parent public."FRT_task_pool"%rowtype; result_json jsonb; sec jsonb; 
begin
 if p_run_id is null or p_run_id !~ '^[0-9]+$' or p_run_attempt is null or p_run_attempt<1 or p_args is null then raise exception 'invalid run identity'; end if;
 if p_op='seed' then
  if jsonb_typeof(p_args->'rows') is distinct from 'array' or jsonb_array_length(p_args->'rows')>1000 then raise exception 'invalid seed batch'; end if;
  if exists(select 1 from public."FRT_task_pool" where run_id<>p_run_id or run_attempt<>p_run_attempt) then raise exception 'pool belongs to another run; clear before seeding'; end if;
  insert into public."FRT_task_pool"(run_id,run_attempt,task_key,task_type,payload,priority)
  select p_run_id,p_run_attempt,r.sid,'store',jsonb_build_object('sid',r.sid,'epoch',p_args->>'epoch','source_sha',p_args->>'source_sha'),greatest(1,r.weight)
  from jsonb_to_recordset(p_args->'rows') as r(sid text,weight integer)
  on conflict(run_id,run_attempt,task_key) do nothing;
  get diagnostics n=row_count;
  return jsonb_build_object('inserted',n);
 elsif p_op='read' then
  select coalesce(jsonb_agg(to_jsonb(t) order by t.id),'[]'::jsonb) into result_json from
   (select id,task_key,task_type,parent_id,payload,priority,status,worker_id,lease_token,lease_expires_at,retry_count,result
    from public."FRT_task_pool" where run_id=p_run_id and run_attempt=p_run_attempt and id>coalesce((p_args->>'after')::bigint,0) order by id limit 1000) t;
  return result_json;
 elsif p_op='exchange' then
  w=(p_args->>'worker')::integer; own=p_args->>'owner'; slots=(p_args->>'slots')::integer; request_id=p_args->>'request_id'; finished=p_args->'finished';
  if w is null or w not between 1 and 15 or own is null or own !~ '^[0-9]+-[a-f0-9]{32}$' or slots is null or slots not between 0 and 12 or request_id is null or request_id !~ '^[a-f0-9]{32}$' or jsonb_typeof(finished) is distinct from 'array' or jsonb_array_length(finished)>100 then raise exception 'invalid exchange'; end if;
  perform pg_advisory_xact_lock(hashtextextended('frt:'||p_run_id||':'||p_run_attempt||':'||own,0));
  update public."FRT_task_pool" t set status='local_done',updated_at=now(),lease_expires_at=null
  from jsonb_to_recordset(finished) as f(task_key text,token uuid)
  where t.run_id=p_run_id and t.run_attempt=p_run_attempt and t.task_key=f.task_key and t.lease_token=f.token and t.worker_id=w and t.result->>'owner'=own and t.status in ('running','local_done');
  get diagnostics n=row_count;
  if n<>jsonb_array_length(finished) then raise exception 'invalid completion lease'; end if;
  -- Renew only when necessary, no repeated heartbeat writes per task.
  update public."FRT_task_pool" set lease_expires_at=now()+interval '3 minutes',updated_at=now()
   where run_id=p_run_id and run_attempt=p_run_attempt and worker_id=w and status='running' and result->>'owner'=own and lease_expires_at<now()+interval '2 minutes';
  select coalesce(jsonb_agg(to_jsonb(t)),'[]'::jsonb) into claimed from
   (select task_key,task_type,payload,lease_token,worker_id,retry_count,result,lease_expires_at from public."FRT_task_pool"
    where run_id=p_run_id and run_attempt=p_run_attempt and worker_id=w and status='running' and result->>'owner'=own and result->>'request_id'=request_id) t;
  if jsonb_array_length(claimed)=0 and slots>0 then
   with picked as (select id from public."FRT_task_pool" where run_id=p_run_id and run_attempt=p_run_attempt and status in ('pending','retry')
        order by priority desc,id for update skip locked limit slots),
    changed as (update public."FRT_task_pool" t set status='running',worker_id=w,lease_token=gen_random_uuid(),lease_expires_at=now()+interval '3 minutes',updated_at=now(),result=jsonb_build_object('owner',own,'request_id',request_id),retry_count=t.retry_count+1 from picked where t.id=picked.id
      returning t.task_key,t.task_type,t.payload,t.lease_token,t.worker_id,t.retry_count,t.result,t.lease_expires_at)
   select coalesce(jsonb_agg(to_jsonb(changed)),'[]'::jsonb) into claimed from changed;
  end if;
  return jsonb_build_object('finished',n,'claimed',claimed,'drained',not exists(select 1 from public."FRT_task_pool" where run_id=p_run_id and run_attempt=p_run_attempt and (status in ('pending','retry') or (status='running' and lease_expires_at>now()))));
 elsif p_op='split' then
  select * into parent from public."FRT_task_pool" where run_id=p_run_id and run_attempt=p_run_attempt
    and task_key=case when p_args->>'key' is null then p_args->>'sid' else (p_args->>'sid')||':section:'||(p_args->>'key') end
    and task_type=case when p_args->>'key' is null then 'store' else 'section' end for update;
  if not found or parent.status<>'running' or parent.lease_token is distinct from (p_args->>'token')::uuid then raise exception 'invalid parent lease'; end if;
  sec=p_args->'sections';
  if jsonb_typeof(sec) is distinct from 'array' or jsonb_array_length(sec) not between 1 and 1000 or (select count(distinct v) from jsonb_array_elements_text(sec) as s(v))<>jsonb_array_length(sec) then raise exception 'invalid section roster'; end if;
  if exists(select 1 from jsonb_array_elements_text(sec) s(v) where length(v)>128 or length(v)=0) then raise exception 'invalid native identity'; end if;
  if p_args->>'key' is not null and (jsonb_array_length(coalesce(parent.payload->'sub_path','[]'::jsonb))>=7 or exists(select 1 from jsonb_array_elements_text(sec) s(v) where v=parent.payload->>'section_uuid' or coalesce(parent.payload->'sub_path','[]'::jsonb) ? v)) then raise exception 'cyclic or too deep native partition'; end if;
  if exists(select 1 from public."FRT_task_pool" where parent_id=parent.id) then
   select jsonb_agg(case when parent.task_type='store' then payload->>'section_uuid' else payload->'sub_path'->>-1 end order by coalesce((payload->>'child_index')::integer,case when parent.task_type='store' then (payload->>'key')::integer else 0 end)) into result_json from public."FRT_task_pool" where parent_id=parent.id;
   if result_json is distinct from sec then raise exception 'section roster changed'; end if;
  else
   insert into public."FRT_task_pool"(run_id,run_attempt,task_key,task_type,parent_id,payload,priority)
   select p_run_id,p_run_attempt,case when parent.task_type='store' then parent.task_key||':section:'||(i-1) else parent.task_key||'.'||(i-1) end,'section',parent.id,
     case when parent.task_type='store' then jsonb_build_object('sid',parent.task_key,'key',(i-1)::text,'section_uuid',v,'child_index',i-1)
     else jsonb_build_object('sid',parent.payload->>'sid','key',(parent.payload->>'key')||'.'||(i-1),'section_uuid',parent.payload->>'section_uuid','sub_path',coalesce(parent.payload->'sub_path','[]'::jsonb)||jsonb_build_array(v),'child_index',i-1) end,
     greatest(1,coalesce((p_args->'weights'->>v)::integer, parent.priority/jsonb_array_length(sec)))
   from jsonb_array_elements_text(sec) with ordinality as s(v,i);
  end if;
  return jsonb_build_object('sections',jsonb_array_length(sec));
 elsif p_op='finalize' then
  own=p_args->>'owner'; finished=p_args->'finished';
  if own is null or jsonb_typeof(finished) is distinct from 'array' or jsonb_array_length(finished)>1000 or coalesce((p_args->>'artifact_id')::bigint,0)<=0 then raise exception 'invalid artifact'; end if;
  update public."FRT_task_pool" t set status='completed',updated_at=now(),lease_expires_at=null,result=t.result||jsonb_build_object('artifact_id',(p_args->>'artifact_id')::bigint,'batch_name',p_args->>'batch_name')
   from jsonb_to_recordset(finished) as f(task_key text,token uuid)
   where t.run_id=p_run_id and t.run_attempt=p_run_attempt and t.task_key=f.task_key and t.lease_token=f.token and t.result->>'owner'=own and (t.status in ('running','local_done') or (t.status='completed' and t.result->>'artifact_id'=p_args->>'artifact_id' and t.result->>'batch_name'=p_args->>'batch_name'));
  get diagnostics n=row_count;
  if n<>jsonb_array_length(finished) then raise exception 'invalid durable artifact lease'; end if;
  return jsonb_build_object('completed',n);
 elsif p_op='reset' then
  update public."FRT_task_pool" set status='pending',retry_count=case when status='failed' then 0 else retry_count end,worker_id=null,lease_token=null,lease_expires_at=null,result=null,updated_at=now()
   where run_id=p_run_id and run_attempt=p_run_attempt and status in ('running','local_done','failed');
  get diagnostics n=row_count; return jsonb_build_object('reset',n);
 elsif p_op in ('cleanup','purge') then
  if p_op='cleanup' and exists(select 1 from public."FRT_task_pool" where run_id=p_run_id and run_attempt=p_run_attempt and status<>'completed') then raise exception 'incomplete pool'; end if;
  delete from public."FRT_task_pool" where run_id=p_run_id and run_attempt=p_run_attempt;
  get diagnostics n=row_count; return jsonb_build_object('deleted',n);
 else raise exception 'invalid operation';
 end if;
end; $function$
;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;
ALTER TABLE public."FRT_task_pool" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."FRT_db_task_pool" ENABLE ROW LEVEL SECURITY;

-- Empty FR decoys verify the FRT dispatcher cannot access the other project.
CREATE TABLE public."FR_task_pool" (LIKE public."FRT_task_pool" INCLUDING ALL);
CREATE TABLE public."FR_db_task_pool" (LIKE public."FRT_db_task_pool" INCLUDING ALL);
REVOKE ALL ON public."FR_task_pool",public."FR_db_task_pool" FROM PUBLIC,anon,authenticated,service_role;
