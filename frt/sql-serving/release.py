"""01/DB16: build static geo-grid shards directly from verified worker State (zero V10/SQL round-trip)."""
import argparse
import json
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "src/fr_db"), str(ROOT / "frt/cf-static")]
from build_shards import build_from_state
from direct_state import StateCollection
from price_retention import retention_cutoff
from validate_delivery import verified_delivery

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
REPO = CFG["hf_repo_id"]


def release(verified: Path, plan: dict, directory: Path, shards_out: Path, delivery_cache: Path | None = None) -> None:
    if not verified.is_dir():
        raise FileNotFoundError(verified)
    if directory.exists() and any(directory.iterdir()):
        raise ValueError("Release directory already used")
    roster = verified_delivery(plan, cache_path=delivery_cache)
    directory.mkdir(parents=True, exist_ok=True)
    if shards_out.exists():
        shutil.rmtree(shards_out)
    shards_out.mkdir(parents=True, exist_ok=True)

    sd = directory / "state"
    sd.mkdir()
    for name in ("stores.pack.zst", "stores.index.json.zst"):
        os.link(verified / "state" / name, sd / name)
    state = StateCollection(verified / "state", plan)
    try:
        if (
            state.meta.get("latest_batch") != plan["batch_id"]
            or state.meta.get("price_history_cutoff") != retention_cutoff(datetime.fromisoformat(plan["retention_at"]))
        ):
            raise ValueError("Worker retention/provenance mismatch")
        expected_stores = len(state.ids())

        api = HfApi(token=os.environ["HF_TOKEN"])
        from state_recovery import canonical_receipt, history_identity, latest_history

        saved_history = verified / "history-commit.json"
        if saved_history.is_file():
            draft = json.loads(saved_history.read_text(encoding="utf-8"))
            if (
                draft["batch_id"] != plan["batch_id"]
                or history_identity(latest_history(api, REPO)) != history_identity(draft)
            ):
                raise ValueError("Historical checkpoint changed before static shard build")
        else:
            from history_checkpoint import persist
            draft = persist(verified, plan, api)

        state.close()
        state = None

        start = time.monotonic()
        summary = build_from_state(verified / "state", plan, roster, shards_out)
        elapsed = time.monotonic() - start
        del roster
        if summary["batch"] != plan["batch_id"] or summary["total_stores"] != expected_stores:
            raise ValueError("Direct shard inventory mismatch")
        timing = summary.get("timing", {"total": elapsed})
        print("FRT_STATIC_SECONDS=" + json.dumps(timing), flush=True)
        if os.getenv("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as out:
                print("DB16 各階段耗時（秒）", {k: round(v, 2) for k, v in timing.items()}, file=out)

        batch = draft["batch_id"]
        sha = summary["sha256"]
        gen = summary["generation"]
        entries = draft["state"]
        counts = {
            "stores": summary["total_stores"],
            "active_stores": summary["stores"],
            "searchable_links": summary["products"],
            "cells": summary["cells"],
        }
        meta = {
            "format": "cf-static-shards-v1",
            "backend": "cf-static",
            "batch": batch,
            "sha256": sha,
            "generation": gen,
            "size": summary["total_bytes"],
            "source_bytes": summary["source_bytes"],
            "counts": counts,
        }
        receipt = canonical_receipt({**draft, "db": meta})

        # Save release-state.json alongside the shard artifact (excluded from public web root)
        # so 02 commits HF State/current/receipt.json ONLY after both CF Pages & GH Pages are verified live.
        (shards_out / "release-state.json").write_text(
            json.dumps({"receipt": receipt, "history_prior": plan.get("previous")}, ensure_ascii=False, sort_keys=True, indent=2),
            encoding="utf-8",
        )
        shutil.copyfile(verified / "report.json", directory / "db16-report.json")
        (sd / "receipt.json").write_bytes(json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8"))
        (directory / "report.json").write_text(json.dumps({"batch": batch, "counts": counts, "timing": timing}, ensure_ascii=False, indent=2), encoding="utf-8")
        (directory / "published.json").write_text(json.dumps({"db": meta, "state": entries}, ensure_ascii=False, indent=2), encoding="utf-8")
        (directory / "static-release-report.json").write_text(
            json.dumps({
                "generation": gen,
                "batch": batch,
                "sha256": sha,
                "backend": "cf-static",
                "stores": summary["stores"],
                "products": summary["products"],
                "cells": summary["cells"],
                "cell_bytes": summary["cell_bytes"],
                "link_bytes": summary.get("link_bytes", 0),
                "hist_bytes": summary["hist_bytes"],
                "max_file_bytes": summary.get("max_file_bytes", 0),
                "total_bytes": summary["total_bytes"],
                "source_bytes": summary["source_bytes"],
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print("FRT_STATIC_RELEASE_READY=" + json.dumps(meta, ensure_ascii=False), flush=True)
        print(
            f"【靜態分片產出完成】批次 {batch}；{summary['stores']:,} 家店、{summary['products']:,} 筆商品、"
            f"{summary['cells']:,} 格，分片總計 {summary['total_bytes'] / 1048576:,.2f} MiB"
            f"（Cell {summary['cell_bytes'] / 1048576:,.2f} / Links {summary.get('link_bytes', 0) / 1048576:,.2f} / "
            f"Hist {summary['hist_bytes'] / 1048576:,.2f} / 最大單檔 {summary.get('max_file_bytes', 0) / 1048576:,.2f} MiB）。",
            flush=True,
        )
    finally:
        if state is not None:
            state.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--verified-dir", type=Path, required=True)
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--shards-out", type=Path, required=True)
    p.add_argument("--delivery-cache", type=Path, default=None)
    a = p.parse_args()
    release(a.verified_dir, json.loads(a.plan.read_text(encoding="utf-8")), a.output, a.shards_out, delivery_cache=a.delivery_cache)
