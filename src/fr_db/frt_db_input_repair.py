"""FRT worker-only recovery of a damaged GitHub Artifact input.

The seeded plan is authoritative; replacement bytes must match its digest.
No HF/SB/CF fallback and no mutation of the plan.
"""
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import time


def artifact_source(relative, env):
    p = PurePosixPath(relative)
    if p.is_absolute() or '..' in p.parts or len(p.parts) < 2:
        raise ValueError("Invalid DB input path")
    group, *rest = p.parts
    if group == "history":
        run, name = env.get("FRT_DB_REPAIR_HISTORY_RUN"), "fr-db-historical-inputs"
    elif group == "current":
        run = env.get("FRT_DB_REPAIR_RAW_RUN")
        name = "fr-current-raw" if rest == ["capture.frames.zst"] else "fr-current-raw-metadata"
    elif group == "legacy" and len(rest) >= 2 and re.fullmatch(r"frt-hf-index-[A-Za-z0-9_.-]+", rest[0]):
        run, name = env.get("GITHUB_RUN_ID"), rest.pop(0)
    else:
        raise ValueError("Unknown DB input Artifact group")
    if not re.fullmatch(r"[0-9]+", str(run or "")):
        raise ValueError("Missing original DB input Run ID")
    return str(run), name, Path(*rest)


def verified(path, item):
    if not path.is_file():
        return False
    if item.get("bytes") is not None and path.stat().st_size != item["bytes"]:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == item["sha256"]


def repair_input(root, item, *, env=None, download=None, sleep=time.sleep):
    env = os.environ if env is None else env
    root = Path(root).resolve()
    target = (root / item["local"]).resolve()
    if not target.is_relative_to(root) or not re.fullmatch(r"[a-f0-9]{64}", str(item.get("sha256", ""))):
        raise ValueError("Invalid DB input repair descriptor")
    run, name, relative = artifact_source(item["local"], env)
    repo = env.get("GITHUB_REPOSITORY", "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("Missing repository for DB input recovery")
    if download is None:
        def download(run, name, directory):
            import sys
            scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
            if scripts_dir not in sys.path:
                sys.path.insert(0, scripts_dir)
            import artifact_vault
            artifact_vault.download_and_unpack(run, name, directory, repo=repo, timeout=900)
    for attempt in range(1, 3):
        print(f"FRT_DB_INPUT_REPAIR attempt={attempt} artifact={name} path={item['local']}", flush=True)
        try:
            with tempfile.TemporaryDirectory(prefix=".frt-db-repair-", dir=root) as tmp:
                folder = Path(tmp)
                download(run, name, folder)
                candidate = (folder / relative).resolve()
                if not candidate.is_relative_to(folder.resolve()) or not verified(candidate, item):
                    raise ValueError("Re-downloaded DB input failed size/SHA256 verification")
                target.parent.mkdir(parents=True, exist_ok=True)
                candidate.replace(target)
                print(f"FRT_DB_INPUT_REPAIRED path={item['local']}", flush=True)
                return target
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"FRT_DB_INPUT_REPAIR_FAILED attempt={attempt} error={type(error).__name__}: {str(error)[:200]}", flush=True)
            if attempt == 2:
                raise RuntimeError("DB input remains invalid after two downloads: " + item["local"]) from error
            sleep(3)
