"""Build only static site version metadata using the already published data revision."""
import json
import os
import sys
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
web = ROOT / "web"
url = "https://fafagoback.github.io/FoodRadar-TW/version.json"
with urlopen(Request(url, headers={"Cache-Control": "no-cache"}), timeout=30) as response:
    previous = json.load(response)
commit = os.environ["GITHUB_SHA"]
version = previous["batch"] + "-sql-" + commit[:12]
html = web / "index.html"
html.write_text(html.read_text().replace("__FOODRADAR_RELEASE__", version))
sys.path.insert(0, str(ROOT / "scripts"))
from build_sqlite_site_version import version_assets
previous.update(asset_hash=version_assets(web), version=version, commit=commit)
(web / "version.json").write_text(json.dumps(previous, ensure_ascii=False))
