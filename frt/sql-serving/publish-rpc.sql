-- Isolated publisher authentication. Does not modify any active catalog rows.
CREATE SCHEMA frt_publish_http;
REVOKE ALL ON SCHEMA frt_publish_http FROM PUBLIC,anon,authenticated,service_role;
CREATE EXTENSION http WITH SCHEMA frt_publish_http;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA frt_publish_http FROM PUBLIC,anon,authenticated,service_role;
CREATE SCHEMA frt_publish_api;
REVOKE ALL ON SCHEMA frt_publish_api FROM PUBLIC,anon,authenticated,service_role;
CREATE TABLE frt_publish_api."FRT_oidc_jwks" (
 singleton boolean PRIMARY KEY CHECK(singleton),
 fetched_at timestamptz NOT NULL DEFAULT '-infinity',
 attempted_at timestamptz NOT NULL DEFAULT '-infinity',
 keys jsonb NOT NULL DEFAULT '[]'::jsonb
);
INSERT INTO frt_publish_api."FRT_oidc_jwks"(singleton) VALUES(true);
REVOKE ALL ON frt_publish_api."FRT_oidc_jwks" FROM PUBLIC,anon,authenticated,service_role;

CREATE OR REPLACE FUNCTION frt_publish_api.refresh_jwks()
 RETURNS boolean
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE j jsonb; st integer; old_attempt timestamptz;
BEGIN
 IF NOT pg_try_advisory_xact_lock(1346405360,20261204) THEN RETURN false; END IF;
 SELECT attempted_at INTO old_attempt FROM frt_publish_api."FRT_oidc_jwks" WHERE singleton;
 IF old_attempt > clock_timestamp()-interval '5 minutes' THEN RETURN false; END IF;
 UPDATE frt_publish_api."FRT_oidc_jwks" SET attempted_at=clock_timestamp() WHERE singleton;
 BEGIN
   -- Fixed HTTPS URL, no caller-supplied hosts or keys; libcurl verifies TLS.
   PERFORM frt_publish_http.http_set_curlopt('CURLOPT_TIMEOUT_MS','4000');
   PERFORM frt_publish_http.http_set_curlopt('CURLOPT_CONNECTTIMEOUT_MS','2000');
   PERFORM frt_publish_http.http_set_curlopt('CURLOPT_SSL_VERIFYPEER','1');
   PERFORM frt_publish_http.http_set_curlopt('CURLOPT_SSL_VERIFYHOST','2');
   SELECT status,content::jsonb INTO st,j FROM frt_publish_http.http_get('https://token.actions.githubusercontent.com/.well-known/jwks');
   PERFORM frt_publish_http.http_reset_curlopt();
   IF st<>200 OR jsonb_typeof(j->'keys') IS DISTINCT FROM 'array'
      OR jsonb_array_length(j->'keys') NOT BETWEEN 1 AND 20 THEN RETURN false; END IF;
   IF NOT EXISTS (SELECT 1 FROM jsonb_array_elements(j->'keys') k
      WHERE k->>'kty'='RSA' AND k->>'e'='AQAB' AND length(k->>'n') BETWEEN 342 AND 683)
   THEN RETURN false; END IF;
   UPDATE frt_publish_api."FRT_oidc_jwks" SET keys=j->'keys',fetched_at=clock_timestamp() WHERE singleton;
   RETURN true;
 EXCEPTION WHEN OTHERS THEN
   PERFORM frt_publish_http.http_reset_curlopt();
   RETURN false;
 END;
END $function$
;
CREATE OR REPLACE FUNCTION frt_publish_api.b64url(t text)
 RETURNS bytea
 LANGUAGE sql
 IMMUTABLE STRICT
 SET search_path TO 'pg_catalog'
AS $function$ SELECT decode(translate(t,'-_','+/')||repeat('=',(4-length(t)%4)%4),'base64') $function$
;
CREATE OR REPLACE FUNCTION frt_publish_api.uint_bytes(b bytea)
 RETURNS numeric
 LANGUAGE plpgsql
 IMMUTABLE STRICT
 SET search_path TO 'pg_catalog'
AS $function$
DECLARE x numeric:=0; i integer;
BEGIN
 FOR i IN 0..length(b)-1 LOOP x:=x*256+get_byte(b,i); END LOOP;
 RETURN x;
END $function$
;
CREATE OR REPLACE FUNCTION frt_publish_api.verify_rs256(signing_input text, sig bytea, modulus bytea)
 RETURNS boolean
 LANGUAGE plpgsql
 IMMUTABLE STRICT
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE n numeric; s numeric; v numeric; expected bytea; k integer:=length(modulus); i integer;
BEGIN
 IF k NOT IN (256,384,512) OR length(sig)<>k
 OR get_byte(modulus,0)<128 OR get_byte(modulus,k-1)%2<>1 THEN RETURN false; END IF;
 n:=frt_publish_api.uint_bytes(modulus); s:=frt_publish_api.uint_bytes(sig);
 IF s<=0 OR s>=n THEN RETURN false; END IF;
 -- RSASSA-PKCS1-v1_5 with SHA-256, fixed public exponent 65537.
 v:=s;
 FOR i IN 1..16 LOOP v:=mod(v*v,n); END LOOP;
 v:=mod(v*s,n);
 expected:=decode('0001'||repeat('ff',k-54)||'003031300d060960864801650304020105000420','hex')
           ||sha256(convert_to(signing_input,'UTF8'));
 RETURN v=frt_publish_api.uint_bytes(expected);
END $function$
;
CREATE OR REPLACE FUNCTION frt_publish_api.github_claims(token text, phase text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE p text[]; h jsonb; c jsonb; j jsonb; keydata jsonb; fetched timestamptz;
 aud text; refname text; workflow text; ts bigint:=floor(extract(epoch from clock_timestamp()))::bigint;
 iat bigint; exp bigint; nbf bigint;
BEGIN
 IF token IS NULL OR length(token) NOT BETWEEN 100 AND 12000 OR token !~ '^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$' THEN RETURN NULL; END IF;
 p:=string_to_array(token,'.');
 h:=convert_from(frt_publish_api.b64url(p[1]),'UTF8')::jsonb;
 c:=convert_from(frt_publish_api.b64url(p[2]),'UTF8')::jsonb;
 IF jsonb_typeof(h) IS DISTINCT FROM 'object' OR jsonb_typeof(c) IS DISTINCT FROM 'object'
 OR h->>'alg' IS DISTINCT FROM 'RS256' OR coalesce(h->>'kid','') !~ '^[A-Za-z0-9_-]{1,128}$'
 THEN RETURN NULL; END IF;
 aud:=CASE phase WHEN 'publish' THEN 'foodradar-tw:catalog-publish' WHEN 'stage' THEN 'foodradar-tw:catalog-publish-test' END;
 refname:=CASE WHEN phase='stage' THEN 'refs/heads/frt-sql-rpc-experiment' ELSE 'refs/heads/main' END;
 workflow:='fafagoback/FoodRadar-TW/.github/workflows/'||
 CASE WHEN phase='stage' THEN 'publish-rpc-test.yml' ELSE 'crawl.yml' END||'@'||refname;
 IF aud IS NULL OR c->>'iss' IS DISTINCT FROM 'https://token.actions.githubusercontent.com'
 OR c->>'aud' IS DISTINCT FROM aud OR c->>'repository_id' IS DISTINCT FROM '1346405360'
 OR c->>'repository' IS DISTINCT FROM 'fafagoback/FoodRadar-TW'
 OR c->>'ref' IS DISTINCT FROM refname OR c->>'workflow_ref' IS DISTINCT FROM workflow
 OR c->>'sub' IS DISTINCT FROM ('repo:fafagoback@320816884/FoodRadar-TW@1346405360:ref:'||refname)
 OR coalesce(c->>'event_name','') NOT IN ('push','schedule','workflow_dispatch')
 OR coalesce(c->>'run_id','') !~ '^[0-9]{1,20}$'
 OR coalesce(c->>'run_attempt','') !~ '^[1-9][0-9]{0,7}$'
 OR coalesce(c->>'iat','') !~ '^[0-9]{1,12}$'
 OR coalesce(c->>'exp','') !~ '^[0-9]{1,12}$'
 THEN RETURN NULL; END IF;
 iat:=(c->>'iat')::bigint; exp:=(c->>'exp')::bigint;
 nbf:=coalesce((c->>'nbf')::bigint,iat);
 IF iat>ts+30 OR iat<ts-600 OR exp<=ts OR exp<=iat OR exp>iat+600 OR nbf>ts+30
 THEN RETURN NULL; END IF;
 SELECT keys,fetched_at INTO j,fetched FROM frt_publish_api."FRT_oidc_jwks" WHERE singleton;
 SELECT k INTO keydata FROM jsonb_array_elements(j) k WHERE k->>'kid'=h->>'kid' AND k->>'kty'='RSA' AND k->>'e'='AQAB' LIMIT 1;
 IF keydata IS NULL OR fetched<clock_timestamp()-interval '15 minutes' THEN
  PERFORM frt_publish_api.refresh_jwks();
  SELECT keys,fetched_at INTO j,fetched FROM frt_publish_api."FRT_oidc_jwks" WHERE singleton;
  SELECT k INTO keydata FROM jsonb_array_elements(j) k WHERE k->>'kid'=h->>'kid' AND k->>'kty'='RSA' AND k->>'e'='AQAB' LIMIT 1;
 END IF;
 IF keydata IS NULL OR fetched<clock_timestamp()-interval '30 minutes' OR
    frt_publish_api.verify_rs256(p[1]||'.'||p[2],frt_publish_api.b64url(p[3]),frt_publish_api.b64url(keydata->>'n')) IS DISTINCT FROM true
 THEN RETURN NULL; END IF;
 RETURN c;
EXCEPTION WHEN OTHERS THEN RETURN NULL;
END $function$
;

CREATE FUNCTION frt_publish_api.capacity() RETURNS jsonb LANGUAGE sql SET search_path=pg_catalog AS $fn$
SELECT jsonb_build_object(
 'version_num',current_setting('server_version_num'),'block_size',current_setting('block_size'),
 'toast',current_setting('default_toast_compression'),'encoding',current_setting('server_encoding'),
 'locale',datlocale,'provider',datlocprovider,
 'project_database_bytes',pg_database_size(current_database())::text,
 'active_generation',(SELECT generation FROM frt_catalog."FRT_release" WHERE singleton),
 'replaceable_partition_bytes',(SELECT coalesce(sum(pg_total_relation_size(c.oid)),0)::text FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_inherits i ON i.inhrelid=c.oid JOIN frt_catalog."FRT_generation" g ON right(c.relname,32)='_'||g.generation WHERE n.nspname='frt_catalog' AND c.relkind='r' AND g.status<>'active'),
 'project_storage_bytes',(SELECT coalesce(sum((metadata->>'size')::bigint),0)::text FROM storage.objects)
) FROM pg_database WHERE datname=current_database()
$fn$;
CREATE FUNCTION frt_publish_api.dispatch(op text,generation text,payload jsonb)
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
 RETURN frt_catalog.ingest(op,generation,c->>'run_id',(c->>'run_attempt')::integer,payload);
EXCEPTION WHEN SQLSTATE 'P0001' THEN
 PERFORM set_config('response.status','409',true);RETURN jsonb_build_object('error','publication_rejected','detail',left(SQLERRM,200));
END $fn$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA frt_publish_api FROM PUBLIC,anon,authenticated,service_role;
GRANT USAGE ON SCHEMA frt_publish_api TO anon;
GRANT EXECUTE ON FUNCTION frt_publish_api.dispatch(text,text,jsonb) TO anon;
CREATE FUNCTION public.frt_catalog_publish_rpc(op text,generation text,payload jsonb)
RETURNS jsonb LANGUAGE sql SECURITY INVOKER SET search_path=pg_catalog SET statement_timeout='40s'
AS $$ SELECT frt_publish_api.dispatch(op,generation,payload) $$;
REVOKE ALL ON FUNCTION public.frt_catalog_publish_rpc(text,text,jsonb) FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION public.frt_catalog_publish_rpc(text,text,jsonb) TO anon;
DO $$ BEGIN
 IF NOT frt_publish_api.refresh_jwks() THEN RAISE EXCEPTION 'GitHub JWKS bootstrap failed';END IF;
 IF has_function_privilege('anon','frt_catalog.ingest(text,text,text,integer,jsonb)','EXECUTE')
 OR has_function_privilege('anon','frt_publish_api.refresh_jwks()','EXECUTE')
 OR has_schema_privilege('anon','frt_publish_http','USAGE')
 OR has_table_privilege('anon','frt_publish_api."FRT_oidc_jwks"','SELECT')
 THEN RAISE EXCEPTION 'publisher privilege isolation failed'; END IF;
END $$;
NOTIFY pgrst,'reload schema';
