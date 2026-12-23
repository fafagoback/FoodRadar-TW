-- Supabase schema & table for FRT (FoodRadar-TW / 省錢怪獸) user feedback.
-- Project: unapiwajmgqqtdkixaab (hub-google's Project)
-- PostgREST db_schema must include "FRT".

CREATE SCHEMA IF NOT EXISTS "FRT";

CREATE TABLE IF NOT EXISTS "FRT".feedback (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at timestamptz NOT NULL DEFAULT now(),
  category text NOT NULL CHECK (category IN ('價格/優惠有誤', '功能許願', '介面或操作異常', '其他建議')),
  message text NOT NULL CHECK (char_length(btrim(message)) BETWEEN 1 AND 500),
  image_urls text[] NOT NULL DEFAULT '{}'::text[] CHECK (coalesce(array_length(image_urls, 1), 0) <= 3),
  contact text CHECK (contact IS NULL OR char_length(contact) <= 200),
  page_url text,
  app_version text,
  -- context jsonb consolidates stage, tab, location, filters, sort, and device/ua without duplicating columns
  context jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS frt_feedback_created_at_idx ON "FRT".feedback (created_at DESC);
CREATE INDEX IF NOT EXISTS frt_feedback_category_idx ON "FRT".feedback (category);

GRANT USAGE ON SCHEMA "FRT" TO anon, authenticated, service_role;
GRANT ALL ON ALL TABLES IN SCHEMA "FRT" TO service_role;
GRANT INSERT ON TABLE "FRT".feedback TO anon, authenticated;

ALTER TABLE "FRT".feedback ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS frt_feedback_public_insert ON "FRT".feedback;
CREATE POLICY frt_feedback_public_insert
  ON "FRT".feedback
  FOR INSERT
  TO anon, authenticated
  WITH CHECK (
    char_length(btrim(message)) BETWEEN 1 AND 500
    AND coalesce(array_length(image_urls, 1), 0) <= 3
    AND (contact IS NULL OR char_length(contact) <= 200)
  );
