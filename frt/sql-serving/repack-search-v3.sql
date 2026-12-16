-- One-time direct physical repack. Only SQL serving partitions are affected.
-- Existing row values, product ordinals, and generation remain unchanged.
BEGIN;
SELECT pg_advisory_xact_lock(hashtextextended('frt-catalog-publication-v1',0));
DO $repack$
DECLARE parent_name text; child record; cand text; old_name text; col text; mismatch boolean; old_size bigint; new_size bigint;
BEGIN
 IF EXISTS(SELECT 1 FROM frt_catalog."FRT_generation" WHERE status='staging') THEN RAISE EXCEPTION 'FRT publication staging'; END IF;
 FOREACH parent_name IN ARRAY ARRAY['FRT_search_store','FRT_search_text'] LOOP
  FOR child IN SELECT c.relname AS name,g.generation FROM frt_catalog."FRT_generation" g JOIN pg_class c ON c.relname=parent_name||'_'||g.generation
    JOIN pg_namespace n ON n.oid=c.relnamespace AND n.nspname='frt_catalog'
    JOIN pg_inherits i ON i.inhrelid=c.oid AND i.inhparent=to_regclass(format('frt_catalog.%I',parent_name))
  LOOP
   cand:=parent_name||'_repack_v3';old_name:=parent_name||'_repack_old';
   EXECUTE format('CREATE TABLE frt_catalog.%I (LIKE frt_catalog.%I INCLUDING ALL) WITH(toast_tuple_target=512)',cand,parent_name);
   FOR col IN SELECT a.attname FROM pg_attribute a WHERE a.attrelid=to_regclass(format('frt_catalog.%I',cand)) AND a.attnum>0 AND NOT a.attisdropped AND a.attstorage<>'p' AND a.atttypid IN('integer[]'::regtype,'smallint[]'::regtype,'double precision[]'::regtype,'text[]'::regtype) LOOP
    EXECUTE format('ALTER TABLE frt_catalog.%I ALTER COLUMN %I SET COMPRESSION pglz',cand,col);
   END LOOP;
   EXECUTE format('INSERT INTO frt_catalog.%I SELECT * FROM frt_catalog.%I',cand,child.name);
   EXECUTE format('SELECT EXISTS((SELECT * FROM frt_catalog.%I EXCEPT ALL SELECT * FROM frt_catalog.%I) UNION ALL (SELECT * FROM frt_catalog.%I EXCEPT ALL SELECT * FROM frt_catalog.%I))',cand,child.name,child.name,cand) INTO mismatch;
   IF mismatch THEN RAISE EXCEPTION 'FRT search repack mismatch %',child.name;END IF;
   old_size:=pg_total_relation_size(to_regclass(format('frt_catalog.%I',child.name)));
   new_size:=pg_total_relation_size(to_regclass(format('frt_catalog.%I',cand)));
   IF new_size>=old_size THEN
    EXECUTE format('DROP TABLE frt_catalog.%I',cand);
    RAISE NOTICE 'Repack retained % (% bytes vs %)',child.name,old_size,new_size;
    CONTINUE;
   END IF;
   EXECUTE format('ALTER TABLE frt_catalog.%I DETACH PARTITION frt_catalog.%I',parent_name,child.name);
   EXECUTE format('ALTER TABLE frt_catalog.%I RENAME TO %I',child.name,old_name);
   EXECUTE format('ALTER TABLE frt_catalog.%I RENAME TO %I',cand,child.name);
   EXECUTE format('ALTER TABLE frt_catalog.%I ENABLE ROW LEVEL SECURITY',child.name);
   EXECUTE format('REVOKE ALL ON frt_catalog.%I FROM PUBLIC,anon,authenticated',child.name);
   EXECUTE format('ALTER TABLE frt_catalog.%I ATTACH PARTITION frt_catalog.%I FOR VALUES IN (%L)',parent_name,child.name,child.generation);
   EXECUTE format('DROP TABLE frt_catalog.%I',old_name);
   EXECUTE format('ANALYZE frt_catalog.%I',child.name);
   RAISE NOTICE 'Repack replaced %: % -> % bytes',child.name,old_size,new_size;
  END LOOP;
 END LOOP;
END $repack$;
COMMIT;
