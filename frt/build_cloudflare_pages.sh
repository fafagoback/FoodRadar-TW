#!/usr/bin/env bash
# Cloudflare Pages production frontend only; no crawler, DB write or cleanup.
set -euo pipefail
export GITHUB_SHA="${CF_PAGES_COMMIT_SHA:-${GITHUB_SHA:-$(git rev-parse HEAD)}}"
python3 frt/prepare_web.py
npm install --no-save --ignore-scripts --no-audit --no-fund sql.js-httpvfs@0.8.12 esbuild@0.27.0 fzstd@0.1.1 @msgpack/msgpack@3.1.3 tailwindcss@3.4.17 lucide@0.469.0 chart.js@4.4.7
mkdir -p web/vendor
npx --no-install esbuild web/relational-v6-vfs-entry.js --bundle --format=esm --platform=browser --outfile=web/vendor/relational-vfs.mjs --minify
printf 'export {decompress} from "fzstd"; export {decode} from "@msgpack/msgpack";\n' > web/.catalog-codecs-entry.mjs
npx --no-install esbuild web/.catalog-codecs-entry.mjs --bundle --format=esm --platform=browser --outfile=web/vendor/catalog-codecs.mjs --minify
rm web/.catalog-codecs-entry.mjs
cp node_modules/sql.js-httpvfs/dist/sqlite.worker.js web/vendor/sqlite.worker.js
cp node_modules/sql.js-httpvfs/dist/sql-wasm.wasm web/vendor/sql-wasm.wasm
bash frt/build_browser_assets.sh
python3 scripts/configure_sqlite_site.py --pointer DB/current.json
# Same version, hashed assets and validated HF pointer contract as GitHub Pages.
python3 - <<'PY'
from pathlib import Path
p=Path("scripts/build_sqlite_site_version.py")
s=p.read_text(encoding="utf-8")
old="https://fafagoback.github.io/FoodRadar-TW/version.json"
if s.count(old)!=1:
    raise RuntimeError("FRT version origin contract changed")
p.write_text(s.replace(old,"https://discount.monsterport.com/version.json"),encoding="utf-8")
PY
python3 frt/site_release.py --source-report data/publication/published.json
