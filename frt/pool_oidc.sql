-- Apply after pool_direct.sql, on the FRT pool project only.
-- No secret is embedded. The only network request is GitHub's public JWKS.
CREATE TABLE frt_pool_api."FRT_oidc_jwks" (
 singleton boolean PRIMARY KEY CHECK(singleton),
 fetched_at timestamptz NOT NULL DEFAULT '-infinity',
 attempted_at timestamptz NOT NULL DEFAULT '-infinity',
 keys jsonb NOT NULL DEFAULT '[]'::jsonb
);
INSERT INTO frt_pool_api."FRT_oidc_jwks"(singleton) VALUES(true);
REVOKE ALL ON frt_pool_api."FRT_oidc_jwks" FROM PUBLIC,anon,authenticated,service_role,frt_pool_runner;
GRANT SELECT ON frt_pool_api."FRT_oidc_jwks" TO frt_pool_api_owner;
CREATE OR REPLACE FUNCTION frt_pool_api.refresh_jwks()
 RETURNS boolean
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE j jsonb; st integer; old_attempt timestamptz;
BEGIN
 IF NOT pg_try_advisory_xact_lock(1346405360,20261204) THEN RETURN false; END IF;
 SELECT attempted_at INTO old_attempt FROM frt_pool_api."FRT_oidc_jwks" WHERE singleton;
 IF old_attempt > clock_timestamp()-interval '5 minutes' THEN RETURN false; END IF;
 UPDATE frt_pool_api."FRT_oidc_jwks" SET attempted_at=clock_timestamp() WHERE singleton;
 BEGIN
   -- Fixed HTTPS URL, no caller-supplied hosts or keys; libcurl verifies TLS.
   PERFORM private.http_set_curlopt('CURLOPT_TIMEOUT_MS','4000');
   PERFORM private.http_set_curlopt('CURLOPT_CONNECTTIMEOUT_MS','2000');
   PERFORM private.http_set_curlopt('CURLOPT_SSL_VERIFYPEER','1');
   PERFORM private.http_set_curlopt('CURLOPT_SSL_VERIFYHOST','2');
   SELECT status,content::jsonb INTO st,j FROM private.http_get('https://token.actions.githubusercontent.com/.well-known/jwks');
   PERFORM private.http_reset_curlopt();
   IF st<>200 OR jsonb_typeof(j->'keys') IS DISTINCT FROM 'array'
      OR jsonb_array_length(j->'keys') NOT BETWEEN 1 AND 20 THEN RETURN false; END IF;
   IF NOT EXISTS (SELECT 1 FROM jsonb_array_elements(j->'keys') k
      WHERE k->>'kty'='RSA' AND k->>'e'='AQAB' AND length(k->>'n') BETWEEN 342 AND 683)
   THEN RETURN false; END IF;
   UPDATE frt_pool_api."FRT_oidc_jwks" SET keys=j->'keys',fetched_at=clock_timestamp() WHERE singleton;
   RETURN true;
 EXCEPTION WHEN OTHERS THEN
   PERFORM private.http_reset_curlopt();
   RETURN false;
 END;
END $function$
;
CREATE OR REPLACE FUNCTION frt_pool_api.b64url(t text)
 RETURNS bytea
 LANGUAGE sql
 IMMUTABLE STRICT
 SET search_path TO 'pg_catalog'
AS $function$ SELECT decode(translate(t,'-_','+/')||repeat('=',(4-length(t)%4)%4),'base64') $function$
;
CREATE OR REPLACE FUNCTION frt_pool_api.uint_bytes(b bytea)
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
CREATE OR REPLACE FUNCTION frt_pool_api.verify_rs256(signing_input text, sig bytea, modulus bytea)
 RETURNS boolean
 LANGUAGE plpgsql
 IMMUTABLE STRICT
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE n numeric; s numeric; v numeric; expected bytea; k integer:=length(modulus); i integer;
BEGIN
 IF k NOT IN (256,384,512) OR length(sig)<>k
 OR get_byte(modulus,0)<128 OR get_byte(modulus,k-1)%2<>1 THEN RETURN false; END IF;
 n:=frt_pool_api.uint_bytes(modulus); s:=frt_pool_api.uint_bytes(sig);
 IF s<=0 OR s>=n THEN RETURN false; END IF;
 -- RSASSA-PKCS1-v1_5 with SHA-256, fixed public exponent 65537.
 v:=s;
 FOR i IN 1..16 LOOP v:=mod(v*v,n); END LOOP;
 v:=mod(v*s,n);
 expected:=decode('0001'||repeat('ff',k-54)||'003031300d060960864801650304020105000420','hex')
           ||sha256(convert_to(signing_input,'UTF8'));
 RETURN v=frt_pool_api.uint_bytes(expected);
END $function$
;
CREATE OR REPLACE FUNCTION frt_pool_api.github_claims(token text, phase text)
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
 h:=convert_from(frt_pool_api.b64url(p[1]),'UTF8')::jsonb;
 c:=convert_from(frt_pool_api.b64url(p[2]),'UTF8')::jsonb;
 IF jsonb_typeof(h) IS DISTINCT FROM 'object' OR jsonb_typeof(c) IS DISTINCT FROM 'object'
 OR h->>'alg' IS DISTINCT FROM 'RS256' OR coalesce(h->>'kid','') !~ '^[A-Za-z0-9_-]{1,128}$'
 THEN RETURN NULL; END IF;
 aud:=CASE phase WHEN 'crawl' THEN 'foodradar-tw:task-pool' WHEN 'db' THEN 'foodradar:db-pool'
 WHEN 'clear' THEN 'foodradar-tw:task-pool-clear' WHEN 'stage' THEN 'foodradar-tw:pool-rpc-test' END;
 refname:=CASE WHEN phase='stage' THEN 'refs/heads/frt-pool-postgres' ELSE 'refs/heads/main' END;
 workflow:='fafagoback/FoodRadar-TW/.github/workflows/'||
 CASE WHEN phase='stage' THEN 'pool-oidc-test.yml' ELSE 'crawl.yml' END||'@'||refname;
 IF aud IS NULL OR c->>'iss' IS DISTINCT FROM 'https://token.actions.githubusercontent.com'
 OR c->>'aud' IS DISTINCT FROM aud OR c->>'repository_id' IS DISTINCT FROM '1346405360'
 OR c->>'repository' IS DISTINCT FROM 'fafagoback/FoodRadar-TW'
 OR c->>'ref' IS DISTINCT FROM refname OR c->>'workflow_ref' IS DISTINCT FROM workflow
 OR c->>'sub' IS DISTINCT FROM ('repo:fafagoback@320816884/FoodRadar-TW@1346405360:ref:'||refname)
 OR coalesce(c->>'event_name','') NOT IN ('push','schedule','workflow_dispatch','workflow_run')
 OR coalesce(c->>'run_id','') !~ '^[0-9]{1,20}$'
 OR coalesce(c->>'run_attempt','') !~ '^[1-9][0-9]{0,7}$'
 OR coalesce(c->>'iat','') !~ '^[0-9]{1,12}$'
 OR coalesce(c->>'exp','') !~ '^[0-9]{1,12}$'
 THEN RETURN NULL; END IF;
 iat:=(c->>'iat')::bigint; exp:=(c->>'exp')::bigint;
 nbf:=coalesce((c->>'nbf')::bigint,iat);
 IF iat>ts+30 OR iat<ts-600 OR exp<=ts OR exp<=iat OR exp>iat+600 OR nbf>ts+30
 THEN RETURN NULL; END IF;
 SELECT keys,fetched_at INTO j,fetched FROM frt_pool_api."FRT_oidc_jwks" WHERE singleton;
 SELECT k INTO keydata FROM jsonb_array_elements(j) k WHERE k->>'kid'=h->>'kid' AND k->>'kty'='RSA' AND k->>'e'='AQAB' LIMIT 1;
 IF keydata IS NULL OR fetched<clock_timestamp()-interval '15 minutes' THEN
  PERFORM frt_pool_api.refresh_jwks();
  SELECT keys,fetched_at INTO j,fetched FROM frt_pool_api."FRT_oidc_jwks" WHERE singleton;
  SELECT k INTO keydata FROM jsonb_array_elements(j) k WHERE k->>'kid'=h->>'kid' AND k->>'kty'='RSA' AND k->>'e'='AQAB' LIMIT 1;
 END IF;
 IF keydata IS NULL OR fetched<clock_timestamp()-interval '30 minutes' OR
    frt_pool_api.verify_rs256(p[1]||'.'||p[2],frt_pool_api.b64url(p[3]),frt_pool_api.b64url(keydata->>'n')) IS DISTINCT FROM true
 THEN RETURN NULL; END IF;
 RETURN c;
EXCEPTION WHEN OTHERS THEN RETURN NULL;
END $function$
;
CREATE OR REPLACE FUNCTION frt_pool_api.oidc_dispatch(phase text, op text, args jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE claims jsonb; token text; r jsonb;
BEGIN
 IF phase IS NULL OR phase NOT IN ('crawl','db','clear')
    OR op IS NULL OR length(op)>32 OR jsonb_typeof(args) IS DISTINCT FROM 'object'
 THEN
  PERFORM set_config('response.status','400',true);
  RETURN jsonb_build_object('error','invalid_operation');
 END IF;
 token:=current_setting('request.headers',true)::jsonb->>'x-fr-workflow-token';
 claims:=frt_pool_api.github_claims(token,phase);
 IF claims IS NULL THEN
  PERFORM set_config('response.status','401',true);
  RETURN jsonb_build_object('error','invalid_workflow_token');
 END IF;
 r:=frt_pool_api.command(phase,claims->>'run_id',(claims->>'run_attempt')::integer,
                          claims->>'event_name',op,args);
 RETURN r;
END $function$
;
CREATE OR REPLACE FUNCTION public.frt_pool_rpc(phase text, op text, args jsonb)
 RETURNS jsonb
 LANGUAGE sql
 SET search_path TO 'pg_catalog'
AS $function$ SELECT frt_pool_api.oidc_dispatch(phase,op,args) $function$
;
REVOKE ALL ON FUNCTION frt_pool_api.refresh_jwks(),frt_pool_api.b64url(text),frt_pool_api.uint_bytes(bytea),frt_pool_api.verify_rs256(text,bytea,bytea),frt_pool_api.github_claims(text,text),frt_pool_api.oidc_dispatch(text,text,jsonb) FROM PUBLIC,anon,authenticated,service_role,frt_pool_runner;
GRANT EXECUTE ON FUNCTION frt_pool_api.refresh_jwks(),frt_pool_api.b64url(text),frt_pool_api.uint_bytes(bytea),frt_pool_api.verify_rs256(text,bytea,bytea),frt_pool_api.github_claims(text,text) TO frt_pool_api_owner;
GRANT CREATE ON SCHEMA frt_pool_api TO frt_pool_api_owner;
ALTER FUNCTION frt_pool_api.oidc_dispatch(text,text,jsonb) OWNER TO frt_pool_api_owner;
REVOKE CREATE ON SCHEMA frt_pool_api FROM frt_pool_api_owner;
GRANT USAGE ON SCHEMA frt_pool_api TO anon;
GRANT EXECUTE ON FUNCTION frt_pool_api.oidc_dispatch(text,text,jsonb) TO anon;
REVOKE ALL ON FUNCTION public.frt_pool_rpc(text,text,jsonb) FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION public.frt_pool_rpc(text,text,jsonb) TO anon;
DO $$ BEGIN IF NOT frt_pool_api.refresh_jwks() THEN RAISE EXCEPTION 'GitHub signing key bootstrap failed'; END IF; END $$;
NOTIFY pgrst,'reload schema';
