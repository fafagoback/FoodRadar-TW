-- FRT Plan 1: Postgres DB diet migration (run once on DB1 and DB2).
-- 1. Remove redundant UNIQUE(generation, uuid) index on FRT_relational_stores (~6.8 MiB).
ALTER TABLE frt_catalog."FRT_relational_stores"
  DROP CONSTRAINT IF EXISTS "FRT_relational_stores_generation_uuid_key";

-- 2. Replace dense float8[] columns in FRT_search_store with sparse arrays
--    and narrow dictionary ID arrays from integer[] to smallint[].
DROP TABLE IF EXISTS frt_catalog."FRT_search_store" CASCADE;
CREATE TABLE frt_catalog."FRT_search_store"(
 generation text NOT NULL,
 store_id integer NOT NULL,
 name_ids integer[] COMPRESSION pglz NOT NULL,
 category_ids smallint[] COMPRESSION pglz NOT NULL,
 price_ids smallint[] COMPRESSION pglz NOT NULL,
 flags smallint[] COMPRESSION pglz NOT NULL,
 disc_ords integer[] COMPRESSION pglz NOT NULL,
 disc_vals double precision[] COMPRESSION pglz NOT NULL,
 sav_vals double precision[] COMPRESSION pglz NOT NULL,
 ver_ords integer[] COMPRESSION pglz NOT NULL,
 ver_vals double precision[] COMPRESSION pglz NOT NULL,
 seen_ids smallint[] COMPRESSION pglz NOT NULL,
 first_ids smallint[] COMPRESSION pglz NOT NULL,
 PRIMARY KEY(generation, store_id)
) PARTITION BY LIST(generation);
GRANT SELECT ON frt_catalog."FRT_search_store" TO frt_catalog_reader;
ALTER TABLE frt_catalog."FRT_search_store" ENABLE ROW LEVEL SECURITY;
CREATE POLICY frt_read_only ON frt_catalog."FRT_search_store"
  FOR SELECT TO frt_catalog_reader USING (true);

-- 3. Switch cold payload tables from lz4 to pglz for higher compression ratio.
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['FRT_dictionary','FRT_relational_frontend_index','FRT_uuid_chunks','FRT_shop_chunks','FRT_history_chunks'] LOOP
  EXECUTE format('ALTER TABLE frt_catalog.%I ALTER COLUMN payload SET COMPRESSION pglz', t);
 END LOOP;
END $$;

-- 4. Clean pg_cron history bloat (~12.5 MiB) and schedule daily 3-day retention.
DELETE FROM cron.job_run_details WHERE start_time < now() - interval '3 days';
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_cron') THEN
    PERFORM cron.unschedule(jobid) FROM cron.job WHERE jobname = 'frt_prune_cron_log';
    PERFORM cron.schedule(
      'frt_prune_cron_log',
      '17 4 * * *',
      $job$DELETE FROM cron.job_run_details WHERE start_time < now() - interval '3 days'$job$
    );
  END IF;
END $$;
