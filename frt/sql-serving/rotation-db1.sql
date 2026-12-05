-- FRT DB1 authoritative routing. Reusable migration, never touches RELEASE or data until an authenticated publish.

-- Requires schema/read-publish-RPC/retire-oidc.sql and pgsql-http extension already installed.

CREATE TABLE IF NOT EXISTS frt_publish_api."FRT_catalog_route" (
 singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
 project_ref text NOT NULL CHECK(project_ref IN ('fanffwnhkxpfhttylntw','unapiwajmgqqtdkixaab')),
 generation text NOT NULL CHECK(generation ~ '^[0-9]{14}_[a-f0-9]{16}$'),
 batch text NOT NULL CHECK(batch ~ '^[0-9]{14}$'),
 sha256 text NOT NULL CHECK(sha256 ~ '^[a-f0-9]{64}$'),
 updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE frt_publish_api."FRT_catalog_route" ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON frt_publish_api."FRT_catalog_route" FROM PUBLIC,anon,authenticated,service_role;

CREATE OR REPLACE FUNCTION frt_publish_api.catalog_peer_rpc(project_ref text, rpc text, body jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE uri text; apikey text; response record;
BEGIN
 IF rpc NOT IN ('frt_catalog_read_rpc','frt_catalog_route_rpc') OR project_ref NOT IN ('fanffwnhkxpfhttylntw','unapiwajmgqqtdkixaab') OR (rpc='frt_catalog_route_rpc' AND project_ref<>'fanffwnhkxpfhttylntw') THEN RAISE EXCEPTION 'invalid peer metadata request'; END IF;
 IF (rpc='frt_catalog_read_rpc' AND body IS DISTINCT FROM '{"method":"version","args":[]}'::jsonb) OR (rpc='frt_catalog_route_rpc' AND body IS DISTINCT FROM '{}'::jsonb) THEN RAISE EXCEPTION 'peer reads limited to version metadata'; END IF;
 uri:='https://'||project_ref||'.supabase.co/rest/v1/rpc/'||rpc;
 apikey:=CASE project_ref WHEN 'fanffwnhkxpfhttylntw' THEN 'sb_publishable_fsrieSLUXlq-_WDpPY9K_w_eO-dN_jT' ELSE 'sb_publishable_L09XC4Tekm6cZaPTTczm3g_Aap-SOSy' END;
 PERFORM frt_publish_http.http_set_curlopt('CURLOPT_TIMEOUT_MS','8000');
 PERFORM frt_publish_http.http_set_curlopt('CURLOPT_CONNECTTIMEOUT_MS','3000');
 PERFORM frt_publish_http.http_set_curlopt('CURLOPT_SSL_VERIFYPEER','1');
 PERFORM frt_publish_http.http_set_curlopt('CURLOPT_SSL_VERIFYHOST','2');
 SELECT status,content INTO response FROM frt_publish_http.http(('POST',uri,ARRAY[frt_publish_http.http_header('apikey',apikey)],'application/json',body::text)::frt_publish_http.http_request);
 PERFORM frt_publish_http.http_reset_curlopt();
 IF response.status<>200 THEN RAISE EXCEPTION 'peer version HTTP %',response.status;END IF;
 RETURN response.content::jsonb;
EXCEPTION WHEN OTHERS THEN
 PERFORM frt_publish_http.http_reset_curlopt(); RAISE;
END $function$;

CREATE OR REPLACE FUNCTION frt_publish_api.route_snapshot()
 RETURNS jsonb
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
 SELECT coalesce(
 (SELECT jsonb_build_object('project_ref',r.project_ref,'generation',r.generation,'batch',r.batch,'sha256',r.sha256,'mode','dual-v1','reader_format','native-indexed-v2') FROM frt_publish_api."FRT_catalog_route" r WHERE singleton),
 (SELECT jsonb_build_object('project_ref','fanffwnhkxpfhttylntw','generation',r.generation,'batch',r.batch,'sha256',r.sha256,'mode','legacy','reader_format','native-indexed-v2') FROM frt_catalog."FRT_release" r WHERE singleton AND r.generation IS NOT NULL)
 )
$function$;

CREATE OR REPLACE FUNCTION frt_publish_api.switch_route(expected_generation text, target_project text, target_generation text, target_sha text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE c jsonb; old jsonb; candidate jsonb; token text;
BEGIN
 token:=coalesce(current_setting('request.headers',true),'{}')::jsonb->>'x-fr-workflow-token';
 c:=frt_publish_api.github_claims(token,'publish');
 IF c IS NULL THEN PERFORM set_config('response.status','401',true);RETURN jsonb_build_object('error','invalid_workflow_token');END IF;
 IF target_project NOT IN ('fanffwnhkxpfhttylntw','unapiwajmgqqtdkixaab') OR coalesce(target_generation,'') !~ '^[0-9]{14}_[a-f0-9]{16}$' OR coalesce(target_sha,'') !~ '^[a-f0-9]{64}$' OR target_generation<>left(target_generation,14)||'_'||left(target_sha,16) THEN RAISE EXCEPTION 'invalid target identity';END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('frt-catalog-route-v1',0));
 old:=frt_publish_api.route_snapshot();
 IF old->>'project_ref'=target_project AND old->>'generation'=target_generation AND old->>'sha256'=target_sha THEN RETURN old; END IF;
 IF old IS NULL OR old->>'generation' IS DISTINCT FROM expected_generation OR old->>'project_ref'=target_project OR left(target_generation,14)<=old->>'batch' THEN RAISE EXCEPTION 'route changed or target not newer'; END IF;
 candidate:=CASE WHEN target_project='fanffwnhkxpfhttylntw' THEN
  (SELECT jsonb_build_object('generation',r.generation,'batch',r.batch,'sha256',r.sha256,'reader_format',(SELECT value::jsonb#>>'{}' FROM frt_catalog."FRT_relational_meta" WHERE generation=r.generation AND key='sql_reader_format')) FROM frt_catalog."FRT_release" r WHERE singleton)
  ELSE frt_publish_api.catalog_peer_rpc(target_project,'frt_catalog_read_rpc','{"method":"version","args":[]}'::jsonb)->'data' END;
 IF candidate IS NULL OR candidate->>'generation' IS DISTINCT FROM target_generation OR candidate->>'sha256' IS DISTINCT FROM target_sha OR candidate->>'batch' IS DISTINCT FROM left(target_generation,14) OR candidate->>'reader_format' IS DISTINCT FROM 'native-indexed-v2' THEN RAISE EXCEPTION 'unverified candidate route';END IF;
 INSERT INTO frt_publish_api."FRT_catalog_route"(singleton,project_ref,generation,batch,sha256)
 VALUES(true,target_project,target_generation,left(target_generation,14),target_sha)
 ON CONFLICT(singleton) DO UPDATE SET project_ref=excluded.project_ref,generation=excluded.generation,batch=excluded.batch,sha256=excluded.sha256,updated_at=now();
 RETURN frt_publish_api.route_snapshot();
END $function$;

CREATE OR REPLACE FUNCTION frt_publish_api.retire_inactive(old_generation text, old_sha text, new_generation text, new_sha text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE c jsonb;token text;route jsonb;local_release record;part record;before_bytes bigint;
BEGIN
 token:=coalesce(current_setting('request.headers',true),'{}')::jsonb->>'x-fr-workflow-token';
 c:=frt_publish_api.github_claims(token,'retire');
 IF c IS NULL THEN PERFORM set_config('response.status','401',true);RETURN jsonb_build_object('error','invalid_workflow_token');END IF;
 IF coalesce(old_generation,'') !~ '^[0-9]{14}_[a-f0-9]{16}$' OR coalesce(new_generation,'') !~ '^[0-9]{14}_[a-f0-9]{16}$' OR coalesce(old_sha,'') !~ '^[a-f0-9]{64}$' OR coalesce(new_sha,'') !~ '^[a-f0-9]{64}$' OR left(old_generation,14)>=left(new_generation,14) THEN RAISE EXCEPTION 'invalid retirement identity'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('frt-catalog-publication-v1',0));
 route:=frt_publish_api.catalog_peer_rpc('fanffwnhkxpfhttylntw','frt_catalog_route_rpc','{}'::jsonb);
 IF route->>'mode' IS DISTINCT FROM 'dual-v1' OR route->>'project_ref' IS NULL OR route->>'project_ref'='fanffwnhkxpfhttylntw' OR route->>'generation' IS DISTINCT FROM new_generation OR route->>'sha256' IS DISTINCT FROM new_sha THEN RAISE EXCEPTION 'active route does not authorize local retirement'; END IF;
 SELECT * INTO STRICT local_release FROM frt_catalog."FRT_release" WHERE singleton;
 IF local_release.generation IS NULL THEN RETURN jsonb_build_object('removed',false,'active_generation',new_generation); END IF;
 IF local_release.generation IS DISTINCT FROM old_generation OR local_release.sha256 IS DISTINCT FROM old_sha OR EXISTS(SELECT 1 FROM frt_catalog."FRT_generation" WHERE status='staging' OR generation<>old_generation) THEN RAISE EXCEPTION 'local generation changed or still staging';END IF;
 before_bytes:=pg_database_size(current_database());
 FOR part IN SELECT child.relname FROM pg_inherits i JOIN pg_class child ON child.oid=i.inhrelid JOIN pg_namespace cn ON cn.oid=child.relnamespace JOIN pg_class par ON par.oid=i.inhparent JOIN pg_namespace pn ON pn.oid=par.relnamespace WHERE cn.nspname='frt_catalog' AND pn.nspname='frt_catalog' AND child.relname=par.relname||'_'||old_generation AND par.relname=ANY(ARRAY['FRT_relational_meta','FRT_relational_stores','FRT_relational_prices','FRT_dictionary','FRT_relational_frontend_index','FRT_uuid_chunks','FRT_shop_chunks','FRT_history_chunks','FRT_geo_scope','FRT_delivery_scope','FRT_search_store','FRT_search_text','FRT_search_time'])
 LOOP EXECUTE format('DROP TABLE frt_catalog.%I',part.relname); END LOOP;
 DELETE FROM frt_catalog."FRT_upload_chunk" WHERE generation=old_generation;
 DELETE FROM frt_catalog."FRT_generation" WHERE generation=old_generation;
 UPDATE frt_catalog."FRT_release" SET generation=NULL,batch=NULL,sha256=NULL,updated_at=now() WHERE singleton;
 RETURN jsonb_build_object('removed',true,'active_generation',new_generation,'before_bytes',before_bytes,'after_bytes',pg_database_size(current_database()));
END $function$;

CREATE OR REPLACE FUNCTION public.frt_catalog_route_rpc()
 RETURNS jsonb
 LANGUAGE sql
 STABLE
 SET search_path TO 'pg_catalog'
AS $function$ SELECT frt_publish_api.route_snapshot() $function$;

CREATE OR REPLACE FUNCTION public.frt_catalog_switch_rpc(expected_generation text, target_project text, target_generation text, target_sha text)
 RETURNS jsonb
 LANGUAGE sql
 SET search_path TO 'pg_catalog'
 SET statement_timeout TO '40s'
AS $function$ SELECT frt_publish_api.switch_route(expected_generation,target_project,target_generation,target_sha) $function$;

CREATE OR REPLACE FUNCTION public.frt_catalog_retire_inactive_rpc(old_generation text, old_sha text, new_generation text, new_sha text)
 RETURNS jsonb
 LANGUAGE sql
 SET search_path TO 'pg_catalog'
 SET statement_timeout TO '40s'
AS $function$ SELECT frt_publish_api.retire_inactive(old_generation,old_sha,new_generation,new_sha) $function$;


REVOKE ALL ON FUNCTION frt_publish_api.catalog_peer_rpc(text,text,jsonb) FROM PUBLIC,anon,authenticated,service_role;
REVOKE ALL ON FUNCTION frt_publish_api.route_snapshot() FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION frt_publish_api.route_snapshot() TO anon;
REVOKE ALL ON FUNCTION frt_publish_api.switch_route(text,text,text,text) FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION frt_publish_api.switch_route(text,text,text,text) TO anon;
REVOKE ALL ON FUNCTION frt_publish_api.retire_inactive(text,text,text,text) FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION frt_publish_api.retire_inactive(text,text,text,text) TO anon;
REVOKE ALL ON FUNCTION public.frt_catalog_route_rpc() FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION public.frt_catalog_route_rpc() TO anon;
REVOKE ALL ON FUNCTION public.frt_catalog_switch_rpc(text,text,text,text) FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION public.frt_catalog_switch_rpc(text,text,text,text) TO anon;
REVOKE ALL ON FUNCTION public.frt_catalog_retire_inactive_rpc(text,text,text,text) FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION public.frt_catalog_retire_inactive_rpc(text,text,text,text) TO anon;
NOTIFY pgrst,'reload schema';

