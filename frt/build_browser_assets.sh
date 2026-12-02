#!/usr/bin/env bash
# Build the original UI's dependencies into same-origin assets; no runtime CDN scripts.
set -euo pipefail
mkdir -p web/vendor
cp node_modules/lucide/dist/umd/lucide.js web/vendor/lucide.js
cp node_modules/chart.js/dist/chart.umd.js web/vendor/chart.umd.js
python3 - <<'PY'
import re
from pathlib import Path
html=Path("web/index.html")
s=html.read_text(encoding="utf-8")
pattern=r'(?s)<script src="https://cdn\.tailwindcss\.com"></script>\s*<script>\s*tailwind\.config\s*=\s*(\{.*?\})\s*</script>'
m=re.search(pattern,s)
if not m:
    raise RuntimeError("Original Tailwind config not found")
Path(".frt-tailwind.config.cjs").write_text("module.exports = "+m.group(1).replace(
    "{", "{ content: ['./web/**/*.html','./web/*.js','./web/*.mjs'], ", 1)+";")
s=s[:m.start()]+'<link rel="stylesheet" href="vendor/tailwind.css">'+s[m.end():]
for old,new in (
    ("https://unpkg.com/lucide@latest","vendor/lucide.js"),
    ("https://cdn.jsdelivr.net/npm/chart.js","vendor/chart.umd.js"),
):
    if s.count(old)!=1:
        raise RuntimeError("Original external script contract changed: "+old)
    s=s.replace(old,new)
html.write_text(s,encoding="utf-8")
Path(".frt-tailwind.css").write_text("@tailwind base;\n@tailwind components;\n@tailwind utilities;\n")
PY
npx --no-install tailwindcss -c .frt-tailwind.config.cjs -i .frt-tailwind.css -o web/vendor/tailwind.css --minify
rm .frt-tailwind.config.cjs .frt-tailwind.css
