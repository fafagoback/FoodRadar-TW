"""Durable HF State checkpoint helpers (zero Supabase)."""
import io, json, re
from pathlib import Path
from huggingface_hub import CommitOperationAdd, CommitOperationDelete, hf_hub_download

ROOT = Path(__file__).resolve().parents[2]
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
STATE = "State/current/receipt.json"
COMPUTED = "State/computed/receipt.json"
PENDING = "State/pending/sql-receipt.json"


def head(api, repo):
    return api.repo_info(repo_id=repo, repo_type="dataset", revision="main").sha


def read(api, repo, path, rev):
    if not api.file_exists(repo, path, repo_type="dataset", revision=rev):
        return None
    return json.loads(Path(hf_hub_download(repo, path, repo_type="dataset", revision=rev, token=api.token)).read_text(encoding="utf-8"))


def write(api, repo, path, value, rev, clear_pending=False):
    operations = [
        CommitOperationAdd(
            path_in_repo=path,
            path_or_fileobj=io.BytesIO(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")),
        )
    ]
    if clear_pending:
        operations.append(CommitOperationDelete(path_in_repo=PENDING))
    api.create_commit(
        repo,
        repo_type="dataset",
        revision="main",
        parent_commit=rev,
        operations=operations,
        commit_message="FRT state checkpoint: " + path,
    )


def canonical_receipt(receipt):
    """Compare persisted JSON rather than Python tuple/list types."""
    return json.loads(json.dumps(receipt, ensure_ascii=False, allow_nan=False))


def history_identity(receipt):
    if receipt is None:
        return None
    return (receipt["batch_id"], *(receipt["state"][k]["sha256"] for k in ("pack", "index")))


def validate_history(api, repo, receipt, rev):
    if (
        receipt.get("format") != "frt-incremental-state-v1"
        or not re.fullmatch(r"\d{14}", str(receipt.get("batch_id", "")))
        or not isinstance(receipt.get("batches"), list)
        or set(receipt.get("state", {})) != {"pack", "index"}
    ):
        raise ValueError("Invalid historical State receipt")
    for item in receipt["state"].values():
        path = item.get("path", "")
        if (
            not path.startswith("State/versions/" + receipt["batch_id"] + "/")
            or not re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256", "")))
            or not isinstance(item.get("bytes"), int)
            or item["bytes"] <= 0
            or not api.file_exists(repo, path, repo_type="dataset", revision=rev)
        ):
            raise ValueError("Missing or invalid historical State file: " + path)
    return receipt


def latest_history(api, repo, rev=None):
    """Latest verified history across State/computed and State/current."""
    rev = rev or head(api, repo)
    computed = read(api, repo, COMPUTED, rev)
    published = read(api, repo, STATE, rev)
    if computed is not None:
        validate_history(api, repo, computed, rev)
    if published is not None:
        validate_history(api, repo, published, rev)
    if computed is None:
        return published
    if published is None:
        return computed
    if computed["batch_id"] == published["batch_id"]:
        if history_identity(computed) != history_identity(published):
            raise ValueError("Computed and published State differ for the same batch")
        return computed
    return max((computed, published), key=lambda r: r["batch_id"])


def commit_computed(api, repo, receipt, expected_previous=None, allow_older=False):
    """Commit verified HF historical State checkpoint."""
    receipt = canonical_receipt({k: v for k, v in receipt.items() if k != "db"})
    for attempt in range(3):
        rev = head(api, repo)
        validate_history(api, repo, receipt, rev)
        current = latest_history(api, repo, rev)
        if current is not None:
            if current["batch_id"] > receipt["batch_id"]:
                if allow_older:
                    return current
                raise ValueError("Computed State rollback")
            if current["batch_id"] == receipt["batch_id"]:
                if history_identity(current) != history_identity(receipt):
                    raise ValueError("Same-batch State checksum mismatch")
                return current
            if history_identity(current) != history_identity(expected_previous):
                raise ValueError("Historical State advanced since DB plan; replan without losing history")
        elif expected_previous and not expected_previous.get("legacy_migrated"):
            raise ValueError("Historical State baseline disappeared")
        try:
            write(api, repo, COMPUTED, receipt, rev)
        except Exception:
            if attempt == 2 or head(api, repo) == rev:
                raise
            continue
        saved = read(api, repo, COMPUTED, head(api, repo))
        if saved != receipt:
            raise ValueError("Computed State pointer verification failed")
        print("FRT_COMPUTED_STATE_COMMITTED=" + receipt["batch_id"], flush=True)
        return saved
    raise RuntimeError("Unable to commit computed State")


def matches(state, active):
    return bool(
        state
        and active
        and state.get("batch_id") == active.get("batch")
        and all(state.get("db", {}).get(k) == active.get(k) for k in ("batch", "generation", "sha256"))
    )


def recover_history_only(api, repo):
    """Return latest verified HF historical State (also adopts any legacy pending journal)."""
    rev = head(api, repo)
    current = latest_history(api, repo, rev)
    pending = read(api, repo, PENDING, rev)
    published = read(api, repo, STATE, rev)
    if not pending or pending.get("prior") != published:
        return current
    receipt = pending.get("receipt") or {}
    if current is not None and receipt.get("batch_id", "") <= current["batch_id"]:
        return current
    if not matches(receipt, receipt.get("db")):
        raise ValueError("Invalid historical recovery journal")
    return commit_computed(api, repo, receipt, published)
