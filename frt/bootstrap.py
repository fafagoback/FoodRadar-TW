#!/usr/bin/env python3
"""Activate the exact, pinned FR source in an FRT Actions workspace.

FR is the *only* source of application code. This repo retains only the UE
coordinate grid, the small national discovery adapter and environment values.
No FR source files are committed to FRT.
"""
import csv
import hashlib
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
EXPECTED_POINTS = 1694
EXPECTED_COORDINATES_SHA256 = "b2f6fadb420dc25982b8c95b2ce4d6cd43c4028173719b5797bbf728c588158c"
EXPECTED_COUNTIES = set("台北市 新北市 基隆市 桃園市 新竹市 新竹縣 苗栗縣 台中市 彰化縣 南投縣 雲林縣 嘉義市 嘉義縣 台南市 高雄市 屏東縣 宜蘭縣 花蓮縣 台東縣 澎湖縣 金門縣 連江縣".split())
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
        raise ValueError(f"UE scan grid must contain {EXPECTED_POINTS} rows; got {len(records)}")
    result = []
    coordinates = set()
    coordinate_digest = hashlib.sha256()
    for index, row in enumerate(records, start=100001):
        ident = str(int(row["id"]))
        if ident != str(index):
            raise ValueError(f"Unexpected v2 UE coordinate ID {ident}")
        lat, lon = float(row["latitude"]), float(row["longitude"])
        if not (10 <= lat <= 27 and 114 <= lon <= 125):
            raise ValueError(f"Invalid Taiwan coordinate {ident}")
        if (lat, lon) in coordinates:
            raise ValueError(f"Duplicate UE coordinate {ident}")
        if row["radius_km"] != "3" or row["is_on_land"].upper() != "TRUE":
            raise ValueError(f"Invalid land-only scan point {ident}")
        coordinates.add((lat, lon))
        coordinate_digest.update(f"{lat:.8f},{lon:.8f}\n".encode("ascii"))
        result.append({
            "id": ident,
            "latitude": lat,
            "longitude": lon,
            "county": row["county"],
        })
    if coordinate_digest.hexdigest() != EXPECTED_COORDINATES_SHA256:
        raise ValueError("UE scan grid differs from the reviewed 1,694-point coverage model")
    if {p["county"] for p in result} != EXPECTED_COUNTIES:
        raise ValueError("UE scan grid must include all 22 counties")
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
        for filename in ("crawl.yml", "pages.yml", "fr-retention.yml", "pool-worker.yml"):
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
        # Retry transient application-level 502/503 on the same page; retain
        # deterministic deep 500 handling and access rejection unchanged.
        replace_file("src/catalog_complete.py", [
            ("and str(failure.get(\"code\") or \"\") in (\"403\", \"500\", \"502\", \"503\")):", "and str(failure.get(\"code\") or \"\") == \"500\"):"),
            ("                data, entries = _catalog_entries(body)\n                global_limiter.record_success()", "                if (isinstance(body, dict) and body.get(\"status\") == \"failure\"\n                        and isinstance(failure, dict)\n                        and str(failure.get(\"code\") or \"\") in (\"502\", \"503\")):\n                    raise ValueError(f\"Catalog application {failure.get('code')}\")\n                data, entries = _catalog_entries(body)\n                global_limiter.record_success()"),
        ])
        # FRT bounded partial catalogs: preserve genuine pages without claiming complete coverage.
        replace_file("src/catalog_complete.py", [
            ("    deferred = None\n    paging = base_data.get(\"catalogSectionPagingInfo\") or {}", "    deferred = None\n    partial_reasons = set()\n    paging = base_data.get(\"catalogSectionPagingInfo\") or {}"),
            ("                    raise _DeepOffsetRejected(\n                        f\"Catalog {section_uuid}/{subsection_uuid} \"\n                        f\"offset {offset}: native code 500\")", "                    if use_probe_first and section_uuid is None and subsection_uuid is None and attempt < 3:\n                        raise ValueError(\"Catalog initial boundary application 500\")\n                    raise _DeepOffsetRejected(\n                        f\"Catalog {section_uuid}/{subsection_uuid} \"\n                        f\"offset {offset}: native code 500\")"),
            ("                    future.set_result(([*base_records, record], [*base_bodies, body]))\n                else:\n                    future.set_result(None)", "                    future.set_result(([*base_records, record], [*base_bodies, body], True))\n                elif use_probe_first:\n                    future.set_result(([*base_records, record], [*base_bodies, body], False))\n                else:\n                    future.set_result(None)"),
            ("                leaf_records, leaf_bodies = boundary\n                mode = \"section_boundary_1000\" if subsection_uuid is None else \"subsection_boundary_1000\"\n                return leaf_records, leaf_bodies, mode, 0", "                leaf_records, leaf_bodies, terminal_boundary = boundary\n                if not terminal_boundary:\n                    partial_reasons.add(\"deep_offset_boundary\")\n                    return leaf_records, leaf_bodies, \"partial_boundary_1000\", 0\n                mode = \"section_boundary_1000\" if subsection_uuid is None else \"subsection_boundary_1000\"\n                return leaf_records, leaf_bodies, mode, 0"),
            ("            raise RuntimeError(\n                f\"Catalog {current_uuid} reached deep-offset boundary; \"", "            if use_probe_first and records and _catalog_skus(bodies):\n                partial_reasons.add(\"deep_offset_boundary\")\n                return records, bodies, \"partial_before_boundary\", 0\n            raise RuntimeError(\n                f\"Catalog {current_uuid} reached deep-offset boundary; \""),
            ("        if missing:\n            raise RuntimeError(\n                f\"Subsections for {current_uuid} omitted {len(missing)} \"\n                f\"previously seen native parent SKUs; refusing partial menu\")", "        if missing:\n            if not use_probe_first:\n                raise RuntimeError(\n                    f\"Subsections for {current_uuid} omitted {len(missing)} \"\n                    f\"previously seen native parent SKUs; refusing partial menu\")\n            partial_reasons.add(\"parent_sku_union\")\n            child_records = records + child_records\n            child_bodies = bodies + child_bodies"),
            ("                if not missing <= unique:\n                    raise RuntimeError(\"Native categories omitted whole-store boundary probe SKUs\")", "                if not missing <= unique:\n                    partial_reasons.add(\"whole_store_sku_union\")\n                    add(0, None, [whole[0]], [whole[1]], \"partial_whole_store_union\", 0)"),
            ("            \"catalog_responses\": responses, \"catalog_complete\": True,\n            \"catalog_section_count\": len(reports),", "            \"catalog_responses\": responses, \"catalog_complete\": not partial_reasons,\n            **({\"catalog_partial\": True, \"catalog_partial_reasons\": sorted(partial_reasons)} if partial_reasons else {}),\n            \"catalog_section_count\": len(reports),"),
        ])
        replace_file("src/raw_capture.py", [
            ("    validate_document(doc)\n    return doc", "    if store.get(\"catalog_partial\") is True:\n        doc[\"catalog_partial\"] = True\n    validate_document(doc)\n    return doc"),
            ("            if store.get(\"catalog_responses\") and store.get(\"catalog_complete\") is not True:\n                raise ValueError(\"Refusing to replay incomplete catalog capture\")", "            if store.get(\"catalog_responses\") and store.get(\"catalog_complete\") is not True:\n                if not (store.get(\"catalog_complete\") is False and store.get(\"catalog_partial\") is True\n                        and store.get(\"catalog_partial_reasons\")\n                        and set(store[\"catalog_partial_reasons\"]) <= {\"deep_offset_boundary\", \"parent_sku_union\", \"whole_store_sku_union\"}\n                        and not store.get(\"inactive\")):\n                    raise ValueError(\"Refusing to replay incomplete catalog capture\")"),
        ])
        replace_file("src/distributed_crawl.py", [
            ("    if store.get(\"catalog_complete\") is not True:\n        raise ValueError(f\"Store catalog not verified: {store.get('store_uuid')}\")", "    if store.get(\"catalog_complete\") is not True:\n        if not (store.get(\"catalog_complete\") is False and store.get(\"catalog_partial\") is True\n                and store.get(\"catalog_responses\") and store.get(\"catalog_unique_skus\", 0) > 0\n                and store.get(\"catalog_partial_reasons\")\n                and set(store[\"catalog_partial_reasons\"]) <= {\"deep_offset_boundary\", \"parent_sku_union\", \"whole_store_sku_union\"}):\n            raise ValueError(f\"Store catalog not verified: {store.get('store_uuid')}\")"),
            ("    successes = [s for s in stores if s.get(\"success\") is True]\n    # No per-error allowlist", "    successes = [s for s in stores if s.get(\"success\") is True]\n    partial_catalogs = [s for s in successes if s.get(\"catalog_partial\") is True]\n    print(\"FRT_PARTIAL_CATALOGS=\" + json.dumps({\"count\": len(partial_catalogs), \"full\": len(successes)-len(partial_catalogs), \"failed\": len(failures)}), flush=True)\n    if not failure_budget_allows(len(failures)+len(partial_catalogs), len(stores)):\n        raise RuntimeError(\"Full catalog coverage below existing 95% publish gate\")\n    # No per-error allowlist"),
        ])
        replace_file("src/serving_state.py", [
            ("        conn.execute(\"INSERT OR REPLACE INTO snapshot_seen_stores VALUES(?,?)\", (sid, catalog_seen))", "        # Partial catalogs give positive item evidence, never disappearance evidence.\n        conn.execute(\"INSERT OR REPLACE INTO snapshot_seen_stores VALUES(?,?)\", (sid, 0 if doc.get(\"catalog_partial\") is True else catalog_seen))"),
        ])
        replace_file("src/catalog_complete.py", [
            ("                except (_DeepOffsetRejected, RuntimeError):\n                    boundary = None", "                except _DeepOffsetRejected:\n                    boundary = None\n                except RuntimeError:\n                    if use_probe_first:\n                        raise\n                    boundary = None"),
            ("            bounded = any(r.get(\"boundary_empty\") for r in records)\n            reports.append({", "            bounded = any(r.get(\"boundary_empty\") for r in records)\n            partial_scope = mode.startswith(\"partial_\") or bool(partial_reasons)\n            reports.append({"),
            ("\"coverage_evidence\": (\"empty_boundary_bounded_scan\" if bounded else", "\"coverage_evidence\": (\"partial_observed_skus\" if partial_scope else \"empty_boundary_bounded_scan\" if bounded else"),
        ])
        # Diagnostic fields only; no extra crawler requests or task-pool writes.
        replace_file("src/raw_capture.py", [
            ("        for attempt in range(1, max_retries + 1):\n            catalog_started = False",
             "        for attempt in range(1, max_retries + 1):\n            result['metadata_attempts'] = attempt\n            catalog_started = False"),
        ])
        replace_file("src/live_crawl_worker.py", [
            ("            # HTTP retry budget is exhausted inside fetch_store_raw.",
             "            if result.get('success') is not True or result.get('error') or result.get('catalog_partial') is True or (result.get('metadata_attempts') or 0) > 1:\n                print('FRT_STORE_CAPTURE='+json.dumps({'store_uuid':sid,'name':discovered[sid].get('name',''),'store_url':discovered[sid].get('store_url',''),'error':result.get('error'),'metadata_attempts':result.get('metadata_attempts'),'catalog_partial':result.get('catalog_partial',False),'catalog_partial_reasons':result.get('catalog_partial_reasons',[]),'success':result.get('success') is True},ensure_ascii=False),flush=True)\n            # HTTP retry budget is exhausted inside fetch_store_raw."),
        ])
        replace_file("src/stream_ingest.py", [
            ('        ids = state["tasks"]\n        failed = finished_matrix_failures(state)',
             '        ids = state["tasks"]\n        (ROOT / "data/crawl-failure-roster.json").write_text(json.dumps({"run":source_run,"stores":{sid:{"name":s.get("name",""),"store_url":s.get("store_url","")} for sid,s in discovered.items()}},ensure_ascii=False),encoding="utf-8")\n        failed = finished_matrix_failures(state)'),
        ])

        replace_file("src/stream_ingest.py", [
            ("    # Report actual job times separately from capture/checkpoint durations.\n    try:", "    # Capture the original discovery timestamp, not a later replay or DB time.\n    discovery_started_at = None\n    # Report actual job times separately from capture/checkpoint durations.\n    try:"),
            ("        discovery_seconds=(max(stamp(j[\"completed_at\"]) for j in discovery_jobs)-min(stamp(j[\"started_at\"]) for j in discovery_jobs)).total_seconds() if discovery_jobs else None", "        discovery_seconds=(max(stamp(j[\"completed_at\"]) for j in discovery_jobs)-min(stamp(j[\"started_at\"]) for j in discovery_jobs)).total_seconds() if discovery_jobs else None\n        prefix = \"店家探索工作機\" if config.get(\"project\") == \"frt\" else \"統一探索設定範圍\"\n        starts = [stamp(j[\"started_at\"]) for j in discovery_jobs if j[\"name\"].startswith(prefix) and int(j.get(\"run_attempt\") or 1) == attempt]\n        if starts:\n            discovery_started_at = min(starts).astimezone(TW).isoformat()"),
            ("    phase_metrics={\"discovery_seconds\":discovery_seconds,", "    phase_metrics={\"discovery_started_at\":discovery_started_at,\"discovery_seconds\":discovery_seconds,"),
        ])
        replace_file("src/distributed_crawl.py", [
            ("complete, partial_replayable=partial_replayable, **options)", "complete, partial_replayable=partial_replayable,\n                           discovery_started_at=(phase_metrics or {}).get(\"discovery_started_at\"), **options)"),
        ])
        replace_file("src/raw_capture.py", [
            ("                       verified_responses=None) -> dict:", "                       verified_responses=None, discovery_started_at=None) -> dict:"),
            ("    if prepared_archive is None:\n        archive_path = root.parent / \"raw-capture.tar.gz\"", "    if discovery_started_at:\n        record[\"discovery_started_at\"] = discovery_started_at\n    if prepared_archive is None:\n        archive_path = root.parent / \"raw-capture.tar.gz\""),
        ])
        replace_file("src/fr_db/hf_plan.py", [
            ("    direct_raw={}\n    legacy_batches=[]", "    direct_raw={}\n    discovery_starts={}\n    legacy_batches=[]"),
            ("        tasks,_=manifest_tasks(manifest)", "        discovery_starts[batch]=manifest.get(\"discovery_started_at\")\n        tasks,_=manifest_tasks(manifest)"),
            ("              \"selected_batches\":selected, \"direct_raw\":direct_raw, \"legacy_batches\":legacy_batches,", "              \"selected_batches\":selected, \"direct_raw\":direct_raw, \"legacy_batches\":legacy_batches,\n              \"discovery_started_at\":discovery_starts.get(selected[-1]) if selected else (previous or {}).get(\"metadata\",{}).get(\"discovery_started_at\"),"),
        ])

        # FRT strict rolling expiry: adapt only the per-store worker, keeping FR
        # and the legacy compact checkpoint source fingerprint unchanged.
        shutil.copy2(ROOT / "frt/entity_retention.py", ROOT / "src/fr_db/frt_entity_retention.py")
        replace_file("src/fr_db/db_store_result.py", [
            ("from storage_lifecycle import _expired", "from storage_lifecycle import _expired\nfrom frt_entity_retention import StrictRetentionStore, retain_shop"),
            ('    part = CompactStore(":memory:", empty=True)', '    part = StrictRetentionStore(":memory:", empty=True)'),
            ("            shop,retention=retain_shop(shop,retention_at)", "            shop,retention=retain_shop(shop,retention_at)\n            part.add_early_expiry(retention)"),
        ])
        expiry_path = ROOT / "src/fr_db/db_store_result.py"
        expiry_source = expiry_path.read_text(encoding="utf-8")
        expiry_start = expiry_source.index("def retain_shop(")
        expiry_end = expiry_source.index("\ndef write_store(", expiry_start)
        expiry_path.write_text(expiry_source[:expiry_start] + expiry_source[expiry_end:], encoding="utf-8")
        # FRT-only adapters: preserve upstream computation, bypass temporary formats.
        replace_file("src/compact_web_v10.py", [
            ("                          delivery_roster, delivery_identity):", "                          delivery_roster, delivery_identity, *, writer_factory=BlockWriter):"),
            ("    writer = BlockWriter(encoder)", "    writer = writer_factory(encoder)"),
        ])
        replace_file("src/fr_db/live_db_worker.py", [
            ("from pool_identity import identity", "from pool_identity import identity\nfrom state_pack import encode_shop"),
            ("                raw=json.dumps({\"store_uuid\":sid,\"shop\":shop},ensure_ascii=False,separators=(\",\",\":\")).encode()\n                (folder/\"shop.json\").write_bytes(raw)\n                result[\"frame\"]=True", "                raw,frame=encode_shop(sid,shop)\n                (folder/\"shop.frame.zst\").write_bytes(frame)\n                result[\"frame\"]=[len(frame),hashlib.sha256(raw).hexdigest(),hashlib.sha256(frame).hexdigest()]"),
            ("            (folder/\"result.json\").write_text(json.dumps(result,ensure_ascii=False,separators=(\",\",\":\")))\n            return folder", "            return folder,result"),
            ("for _,folder in rows:shutil.rmtree(folder)", "for _,(folder,_) in rows:shutil.rmtree(folder)"),
            ("        compressor=zstd.ZstdCompressor(level=9)\n", ""),
            ("                for lease,folder in rows:\n                    result=json.loads((folder/\"result.json\").read_text())\n                    if result[\"frame\"]:\n                        raw=(folder/\"shop.json\").read_bytes()\n                        frame=compressor.compress(raw)\n                        result[\"frame\"]=[frames.tell(),len(frame),hashlib.sha256(raw).hexdigest(),hashlib.sha256(frame).hexdigest()]\n                        frames.write(frame)", "                for lease,(folder,original) in rows:\n                    result=dict(original)\n                    if result[\"frame\"]:\n                        size,raw_sha,frame_sha=result[\"frame\"]\n                        frame=(folder/\"shop.frame.zst\").read_bytes()\n                        if len(frame)!=size or hashlib.sha256(frame).hexdigest()!=frame_sha:raise ValueError(\"Local State frame checksum mismatch\")\n                        result[\"frame\"]=[frames.tell(),size,raw_sha,frame_sha]\n                        frames.write(frame)"),
        ])
        # FRT DB workers prepare local serving records, keeping global IDs/codec on DB16.
        shutil.copy2(ROOT / "frt/serving_preprocess.py", ROOT / "src/fr_db/frt_serving_preprocess.py")
        replace_file("src/relational_overlay_v9.py", [
            ("def project_overlay_inventory(collection, *, include_sql_links=False):",
             "def project_overlay_inventory(collection, *, include_sql_links=False, include_definitions=False):"),
            ("def_rows = [] if include_sql_links else None",
             "def_rows = [] if include_sql_links or include_definitions else None"),
            ("                if include_sql_links:\n                    def_rows.append",
             "                if include_sql_links or include_definitions:\n                    def_rows.append"),
        ])
        # Extract the existing upstream candidate collector, rather than duplicate its semantics.
        token_path = ROOT / "src/compact_web_v2.py"
        token_source = token_path.read_text(encoding="utf-8")
        start = "def _build_token_pools(src: _OverlaySource) -> _TokenPools:\n"
        boundary = "    sorted_names, name_map = _sorted_with_map(used_names)\n"
        if token_source.count(start) != 1 or token_source.count(boundary) != 1:
            raise RuntimeError("FR token pool contract changed")
        begin = token_source.index(start)
        end = token_source.index(boundary, begin)
        fields = ("used_names, used_cats, ts_pool, ptype_pool, ev_pool, pdir_pool, "
                  "avail_pool, npromo_pool, clabel_pool, rprices_pool, price_freq")
        token_source = (token_source[:begin] + "def _collect_token_candidates(src):\n"
                        + token_source[begin+len(start):end] + "    return " + fields + "\n\n\n"
                        + start + "    (" + fields + ") = (getattr(src, 'token_candidates', None)"
                        + " or _collect_token_candidates(src))\n\n" + token_source[end:])
        token_path.write_text(token_source, encoding="utf-8")
        replace_file("src/fr_db/live_db_worker.py", [
            ("from state_pack import encode_shop", "from state_pack import encode_shop\nfrom frt_serving_preprocess import latest_for_plan, prepare_shop, encode_prepared"),
            ("    prior=plan.get(\"previous\");retention=", "    latest=latest_for_plan(plan) if plan.get('batch_id') else None\n    prior=plan.get(\"previous\");retention="),
            ("                result[\"frame\"]=[len(frame),hashlib.sha256(raw).hexdigest(),hashlib.sha256(frame).hexdigest()]",
             "                result[\"frame\"]=[len(frame),hashlib.sha256(raw).hexdigest(),hashlib.sha256(frame).hexdigest()]\n"
             "                if latest is not None:\n"
             "                    prepared=encode_prepared(prepare_shop(shop,latest,result['frame'][1]))\n"
             "                    (folder/'serving.frame.zst').write_bytes(prepared)\n"
             "                    result['serving']=[len(prepared),hashlib.sha256(prepared).hexdigest()]"),
            ('(target/"state.frames.zst").open("wb") as frames:',
             '(target/"state.frames.zst").open("wb") as frames,(target/"serving.frames.zst").open("wb") as serving:'),
            ("                        frames.write(frame)\n                    data=", 
             "                        frames.write(frame)\n"
             "                        if result.get('serving') is not None:\n"
             "                            n,sha=result['serving'];payload=(folder/'serving.frame.zst').read_bytes()\n"
             "                            if len(payload)!=n or hashlib.sha256(payload).hexdigest()!=sha:raise ValueError('Local serving frame checksum mismatch')\n"
             "                            result['serving']=[serving.tell(),n,sha];serving.write(payload)\n"
             "                    data="),
        ])
        # Old DB Artifacts remain accepted for resume; reject unexpected ZIP members.
        replace_file("src/fr_db/download_db_artifacts.py", [
            ("        if set(names) != FILES or len(names) != len(FILES):",
             "        if set(names) not in (FILES, FILES | {'serving.frames.zst'}) or len(names) != len(set(names)):"),
            ("        for name in sorted(FILES):", "        for name in sorted(names):"),
        ])
        # Inventory projection accepts the pre-parsed catalog object from the FRT serving cache.
        replace_file("src/relational_overlay_v9.py", [
            ('stock = json.loads(item.get("catalog_web") or "{}")',
             'stock = item.get("catalog_web") or {}\n            if isinstance(stock, str): stock = json.loads(stock)'),
        ])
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
        ])

        # FRT permits terminal DB failures within its 95% publish budget.
        # Keep retry/reconciliation intact; DB16 validates the final terminal
        # roster and preserves history for explicitly failed stores.
        replace_file("src/runner_pool/recovery_plan.py", [
            ('    if pool.phase=="db" and status.get("failed",0):\n'
             '        raise RuntimeError("Unresolved DB store failures; keep existing website")\n',
             ''),
        ])

        # Shared FR runner transport is used unchanged. No project-specific remote pool adapter.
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
            # The shared core used the old job display title. Identify the
            # actual running handoff step instead; the exact parent, successful
            # DB16 and completed writers are still required by the shared guard.
            ('    gates=[j for j in jobs if j.get("name")=="01｜SB 正式 SQL 完成後才啟動網站 02"]',
             '    gates=[j for j in jobs if any(s.get("name") in ("FRT_HANDOFF｜觸發 02 網站部署", "FRT_HANDOFF｜交接 02 網站及 03 清理", "本 Run SQL 驗證及發布成功才進行 Pages") and s.get("status")=="in_progress" for s in (j.get("steps") or []))]'),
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

        # FRT historical State is independent of the serving SQL publication.
        replace_file("src/fr_db/hf_plan.py", [("def read_current(api, repo, token):\n    if not api.file_exists(repo, RECEIPT, repo_type=\"dataset\"):\n        return migrate_legacy(api,repo,token)\n    file = hf_hub_download(repo, RECEIPT, repo_type=\"dataset\", token=token)\n    current = json.loads(Path(file).read_text(encoding=\"utf-8\"))\n    if (current.get(\"format\") != \"frt-incremental-state-v1\"\n            or not BATCH.fullmatch(str(current.get(\"batch_id\", \"\")))\n            or not isinstance(current.get(\"batches\"), list)):\n        raise ValueError(\"Invalid remote incremental provenance; refusing history loss\")\n    # The published serving SQLite and historical State must identify the same release.\n    live=hf_hub_download(repo,\"DB/current.json\",repo_type=\"dataset\",token=token)\n    pointer=json.loads(Path(live).read_text())\n    if pointer.get(\"batch\")!=current[\"batch_id\"] or pointer.get(\"sha256\")!=current.get(\"db\",{}).get(\"sha256\"):\n        raise ValueError(\"Published DB and historical State do not match\")\n    return current",
             "def read_current(api, repo, token):\n    sys.path.insert(0,str(ROOT/\"frt/sql-serving\"))\n    from state_recovery import recover_history_only\n    current=recover_history_only(api,repo)\n    if current is None:return migrate_legacy(api,repo,token)\n    return current")])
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
            scan_points_csv=settings["scan_points_csv"],
            discovery_scope="custom",
            discovery_points=points,
            discovery_expected_points=len(points),
            max_pages=0,
            # Keep the shared core 60-day DB/checkpoint feature flag unchanged.
            hf_raw_retention_days=settings["hf_raw_retention_days"],
            hf_raw_archive_retention_days=settings["hf_raw_archive_retention_days"],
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
