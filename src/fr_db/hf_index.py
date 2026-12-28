"""Index one immutable HF Raw batch once for independent, range-addressed store tasks.

Staging contains derived temporary evidence; Raw remains immutable. 15 DB
workers never download the original nationwide archive or full staging pack.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote

import requests
import zstandard as zstd
from huggingface_hub import HfApi, hf_hub_download

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from raw_store_input import route_archive

ROOT = Path(__file__).resolve().parents[2]
CHUNK = 1024 * 1024
BATCH = re.compile(r"\d{14}$")
RUN_ID = re.compile(r"\d+$")


def digest(path):
    hash_value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(CHUNK), b""):
            hash_value.update(block)
    return hash_value.hexdigest()


def make_index(raw_source, manifest, frames, index_file):
    """Verify every Raw byte and response; emit per-store offsets, not duplicate Raw."""
    tasks = route_archive(raw_source, manifest, frames)
    if not tasks or not manifest.get("archive_sha256"):
        raise ValueError("Cannot index an empty/unverified Raw batch")
    result = {
        "format": "frt-store-evidence-index-v1",
        "batch_id": manifest["batch_id"],
        "archive_sha256": manifest["archive_sha256"],
        "stores": tasks,
    }
    with zstd.ZstdCompressor(level=10).stream_writer(index_file, closefd=False) as compressed:
        with io.TextIOWrapper(compressed, encoding="utf-8", write_through=True) as stream:
            json.dump(result, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
    return {"batch_id": manifest["batch_id"], "stores": len(tasks),
            "responses": len(manifest["responses"]), "raw_sha256": manifest["archive_sha256"]}


def read_index(index_file):
    with zstd.ZstdDecompressor().stream_reader(index_file) as compressed:
        with io.TextIOWrapper(compressed, encoding="utf-8") as stream:
            result = json.load(stream)
    fmt = result.get("format")
    if fmt not in ("frt-store-evidence-index-v1", "foodradar-raw-frames-index-v2") or not BATCH.fullmatch(result.get("batch_id", "")):
        raise ValueError("Invalid verified evidence index")
    if len(result.get("stores", {})) != len(set(result["stores"])):
        raise ValueError("Duplicated canonical stores")
    return result


class RemoteRange:
    """HTTP range reader for one immutable, FRTE1-encrypted Raw/State/Stage pack."""
    def __init__(self, repo, path, token=None, session=None):
        if (".." in path or not path.endswith(".zst") or not (
                path.startswith("Stage/db/")
                or path.startswith("State/versions/")
                or re.fullmatch(r"Raw/\d{14}/capture\.frames\.zst", path))):
            raise ValueError("Unsafe staging path")
        import hf_storage
        self.url = hf_storage.resolve_url(path, repo_override=repo)
        self.session = session or requests.Session()
        self.token = token
        self._adapter = None

    def _raw_range(self, offset, size):
        if not isinstance(offset, int) or not isinstance(size, int) or offset < 0 or size <= 0:
            raise ValueError("Invalid evidence range")
        end = offset + size - 1
        headers = {"Range": f"bytes={offset}-{end}", "Accept-Encoding": "identity"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        for attempt in range(5):
            try:
                with self.session.get(self.url, headers=headers, timeout=(15, 120), stream=True) as response:
                    if response.status_code in (429, 500, 502, 503, 504):
                        response.raise_for_status()
                    if response.status_code != 206:
                        raise ValueError("Remote evidence did not return 206 Partial Content")
                    if not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-{end}/"):
                        raise ValueError("Remote evidence content-range mismatch")
                    body = response.raw.read(size + 1)
                    if len(body) != size:
                        raise ValueError("Remote evidence truncated or overlong")
                    return body
            except (requests.RequestException, OSError):
                if attempt == 4:
                    raise
                retry=getattr(getattr(__import__("sys").exc_info()[1],"response",None),"headers",{}).get("Retry-After","0")
                try: delay=float(retry)
                except (TypeError,ValueError): delay=0
                time.sleep(max(delay,min(60,2**attempt)))
        raise RuntimeError("Unreachable evidence retry path")

    def __call__(self, offset, size):
        if self._adapter is None:
            import frt_crypto
            self._adapter = frt_crypto.EncryptedRangeAdapter(
                self._raw_range,
                context=frt_crypto.CONTEXT_HF_LIVE,
            )
        return self._adapter.read_range(offset, size)


def upload_verified(api, repo, path, source):
    import frt_crypto
    import hf_storage
    source = Path(source)
    checksum = digest(source)
    expected_remote_size = frt_crypto.encrypted_size(source.stat().st_size)
    previous = hf_storage.get_file_info(api, path, repo_override=repo)
    if previous is not None:
        if previous.get("size") != expected_remote_size:
            raise ValueError("Staging path already exists with different content")
    else:
        hf_storage.upload_files(
            api,
            [(source, path)],
            commit_message="Stage verified per-store Raw evidence " + path,
            repo_override=repo,
        )
    verified = hf_storage.get_file_info(api, path, repo_override=repo)
    if verified is None or verified.get("size") != expected_remote_size:
        raise ValueError("Staging remote upload size mismatch")
    return {"path": path, "bytes": source.stat().st_size, "sha256": checksum}


def route_batch(batch, run_id, *, publish=True, root=None, artifact_only=False):
    import frt_crypto
    import hf_storage
    if not BATCH.fullmatch(batch) or not RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid immutable batch/run")
    config = hf_storage.load_storage_config(ROOT)
    repo = config.get("hf_repo_id") or None
    token = os.environ.get("HF_TOKEN")
    api = HfApi(token=token)
    manifest_file = hf_storage.download_file(api, f"Raw/{batch}/manifest.json", cfg=config, repo_override=repo)
    manifest = json.loads(Path(manifest_file).read_text(encoding="utf-8"))
    if manifest.get("batch_id") != batch:
        raise ValueError("HF Raw manifest batch mismatch")
    destination = Path(root) if root else ROOT / "data/hf-stage" / batch
    destination.mkdir(parents=True, exist_ok=True)
    frame_path = destination / "evidence.frames.zst"
    index_path = destination / "evidence.index.json.zst"
    if frame_path.exists() or index_path.exists():
        raise FileExistsError("Refusing to mix staged input from another attempt")
    archive = manifest["archive_path"]
    if archive != f"Raw/{batch}/capture.tar.gz":
        raise ValueError("Unexpected HF Raw archive identity")
    url = hf_storage.resolve_url(archive, cfg=config, repo_override=repo)
    headers = {"Accept-Encoding": "identity"}
    if token:
        headers["Authorization"] = "Bearer " + token
    with requests.get(url, headers=headers, stream=True, timeout=(30, 180)) as response:
        response.raise_for_status()
        response.raw.decode_content = False
        decrypted_stream = frt_crypto.DecryptingReader(response.raw, context=frt_crypto.CONTEXT_HF_LIVE)
        with frame_path.open("wb") as frames, index_path.open("wb") as index:
            stats = make_index(decrypted_stream, manifest, frames, index)
    prefix = f"Stage/db/{run_id}/{batch}"
    if publish:
        frame_receipt = upload_verified(api, repo, prefix + "/evidence.frames.zst", frame_path)
        index_receipt = upload_verified(api, repo, prefix + "/evidence.index.json.zst", index_path)
    else:
        frame_receipt = {"path": prefix + "/evidence.frames.zst",
                         "bytes": frame_path.stat().st_size, "sha256": digest(frame_path)}
        index_receipt = {"path": prefix + "/evidence.index.json.zst",
                         "bytes": index_path.stat().st_size, "sha256": digest(index_path)}
    if artifact_only:
        for item,filename in ((frame_receipt,"evidence.frames.zst"),(index_receipt,"evidence.index.json.zst")):
            item["local"]="legacy/frt-hf-index-"+batch+"/"+filename
    receipt = {**stats, "artifact_local":artifact_only, "format": "frt-raw-stage-receipt-v1", "source_run": run_id,
               "frames": frame_receipt, "index": index_receipt, "published": publish}
    receipt_path = destination / "receipt.json"
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print("FRT_VERIFIED_RAW_INDEX=" + json.dumps(receipt, ensure_ascii=False), flush=True)
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch", required=True)
    parser.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--artifact-only",action="store_true")
    args = parser.parse_args()
    if args.batch=="prior":
        # No new Raw for a State-only rebuild. Prior is already verified in plan.
        folder=ROOT/"data/hf-stage/prior"
        folder.mkdir(parents=True,exist_ok=True)
        (folder/"receipt.json").write_text(json.dumps({"source_run":args.run_id,"prior_only":True}))
    else:
        route_batch(args.batch, args.run_id, publish=not (args.dry_run or args.artifact_only), artifact_only=args.artifact_only)
