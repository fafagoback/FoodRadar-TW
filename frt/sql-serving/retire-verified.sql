-- Private, explicitly called post-cutover cleanup. Never deletes active or staging versions.
-- Invoke only after both website origins pass their new-generation RPC browser smoke.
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
