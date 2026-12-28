"""FRT terminal DB failure budget and history-only quarantine."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import zstandard as zstd
from release_policy import require_failure_budget

FALLBACK_ARTIFACT = "frt-db-history-fallback"

def terminal_counts(status, expected):
    if (type(expected) is not int or expected < 1 or not isinstance(status, dict)
            or any(k not in {"completed", "failed", "pending", "running", "retry", "local_done"}
                   or type(v) is not int or v < 0 for k, v in status.items())
            or sum(status.values()) != expected
            or any(status.get(k, 0) for k in ("pending", "running", "retry", "local_done"))
            or not status.get("completed")):
        raise ValueError("DB pool not terminal or roster inconsistent")
    failed = status.get("failed", 0)
    require_failure_budget(failed, expected)
    return status["completed"], failed

def terminal_registry(pool, plan, status):
    completed, failed = terminal_counts(status, plan["stores"])
    seen = set()
    good, bad = [], []
    for row in pool.results():
        sid = row["store_uuid"]
        if sid in seen or sid not in plan["weights"]:
            raise ValueError("Duplicate or unplanned terminal store")
        seen.add(sid)
        if row["status"] == "completed":
            good.append(row)
        elif row["status"] == "failed":
            bad.append(row)
        else:
            raise ValueError("Nonterminal store in DB registry")
    if seen != set(plan["weights"]) or (len(good), len(bad)) != (completed, failed):
        raise ValueError("Terminal registry count/identity mismatch")
    return good, bad

def quarantine_record(sid, plan, indices, prior_shop):
    # All selected observations for this failed DB task are unknown, including
    # census absence. Never fabricate a price, closure or missing streak.
    from db_store_result import compute_store
    previous = plan.get("previous") or {}
    batches = plan["selected_batches"]
    result = compute_store(
        sid, [(batch, None, True) for batch in batches],
        prior_shop=prior_shop, prior_metadata=previous.get("metadata"),
        prior_batches=previous.get("batches", ()),
        retention_at=datetime.fromisoformat(plan["retention_at"]))
    for batch in batches:
        if sid in indices[batch]:
            result["counts"][batch].update(_task=1, _observed=0, _excluded=1,
                                          _valid=0, _menu=0, _banner=0)
    return result

def download_fallback_inputs(plan):
    # Download only metadata/index and previous State, never recrawl or fetch
    # current HTTP body frames. All inputs are subsequently checked against
    # the original seeded plan hashes.
    from dynamic_input import INPUT_ROOT
    origin = plan["source_run_id"]
    def download(name, folder, runs, pattern=False):
        import sys
        scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import artifact_vault
        target = INPUT_ROOT / folder
        target.mkdir(parents=True, exist_ok=True)
        candidates = []
        for r in (runs if isinstance(runs, (list, tuple)) else (runs,)):
            s = str(r or "").strip()
            if s and s not in candidates:
                candidates.append(s)
        last_err = None
        for run in candidates:
            for attempt in range(3):
                try:
                    artifact_vault.download_and_unpack(
                        run, name, target,
                        repo=os.environ["GITHUB_REPOSITORY"],
                        pattern=pattern, merge_multiple=False, timeout=900,
                    )
                    return
                except (subprocess.SubprocessError, OSError) as exc:
                    last_err = exc
                    if attempt < 2:
                        import time
                        time.sleep(5 * (attempt + 1))
        if last_err is not None:
            raise last_err
    descriptors = [item for receipt in plan["staged"].values()
                   for key, item in receipt.items()
                   if key in ("index", "manifest") and isinstance(item, dict)]
    if plan.get("previous"):
        descriptors.extend(plan["previous"]["state"][key] for key in ("pack", "index"))
    prefixes = {str(item.get("local", "")).split("/")[0] for item in descriptors}
    history_run = os.getenv("FRT_FALLBACK_HISTORY_RUN")
    raw_run = os.getenv("FRT_FALLBACK_RAW_RUN")
    if "history" in prefixes:
        download("fr-db-historical-inputs", "history", (history_run, origin))
    if "current" in prefixes:
        download("fr-current-raw-metadata", "current", (raw_run, origin))
    if "legacy" in prefixes:
        download("frt-hf-index-*", "legacy", (history_run, origin), pattern=True)

def build_fallback(directory, plan, failed):
    from contextlib import nullcontext
    from dynamic_input import load_inputs, local_file
    from state_pack import encode_shop, load_shop
    download_fallback_inputs(plan)
    indices, old = load_inputs(plan)
    previous = plan.get("previous")
    pack = local_file(previous["state"]["pack"]) if previous else None
    path = directory / FALLBACK_ARTIFACT
    path.mkdir()
    proof = {}
    with (path/"state.frames.zst").open("wb") as frames, (path/"stores.jsonl.zst").open("wb") as out, (
        pack.open("rb") if pack is not None else nullcontext(None)
    ) as pack_fp:
        with zstd.ZstdCompressor(level=3).stream_writer(out, closefd=False) as records:
            def read(offset, size):
                pack_fp.seek(offset)
                return pack_fp.read(size)
            for row in sorted(failed, key=lambda row: row["store_uuid"]):
                sid = row["store_uuid"]
                print("FRT_DB_QUARANTINE="+json.dumps({"store_uuid":sid,"reason":(row.get("result") or {}).get("reason","unknown")},ensure_ascii=False),flush=True)
                prior = load_shop(sid, old, read) if old is not None else None
                result = quarantine_record(sid, plan, indices, prior)
                shop = result.pop("shop")
                result["frame"] = None
                if shop is not None:
                    raw, frame = encode_shop(sid, shop)
                    result["frame"] = [frames.tell(), len(frame), hashlib.sha256(raw).hexdigest(),
                                       hashlib.sha256(frame).hexdigest()]
                    frames.write(frame)
                line = (json.dumps(result, ensure_ascii=False, separators=(",", ":"))+"\n").encode()
                records.write(line)
                proof[sid] = hashlib.sha256(line).hexdigest()
    return proof
