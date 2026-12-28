"""Public release guard: never disclose internal repository/storage identifiers."""
import argparse
import gzip
import os
import re
from pathlib import Path

TEXT_EXT = {".html", ".js", ".mjs", ".css", ".json", ".xml", ".txt", ".svg", ".webmanifest"}
PRIVATE = re.compile(rb"foodradar|fafagoback|(?:hub|lab)-google|hugging\s*face|huggingface\.co|(?:^|[/.:])hf\.co(?:[/.:]|$)|hf_sqlite|sql-serving|sql\.js-httpvfs|compact-web-v\d|github\.io", re.I)

def text_asset(p):
    return p.suffix.lower() in TEXT_EXT or p.name in ("_headers", "_redirects")

def sanitize_web(root):
    # The pinned shared frontend contains legacy application names in comments,
    # identifiers and browser cache keys. Replace consistently, before hashing.
    def rename(match):
        old = match.group()
        return "DISCOUNTCATALOG" if old.isupper() else "discountcatalog" if old.islower() else "DiscountCatalog"
    for p in root.iterdir():
        if not p.is_file() or not text_asset(p) or p.name == "version.json":
            continue
        content = p.read_text(encoding="utf-8")
        updated = re.sub("foodradar", rename, content, flags=re.I)
        if updated != content:
            p.write_text(updated, encoding="utf-8")
    for p in root.rglob("*.map"):
        if p.is_file():
            p.unlink()

def audit_public(root, commit=""):
    failures = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        # Public catalogue manifest may expose metadata inherited from internal storage.
        # Individual product/doorplate shards contain data, not deployment configuration.
        if p.name == "manifest.json.gz":
            with gzip.open(p, "rb") as f:
                data = f.read()
        elif text_asset(p):
            data = p.read_bytes()
        elif p.suffix == ".map":
            failures.append(str(p.relative_to(root)) + ": source map")
            continue
        else:
            continue
        if PRIVATE.search(data):
            failures.append(str(p.relative_to(root)) + ": internal project/storage identifier")
        if commit and re.fullmatch(r"[0-9a-f]{40}", commit, re.I) and (commit.encode() in data or commit[:12].encode() in data):
            failures.append(str(p.relative_to(root)) + ": Git revision")
        if p.suffix in {".js", ".mjs", ".css"} and re.search(rb"sourceMappingURL\s*=", data):
            failures.append(str(p.relative_to(root)) + ": source map reference")
    if failures:
        raise ValueError("Public release blocked:\n" + "\n".join(failures))
    print("Public release privacy check passed:", root, flush=True)

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--commit", default=os.environ.get("GITHUB_SHA", ""))
    args = parser.parse_args()
    audit_public(args.root, args.commit)
