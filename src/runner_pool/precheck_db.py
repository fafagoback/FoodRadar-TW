"""Pre-download connectivity gate for DB pool workers.

Verifies STUN (non-Symmetric NAT), wave status (not draining/empty), and a
real direct UDP ``slot_probe`` round-trip to the coordinator BEFORE the job
downloads multi-GB historical/raw Artifacts. Persists the worker's X25519
private key in RUNNER_TEMP so the subsequent ``db_worker.py`` process reuses
the exact same wire identity and already-published signaling Artifact.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from cryptography.hazmat.primitives import serialization

from pool_identity import identity
from runner_pool.network import Peer
from runner_pool.replacement import Worker, pool_draining, pool_empty
from runner_pool.runtime import publish_signal, recover_signal


def _write_output(key, value):
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with Path(out).open("a", encoding="utf-8") as stream:
            stream.write(f"{key}={value}\n")


def precheck(index, plan):
    if os.getenv("FR_QUEUE_BACKEND") != "runner" or os.getenv("FR_RUNNER_POOL_REPLACEMENT") != "1":
        _write_output("empty", "false")
        return "skipped"
    pool_run, pool_attempt = identity(plan)
    generation = int(os.environ["FR_RUNNER_POOL_GENERATION"])
    worker = Worker("db", pool_run, pool_attempt, index, generation)
    if pool_empty(worker.prefix):
        print("RUNNER_POOL_EMPTY_NO_WORK", flush=True)
        _write_output("empty", "true")
        return "empty"
    if pool_draining(worker.prefix):
        raise RuntimeError("Wave stopped for whole-pool restart")

    work_dir = Path(tempfile.mkdtemp(prefix="fr-precheck-worker-"))
    node = Peer(worker.physical, worker.scope, work_dir)
    try:
        if (
            getattr(node, "direct_only", False) is True
            and isinstance(getattr(node, "stun_services", None), int)
            and isinstance(getattr(node, "public_candidates", None), int)
            and node.stun_services >= 2
            and node.public_candidates > 1
        ):
            raise RuntimeError(
                f"Worker behind symmetric NAT ({node.public_candidates}/{node.stun_services}); "
                "aborting before downloading DB artifacts"
            )

        runner_temp = os.environ.get("RUNNER_TEMP")
        key_path = Path(runner_temp) / f"{worker.prefix}-peer-{worker.physical}.key" if runner_temp else None
        if key_path is not None:
            raw_key = node.secret.private_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PrivateFormat.Raw,
                encryption_algorithm=serialization.NoEncryption(),
            )
            tmp_key = key_path.with_suffix(".tmp")
            tmp_key.write_bytes(raw_key)
            os.chmod(tmp_key, 0o600)
            tmp_key.replace(key_path)
            ep_path = Path(runner_temp) / f"{worker.prefix}-peer-{worker.physical}.endpoints.json"
            tmp_ep = ep_path.with_suffix(".tmp")
            tmp_ep.write_text(json.dumps([list(e) for e in node.endpoints]), encoding="utf-8")
            tmp_ep.replace(ep_path)

        publish_signal(worker.prefix, worker.physical, node.dir)

        recovery = int(os.getenv("GITHUB_RUN_ATTEMPT", "1")) > 1 or int(os.getenv("FR_DB_WAVE", "0")) > 0
        deadline = time.monotonic() + (900 if recovery else 180)
        while time.monotonic() < deadline:
            if pool_draining(worker.prefix):
                raise RuntimeError("Wave stopped for whole-pool restart")
            if pool_empty(worker.prefix):
                print("RUNNER_POOL_EMPTY_NO_WORK", flush=True)
                _write_output("empty", "true")
                return "empty"
            try:
                if recover_signal(worker.prefix, 0, node.dir):
                    break
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                pass
            time.sleep(5)
        else:
            if pool_empty(worker.prefix):
                print("RUNNER_POOL_EMPTY_NO_WORK", flush=True)
                _write_output("empty", "true")
                return "empty"
            raise TimeoutError("coordinator signal unavailable")

        node.load_peers()
        nonce = uuid.uuid4().hex
        before = time.monotonic()
        try:
            reply = node.call("slot_probe", {"nonce": nonce}, timeout=30)
        except (TimeoutError, OSError, RuntimeError, ValueError):
            if pool_empty(worker.prefix):
                print("RUNNER_POOL_EMPTY_NO_WORK", flush=True)
                _write_output("empty", "true")
                return "empty"
            raise
        if reply.get("terminal"):
            print("RUNNER_POOL_EMPTY_NO_WORK", flush=True)
            _write_output("empty", "true")
            return "empty"
        if reply.get("wave_draining"):
            raise RuntimeError("Wave stopped for whole-pool restart")
        if reply.get("nonce") != nonce or not node.direct_live(0):
            raise ValueError("Direct UDP probe to coordinator failed")
        rtt_ms = round((time.monotonic() - before) * 1000.0, 1)
        print(
            "RUNNER_POOL_PRECHECK_OK=" + json.dumps({"slot": index, "generation": generation, "rtt_ms": rtt_ms}),
            flush=True,
        )
        _write_output("empty", "false")
        return "ok"
    finally:
        node.close()
        shutil.rmtree(work_dir, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--index", type=int, required=True)
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    try:
        precheck(args.index, plan)
    except (TimeoutError, OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"RUNNER_POOL_PRECHECK_FAILED={exc}", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
