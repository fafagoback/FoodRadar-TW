#!/usr/bin/env bash
# Same SQL-only static site build as GitHub Pages. No database generation/upload.
set -euo pipefail
export GITHUB_SHA="${CF_PAGES_COMMIT_SHA:-${GITHUB_SHA:-$(git rev-parse HEAD)}}"
# Share PNG is derived from the existing header logo at build time.
share_deps="$(mktemp -d)"
trap 'rm -rf "$share_deps"' EXIT
python3 -m pip install --disable-pip-version-check --target "$share_deps" 'Pillow==11.3.0'
PYTHONPATH="$share_deps${PYTHONPATH:+:$PYTHONPATH}" python3 frt/prepare_web.py
python3 frt/sql-serving/pages_release.py --source-report data/publication/published.json
