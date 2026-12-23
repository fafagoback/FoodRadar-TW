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
  client_ip text,
  location text,
  device text,
  browser text,
  -- context jsonb consolidates stage, tab, location, filters, sort, and device/ua metadata
  context jsonb NOT NULL DEFAULT '{}'::jsonb
);

ALTER TABLE "FRT".feedback
  ADD COLUMN IF NOT EXISTS client_ip text,
  ADD COLUMN IF NOT EXISTS location text,
  ADD COLUMN IF NOT EXISTS device text,
  ADD COLUMN IF NOT EXISTS browser text;

CREATE INDEX IF NOT EXISTS frt_feedback_created_at_idx ON "FRT".feedback (created_at DESC);
CREATE INDEX IF NOT EXISTS frt_feedback_category_idx ON "FRT".feedback (category);

CREATE OR REPLACE FUNCTION "FRT".enrich_feedback_context()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
  headers_raw text;
  headers jsonb := '{}'::jsonb;
  header_ip text;
  existing_ip text;
  ua text;
  is_touch boolean := false;
  android_model text;
BEGIN
  headers_raw := current_setting('request.headers', true);
  IF headers_raw IS NOT NULL AND headers_raw <> '' THEN
    BEGIN
      headers := headers_raw::jsonb;
    EXCEPTION WHEN OTHERS THEN
      headers := '{}'::jsonb;
    END;
  END IF;

  -- 1. Client IP: support dual-stack format "ipv4 (ipv6)"
  header_ip := NULLIF(btrim(COALESCE(
    headers->>'cf-connecting-ip',
    split_part(COALESCE(headers->>'x-forwarded-for', ''), ',', 1),
    headers->>'x-real-ip',
    ''
  )), '');

  existing_ip := NULLIF(btrim(COALESCE(NEW.client_ip, '')), '');
  IF existing_ip IS NULL THEN
    existing_ip := NULLIF(btrim(COALESCE(NEW.context->>'ip', '')), '');
  END IF;

  IF header_ip IS NOT NULL THEN
    IF existing_ip IS NULL THEN
      NEW.client_ip := header_ip;
    ELSIF position('(' in existing_ip) = 0 THEN
      IF existing_ip ~ '^[0-9.]+$' AND header_ip LIKE '%:%' THEN
        NEW.client_ip := existing_ip || ' (' || header_ip || ')';
      ELSIF existing_ip LIKE '%:%' AND header_ip ~ '^[0-9.]+$' THEN
        NEW.client_ip := header_ip || ' (' || existing_ip || ')';
      ELSE
        NEW.client_ip := existing_ip;
      END IF;
    END IF;
  ELSIF existing_ip IS NOT NULL THEN
    NEW.client_ip := existing_ip;
  END IF;

  IF NULLIF(btrim(COALESCE(NEW.location, '')), '') IS NULL THEN
    NEW.location := NULLIF(btrim(COALESCE(NEW.context->>'ip_location', '')), '');
  END IF;

  ua := COALESCE(
    NULLIF(btrim(COALESCE(NEW.context->'device'->>'ua', '')), ''),
    NULLIF(btrim(COALESCE(headers->>'user-agent', '')), ''),
    ''
  );
  is_touch := COALESCE((NEW.context->'device'->>'touch')::boolean, false);

  -- 2. Device name (e.g. iPhone, iPad, Android, Mac, Windows)
  IF NULLIF(btrim(COALESCE(NEW.device, '')), '') IS NULL THEN
    NEW.device := NULLIF(btrim(COALESCE(NEW.context->'device'->>'name', '')), '');
  END IF;
  IF NEW.device IS NULL AND ua <> '' THEN
    IF ua ~* 'iPhone' THEN
      NEW.device := 'iPhone';
    ELSIF ua ~* 'iPad' OR (ua ~* 'Macintosh' AND is_touch) THEN
      NEW.device := 'iPad';
    ELSIF ua ~* 'iPod' THEN
      NEW.device := 'iPod';
    ELSIF ua ~* 'Android' THEN
      android_model := NULLIF(btrim(regexp_replace(
        COALESCE((regexp_match(ua, 'Android[^;)]*;\s*([^;)]+)', 'i'))[1], ''),
        '\s+Build/.*$', '', 'i'
      )), '');
      IF android_model IS NOT NULL AND android_model <> 'K' AND android_model !~* '^(Linux|U|wv|Mobile|Tablet|[a-z]{2}(?:-[A-Z]{2})?)$' THEN
        NEW.device := 'Android (' || android_model || ')';
      ELSIF ua ~* 'Mobile' THEN
        NEW.device := 'Android';
      ELSE
        NEW.device := 'Android Tablet';
      END IF;
    ELSIF ua ~* 'CrOS' THEN
      NEW.device := 'Chromebook';
    ELSIF ua ~* 'Windows' THEN
      NEW.device := 'Windows';
    ELSIF ua ~* 'Macintosh|Mac OS X' THEN
      NEW.device := 'Mac';
    ELSIF ua ~* 'Linux' THEN
      NEW.device := 'Linux';
    ELSE
      NEW.device := 'Unknown';
    END IF;
  END IF;

  -- 3. Browser name (e.g. Safari, Chrome, Edge, Firefox, LINE)
  IF NULLIF(btrim(COALESCE(NEW.browser, '')), '') IS NULL THEN
    NEW.browser := NULLIF(btrim(COALESCE(NEW.context->'device'->>'browser', '')), '');
  END IF;
  IF NEW.browser IS NULL AND ua <> '' THEN
    IF ua ~* 'Line/' THEN
      NEW.browser := 'LINE';
    ELSIF ua ~* 'FBAN|FBAV' THEN
      NEW.browser := 'Facebook';
    ELSIF ua ~* 'Instagram' THEN
      NEW.browser := 'Instagram';
    ELSIF ua ~* 'MicroMessenger' THEN
      NEW.browser := 'WeChat';
    ELSIF ua ~* 'EdgA?/|EdgiOS/' THEN
      NEW.browser := 'Edge';
    ELSIF ua ~* 'OPR/|OPT/|Opera' THEN
      NEW.browser := 'Opera';
    ELSIF ua ~* 'SamsungBrowser/' THEN
      NEW.browser := 'Samsung Internet';
    ELSIF ua ~* 'DuckDuckGo/' THEN
      NEW.browser := 'DuckDuckGo';
    ELSIF ua ~* 'CriOS/' THEN
      NEW.browser := 'Chrome';
    ELSIF ua ~* 'FxiOS/|Firefox/' THEN
      NEW.browser := 'Firefox';
    ELSIF ua ~* 'Chrome/|Chromium/' THEN
      NEW.browser := 'Chrome';
    ELSIF ua ~* 'Safari/' THEN
      NEW.browser := 'Safari';
    ELSIF ua ~* 'AppleWebKit' AND ua ~* 'iPhone|iPad|iPod' THEN
      NEW.browser := 'Safari (WebView)';
    ELSE
      NEW.browser := 'Unknown';
    END IF;
  END IF;

  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS frt_feedback_enrich_context_trg ON "FRT".feedback;
CREATE TRIGGER frt_feedback_enrich_context_trg
  BEFORE INSERT ON "FRT".feedback
  FOR EACH ROW
  EXECUTE FUNCTION "FRT".enrich_feedback_context();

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
