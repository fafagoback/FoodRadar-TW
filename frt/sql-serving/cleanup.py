"""03: protect active State and live static-shard generation; remove expired HF Raw and obsolete files."""
import argparse, json, os, re, sys, time, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from huggingface_hub import HfApi, CommitOperationDelete, hf_hub_download
from huggingface_hub.hf_api import RepoFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
import hf_storage
CFG = hf_storage.load_storage_config(ROOT)
REPO = CFG.get("hf_repo_id", "")
RETENTION_DAYS = int(CFG.get("hf_raw_retention_days", 60))
STATE = "State/current/receipt.json"
PENDING = "State/pending/sql-receipt.json"
COMPUTED = "State/computed/receipt.json"


def get(url):
    req = urllib.request.Request(url, headers={"Cache-Control": "no-store", "User-Agent": "FRT-Cleanup/1.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"{url} HTTP {resp.status}")
                value = json.loads(resp.read().decode("utf-8"))
                print("FRT_CLEANUP_READER_OK", url.split("?")[0], flush=True)
                return value
        except Exception as exc:
            print("FRT_CLEANUP_READER_RETRY", str(exc)[:250], flush=True)
            if attempt < 2:
                time.sleep(2)
    raise RuntimeError("Cannot verify live reader: " + url.split("?")[0])


def _data_site_base():
    base = str(os.environ.get("FRT_DATA_ORIGIN") or os.environ.get("FRT_DATA_BASE") or "").strip().rstrip("/")
    if not base:
        raise ValueError("Missing FRT_DATA_ORIGIN secret")
    return base + "/"


def require_reader(meta):
    data_base = _data_site_base()
    latest = get(data_base + "data/latest.json?cleanup=" + str(time.time_ns()))
    if not latest.get("batch") or latest["batch"] > meta["batch"]:
        raise ValueError("Data site batch invalid: " + data_base)
    if latest.get("generation") != meta["generation"] or latest.get("sha256") != meta["sha256"]:
        raise ValueError("Live static shards and HF State differ: " + data_base)


def protected_state_paths(paths, state, computed=None):
    if state.get("format") != "frt-incremental-state-v1" or state.get("retention_days") != RETENTION_DAYS or state.get("db", {}).get("backend") != "cf-static":
        raise ValueError("State not ready")
    protected = {STATE, *[v["path"] for v in state["state"].values()]}
    if computed is not None:
        if (
            computed.get("format") != "frt-incremental-state-v1"
            or computed.get("retention_days") != RETENTION_DAYS
            or set(computed.get("state", {})) != {"pack", "index"}
        ):
            raise ValueError("Invalid computed State; retain files")
        protected.add(COMPUTED)
        for entry in computed["state"].values():
            path = entry.get("path", "")
            if not path.startswith("State/versions/" + computed["batch_id"] + "/"):
                raise ValueError("Invalid computed State path")
            protected.add(path)
    elif COMPUTED in paths:
        raise ValueError("Computed State must be inspected before cleanup")
    if not protected.issubset(paths):
        raise ValueError("Active State missing")
    return protected


def selection(paths, state, now=None, computed=None, *, include_legacy_db=False, archived_batches=None, retention_days=None):
    protected = protected_state_paths(paths, state, computed)
    batch = state["batch_id"]
    tz = timezone(timedelta(hours=8))
    ref_now = now or datetime.now(tz)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=tz)
    effective_retention = int(CFG.get("hf_raw_archive_retention_days", 0) if retention_days is None else retention_days)
    cutoff = (ref_now - timedelta(days=effective_retention)) if effective_retention > 0 else None
    recovery_cutoff = ref_now - timedelta(days=7)
    verified_archived = set(archived_batches or ())
    proven_batches = {
        str(item[0]) if isinstance(item, (list, tuple)) and item else (str(item.get("batch_id") or "") if isinstance(item, dict) else str(item))
        for item in (state.get("batches") or ())
    } - {""}
    targets = set()
    for p in paths:
        if p.startswith("DB/"):
            if include_legacy_db:
                targets.add(p)
            continue
        if p == PENDING:
            targets.add(p)
            continue
        if p.startswith("State/versions/") and p not in protected:
            m = re.fullmatch(r"State/versions/(\d{14})/.+", p)
            if m and m[1] > batch and datetime.strptime(m[1], "%Y%m%d%H%M%S").replace(tzinfo=tz) >= recovery_cutoff:
                continue
            targets.add(p)
            continue
        if p.startswith("State/current/") and p != STATE:
            targets.add(p)
            continue
        m = re.fullmatch(r"Raw/(\d{14})/.+", p)
        if m and m[1] <= batch:
            expired_by_age = (cutoff is not None) and (datetime.strptime(m[1], "%Y%m%d%H%M%S").replace(tzinfo=tz) < cutoff)
            archived_and_proven = (m[1] in verified_archived) and (not proven_batches or m[1] in proven_batches)
            if expired_by_age or archived_and_proven:
                targets.add(p)
        m = re.fullmatch(r"Stage/db/\d+/(\d{14})/.+", p)
        if m and m[1] <= batch:
            targets.add(p)
    if targets & (protected | {STATE}):
        raise ValueError("Protected data selected")
    return sorted(targets)


def _load_verified_bucket_batches(api):
    if not CFG.get("hf_archive_bucket_enabled"):
        return set()
    bucket_id = CFG.get("hf_archive_bucket_id")
    if not bucket_id:
        return set()
    sys.path.insert(0, str(ROOT / "src"))
    from hf_bucket_archive import read_bucket_ledger, verified_archived_batches
    try:
        ledger = read_bucket_ledger(api, bucket_id)
        return verified_archived_batches(ledger)
    except Exception as exc:
        print(f"::warning::無法讀取 Bucket 封存總帳，本次保留 Dataset Raw：{str(exc)[:200]}", flush=True)
        return set()


def cleanup(apply=False, db_only=False, squash_history=False):
    sys.path.insert(0, str(ROOT / "src"))
    import hf_storage

    api = HfApi(token=os.environ["HF_TOKEN"])
    bucket_mode = hf_storage.is_bucket_backend(CFG)

    def read(rev, path=STATE):
        return hf_storage.read_json(api, path, rev=rev, cfg=CFG, repo_override=REPO)

    rev = hf_storage.head_rev(api, cfg=CFG, repo_override=REPO)
    state = read(rev)
    computed = read(rev, COMPUTED)
    if not state or state.get("db", {}).get("backend") != "cf-static":
        raise ValueError("State not ready for cf-static cleanup")
    sizes = hf_storage.list_tree_sizes(api, cfg=CFG, rev=rev, repo_override=REPO)
    paths = set(sizes)
    protected = protected_state_paths(paths, state, computed)
    archived_batches = set() if db_only else _load_verified_bucket_batches(api)
    targets = selection(paths, state, computed=computed, include_legacy_db=db_only, archived_batches=archived_batches)
    legacy = sum(p.startswith("DB/") for p in paths)
    if legacy and not db_only:
        print(f"::warning::發現 {legacy} 個退役 HF DB 檔案，請使用 03 db_only 維護入口。", flush=True)
    if db_only:
        targets = [p for p in targets if p.startswith("DB/")]
    require_reader(state["db"])
    target_set = set(targets)
    retired_bytes = sum(sizes.get(p, 0) for p in target_set)
    print("FRT_HF_RETIRED_BYTES", retired_bytes, flush=True)
    print(
        "FRT_STATIC_HF_CLEANUP",
        json.dumps({"apply": apply, "targets": len(targets), "obsolete_hf_db_files": legacy, "squash_history": squash_history, "backend": "bucket" if bucket_mode else "dataset"}),
        flush=True,
    )
    print(f"【HF 清理盤點】預計清理 {len(targets):,} 個檔案，約 {retired_bytes / 1048576:,.2f} MiB；保護現行資料與歷史保留範圍。", flush=True)
    if not apply:
        print("僅預覽，沒有刪除任何資料。", flush=True)
        return
    sys.path.insert(0, str(ROOT / "scripts"))
    from cleanup_artifacts import active_crawl, active_deploy

    if not targets:
        remaining = set(paths)
        print("FRT_HF_CLEANUP_DONE", True, flush=True)
        print("【HF 清理成果】無過期或需清理檔案；現行資料維持受保護。", flush=True)
    else:
        chunk_size = 500 if bucket_mode else 100
        for offset in range(0, len(targets), chunk_size):
            rev = hf_storage.head_rev(api, cfg=CFG, repo_override=REPO)
            if read(rev) != state or read(rev, COMPUTED) != computed or active_deploy() or (not db_only and active_crawl()):
                raise ValueError("Concurrent release; retain files")
            require_reader(state["db"])
            hf_storage.delete_files(
                api,
                targets[offset : offset + chunk_size],
                commit_message="FRT verified static-shard cleanup: retire expired Raw, State, and legacy DB files",
                parent_commit=rev,
                cfg=CFG,
                repo_override=REPO,
            )
        rev = hf_storage.head_rev(api, cfg=CFG, repo_override=REPO)
        remaining = set(hf_storage.list_files(api, rev=rev, cfg=CFG, repo_override=REPO))
        if read(rev) != state or read(rev, COMPUTED) != computed or any(p in remaining for p in target_set) or not protected.issubset(remaining):
            raise ValueError("Cleanup inventory mismatch")
        if not db_only and remaining != paths - target_set:
            raise ValueError("Concurrent inventory change")
        if db_only and any(not p.startswith("DB/") for p in target_set):
            raise ValueError("Unexpected deletion target")
        require_reader(state["db"])
        if db_only and any(p.startswith("DB/") for p in remaining):
            raise ValueError("Obsolete HF DB still exists")
        print("FRT_HF_CLEANUP_DONE", True, flush=True)
        print(f"【HF 清理成果】已確認移除 {len(targets):,} 個檔案，原檔大小約 {retired_bytes / 1048576:,.2f} MiB；現行資料仍受保護。", flush=True)

    if squash_history and not db_only and not bucket_mode:
        refs = api.list_repo_refs(REPO, repo_type="dataset", include_pull_requests=True)
        extra = [r.ref for r in refs.branches if r.name != "main"] + [r.ref for r in refs.tags]
        extra += [r.ref for r in (getattr(refs, "pull_requests", None) or [])]
        commits = api.list_repo_commits(REPO, repo_type="dataset", revision="main")
        if extra or active_crawl() or active_deploy():
            print(f"FRT_HF_HISTORY_SQUASH_DEFERRED extra_refs={extra}", flush=True)
        elif len(commits) > 1:
            if api.repo_info(repo_id=REPO, repo_type="dataset", revision="main").sha != rev:
                raise RuntimeError("HF main changed; refusing history rewrite")
            require_reader(state["db"])
            api.super_squash_history(
                REPO,
                branch="main",
                repo_type="dataset",
                commit_message="FRT verified history squash: reclaim archived Raw and replaced commits",
            )
            new_rev = api.repo_info(repo_id=REPO, repo_type="dataset", revision="main").sha
            new_files = set(api.list_repo_files(REPO, repo_type="dataset", revision=new_rev))
            new_commits = api.list_repo_commits(REPO, repo_type="dataset", revision="main")
            if new_files != remaining or read(new_rev) != state or read(new_rev, COMPUTED) != computed or len(new_commits) != 1:
                raise RuntimeError("HF history squash failed inventory or pointer verification")
            print(f"FRT_HF_HISTORY_SQUASHED old_commits={len(commits)} new_commits={len(new_commits)} files={len(new_files)}", flush=True)
            print(f"【HF 歷史壓平完成】已將 {len(commits)} 筆 Git 歷史壓縮為 1 筆，保留全部 {len(new_files)} 個現行檔案。", flush=True)
        else:
            print("FRT_HF_HISTORY_ALREADY_SQUASHED commits=1", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--apply", action="store_true")
    p.add_argument("--db-only", action="store_true")
    p.add_argument("--squash-history", action="store_true")
    a = p.parse_args()
    cleanup(a.apply, a.db_only, a.squash_history)
