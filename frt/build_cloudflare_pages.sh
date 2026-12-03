#!/usr/bin/env bash
# Same SQL-only static site build as GitHub Pages. No database generation/upload.
set -euo pipefail
export GITHUB_SHA="${CF_PAGES_COMMIT_SHA:-${GITHUB_SHA:-$(git rev-parse HEAD)}}"
python3 frt/prepare_web.py
python3 frt/sql-serving/pages_release.py --source-report data/publication/published.json
