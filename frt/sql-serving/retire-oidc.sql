-- Private, explicitly called post-cutover cleanup. Never deletes active or staging versions.
-- Dual-replica cleanup may run immediately after an authenticated successful switch.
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
 'FRT_uuid_chunks','FRT_shop_chunks','FRT_history_chunks','FRT_geo_scope','FRT_delivery_scope','FRT_search_store','FRT_search_text','FRT_search_time'])
  LOOP EXECUTE format('DROP TABLE frt_catalog.%I',part.relname);END LOOP;
  DELETE FROM frt_catalog."FRT_upload_chunk" WHERE generation=old.generation;
  DELETE FROM frt_catalog."FRT_generation" WHERE generation=old.generation AND status='retired';
  removed:=array_append(removed,old.generation);
 END LOOP;
 RETURN jsonb_build_object('active_generation',active.generation,'retired_generations_removed',to_jsonb(removed),
 'before_bytes',before_bytes,'after_bytes',pg_database_size(current_database()));
END $fn$;
REVOKE ALL ON FUNCTION frt_catalog.retire_verified_catalog(text,text) FROM PUBLIC,anon,authenticated,frt_catalog_reader,service_role;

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
 aud:=CASE phase WHEN 'publish' THEN 'foodradar-tw:catalog-publish' WHEN 'stage' THEN 'foodradar-tw:catalog-publish-test' WHEN 'retire' THEN 'foodradar-tw:catalog-retire' END;
 refname:=CASE WHEN phase='stage' THEN 'refs/heads/frt-sql-rpc-experiment' ELSE 'refs/heads/main' END;
 workflow:='fafagoback/FoodRadar-TW/.github/workflows/'||
 CASE WHEN phase='stage' THEN 'publish-rpc-test.yml' WHEN phase='retire' THEN 'pages.yml' ELSE 'crawl.yml' END||'@'||refname;
 IF aud IS NULL OR c->>'iss' IS DISTINCT FROM 'https://token.actions.githubusercontent.com'
 OR c->>'aud' IS DISTINCT FROM aud OR c->>'repository_id' IS DISTINCT FROM '1346405360'
 OR c->>'repository' IS DISTINCT FROM 'fafagoback/FoodRadar-TW'
 OR c->>'ref' IS DISTINCT FROM refname
 OR (c->>'workflow_ref' IS DISTINCT FROM workflow AND NOT (phase='retire' AND c->>'workflow_ref' IS NOT DISTINCT FROM 'fafagoback/FoodRadar-TW/.github/workflows/crawl.yml@refs/heads/main'))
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
CREATE OR REPLACE FUNCTION frt_publish_api.retire(generation text,sha256 text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $fn$
DECLARE c jsonb; t text;
BEGIN
 t:=coalesce(current_setting('request.headers',true),'{}')::jsonb->>'x-fr-workflow-token';
 c:=frt_publish_api.github_claims(t,'retire');
 IF c IS NULL THEN PERFORM set_config('response.status','401',true);RETURN jsonb_build_object('error','invalid_workflow_token');END IF;
 RETURN frt_catalog.retire_verified_catalog(generation,sha256);
END $fn$;
REVOKE ALL ON FUNCTION frt_publish_api.retire(text,text) FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION frt_publish_api.retire(text,text) TO anon;
CREATE OR REPLACE FUNCTION public.frt_catalog_retire_rpc(generation text,sha256 text) RETURNS jsonb
LANGUAGE sql SECURITY INVOKER SET search_path=pg_catalog SET statement_timeout='40s' AS $$ SELECT frt_publish_api.retire(generation,sha256) $$;
REVOKE ALL ON FUNCTION public.frt_catalog_retire_rpc(text,text) FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION public.frt_catalog_retire_rpc(text,text) TO anon;
NOTIFY pgrst,'reload schema';
