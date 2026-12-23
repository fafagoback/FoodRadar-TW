"""01/DB16: build static geo-grid shards directly from verified worker State (zero Supabase / zero SQL spool)."""
import time
import argparse, json, os, re, shutil, subprocess, sys, tempfile
from datetime import datetime
from pathlib import Path
from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "src/fr_db"), str(ROOT / "scripts"), str(ROOT / "frt/cf-static")]
from direct_state import StateCollection
from state_pack import read_index
from price_retention import retention_cutoff
from native import build_native
from validate_delivery import verified_delivery
from build_shards import build_from_native

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
REPO = CFG["hf_repo_id"]


def _run(*args, cwd=None, timeout=600, retries=1):
    for attempt in range(retries):
        try:
            subprocess.run(args, cwd=cwd, check=True, timeout=timeout)
            return
        except (subprocess.SubprocessError, OSError):
            if attempt + 1 >= retries:
                raise
            time.sleep(3 * (attempt + 1))


def run_projection(native_dir: Path, proj_dir: Path) -> None:
    sha = CFG["fr_reader_sha"]
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ValueError("Unpinned FR reader SHA")
    proj_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="frt-proj-core-") as tmp:
        core = Path(tmp) / "core"
        _run("git", "init", "-q", str(core), timeout=60)
        _run("git", "-C", str(core), "fetch", "-q", "--depth=1", "https://github.com/fafagoback/FoodRadar.git", sha, timeout=180, retries=3)
        _run("git", "-C", str(core), "checkout", "-q", "--detach", "FETCH_HEAD", timeout=60)
        if subprocess.check_output(["git", "-C", str(core), "rev-parse", "HEAD"], text=True, timeout=30).strip() != sha:
            raise ValueError("FR reader SHA mismatch")
        (core / "package.json").write_text('{"type":"module","private":true}', encoding="utf-8")
        _run(shutil.which("npm") or "npm", "install", "--no-save", "--ignore-scripts", "fzstd@0.1.1", "@msgpack/msgpack@3.1.3", cwd=core, timeout=180, retries=3)
        (core / "web/vendor").mkdir(exist_ok=True)
        (core / "web/vendor/catalog-codecs.mjs").write_text(
            'export {decompress} from "fzstd"; export {decode} from "@msgpack/msgpack";\n',
            encoding="utf-8",
        )
        _run(
            "node", "--max-old-space-size=4096",
            str(ROOT / "frt/sql-serving/project.mjs"),
            str(native_dir), str(core), str(proj_dir), "--static-only",
            timeout=1800,
        )


def release(verified: Path, plan: dict, directory: Path, shards_out: Path) -> None:
    if not verified.is_dir():
        raise FileNotFoundError(verified)
    if directory.exists() and any(directory.iterdir()):
        raise ValueError("Release directory already used")
    if not re.fullmatch(r"[a-f0-9]{40}", CFG.get("fr_reader_sha", "")):
        raise ValueError("Unpinned FR reader SHA")
    roster = verified_delivery(plan)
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
        from state_recovery import latest_history, history_identity, canonical_receipt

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

        with tempfile.TemporaryDirectory(prefix="frt-static-build-") as tmp:
            tmp_path = Path(tmp)
            native_dir = tmp_path / "native"
            proj_dir = tmp_path / "projection"
            start = time.monotonic()
            report = build_native(state, native_dir, roster, static=True,
                                  direct_static=os.getenv("FRT_LEGACY_STATIC_CODEC") != "1")
            native_end = time.monotonic()
            del roster
            print("FRT_NATIVE_BUILD_COMPLETE", report["counts"]["stores"], report["counts"]["searchable_links"], flush=True)
            if report["batch"] != plan["batch_id"] or report["counts"]["stores"] != expected_stores:
                raise ValueError("Native inventory mismatch")
            state.close()
            state = None

            run_projection(native_dir, proj_dir)
            projection_end = time.monotonic()
            summary = build_from_native(native_dir, proj_dir, shards_out)
            timing = {"native": native_end-start, "projection": projection_end-native_end,
                      "shards": time.monotonic()-projection_end}
            print("FRT_STATIC_SECONDS=" + json.dumps(timing), flush=True)
            if os.getenv("GITHUB_STEP_SUMMARY"):
                with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as out:
                    print("DB16 各階段耗時（秒）", {k:round(v,2) for k,v in timing.items()}, file=out)

        batch = draft["batch_id"]
        sha = summary["sha256"]
        gen = summary["generation"]
        entries = draft["state"]
        meta = {
            "format": "cf-static-shards-v1",
            "backend": "cf-static",
            "batch": batch,
            "sha256": sha,
            "generation": gen,
            "size": summary["total_bytes"],
            "source_bytes": summary["source_bytes"],
            "counts": report["counts"],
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
        (directory / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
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
    a = p.parse_args()
    release(a.verified_dir, json.loads(a.plan.read_text(encoding="utf-8")), a.output, a.shards_out)
