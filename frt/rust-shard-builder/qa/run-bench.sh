#!/usr/bin/env bash
# CPU-only, synthetic QA. Prerequisites must already be installed/cached.
# Does NOT dispatch a workflow, install packages, read live HF State or deploy.
# Usage: qa/run-bench.sh /absolute/path/to/a/fresh/work-directory
set -euo pipefail
if [[ $# != 1 ]]; then
    echo "usage: $0 FRESH_WORK_DIRECTORY" >&2
    exit 2
fi
Q="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CRATE="$(dirname "$Q")"
REPO="$(cd "$CRATE/../.." && pwd)"
cd "$REPO"
ROOT="$(realpath -m "$1")"
if [[ "$ROOT" == "$REPO" || "$ROOT" == "$REPO/"* ]]; then
    echo "Keep synthetic fixture/intermediate outputs outside the checkout" >&2
    exit 2
fi
mkdir "$ROOT"
EVIDENCE="$ROOT/evidence"
mkdir "$EVIDENCE"
export HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 HF_HUB_DISABLE_IMPLICIT_TOKEN=1 HF_HUB_DISABLE_TELEMETRY=1
export PYTHONDONTWRITEBYTECODE=1
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$CRATE/target}"
export CARGO_NET_OFFLINE=true
PYTHON="${PYTHON:-python3}"
CARGO="${CARGO:-cargo}"
BIN="$CARGO_TARGET_DIR/release/frt-shard-builder"
CAP=26214400
REPEATS="${REPEATS:-3}"
LARGE_REPEATS="${LARGE_REPEATS:-2}"
for repeat in "$REPEATS" "$LARGE_REPEATS"; do
    [[ "$repeat" =~ ^[2-9][0-9]*$ || "$repeat" =~ ^1[0-9]+$ ]] || { echo "Repeats must be at least 2" >&2; exit 2; }
done

FAIL=0
record() {
    local label="$1" rc=0
    shift
    "$@" 2>&1 | tee "$EVIDENCE/$label.log" || rc=$?
    printf '%s=%s\n' "$label" "$rc" | tee -a "$EVIDENCE/step-outcomes.txt"
    if (( rc != 0 )); then FAIL=1; fi
    return "$rc"
}
required() {
    record "$@" || exit 1
}
collect_evidence() {
    local rc=$?
    trap - EXIT
    set +e
    for dir in "$ROOT"/golden-* "$ROOT"/bench-*; do
        [[ -d "$dir" ]] || continue
        # Never match absolute "*/work/*": GitHub itself runs beneath /home/runner/work.
        # Whitelist only the small evidence at a known position, not scratch or public outputs.
        for file in "$dir"/benchmark.json "$dir"/golden.json "$dir"/sha256.json "$dir"/*.log "$dir"/*/log.txt; do
            [[ -f "$file" ]] || continue
            install -D -m 0644 "$file" "$EVIDENCE/${file#"$ROOT"/}" || rc=1
        done
    done
    for profile in rich mid large; do
        test -s "$EVIDENCE/bench-$profile/benchmark.json" || rc=1
        test -s "$EVIDENCE/golden-$profile-cold/sha256.json" || rc=1
        test -s "$EVIDENCE/bench-$profile/rust-0/log.txt" || rc=1
    done
    printf 'suite_exit=%s\n' "$rc" | tee -a "$EVIDENCE/step-outcomes.txt"
    {
        if (( rc != 0 )); then echo "NO-GO: at least one test or measurement did not pass."
        else echo "Synthetic gates pass; full-size validation and human approval remain required."; fi
        echo
        echo "One host; alternating cold Python, Rust, prepared Python, with four CPU ids."
        echo "Timed phases exclude builds, dependency installation and fixture/Golden generation."
        echo "Prepared Python includes worker sidecar use; three-file cold Python is distinct."
        echo "Actual worker sidecar/row-cache verification is in Golden metrics, not inferred."
        echo "Split profile is high entropy to stress 25 MiB, not representative of production speed."
        echo "Broad geography profile is a one-pass correctness check, not timed for speed comparisons."
        echo "No production workflows, crawler, HF State, or public deployment used."
    } > "$EVIDENCE/SUMMARY.md"
    exit "$rc"
}
trap collect_evidence EXIT
{
    git rev-parse HEAD
    uname -a
    lscpu || true
    taskset -pc $$
    cat /proc/meminfo
    for f in /sys/fs/cgroup/{cpu.max,memory.max}; do
        if [[ -r "$f" ]]; then printf '%s: ' "$f"; cat "$f"; fi
    done
    df -h "$ROOT"
    "$PYTHON" - <<'PY'
import os, sys, zlib, psutil
print(sys.version)
print("zlib compile/runtime:", zlib.ZLIB_VERSION, zlib.ZLIB_RUNTIME_VERSION)
print("Affinity CPUs:", sorted(os.sched_getaffinity(0)))
print("Visible RAM:", psutil.virtual_memory().total)
assert len(os.sched_getaffinity(0)) >= 4, "Four CPU benchmark requires four available CPU ids"
PY
    "$CARGO" --version
    rustc --version
    node --version
    pkg-config --modversion zlib || true
} 2>&1 | tee "$EVIDENCE/host.txt"
test -d frt/sql-serving/reader-core/node_modules/fzstd
test -d frt/sql-serving/reader-core/node_modules/@msgpack/msgpack
"$PYTHON" -m pip list --format=json --disable-pip-version-check > "$EVIDENCE/python-package-versions.json"
# Dependencies are deliberately pre-installed; these commands may not download crates.
required fixture-rich "$PYTHON" -B "$Q/fixture.py" "$ROOT/rich" \
    --stores 12 --items 12 --history 10 --max-items 128 --prepared --sparse-middle --journey
required fixture-mid "$PYTHON" -B "$Q/fixture.py" "$ROOT/mid" \
    --stores "${MID_STORES:-72}" --items "${MID_ITEMS:-80}" --history "${MID_HISTORY:-24}" --max-items "${MID_MAX_ITEMS:-768}" \
    --prepared --sparse-middle
required fixture-large "$PYTHON" -B "$Q/fixture.py" "$ROOT/large" \
    --stores "${LARGE_STORES:-256}" --items "${LARGE_ITEMS:-96}" --history "${LARGE_HISTORY:-25}" --max-items "${LARGE_MAX_ITEMS:-1024}" \
    --prepared --sparse-middle --spread-cells 48
profiles=(rich mid large)
if [[ "${SPLIT_STRESS:-1}" == 1 ]]; then
    required fixture-split "$PYTHON" -B "$Q/fixture.py" "$ROOT/split" \
        --stores 32 --items 12 --history 3 --max-items 24 --sparse-middle --entropy 205000
    profiles+=(split)
fi
required fixture-broad "$PYTHON" -B "$Q/fixture.py" "$ROOT/broad" \
    --stores 572 --items 4 --max-items 16 --history 3 --spread-cells 560 --sparse-middle
# Broad geography is a separate one-pass correctness check, not part of the timed profiles.
for profile in "${profiles[@]}" broad; do
    cp "$ROOT/$profile/expect.json" "$EVIDENCE/fixture-$profile-counts.json"
    du -h "$ROOT/$profile/state/"* > "$EVIDENCE/fixture-$profile-state-size.txt"
    required "golden-$profile-cold" "$PYTHON" -B "$Q/golden.py" "$ROOT/$profile" "$ROOT/golden-$profile-cold" --max-file-bytes "$CAP"
    if [[ "$profile" != split && "$profile" != broad ]]; then
        du -h "$ROOT/$profile/prepared-state/"* > "$EVIDENCE/fixture-$profile-sidecar-size.txt"
        required "golden-$profile-prepared" "$PYTHON" -B "$Q/golden.py" "$ROOT/$profile" "$ROOT/golden-$profile-prepared" --mode prepared --max-file-bytes "$CAP"
        required "golden-$profile-cold-prepared-bytes" cmp \
            "$ROOT/golden-$profile-cold/sha256.json" "$ROOT/golden-$profile-prepared/sha256.json"
    fi
done
required rust-build "$CARGO" build --locked --offline --release --manifest-path "$CRATE/Cargo.toml"
ldd "$BIN" > "$EVIDENCE/rust-ldd.txt" || true
record rust-unit "$CARGO" test --locked --offline --release --manifest-path "$CRATE/Cargo.toml" || true
for profile in "${profiles[@]}"; do
    repeat="$REPEATS"
    if [[ "$profile" == large || "$profile" == split ]]; then repeat="$LARGE_REPEATS"; fi
    options=(--repeats "$repeat" --cap "$CAP" --interval .05 --binary "$BIN")
    if [[ "$profile" != split ]]; then options+=(--prepared); fi
    # A failed parity result is recorded, NOT a reason to skip the other profiles.
    record "bench-$profile" "$PYTHON" -B "$Q/benchmark.py" "$ROOT/$profile" "$ROOT/bench-$profile" "${options[@]}" || true
    if [[ "$profile" != split ]]; then
        record "cold-prepared-all-repeats-$profile" "$PYTHON" -B -c \
            'import json,sys; x=json.load(open(sys.argv[1])); assert x["parity"] and all(g.get("python_cold_vs_prepared_exact") is True for g in x["parity"])' \
            "$ROOT/bench-$profile/benchmark.json" || true
    fi
    record "business-oracle-$profile-rust" env PYTHONPATH="$Q" "$PYTHON" -B -c \
        'from golden import verify_business; from pathlib import Path; import json,sys; print(json.dumps(verify_business(Path(sys.argv[1]), Path(sys.argv[2]))))' \
        "$ROOT/$profile" "$ROOT/bench-$profile/rust-0/out" || true
done
cpus="$("$PYTHON" -c 'import os; print(",".join(map(str,sorted(os.sched_getaffinity(0))[:4])))')"
record broad-rust taskset -c "$cpus" "$BIN" \
    --state "$ROOT/broad/state" --plan "$ROOT/broad/plan.json" --roster "$ROOT/broad/roster.json" \
    --repo-root "$REPO" --tmp "$ROOT/broad-scratch" --out "$ROOT/broad-rust-out" --threads 4 --max-file-bytes "$CAP" || true
record broad-parity "$PYTHON" -B "$Q/parity.py" "$ROOT/golden-broad-cold/out" "$ROOT/broad-rust-out" \
    --cap "$CAP" --json "$EVIDENCE/broad-parity.json" || true
record business-oracle-broad-rust env PYTHONPATH="$Q" "$PYTHON" -B -c \
    'from golden import verify_business; from pathlib import Path; import json,sys; print(json.dumps(verify_business(Path(sys.argv[1]), Path(sys.argv[2]))))' \
    "$ROOT/broad" "$ROOT/broad-rust-out" || true
record client-regression node frt/tests/test_static_client_perf_and_filters.mjs || true
record client-multisort node frt/tests/test_multi_sort.mjs || true
record client-parity node "$Q/client-parity.mjs" "$ROOT/golden-rich-cold/out" "$ROOT/bench-rich/rust-0/out" || true
exit "$FAIL"
