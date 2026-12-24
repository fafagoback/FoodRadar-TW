"""Build the tracked FRT front end into a separate clean staging directory."""
import argparse
import os
import re
import shutil
from pathlib import Path
from analytics_overlay import apply_analytics

ROOT = Path(__file__).resolve().parents[1]
def build_share_logo(web):
    """Use the actual header logo, not the legacy radar favicon."""
    import base64
    import io
    from PIL import Image

    source = (web / "monster-coin.svg").read_text(encoding="utf-8")
    match = re.search(r'data:image/webp;base64,([A-Za-z0-9+/=]+)', source)
    if not match:
        raise RuntimeError("Expected embedded WebP in the official monster logo")
    with Image.open(io.BytesIO(base64.b64decode(match.group(1), validate=True))) as original:
        logo = original.convert("RGBA")
    logo = logo.resize((480, round(480 * logo.height / logo.width)), Image.Resampling.LANCZOS)
    logo.thumbnail((480, 480), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (512, 512), "white")
    canvas.alpha_composite(logo, ((512 - logo.width) // 2, (512 - logo.height) // 2))
    canvas.convert("RGB").save(web / "monster-share-v1.png", format="PNG", optimize=True)


def prepare(out):
    out = Path(out).resolve()
    source = ROOT / "web"
    if out == source or source in out.parents or out in source.parents:
        raise ValueError("Staging directory must not overlap tracked web")
    if out.exists():
        if not out.is_dir() or any(out.iterdir()):
            raise ValueError("Use an empty staging directory")
        out.rmdir()
    shutil.copytree(source, out)
    build_share_logo(out)
    production = os.environ.get("FRT_SEO_PRODUCTION", "1") != "0"
    if production:
        (out / "robots.txt").write_text("User-agent: *\nAllow: /\nSitemap: https://discount.monsterport.com/sitemap.xml\n", encoding="utf-8")
        (out / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://discount.monsterport.com/</loc></url><url><loc>https://discount.monsterport.com/about</loc></url></urlset>\n', encoding="utf-8")
    else:
        for name in ("index.html", "about.html"):
            p = out/name
            s = p.read_text(encoding="utf-8").replace("index, follow, max-image-preview:large", "noindex, follow")
            s = re.sub(r'<link rel="canonical"[^>]*>', '', s)
            s = re.sub(r'<script type="application/ld\+json">.*?</script>', '', s)
            s = s.replace('property="og:url" content="https://discount.monsterport.com/about"', 'property="og:url" content="https://discount.monsterport.com/about.html"')
            p.write_text(s, encoding="utf-8")
    apply_analytics(out)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT/"dist-web-stage")
    prepare(parser.parse_args().out)
