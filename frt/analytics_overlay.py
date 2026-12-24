"""FRT-only analytics assets, gated off unless explicitly configured."""
import json
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent

def boolean(key):
    return os.environ.get(key, "").lower() == "true"

def number(key, default):
    try:
        n = float(os.environ.get(key, default))
        return n if 0 <= n <= 1 else default
    except ValueError:
        return default

def apply_analytics(web):
    for name in ("analytics", "analytics-schema", "analytics-events"):
        shutil.copy2(ROOT / (name + ".js"), web / ("frt-" + name + ".js"))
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
    scripts = '\n'.join(f'<script src="frt-{name}.js"></script>' for name in ("analytics-config","analytics-schema","analytics"))
    # Instrument the actual copy outcome, not the click or clipboard contents.
    app = web / "app.js"
    source = app.read_text(encoding="utf-8")
    def edit(old, new):
        nonlocal source
        assert source.count(old) == 1, "analytics copy outcome contract changed"
        source = source.replace(old, new, 1)
    edit("if (body?.getAttribute('aria-busy')==='true') {showToast", "if (body?.getAttribute('aria-busy')==='true') {window.analytics?.track('table_copied',{row_count:0,success:false,error_reason:'loading'});showToast")
    edit("if (!rows.length) {showToast('沒有可複製的資料'", "if (!rows.length) {window.analytics?.track('table_copied',{row_count:0,success:false,error_reason:'empty'});showToast('沒有可複製的資料'")
    edit("await navigator.clipboard.writeText(tsv);showToast", "await navigator.clipboard.writeText(tsv);window.analytics?.track('table_copied',{row_count:rows.length,success:true});showToast")
    edit("catch (_) {showToast('無法自動複製'", "catch (_) {window.analytics?.track('table_copied',{row_count:rows.length,success:false,error_reason:'clipboard_failed'});showToast('無法自動複製'")
    app.write_text(source, encoding="utf-8")
    html = web / "index.html"
    content = html.read_text(encoding="utf-8")
    marker = '<script src="frt-location.js"'
    assert content.count(marker) == 1, "analytics: location script contract changed"
    content = content.replace(marker, scripts + '\n  ' + marker)
    # Immediately after the synchronous app script, before its DOMContentLoaded callback.
    import re
    content, count = re.subn(r'(<script src="app\.js"[^>]*></script>)', r'\1\n  <script src="frt-analytics-events.js"></script>', content)
    assert count == 1, "analytics: app script contract changed"
    html.write_text(content, encoding="utf-8")
    about = web / "about.html"
    text = about.read_text(encoding="utf-8")
    privacy = """<section><h2>網站使用分析與隱私</h2><p>本網站使用 Google Analytics 及 PostHog（如已啟用），以了解匿名或假名化訪客的使用情形、改善搜尋與位置服務。分析不收集精確定位、手動地址或回饋內容。供應商保存期限依實際方案設定；正式收集需完成隱私及額度驗證才啟用。</p><p><label><input type="checkbox" id="frt-analytics-optout"> 停用這個瀏覽器的網站使用分析</label></p><p>如需行使資料權利，請透過網站意見回饋功能聯繫。</p></section>"""
    text = text.replace("</body>", privacy + scripts + '<script src="frt-analytics-events.js"></script><script src="frt-analytics-privacy.js"></script></body>', 1)
    about.write_text(text, encoding="utf-8")
    (web / "frt-analytics-privacy.js").write_text("""const opt=document.getElementById('frt-analytics-optout');if(opt){try{opt.checked=localStorage.getItem('frt.analytics.optout')==='true'}catch{}opt.addEventListener('change',()=>window.analytics?.optOut(opt.checked));}\n""", encoding="utf-8")
