"""Build the production FRT SQLite using the shared FR Gemini encoder."""
import argparse
import hashlib
import json
import sys
from pathlib import Path

import zstandard as zstd

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from build_relational_db import load_checkpoint
from compact_web_v2 import _compact_from_source
from compact_web_adapter import load_partitioned_source


def build_serving_db(collection, output):
    output = Path(output)
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite {output}")
    source, store_rows = load_partitioned_source(collection)
    encoder = zstd.ZstdCompressor(level=22, write_content_size=True)
    return _compact_from_source(output, source, encoder, store_full_rows=store_rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    state, _ = load_checkpoint(args.checkpoint)
    try:
        report = build_serving_db(state, args.output)
    finally:
        state.close()
    with args.output.open("rb") as file:
        report["sha256"] = hashlib.file_digest(file, "sha256").hexdigest()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("FR_SINGLE_DB_COMPACTION=" + json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
