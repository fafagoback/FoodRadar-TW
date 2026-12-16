-- FRT DB2 inactive-catalog retirement. Reusable migration; deployment itself deletes no user data.

-- Requires schema/read-publish-RPC/retire-oidc.sql and private.http extension already installed.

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
 PERFORM private.http_set_curlopt('CURLOPT_TIMEOUT_MS','8000');
 PERFORM private.http_set_curlopt('CURLOPT_CONNECTTIMEOUT_MS','3000');
 PERFORM private.http_set_curlopt('CURLOPT_SSL_VERIFYPEER','1');
 PERFORM private.http_set_curlopt('CURLOPT_SSL_VERIFYHOST','2');
 SELECT status,content INTO response FROM private.http(('POST',uri,ARRAY[private.http_header('apikey',apikey)],'application/json',body::text)::private.http_request);
 PERFORM private.http_reset_curlopt();
 IF response.status<>200 THEN RAISE EXCEPTION 'peer version HTTP %',response.status;END IF;
 RETURN response.content::jsonb;
EXCEPTION WHEN OTHERS THEN
 PERFORM private.http_reset_curlopt(); RAISE;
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
 IF coalesce(old_generation,'') !~ '^[0-9]{14}_[a-f0-9]{16}$' OR coalesce(new_generation,'') !~ '^[0-9]{14}_[a-f0-9]{16}$' OR coalesce(old_sha,'') !~ '^[a-f0-9]{64}$' OR coalesce(new_sha,'') !~ '^[a-f0-9]{64}$' OR (left(old_generation,14)>left(new_generation,14) OR old_generation=new_generation) THEN RAISE EXCEPTION 'invalid retirement identity'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('frt-catalog-publication-v1',0));
 route:=frt_publish_api.catalog_peer_rpc('fanffwnhkxpfhttylntw','frt_catalog_route_rpc','{}'::jsonb);
 IF route->>'mode' IS DISTINCT FROM 'dual-v1' OR route->>'project_ref' IS NULL OR route->>'project_ref'='unapiwajmgqqtdkixaab' OR route->>'generation' IS DISTINCT FROM new_generation OR route->>'sha256' IS DISTINCT FROM new_sha THEN RAISE EXCEPTION 'active route does not authorize local retirement'; END IF;
 SELECT * INTO STRICT local_release FROM frt_catalog."FRT_release" WHERE singleton;
 IF local_release.generation IS NULL THEN RETURN jsonb_build_object('removed',false,'active_generation',new_generation); END IF;
 IF local_release.generation IS DISTINCT FROM old_generation OR local_release.sha256 IS DISTINCT FROM old_sha OR EXISTS(SELECT 1 FROM frt_catalog."FRT_generation" WHERE status='staging' OR generation<>old_generation) THEN RAISE EXCEPTION 'local generation changed or still staging';END IF;
 before_bytes:=pg_database_size(current_database());
 FOR part IN SELECT child.relname FROM pg_inherits i JOIN pg_class child ON child.oid=i.inhrelid JOIN pg_namespace cn ON cn.oid=child.relnamespace JOIN pg_class par ON par.oid=i.inhparent JOIN pg_namespace pn ON pn.oid=par.relnamespace WHERE cn.nspname='frt_catalog' AND pn.nspname='frt_catalog' AND child.relname=par.relname||'_'||old_generation AND par.relname=ANY(ARRAY['FRT_relational_meta','FRT_relational_stores','FRT_relational_prices','FRT_dictionary','FRT_relational_frontend_index','FRT_uuid_chunks','FRT_shop_chunks','FRT_history_chunks','FRT_delivery_scope','FRT_search_store','FRT_search_text','FRT_search_time'])
 LOOP EXECUTE format('DROP TABLE frt_catalog.%I',part.relname); END LOOP;
 DELETE FROM frt_catalog."FRT_upload_chunk" WHERE generation=old_generation;
 DELETE FROM frt_catalog."FRT_generation" WHERE generation=old_generation;
 UPDATE frt_catalog."FRT_release" SET generation=NULL,batch=NULL,sha256=NULL,updated_at=now() WHERE singleton;
 RETURN jsonb_build_object('removed',true,'active_generation',new_generation,'before_bytes',before_bytes,'after_bytes',pg_database_size(current_database()));
END $function$;

CREATE OR REPLACE FUNCTION public.frt_catalog_retire_inactive_rpc(old_generation text, old_sha text, new_generation text, new_sha text)
 RETURNS jsonb
 LANGUAGE sql
 SET search_path TO 'pg_catalog'
 SET statement_timeout TO '40s'
AS $function$ SELECT frt_publish_api.retire_inactive(old_generation,old_sha,new_generation,new_sha) $function$;

REVOKE ALL ON FUNCTION frt_publish_api.catalog_peer_rpc(text,text,jsonb) FROM PUBLIC,anon,authenticated,service_role;
REVOKE ALL ON FUNCTION frt_publish_api.retire_inactive(text,text,text,text) FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION frt_publish_api.retire_inactive(text,text,text,text) TO anon;
REVOKE ALL ON FUNCTION public.frt_catalog_retire_inactive_rpc(text,text,text,text) FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION public.frt_catalog_retire_inactive_rpc(text,text,text,text) TO anon;
NOTIFY pgrst,'reload schema';
