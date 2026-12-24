"""Finalize static site dist directory: stamp release version, bust asset cache, write version.json."""
import argparse, hashlib, json, os, re
from pathlib import Path
from public_asset_guard import sanitize_web, audit_public

ASSET_EXTS = (".css", ".js", ".mjs")


def compute_asset_hash(dist_dir: Path) -> str:
    h = hashlib.sha256()
    files = sorted(
        p for p in dist_dir.rglob("*")
        if p.is_file()
        and (p.suffix in (*ASSET_EXTS, ".html") or p.name == "manifest.json")
        and "version.json" != p.name
    )
    for p in files:
        rel = p.relative_to(dist_dir).as_posix()
        h.update(rel.encode("utf-8") + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()[:20]


def bust_html_assets(html: str, tag: str) -> str:
    def repl(match):
        attr, quote, url = match.group(1), match.group(2), match.group(3)
        if re.match(r"^(?:https?:|data:|//|#)", url):
            return match.group(0)
        base = url.split("?", 1)[0]
        if not base.endswith(ASSET_EXTS):
            return match.group(0)
        return f"{attr}={quote}{base}?v={tag}{quote}"

    return re.sub(r"\b(href|src)=([\"'])([^\"']+)\2", repl, html)


def bust_js_imports(path: Path, tag: str) -> None:
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8")
    updated = re.sub(
        r"(['\"])(\./[A-Za-z0-9_.-]+\.(?:js|mjs))\1",
        lambda m: f"{m.group(1)}{m.group(2)}?v={tag}{m.group(1)}",
        text,
    )
    if updated != text:
        path.write_text(updated, encoding="utf-8")


DEFAULT_DATA_BASE = "https://discount-data.monsterport.com/"


def finalize(dist_dir: Path, commit: str, data_base: str = DEFAULT_DATA_BASE) -> dict:
    sanitize_web(dist_dir)
    tag = compute_asset_hash(dist_dir)
    version = f"web-{tag}"
    analytics_config = dist_dir / "frt-analytics-config.js"
    if analytics_config.is_file():
        text = analytics_config.read_text(encoding="utf-8")
        analytics_config.write_text(text.replace("__PUBLIC_SITE_VERSION__", version), encoding="utf-8")

    html_path = dist_dir / "index.html"
    html = html_path.read_text(encoding="utf-8")
    if "__DISCOUNTCATALOG_RELEASE__" in html:
        if html.count("__DISCOUNTCATALOG_RELEASE__") != 1:
            raise ValueError("Unexpected __DISCOUNTCATALOG_RELEASE__ placeholder count")
        html = html.replace("__DISCOUNTCATALOG_RELEASE__", version)
    html = bust_html_assets(html, tag)
    html_path.write_text(html, encoding="utf-8")

    about = dist_dir / "about.html"
    if about.is_file():
        about.write_text(bust_html_assets(about.read_text(encoding="utf-8"), tag), encoding="utf-8")

    # Desktop and compact/mobile sorting assets share the same release tag.
    for js_name in ("app.js", "responsive-dashboard.js", "frt-static-client.js",
                    "frt-location.js", "frt-analytics.js", "frt-analytics-events.js"):
        bust_js_imports(dist_dir / js_name, tag)

    (dist_dir / "_headers").write_text(
        "/address-data/*\n"
        "  Access-Control-Allow-Origin: *\n"
        "/address-data/data/manifest.json\n"
        "  Cache-Control: no-store\n"
        "/address-data/engine.mjs\n"
        "  Cache-Control: no-cache\n"
        "/address-data/fallback-batch.mjs\n"
        "  Cache-Control: no-cache\n"
        "/version.json\n"
        "  Cache-Control: no-store\n"
        "/*.css\n"
        "  Cache-Control: public, max-age=31536000, immutable\n"
        "/*.js\n"
        "  Cache-Control: public, max-age=31536000, immutable\n"
        "/*.mjs\n"
        "  Cache-Control: public, max-age=31536000, immutable\n",
        encoding="utf-8",
    )

    meta = {
        "version": version,
        "asset_hash": tag,
        "data_base": data_base.rstrip("/") + "/",
        "storage": "cf-static-shards-v1",
    }
    (dist_dir / "version.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    audit_public(dist_dir, commit=commit)
    print("FRT_STATIC_SITE_FINALIZED=" + json.dumps(meta, ensure_ascii=False), flush=True)
    return meta


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dist", type=Path, required=True)
    p.add_argument("--commit", default=os.environ.get("GITHUB_SHA", "local"))
    p.add_argument("--data-base", default=os.environ.get("FRT_DATA_BASE", DEFAULT_DATA_BASE))
    a = p.parse_args()
    finalize(a.dist, a.commit, a.data_base)


if __name__ == "__main__":
    main()

