"""03: protect active State and live static-shard generation; remove expired HF Raw and obsolete files."""
import argparse, json, os, re, sys, time, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from huggingface_hub import HfApi, CommitOperationDelete, hf_hub_download
from huggingface_hub.hf_api import RepoFile

ROOT = Path(__file__).resolve().parents[2]
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
REPO = CFG["hf_repo_id"]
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


DATA_SITE_BASE = "https://discount-data.monsterport.com/"


def require_reader(meta):
    latest = get(DATA_SITE_BASE + "data/latest.json?cleanup=" + str(time.time_ns()))
    if not latest.get("batch") or latest["batch"] > meta["batch"]:
        raise ValueError("Data site batch invalid: " + DATA_SITE_BASE)
    if latest.get("generation") != meta["generation"] or latest.get("sha256") != meta["sha256"]:
        raise ValueError("Live static shards and HF State differ: " + DATA_SITE_BASE)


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


def selection(paths, state, now=None, computed=None, *, include_legacy_db=False):
    protected = protected_state_paths(paths, state, computed)
    batch = state["batch_id"]
    tz = timezone(timedelta(hours=8))
    ref_now = now or datetime.now(tz)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=tz)
    cutoff = ref_now - timedelta(days=CFG["hf_raw_archive_retention_days"])
    recovery_cutoff = ref_now - timedelta(days=7)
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
        if m and m[1] <= batch and datetime.strptime(m[1], "%Y%m%d%H%M%S").replace(tzinfo=tz) < cutoff:
            targets.add(p)
        m = re.fullmatch(r"Stage/db/\d+/(\d{14})/.+", p)
        if m and m[1] <= batch:
            targets.add(p)
    if targets & (protected | {STATE}):
        raise ValueError("Protected data selected")
    return sorted(targets)


def cleanup(apply=False, db_only=False):
    api = HfApi(token=os.environ["HF_TOKEN"])

    def read(rev, path=STATE):
        if path == COMPUTED and not api.file_exists(REPO, path, repo_type="dataset", revision=rev):
            return None
        return json.loads(Path(hf_hub_download(REPO, path, repo_type="dataset", revision=rev, token=api.token)).read_text(encoding="utf-8"))

    rev = api.repo_info(repo_id=REPO, repo_type="dataset", revision="main").sha
    state = read(rev)
    computed = read(rev, COMPUTED)
    if state.get("db", {}).get("backend") != "cf-static":
        raise ValueError("State not ready for cf-static cleanup")
    tree = [
        x for x in api.list_repo_tree(REPO, repo_type="dataset", revision=rev, recursive=True)
        if isinstance(x, RepoFile) and getattr(x, "path", "")
    ]
    sizes = {getattr(x, "path", ""): int(getattr(x, "size", 0) or 0) for x in tree}
    paths = set(sizes)
    protected = protected_state_paths(paths, state, computed)
    targets = selection(paths, state, computed=computed, include_legacy_db=db_only)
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
        json.dumps({"apply": apply, "targets": len(targets), "obsolete_hf_db_files": legacy}),
        flush=True,
    )
    print(f"【HF 清理盤點】預計清理 {len(targets):,} 個檔案，約 {retired_bytes / 1048576:,.2f} MiB；保護現行資料與歷史保留範圍。", flush=True)
    if not apply:
        print("僅預覽，沒有刪除任何資料。", flush=True)
        return
    if not targets:
        print("FRT_HF_CLEANUP_DONE", True, flush=True)
        print("【HF 清理成果】無過期或需清理檔案；現行資料維持受保護。", flush=True)
        return
    sys.path.insert(0, str(ROOT / "scripts"))
    from cleanup_artifacts import active_crawl, active_deploy

    for offset in range(0, len(targets), 100):
        rev = api.repo_info(repo_id=REPO, repo_type="dataset", revision="main").sha
        if read(rev) != state or read(rev, COMPUTED) != computed or active_deploy() or (not db_only and active_crawl()):
            raise ValueError("Concurrent release; retain files")
        require_reader(state["db"])
        api.create_commit(
            REPO,
            repo_type="dataset",
            revision="main",
            parent_commit=rev,
            operations=[CommitOperationDelete(path_in_repo=p) for p in targets[offset : offset + 100]],
            commit_message="FRT verified static-shard cleanup: retire expired Raw, State, and legacy DB files",
        )
    rev = api.repo_info(repo_id=REPO, repo_type="dataset", revision="main").sha
    remaining = set(api.list_repo_files(REPO, repo_type="dataset", revision=rev))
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


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--apply", action="store_true")
    p.add_argument("--db-only", action="store_true")
    a = p.parse_args()
    cleanup(a.apply, a.db_only)
