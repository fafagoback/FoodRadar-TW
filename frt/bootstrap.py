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
FRT_CURRENT_CONTRACT_DIGEST = "03188ab6f4d72fe17ff7aa556202aa4e9832aa77387d8f004c6df4010b13bdbb"
FRT_PRIOR_CHECKPOINT_DIGESTS = (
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
        # The shared crawler and HF utilities now read the project config.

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
                f'        "{FRT_PRIOR_CHECKPOINT_DIGESTS[0]}",\n'
                f'        "{FRT_PRIOR_CHECKPOINT_DIGESTS[1]}",\n'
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
            (
                'REVIEWED_FRAMED_RAW_TRANSITIONS = {\n'
                '    "hub-google/FoodRadar": (\n'
                '        "229c8ad3fee0031b6fb290092f01c7eb86fdd6742a05c4e449c44e109a38ba9d",\n'
                '        "03ff7191e793860b924c7ba1e95110bc485454b3b01197d4e7a4dada323529fc",\n'
                '    ),\n'
                '    "hub-google/Foodradar-TW": (\n'
                '        "03188ab6f4d72fe17ff7aa556202aa4e9832aa77387d8f004c6df4010b13bdbb",\n'
                '        "73999c831d541318c7c14377aa17b459e2394ff7549d991a17ceb50d334809d6",\n'
                '    ),\n'
                '}',
                'REVIEWED_FRAMED_RAW_TRANSITIONS = {\n'
                '    "hub-google/FoodRadar": ((\n'
                '        "229c8ad3fee0031b6fb290092f01c7eb86fdd6742a05c4e449c44e109a38ba9d",\n'
                '        "03ff7191e793860b924c7ba1e95110bc485454b3b01197d4e7a4dada323529fc",\n'
                '    ),),\n'
                '    "hub-google/Foodradar-TW": (\n'
                '        (\n'
                '            "03188ab6f4d72fe17ff7aa556202aa4e9832aa77387d8f004c6df4010b13bdbb",\n'
                '            "73999c831d541318c7c14377aa17b459e2394ff7549d991a17ceb50d334809d6",\n'
                '        ),\n'
                '        (\n'
                '            "8ab9f58be8eb50149fae42c2b27aac02902bdcd98298db099ac490d7a0c0cff1",\n'
                '            "03188ab6f4d72fe17ff7aa556202aa4e9832aa77387d8f004c6df4010b13bdbb",\n'
                '        ),\n'
                '    ),\n'
                '}',
            ),
            (
                '    transition=REVIEWED_FRAMED_RAW_TRANSITIONS.get(meta.get("repo_id"))\n'
                '    if fmt=="foodradar-checkpoint-v4" and transition==(current,meta.get("contract_digest")):',
                '    transitions=REVIEWED_FRAMED_RAW_TRANSITIONS.get(meta.get("repo_id"),())\n'
                '    if fmt=="foodradar-checkpoint-v4" and (current,meta.get("contract_digest")) in transitions:',
            ),
        ])

        # FRT pool traffic uses Data API SQL RPC, never Edge Functions.
        shutil.copy2(ROOT / "frt/pool_rpc.py", ROOT / "src/frt_pool_rpc.py")
        replace_file("src/sb_task_pool.py", [
            ('from oidc_rpc import OIDCRpcClient', 'from oidc_rpc import OIDCRpcClient\nfrom frt_pool_rpc import ENDPOINT as FRT_POOL_RPC_ENDPOINT'),
            ('return "https://unapiwajmgqqtdkixaab.supabase.co/functions/v1/" + endpoint, audience',
             'return FRT_POOL_RPC_ENDPOINT, audience'),
        ])
        replace_file("src/db_task_pool.py", [
            ('ENDPOINT = "https://unapiwajmgqqtdkixaab.supabase.co/functions/v1/foodradar-db-pool"',
             'from frt_pool_rpc import ENDPOINT'),
        ])
        replace_file("src/oidc_rpc.py", [
            ('payload = {"op": op, "args": args}',
             'from frt_pool_rpc import ENDPOINT, PHASE, PUBLISHABLE_KEY\n'
             '        payload = {"op": op, "args": args}\n'
             '        if self.endpoint == ENDPOINT:\n'
             '            payload["phase"] = PHASE[self.audience]'),
            ('                    try:\n                        if self.send_json:',
             '                    if self.endpoint == ENDPOINT:\n'
             '                        headers["apikey"] = PUBLISHABLE_KEY\n'
             '                    try:\n                        if self.send_json:'),
        ])
        replace_file("scripts/fr_clear_task_pool.py", [
            ('ENDPOINT = "https://unapiwajmgqqtdkixaab.supabase.co/functions/v1/fr-task-pool-clear"',
             'from frt_pool_rpc import ENDPOINT, PUBLISHABLE_KEY'),
            ('foodradar:task-pool-clear', 'foodradar-tw:task-pool-clear'),
            ('"Content-Type": "application/json",\n    }, b"{}")',
             '"Content-Type": "application/json",\n'
             '        "apikey": PUBLISHABLE_KEY,\n'
             '    }, b\'{"phase":"clear","op":"clear","args":{}}\')'),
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
        replace_file("scripts/cleanup_artifacts.py", [
            ("## FoodRadar 03｜儲存空間清理", "## FRT 03｜儲存空間清理"),
        ])

        # FRT production also reads the live HF pointer; check the actual
        # deployed reader before removing older data, without requiring a
        # Cloudflare code deployment for every new data batch.
        shutil.copy2(ROOT / "frt/retention_guard.py", ROOT / "src/fr_db/retention_guard.py")
        replace_file("src/fr_db/hf_cleanup.py", [
            ("    return version\n", "    if repo.lower() == 'hub-google/foodradar-tw':\n"
             "        from retention_guard import require_cloudflare_reader\n"
             "        require_cloudflare_reader(db_pointer, repo)\n"
             "    return version\n"),
            ('if targets and os.getenv("GITHUB_REPOSITORY") and os.getenv("GH_TOKEN"):',
             'if os.getenv("FRT_ALLOW_HISTORY_SQUASH") == "true" and os.getenv("GITHUB_REPOSITORY") and os.getenv("GH_TOKEN"):'),
        ])
        # Existing shared cleanup test mocks only the GitHub Pages response.
        # Retain its original scope and separately test the FRT production gate.
        replace_file("src/fr_db/tests/test_hf_cleanup.py", [
            ("require_deployed_db(db)", 'require_deployed_db(db, repo="hub-google/FoodRadar")'),
        ])

        # Shared FR frontend tests now verify the actual store map hyperlink.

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

        # The next DB plan checks the active SB generation rather than an obsolete HF serving file.
        replace_file("src/fr_db/hf_plan.py", [
            ('    live=hf_hub_download(repo,"DB/current.json",repo_type="dataset",token=token)\n'
             '    pointer=json.loads(Path(live).read_text())',
             '    if current.get("db",{}).get("backend")=="supabase":\n'
             '        from urllib.request import Request,urlopen\n'
             '        endpoint=json.loads((ROOT/"config.json").read_text())["sql_serving"]["endpoint"]\n'
             '        from runpy import run_path\n'
             '        public_key=run_path(str(ROOT/"frt/sql-serving/publish.py"))["PUBLISHABLE_KEY"]\n'
             '        req=Request(endpoint,data=b\'{"method":"version","args":[]}\',headers={"Content-Type":"application/json","apikey":public_key})\n'
             '        with urlopen(req,timeout=30) as response: pointer=json.load(response)["data"]\n'
             '    else:\n'
             '        live=hf_hub_download(repo,"DB/current.json",repo_type="dataset",token=token)\n'
             '        pointer=json.loads(Path(live).read_text())')
        ])
        # FR native configuration is the authoritative structure; only FRT
        # scanning coordinates and storage identity are overlaid.
        frconfig = json.loads((old / "config.json").read_text(encoding="utf-8"))
        frconfig.update(
            project=settings["project"],
            fr_reader_sha=settings.get("fr_reader_sha",sha),
            sql_serving=settings.get("sql_serving",{}),
            serving_format=settings.get("serving_format","v9"),
            v10_reader=settings.get("v10_reader",False),
            catalog_grouping=settings.get("catalog_grouping",False),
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
