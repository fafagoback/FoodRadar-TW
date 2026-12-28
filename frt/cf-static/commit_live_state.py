"""Commit HF State/current/receipt.json only after live static shards are verified on CF Pages & GitHub Pages."""
import argparse, json, os, sys
from pathlib import Path
from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "frt/sql-serving"))
from state_recovery import CFG, STATE, PENDING, head, write, canonical_receipt, commit_computed, read, history_identity, validate_history, latest_history


def commit_live(state_file: Path, latest_file: Path, *, check_only=False) -> dict:
    payload = json.loads(state_file.read_text(encoding="utf-8"))
    latest = json.loads(latest_file.read_text(encoding="utf-8"))
    receipt = canonical_receipt(payload["receipt"])
    db = receipt.get("db") or {}
    if (
        db.get("backend") != "cf-static"
        or db.get("generation") != latest.get("generation")
        or db.get("sha256") != latest.get("sha256")
        or db.get("batch") != latest.get("batch")
    ):
        raise ValueError("Live static shards do not match release state receipt")

    api = HfApi(token=os.environ["HF_TOKEN"])
    repo = CFG["hf_repo_id"]
    rev = head(api, repo)
    current = read(api, repo, STATE, rev)
    if current and (current["batch_id"] > receipt["batch_id"] or (
            current["batch_id"] == receipt["batch_id"] and history_identity(current) != history_identity(receipt))):
        raise ValueError("Refusing stale or conflicting static deployment")
    history_receipt = canonical_receipt({k: v for k, v in receipt.items() if k != "db"})
    validate_history(api, repo, history_receipt, rev)
    latest_hist = latest_history(api, repo, rev)
    expected_previous = payload.get("history_prior")
    if latest_hist is not None:
        if latest_hist["batch_id"] == history_receipt["batch_id"] and history_identity(latest_hist) != history_identity(history_receipt):
            raise ValueError("Same-batch computed State checksum mismatch")
        if latest_hist["batch_id"] < history_receipt["batch_id"] and history_identity(latest_hist) != history_identity(expected_previous):
            raise ValueError("Historical State advanced since DB plan; refusing out-of-order deploy")
    if check_only:
        return receipt
    commit_computed(api, repo, receipt, expected_previous, allow_older=True)
    for attempt in range(4):
        rev = head(api, repo)
        current = read(api, repo, STATE, rev)
        if current and (current["batch_id"] > receipt["batch_id"] or (
                current["batch_id"] == receipt["batch_id"] and history_identity(current) != history_identity(receipt))):
            raise ValueError("Refusing stale or conflicting static deployment")
        try:
            import hf_storage
            write(
                api,
                repo,
                STATE,
                receipt,
                rev,
                clear_pending=hf_storage.file_exists(api, PENDING, rev=rev, repo_override=repo),
            )
        except Exception:
            if attempt == 3 or head(api, repo) == rev:
                raise
            continue
        saved = read(api, repo, STATE, head(api, repo))
        if saved != receipt:
            raise ValueError("Live State/current pointer verification failed")
        break
    print("FRT_LIVE_STATE_COMMITTED=" + json.dumps({"batch": db["batch"], "generation": db["generation"]}, ensure_ascii=False), flush=True)
    return receipt


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--state", type=Path, required=True)
    p.add_argument("--latest", type=Path, required=True)
    p.add_argument("--check-only",action="store_true")
    a = p.parse_args()
    commit_live(a.state, a.latest, check_only=a.check_only)


if __name__ == "__main__":
    main()
