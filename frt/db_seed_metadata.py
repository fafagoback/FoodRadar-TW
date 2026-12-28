"""Package only immutable historical metadata consumed by DB seed.

The complete historical input remains untouched for workers and legacy replay.
The seed download uses the original producer run, falling back only when an
older run has no metadata artifact.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

ARTIFACT = "fr-db-historical-metadata"
FULL_ARTIFACT = "fr-db-historical-inputs"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def package(plan, inputs, output):
    plan = json.loads(Path(plan).read_text(encoding="utf-8"))
    inputs = Path(inputs).resolve()
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    descriptors = []
    for receipt in (plan.get("direct_raw") or {}).values():
        descriptors.extend(receipt[key] for key in ("manifest", "index"))
    if plan.get("previous"):
        descriptors.append(plan["previous"]["state"]["index"])
    for item in descriptors:
        relative = Path(item.get("local", ""))
        if not relative.parts or relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Unsafe metadata path")
        if relative.parts[0] != "history":
            # Current Raw metadata is downloaded independently by the existing workflow.
            if relative.parts[0] == "current":
                continue
            raise ValueError("Unexpected metadata path: " + str(relative))
        source = (inputs / relative).resolve(strict=True)
        if not source.is_relative_to(inputs) or not source.is_file():
            raise ValueError("Unsafe metadata source")
        if digest(source) != item["sha256"] or (item.get("bytes") is not None and source.stat().st_size != item["bytes"]):
            raise ValueError("Metadata identity mismatch")
        dest = output.joinpath(*relative.parts[1:])
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    # An empty historical plan still needs a nonempty Artifact.
    (output / "prepared.json").write_bytes((inputs / "history" / "prepared.json").read_bytes())
    print("FRT_DB_SEED_METADATA_BYTES=" + str(sum(p.stat().st_size for p in output.rglob("*") if p.is_file())))


def choose(run):
    if not str(run).isdecimal():
        raise ValueError("Invalid history producer")
    names = subprocess.check_output([
        "gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{run}/artifacts?per_page=100",
        "--paginate", "--jq", ".artifacts[] | select(.expired == false) | .name",
    ], text=True).splitlines()
    if ARTIFACT in names:
        return ARTIFACT
    if FULL_ARTIFACT in names:
        return FULL_ARTIFACT
    raise ValueError("Original history artifact missing")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="action", required=True)
    make = sub.add_parser("package")
    make.add_argument("--plan", required=True)
    make.add_argument("--inputs", required=True)
    make.add_argument("--output", required=True)
    pick = sub.add_parser("choose")
    pick.add_argument("--run", required=True)
    args = p.parse_args()
    if args.action == "package":
        package(args.plan, args.inputs, args.output)
    else:
        name = choose(args.run)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"name={name}\n")
