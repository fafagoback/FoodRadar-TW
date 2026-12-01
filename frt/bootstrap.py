#!/usr/bin/env python3
"""Activate the exact, pinned FR source in an FRT Actions workspace.

FR is the *only* source of application code. This repo retains only the UE
coordinate grid, the small national discovery adapter and environment values.
No FR source files are committed to FRT.
"""
import csv
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CFG = ROOT / "config.json"
ORIGIN = "https://github.com/fafagoback/FoodRadar.git"
EXPECTED_POINTS = 1558
FRT_CURRENT_CONTRACT_DIGEST = "73999c831d541318c7c14377aa17b459e2394ff7549d991a17ceb50d334809d6"
FRT_PRIOR_RESHARD_DIGESTS = (
    "2d1aa8346acc8190b8fa5b4a8fb9dca1f9a0d931f51bfe72e4e627fb5d61a174",
    "f00f062980735e9a2de115caeeb02d120cf1633b4a87f76a5a7976a6642933f8",
)
FRT_PRIOR_CAPTURE_DIGEST = "e6e2e3c8d27b8a58cb5e11280d4037ab90d142950ad4d96a184de13502a72200"


def points_from_ue_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as stream:
        records = list(csv.DictReader(stream))
    if len(records) != EXPECTED_POINTS:
        raise ValueError(f"Original UE scan grid must contain {EXPECTED_POINTS} rows; got {len(records)}")
    result = []
    ids = set()
    for row in records:
        ident = str(int(row["id"]))
        if ident in ids:
            raise ValueError(f"Duplicate UE coordinate ID {ident}")
        ids.add(ident)
        result.append({
            "id": ident,
            "latitude": float(row["latitude"]),
            "longitude": float(row["longitude"]),
            "county": row["county"],
        })
    return result


def checkout_fr(destination, sha):
    subprocess.run(["git", "init", "-q", str(destination)], check=True)
    subprocess.run(["git", "-C", str(destination), "config", "core.autocrlf", "false"], check=True)
    subprocess.run(["git", "-C", str(destination), "fetch", "-q", "--depth=1", ORIGIN, sha], check=True)
    subprocess.run(["git", "-C", str(destination), "checkout", "-q", "--detach", "FETCH_HEAD"], check=True)
    actual = subprocess.check_output(["git", "-C", str(destination), "rev-parse", "HEAD"], text=True).strip()
    if actual != sha:
        raise RuntimeError("Fetched FR source commit differs from pinned ref")


def replace_file(path, replacements):
    p = ROOT / path
    original = p.read_text(encoding="utf-8")
    content = original
    for old, new in replacements:
        if old not in content:
            raise RuntimeError(f"FR source contract changed; missing {old!r} in {path}")
        content = content.replace(old, new)
    with p.open("w", encoding="utf-8", newline="\n") as out:
        out.write(content)


def main():
    settings = json.loads(CFG.read_text(encoding="utf-8"))
    sha = settings["fr_core_sha"]
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ValueError("FR source must be an immutable 40-character SHA")
    seed = ROOT / settings["scan_points_csv"]
    points = points_from_ue_csv(seed)
    old = ROOT / ".fr-source"
    if old.exists():
        raise RuntimeError("Refusing pre-existing FR checkout")
    try:
        checkout_fr(old, sha)
        # Make upstream workflow definitions available for contract tests only.
        # They are not committed to FRT or used as a second workflow implementation.
        canonical = ROOT / "frt" / ".upstream-workflows"
        canonical.mkdir(exist_ok=True)
        for filename in ("crawl.yml", "pages.yml", "fr-retention.yml"):
            shutil.copy2(old / ".github/workflows" / filename, canonical / filename)
        # Copy the official FR runtime only; preserve FRT's 3 workflows,
        # coordinate CSV, repo settings, README and adapter.
        for name in (
            "src",
            "scripts",
            "web",
            "tests",
            "docs",
            "PRD.md",
            "PRICE_V2.md",
            "PROJECT_SPEC.md",
            "WORKFLOWS.md",
            "requirements.txt",
            "requirements-crawl.txt",
            "requirements-retention.txt",
            ".github/actions",
        ):
            source = old / name
            if not source.exists():
                raise RuntimeError(f"Missing FR runtime component: {name}")
            destination = ROOT / name
            if destination.exists():
                raise RuntimeError(f"FRT contains a duplicate FR component: {name}")
            if source.is_dir():
                shutil.copytree(source, destination)
            else:
                shutil.copy2(source, destination)
        shutil.copy2(ROOT / "frt/national_discovery.py", ROOT / "src/national_discovery.py")
        shutil.copy2(ROOT / "frt/compact_web_adapter.py", ROOT / "src/compact_web_adapter.py")
        replace_file("src/compact_web_v2.py", [(
            '    if len(collection.parts) != 1:\n        raise ValueError("Only a single verified FR checkpoint shard is supported")',
            '    if len(collection.parts) != 1:\n        from compact_web_adapter import load_partitioned_source\n        return load_partitioned_source(collection)',
        )])

        # Report bounded progress in the shared FR store loop without changing pricing.
        replace_file("src/compact_direct.py", [(
            "        for sid,value in by_store.items():",
            "        from resource import RUSAGE_SELF, getrusage\n"
            "        from shutil import disk_usage\n"
            "        last_progress = perf_counter()\n"
            "        for processed, (sid, value) in enumerate(by_store.items(), 1):",
        ), (
            "            if sid in part.ids:self.lookup[sid]=part",
            "            if sid in part.ids:self.lookup[sid]=part\n"
            "            now = perf_counter()\n"
            "            if processed == 1 or processed == len(by_store) or now - last_progress >= 30:\n"
            "                usage = getrusage(RUSAGE_SELF)\n"
            "                print('FRT_SQLITE_STORE_PROGRESS=' + json.dumps({\n"
            "                    'batch': batch, 'processed': processed, 'total': len(by_store),\n"
            "                    'cpu_seconds': round(usage.ru_utime + usage.ru_stime, 2),\n"
            "                    'peak_rss_kib': usage.ru_maxrss,\n"
            "                    'disk_free_bytes': disk_usage(part.path.parent).free,\n"
            "                }), flush=True)\n"
            "                last_progress = now",
        )])

        # Point FR's HF dataset references to the isolated FRT dataset.
        for path in (
            "src/raw_capture.py",
            "scripts/audit_full_catalog.py",
            "scripts/publish_relational_overlay_v9.py",
            "scripts/cleanup_sqlite_previews.py",
            "scripts/repair_hf_batch.py",
        ):
            replace_file(path, [("hub-google/FoodRadar", settings["hf_repo_id"])])

        # Register the reviewed FRT compact-contract successor so FRT's
        # existing 60-day State/current checkpoint on HF remains directly reusable.
        replace_file("src/state_checkpoint.py", [
            (
                '    "2d1aa8346acc8190b8fa5b4a8fb9dca1f9a0d931f51bfe72e4e627fb5d61a174": (\n'
                '        "f00f062980735e9a2de115caeeb02d120cf1633b4a87f76a5a7976a6642933f8",\n'
                "    ),",
                '    "2d1aa8346acc8190b8fa5b4a8fb9dca1f9a0d931f51bfe72e4e627fb5d61a174": (\n'
                '        "f00f062980735e9a2de115caeeb02d120cf1633b4a87f76a5a7976a6642933f8",\n'
                "    ),\n"
                f'    "{FRT_CURRENT_CONTRACT_DIGEST}": (\n'
                f'        "{FRT_PRIOR_RESHARD_DIGESTS[0]}",\n'
                f'        "{FRT_PRIOR_RESHARD_DIGESTS[1]}",\n'
                "    ),",
            ),
            (
                '    "f00f062980735e9a2de115caeeb02d120cf1633b4a87f76a5a7976a6642933f8":\n'
                '        "e6e2e3c8d27b8a58cb5e11280d4037ab90d142950ad4d96a184de13502a72200",',
                '    "f00f062980735e9a2de115caeeb02d120cf1633b4a87f76a5a7976a6642933f8":\n'
                '        "e6e2e3c8d27b8a58cb5e11280d4037ab90d142950ad4d96a184de13502a72200",\n'
                f'    "{FRT_CURRENT_CONTRACT_DIGEST}":\n'
                f'        "{FRT_PRIOR_CAPTURE_DIGEST}",',
            ),
        ])

        replace_file("src/sb_task_pool.py", [
            ("/functions/v1/fr-task-pool", "/functions/v1/frt-task-pool"),
            ("foodradar:task-pool", "foodradar-tw:task-pool"),
        ])
        replace_file("scripts/fr_clear_task_pool.py", [
            ("/functions/v1/fr-task-pool-clear", "/functions/v1/frt-task-pool-clear"),
            ("foodradar:task-pool-clear", "foodradar-tw:task-pool-clear"),
        ])
        replace_file("src/export_static_snapshots.py", [
            ("hub-google/UberEat", settings["hf_repo_id"]),
        ])
        replace_file("web/config.js", [("SINGLE_POINT: true", "SINGLE_POINT: false")])
        replace_file("web/sqlite-storage.js", [
            ("hub-google/FoodRadar/resolve/main/", settings["hf_repo_id"] + "/resolve/main/"),
        ])
        replace_file("scripts/build_sqlite_site_version.py", [
            ("fafagoback.github.io/FoodRadar/version.json", "fafagoback.github.io/FoodRadar-TW/version.json"),
        ])
        replace_file("scripts/action_summary.py", [
            ("https://fafagoback.github.io/FoodRadar/", "https://fafagoback.github.io/FoodRadar-TW/"),
            ("[開啟 FoodRadar]", "[開啟 FoodRadar-TW]"),
            ("fafagoback/FoodRadar", "fafagoback/FoodRadar-TW"),
            ("01｜資料爬取與更新", "01｜全台資料爬取與更新"),
            ('"## FoodRadar "', '"## FRT "'),
        ])
        replace_file("scripts/cleanup_artifacts.py", [
            ("## FoodRadar 03｜儲存空間清理", "## FRT 03｜儲存空間清理"),
        ])

        # FR-only historical Git commit test & FR-only workflow name wiring test.
        test_file = ROOT / "tests/test_incremental_checkpoint.py"
        source = test_file.read_text(encoding="utf-8")
        marker = "    def test_real_layout_migration_exact_contract(self):"
        if source.count(marker) != 1:
            raise RuntimeError("FR historical-contract test changed; review required")
        test_file.write_text(
            source.replace(
                marker,
                '    @unittest.skip("FRT has no FR legacy Git history; FRT current digest is tested separately")\n'
                + marker,
            ),
            encoding="utf-8",
        )
        wiring_file = ROOT / "tests/test_fr_workflow_wiring.py"
        wiring_src = wiring_file.read_text(encoding="utf-8")
        wiring_marker = "class PipelineWiringTests(unittest.TestCase):"
        if wiring_src.count(wiring_marker) != 1:
            raise RuntimeError("FR workflow-wiring test changed; review required")
        wiring_file.write_text(
            wiring_src.replace(
                wiring_marker,
                '@unittest.skip("FRT verifies its 3 workflows via frt/test_workflow_parity.py")\n'
                + wiring_marker,
            ),
            encoding="utf-8",
        )

        # FR native configuration is the authoritative structure; only FRT
        # scanning coordinates and storage identity are overlaid.
        frconfig = json.loads((old / "config.json").read_text(encoding="utf-8"))
        frconfig.update(
            hf_repo_id=settings["hf_repo_id"],
            hf_folder=settings["hf_folder"],
            discovery_scope="custom",
            discovery_points=points,
            max_pages=0,
            hf_raw_retention_days=settings["hf_raw_retention_days"],
        )
        with (ROOT / "config.json").open("w", encoding="utf-8", newline="\n") as out:
            out.write(json.dumps(frconfig, ensure_ascii=False, indent=2) + "\n")
        with (ROOT / "fr-core-revision.txt").open("w", encoding="utf-8", newline="\n") as out:
            out.write(sha + "\n")
        print(
            json.dumps(
                {
                    "fr_upstream_sha": sha,
                    "fetched_core": "FoodRadar",
                    "FRT_UE_points": len(points),
                    "hf_repo_id": settings["hf_repo_id"],
                    "hf_folder": settings["hf_folder"],
                    "frt_adapter": "src/national_discovery.py",
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
    finally:
        if old.exists():
            def _handle_readonly(func, path, exc_info):
                os.chmod(path, stat.S_IWRITE)
                func(path)
            shutil.rmtree(old, onerror=_handle_readonly)


if __name__ == "__main__":
    main()
