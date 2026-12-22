"""Pure-GitHub coordinator NAT election and worker release gate.

Runs inside the JS action (``.github/actions/fr-dynamic-crawl``) so that all
coordination uses GitHub Actions Runtime Artifacts (``ACTIONS_RUNTIME_TOKEN``)
with zero GitHub REST API calls in the normal path.

Two modes:
- ``elect``: Run by each candidate coordinator job (matrix 1..N). Checks if a
  leader or stop marker already exists; otherwise probes STUN on the runner's
  UDP port. If behind Cone NAT (``public_candidates == 1`` across >= 2 STUN
  servers), atomically claims ``<prefix>-leader`` via immutable Artifact
  upload. If behind Symmetric NAT, records ``<prefix>-cand-<k>-sym`` and, if
  all N candidates have failed, writes ``<prefix>-drain`` so the gate skips
  the workers cleanly.
- ``gate``: Run by a single lightweight job before the 15 worker jobs start.
  Polls Runtime Artifacts until ``<prefix>-signal-0`` appears (``ready=true``)
  or ``<prefix>-drain`` / ``<prefix>-empty`` appears (``ready=false``),
  preventing workers from starving coordinator candidates on shared accounts.
"""
import argparse
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COOKIE = 0x2112A442
STUN_SERVERS = (
    ("stun.l.google.com", 19302),
    ("stun.cloudflare.com", 3478),
    ("stun.nextcloud.com", 3478),
    ("stun1.l.google.com", 19302),
)


def _write_output(key, value):
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with Path(out).open("a", encoding="utf-8") as stream:
            stream.write(f"{key}={value}\n")


def _prefix(phase, wave, attempt=None):
    if attempt is None:
        attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    return f"fr-runner-pool-{phase}-a{attempt}-w{wave}"


def _coordinator_name_prefix(phase, wave):
    wave_int = int(wave)
    if phase == "crawl":
        base = "爬蟲 工作池中央伺服器 00"
        if wave_int == 1:
            return f"接手 {base}"
        if wave_int > 1:
            return f"接手{wave_int} {base}"
        return base
    base = "DB 工作池中央伺服器 00"
    if wave_int == 2:
        return f"接手 {base}"
    if wave_int > 2:
        return f"接手{wave_int} {base}"
    return base


def _artifact_helper():
    helper = ROOT / ".github/actions/fr-dynamic-crawl/artifact.cjs"
    return helper if helper.is_file() else None


def _run_artifact(op, name, path, timeout=90):
    helper = _artifact_helper()
    if helper is None:
        raise RuntimeError("Missing artifact.cjs helper")
    proc = subprocess.run(
        ["node", str(helper), op, name, str(path)],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        msg = detail[-1][:240] if detail else f"exit {proc.returncode}"
        return False, msg
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith("FR_ARTIFACT_RESULT="):
            return True, json.loads(line.split("=", 1)[1])
    return False, "Missing FR_ARTIFACT_RESULT"


def list_artifacts():
    ok, data = _run_artifact("list", "", ".")
    if not ok or not isinstance(data, list):
        return None
    return {row["name"] for row in data if isinstance(row, dict) and row.get("name")}


def upload_json_artifact(name, filename, payload):
    with tempfile.TemporaryDirectory(prefix="fr-elect-") as tmp:
        Path(tmp, filename).write_text(
            json.dumps(payload, separators=(",", ":")),
            encoding="utf-8",
        )
        ok, data = _run_artifact("upload", name, tmp)
        return ok and isinstance(data, dict) and bool(data.get("id"))


def probe_stun(port=45873, servers=STUN_SERVERS, timeout_per_server=1.2):
    """Return ``(public_candidates, stun_services)`` using a single UDP socket."""
    endpoints = set()
    responded = set()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", int(port)))
        except OSError:
            sock.bind(("0.0.0.0", 0))
        for idx, (host, sport) in enumerate(servers):
            # Only query the 4th backup server if fewer than 2 of the first 3 replied.
            if idx >= 3 and len(responded) >= 2:
                break
            try:
                addr = socket.getaddrinfo(host, sport, socket.AF_INET, socket.SOCK_DGRAM)[0][4]
                tx = os.urandom(12)
                sock.sendto(struct.pack("!HHI", 1, 0, COOKIE) + tx, addr)
                end = time.monotonic() + timeout_per_server
                while time.monotonic() < end:
                    sock.settimeout(max(0.01, end - time.monotonic()))
                    data, src = sock.recvfrom(2048)
                    if src != addr or len(data) < 20 or data[8:20] != tx:
                        continue
                    pos = 20
                    found = False
                    while pos + 4 <= len(data):
                        typ, length = struct.unpack("!HH", data[pos : pos + 4])
                        attr = data[pos + 4 : pos + 4 + length]
                        if typ in (1, 0x20) and len(attr) >= 8 and attr[1] == 1:
                            mapped_port = struct.unpack("!H", attr[2:4])[0]
                            mapped_ip = struct.unpack("!I", attr[4:8])[0]
                            if typ == 0x20:
                                mapped_port ^= COOKIE >> 16
                                mapped_ip ^= COOKIE
                            endpoints.add((socket.inet_ntoa(struct.pack("!I", mapped_ip)), mapped_port))
                            responded.add(addr)
                            found = True
                            break
                        pos += 4 + ((length + 3) // 4) * 4
                    if found:
                        break
            except OSError:
                continue
    finally:
        sock.close()
    return len(endpoints), len(responded)


def all_candidates_completed(phase, wave):
    """Best-effort REST fallback: True only if all matching coordinator jobs completed."""
    repo = os.environ.get("GITHUB_REPOSITORY")
    run_id = os.environ.get("GITHUB_RUN_ID")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    if not repo or not run_id:
        return False
    coord_prefix = _coordinator_name_prefix(phase, wave)
    jq_expr = (
        f'[.jobs[] | select(.name | startswith("{coord_prefix}")) | .status] '
        '| if length > 0 and all(. == "completed") then "completed" else "active" end'
    )
    try:
        out = subprocess.check_output(
            [
                "gh",
                "api",
                "--paginate",
                f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100",
                "--jq",
                jq_expr,
            ],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=30,
        ).strip()
        return out == "completed"
    except (OSError, subprocess.SubprocessError):
        return False


def elect(phase, wave, candidate, total, port=45873, stun_fn=probe_stun, list_fn=list_artifacts, upload_fn=upload_json_artifact):
    prefix = _prefix(phase, wave)
    leader_name = f"{prefix}-leader"
    drain_name = f"{prefix}-drain"
    empty_name = f"{prefix}-empty"
    signal0_name = f"{prefix}-signal-0"

    existing = list_fn()
    if existing is not None and (
        leader_name in existing
        or signal0_name in existing
        or drain_name in existing
        or empty_name in existing
    ):
        print(
            "RUNNER_POOL_ELECT_SKIP="
            + json.dumps({"phase": phase, "wave": int(wave), "candidate": candidate, "reason": "already_decided"}),
            flush=True,
        )
        _write_output("won", "false")
        return False

    public_candidates, stun_services = stun_fn(port)
    print(
        "RUNNER_POOL_ELECT_STUN="
        + json.dumps(
            {
                "phase": phase,
                "wave": int(wave),
                "candidate": candidate,
                "public_candidates": public_candidates,
                "stun_services": stun_services,
            }
        ),
        flush=True,
    )

    cone_ok = stun_services >= 2 and public_candidates == 1
    if cone_ok:
        payload = {
            "candidate": candidate,
            "nonce": uuid.uuid4().hex,
            "phase": phase,
            "wave": int(wave),
        }
        if upload_fn(leader_name, "leader.json", payload):
            print(
                "RUNNER_POOL_ELECT_WON="
                + json.dumps({"phase": phase, "wave": int(wave), "candidate": candidate}),
                flush=True,
            )
            _write_output("won", "true")
            return True
        print(
            "RUNNER_POOL_ELECT_LOST="
            + json.dumps({"phase": phase, "wave": int(wave), "candidate": candidate, "reason": "leader_taken"}),
            flush=True,
        )
        _write_output("won", "false")
        return False

    sym_name = f"{prefix}-cand-{candidate}-sym"
    upload_fn(
        sym_name,
        "sym.json",
        {
            "candidate": candidate,
            "public_candidates": public_candidates,
            "stun_services": stun_services,
        },
    )
    after = list_fn()
    if after is not None and leader_name not in after and signal0_name not in after and drain_name not in after and empty_name not in after:
        sym_pattern = re.compile(rf"^{re.escape(prefix)}-cand-\d+-sym$")
        sym_count = sum(1 for name in after if sym_pattern.match(name))
        if sym_count >= total:
            upload_fn(drain_name, "drain.json", {})
            print(
                "RUNNER_POOL_ELECT_ALL_SYMMETRIC="
                + json.dumps(
                    {
                        "phase": phase,
                        "wave": int(wave),
                        "failed_candidates": sym_count,
                        "total": total,
                    }
                ),
                flush=True,
            )
    _write_output("won", "false")
    return False


def gate(
    phase,
    wave,
    timeout_seconds=300,
    poll_interval=2.5,
    list_fn=list_artifacts,
    completed_fn=all_candidates_completed,
    sleep_fn=time.sleep,
    now_fn=time.monotonic,
):
    prefix = _prefix(phase, wave)
    signal0_name = f"{prefix}-signal-0"
    drain_name = f"{prefix}-drain"
    empty_name = f"{prefix}-empty"

    start = now_fn()
    deadline = start + timeout_seconds
    last_job_check = start
    while True:
        names = list_fn()
        if names is not None:
            if signal0_name in names:
                elapsed = round(now_fn() - start, 1)
                print(
                    "RUNNER_POOL_GATE_READY="
                    + json.dumps({"phase": phase, "wave": int(wave), "elapsed_s": elapsed}),
                    flush=True,
                )
                _write_output("ready", "true")
                return True
            if drain_name in names or empty_name in names:
                reason = "empty" if empty_name in names else "drain"
                print(
                    "RUNNER_POOL_GATE_SKIP="
                    + json.dumps({"phase": phase, "wave": int(wave), "reason": reason}),
                    flush=True,
                )
                _write_output("ready", "false")
                return False

        now = now_fn()
        if now - last_job_check >= 20:
            last_job_check = now
            if completed_fn(phase, wave):
                # Re-check artifacts once before declaring skip to avoid a race with final upload.
                final_names = list_fn()
                if final_names is not None and signal0_name in final_names:
                    _write_output("ready", "true")
                    return True
                print(
                    "RUNNER_POOL_GATE_SKIP="
                    + json.dumps({"phase": phase, "wave": int(wave), "reason": "coordinators_completed"}),
                    flush=True,
                )
                _write_output("ready", "false")
                return False

        if now >= deadline:
            print(
                "RUNNER_POOL_GATE_SKIP="
                + json.dumps({"phase": phase, "wave": int(wave), "reason": "timeout"}),
                flush=True,
            )
            _write_output("ready", "false")
            return False
        sleep_fn(poll_interval)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("elect", "gate"))
    parser.add_argument("--phase", required=True, choices=("crawl", "db"))
    parser.add_argument("--wave", type=int, required=True)
    parser.add_argument("--candidate", type=int, default=1)
    parser.add_argument("--total", type=int, default=15)
    parser.add_argument("--port", type=int, default=int(os.getenv("FR_RUNNER_POOL_PORT", "45873")))
    parser.add_argument("--timeout", type=int, default=int(os.getenv("FR_GATE_TIMEOUT_SECONDS", "300")))
    args = parser.parse_args()
    if args.mode == "elect":
        elect(args.phase, args.wave, args.candidate, args.total, port=args.port)
    else:
        gate(args.phase, args.wave, timeout_seconds=args.timeout)


if __name__ == "__main__":
    main()
