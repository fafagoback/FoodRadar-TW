-- Supabase schema & table for FRT (FoodRadar-TW / 省錢怪獸) user feedback.
-- Project: unapiwajmgqqtdkixaab (hub-google's Project)
-- PostgREST db_schema must include "FRT".

CREATE SCHEMA IF NOT EXISTS "FRT";

CREATE TABLE IF NOT EXISTS "FRT".feedback (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at timestamptz NOT NULL DEFAULT now(),
  category text NOT NULL CHECK (category IN ('價格/優惠有誤', '功能許願', '介面或操作異常', '其他建議')),
  message text NOT NULL CHECK (char_length(btrim(message)) BETWEEN 1 AND 500),
  contact text CHECK (contact IS NULL OR char_length(contact) <= 200),
  image_urls text[] NOT NULL DEFAULT '{}'::text[] CHECK (coalesce(array_length(image_urls, 1), 0) <= 3),
  page_stage text NOT NULL DEFAULT 'landing' CHECK (page_stage IN ('landing', 'results')),
  current_tab text,
  latitude double precision,
  longitude double precision,
  radius_km double precision,
  filter_summary text,
  sort_mode text,
  sort_summary text,
  device_type text CHECK (device_type IS NULL OR device_type IN ('mobile', 'tablet', 'desktop')),
  viewport text,
  page_url text,
  app_version text,
  user_agent text,
  -- context jsonb includes device/location/filter/sort metadata and images (string[] of ImgBB URLs)
  context jsonb NOT NULL DEFAULT '{}'::jsonb
);

ALTER TABLE "FRT".feedback
  ADD COLUMN IF NOT EXISTS image_urls text[] NOT NULL DEFAULT '{}'::text[];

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
    AND (contact IS NULL OR char_length(contact) <= 200)
  );
