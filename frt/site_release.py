"""FRT deployment guard; never write HF data or change the location/search code."""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def current():
    repo = json.loads((ROOT / "config.json").read_text())["hf_repo_id"]
    if repo.lower() != "hub-google/foodradar-tw":
        raise ValueError("Unexpected FRT dataset")
    for attempt in range(3):
        try:
            with urlopen(Request(
                "https://huggingface.co/datasets/" + repo + "/resolve/main/DB/current.json",
                headers={"Cache-Control": "no-cache"}), timeout=30) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(1 + attempt)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-report", type=Path, required=True)
    args = parser.parse_args()
    if args.source_report.is_file():
        receipt = json.loads(args.source_report.read_text())["db"]
        live = current()
        if not live or any(receipt.get(key) != live.get(key)
                           for key in ("batch", "sha256", "path", "format")):
            raise RuntimeError("Producer receipt is not the current FRT SQLite; refuse stale deployment")
    elif os.environ.get("FR_PUBLICATION_SOURCE"):
        raise FileNotFoundError("Requested producer publication receipt is missing")
    else:
        live = current()
        if live is not None:
            args.source_report.parent.mkdir(parents=True, exist_ok=True)
            args.source_report.write_text(json.dumps({"db": live}))
    subprocess.run([sys.executable, str(ROOT / "scripts/pages_release.py"),
                    "--source-report", str(args.source_report)], check=True, cwd=ROOT)


if __name__ == "__main__":
    main()
