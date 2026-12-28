"""FRT-only analytics assets, gated off unless explicitly configured."""
import json
import os


def boolean(key):
    return os.environ.get(key, "").lower() == "true"

def number(key, default):
    try:
        n = float(os.environ.get(key, default))
        return n if 0 <= n <= 1 else default
    except ValueError:
        return default

def apply_analytics(web):
    cfg = {
        "enabled": boolean("ANALYTICS_ENABLED") and (boolean("ANALYTICS_DEBUG") or boolean("ANALYTICS_PRIVACY_VERIFIED")), # Explicit release acceptance required.
        "debug": boolean("ANALYTICS_DEBUG"),
        "hosts": ["discount.monsterport.com"],
        "ga4_id": os.environ.get("GA4_MEASUREMENT_ID", ""),
        "posthog_key": os.environ.get("POSTHOG_KEY", ""),
        "posthog_host": os.environ.get("POSTHOG_HOST") or "https://us.i.posthog.com",
        "app_version": "__PUBLIC_SITE_VERSION__",
        "sample_version": os.environ.get("ANALYTICS_SAMPLE_VERSION") or "v1",
        "event_sample_rate": number("POSTHOG_EVENT_SAMPLE_RATE", 1),
        "impression_sample_rate": number("POSTHOG_IMPRESSION_SAMPLE_RATE", 1),
        "diagnostic_sample_rate": number("POSTHOG_DIAGNOSTIC_SAMPLE_RATE", 0.1),
        "active_idle_sec": 60,
        "session_timeout_min": 30,
        "heatmap_enabled": boolean("POSTHOG_HEATMAP_ENABLED"),
        "autocapture_enabled": boolean("POSTHOG_AUTOCAPTURE_ENABLED"),
        "replay_enabled": False,  # Fail closed until SDK privacy and quota tests pass.
        "experiments_enabled": boolean("ANALYTICS_EXPERIMENTS_ENABLED"),
    }
    (web / "frt-analytics-config.js").write_text("window.FRT_ANALYTICS_CONFIG = " + json.dumps(cfg, ensure_ascii=True) + ";\n", encoding="utf-8")
