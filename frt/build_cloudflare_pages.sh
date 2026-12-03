#!/usr/bin/env bash
# Cloudflare Pages production frontend only; no crawler, DB write or cleanup.
set -euo pipefail
export GITHUB_SHA="${CF_PAGES_COMMIT_SHA:-${GITHUB_SHA:-$(git rev-parse HEAD)}}"
python3 frt/prepare_web.py
npm install --no-save --ignore-scripts --no-audit --no-fund sql.js-httpvfs@0.8.12 esbuild@0.27.0 fzstd@0.1.1 @msgpack/msgpack@3.1.3
mkdir -p web/vendor
npx --no-install esbuild web/relational-v6-vfs-entry.js --bundle --format=esm --platform=browser --outfile=web/vendor/relational-vfs.mjs --minify
printf 'export {decompress} from "fzstd"; export {decode} from "@msgpack/msgpack";\n' > web/.catalog-codecs-entry.mjs
npx --no-install esbuild web/.catalog-codecs-entry.mjs --bundle --format=esm --platform=browser --outfile=web/vendor/catalog-codecs.mjs --minify
rm web/.catalog-codecs-entry.mjs
cp node_modules/sql.js-httpvfs/dist/sqlite.worker.js web/vendor/sqlite.worker.js
cp node_modules/sql.js-httpvfs/dist/sql-wasm.wasm web/vendor/sql-wasm.wasm
python3 scripts/configure_sqlite_site.py --pointer DB/current.json
read -r batch db_format <<< "$(python3 - <<'PY'
import json
from urllib.request import Request,urlopen
url="https://huggingface.co/datasets/hub-google/Foodradar-TW/resolve/main/DB/current.json"
with urlopen(Request(url,headers={"Cache-Control":"no-cache"}),timeout=30) as response:
    meta=json.load(response)
cfg=json.load(open("config.json"))
formats=["foodradar-relational-overlay-v9"]
if cfg.get("v10_reader") is True: formats.append("foodradar-relational-overlay-v10")
if meta.get("format") not in formats or not meta.get("path"):
    raise SystemExit("No compatible FRT production database")
print(meta["batch"],meta["format"])
PY
)"
# The production site's own version is independent of the GitHub Pages test site.
python3 - <<'PY'
from pathlib import Path
p=Path("scripts/build_sqlite_site_version.py")
s=p.read_text()
old="https://fafagoback.github.io/FoodRadar-TW/version.json"
assert s.count(old)==1
p.write_text(s.replace(old,"https://discount.monsterport.com/version.json"))
PY
# Initial launch: use the same version format without requiring the not-yet-live origin.
python3 - "$batch" "$db_format" <<'PY'
import json,os,sys
from pathlib import Path
batch=sys.argv[1]
sha=os.environ["GITHUB_SHA"]
assert len(batch)==14 and batch.isdecimal() and len(sha)==40
web=Path("web")
html=web/"index.html"
s=html.read_text(encoding="utf-8")
assert s.count("__FOODRADAR_RELEASE__")==1
version=batch+"-sql-"+sha[:12]
html.write_text(s.replace("__FOODRADAR_RELEASE__",version),encoding="utf-8")
formats=["foodradar-relational-overlay-v9"]
if json.load(open("config.json")).get("v10_reader") is True: formats.append("foodradar-relational-overlay-v10")
(web/"version.json").write_text(json.dumps({"version":version,"batch":batch,"commit":sha,"data_revision":"sqlite-v10" if sys.argv[2].endswith("-v10") else "sqlite-v9","storage":"huggingface-single-sqlite","reader_formats":formats}),encoding="utf-8")
PY
# Same immutable JS/CSS/WASM URLs as GitHub Pages; no data copy.
python3 scripts/build_sqlite_site_version.py --assets-only
