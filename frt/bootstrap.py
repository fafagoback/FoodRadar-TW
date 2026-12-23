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
        shutil.copy2(ROOT / "frt/workload.py", ROOT / "src/frt_workload.py")
        replace_file("src/stream_ingest.py", [
            ('    mf=stage/"manifest.json"', '    if shared.get("crawl_scope"):\n        from frt_workload import Ledger\n        Ledger(config).finish(shared["crawl_scope"], discovered, [s for group in by_worker.values() for s in group], batch, response_checks)\n    mf=stage/"manifest.json"'),
        ])
        # Catalog capture, retry, lifecycle and diagnostic logic are inherited from FR.
        replace_file("src/stream_ingest.py", [
            ('    if ingest:\n        stamp=min(j["started_at"] for j in ingest)\n    else:\n        completed=[j["completed_at"] for j in jobs if (re.fullmatch(r"(?:接手(?:[2-9][0-9]*)? )?爬蟲工作機 \\d+(?: / 第 \\d+ 台)?",j["name"]) or j["name"].startswith("接手 01")) and j.get("conclusion") in ("success","failure","cancelled","timed_out") and j.get("completed_at")]\n        if not completed:raise ValueError("No completed crawler timestamp")\n        stamp=max(completed)',
             '    stamp = run.get("created_at")\n    if not stamp:\n        raise ValueError("Cannot establish immutable Raw batch timestamp")'),
            ('        jobs = gh.pages("/actions/runs/" + source_run + "/jobs?filter=all", "jobs")\n        ingest_jobs = [j for j in jobs if j["name"].startswith(("第十六台", "16｜")) and j.get("started_at")]\n        if not ingest_jobs:\n            raise ValueError("Cannot establish immutable Raw batch timestamp")\n        batch = datetime.fromisoformat(min(j["started_at"] for j in ingest_jobs).replace("Z", "+00:00")).astimezone(TW).strftime("%Y%m%d%H%M%S")',
             '        run = gh.get("/actions/runs/" + source_run)\n        created_at = run.get("created_at")\n        if not created_at:\n            raise ValueError("Cannot establish immutable Raw batch timestamp")\n        batch = datetime.fromisoformat(created_at.replace("Z", "+00:00")).astimezone(TW).strftime("%Y%m%d%H%M%S")'),
            ('        ids = state["tasks"]\n        failed = finished_matrix_failures(state)',
             '        ids = state["tasks"]\n        (ROOT / "data/crawl-failure-roster.json").write_text(json.dumps({"run":source_run,"stores":{sid:{"name":s.get("name",""),"store_url":s.get("store_url","")} for sid,s in discovered.items()}},ensure_ascii=False),encoding="utf-8")\n        failed = finished_matrix_failures(state)'),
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
        # FRT static chunks consume plain descriptions immediately. Do not encode
        # the legacy CJK dictionary only to decode it again in the adapter.
        replace_file("src/compact_web_v2.py", [
            ("    c1_chars, c2_chars = adaptive_cjk_build_table(\n        pools.sorted_names + pools.sorted_cats + sorted(all_descs)\n    )",
             "    c1_chars, c2_chars = ([], []) if static else adaptive_cjk_build_table(\n        pools.sorted_names + pools.sorted_cats + sorted(all_descs)\n    )"),
            ("            front_encode_bytes([adaptive_cjk_encode(d, c1_chars, c2_chars) for d in chunk_descs]),",
             "            chunk_descs if static else front_encode_bytes([adaptive_cjk_encode(d, c1_chars, c2_chars) for d in chunk_descs]),"),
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
            ("from state_pack import encode_shop", "from state_pack import encode_shop\nfrom frt_serving_preprocess import latest_for_plan, scoped_for_plan, prepare_shop, encode_prepared"),
            ("    prior=plan.get(\"previous\");retention=", "    latest=latest_for_plan(plan) if plan.get('batch_id') else None\n    prior=plan.get(\"previous\");retention="),
            ("                result[\"frame\"]=[len(frame),hashlib.sha256(raw).hexdigest(),hashlib.sha256(frame).hexdigest()]",
             "                result[\"frame\"]=[len(frame),hashlib.sha256(raw).hexdigest(),hashlib.sha256(frame).hexdigest()]\n"
             "                if latest is not None:\n"
             "                    prepared=encode_prepared(prepare_shop(shop,latest,result['frame'][1], scoped=scoped_for_plan(plan)))\n"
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
            ('def is_old_store_new_item(',
             'SCOPED_RETENTION = timedelta(hours=23)\n\n'
             'def _scoped_recent(store, latest):\n'
             '    seen, end = observed_time(store.get("last_seen")), observed_time(latest)\n'
             '    return bool(seen and end and end - SCOPED_RETENTION <= seen < end and not store.get("missing_streak"))\n\n'
             'def is_old_store_new_item('),
            ('        store_full_rows.append((\n'
             '            store_id, binary_uuid(sid), store.get("name"), store.get("city"),\n'
             '            store.get("locality"), store.get("latitude"), store.get("longitude"),\n'
             '            store.get("rating"), store.get("review_count"),\n'
             '            int(store.get("status") == "active"),\n'
             '        ))\n'
             '        quick_store = [\n'
             '            store_id, store.get("name"), store.get("city"),\n'
             '            store.get("locality"), store.get("latitude"),\n'
             '            store.get("longitude"), store.get("rating"),\n'
             '            store.get("review_count"),\n'
             '            int(store.get("status") == "active"),',
             '        store_current = bool(store.get("last_seen") == latest or (getattr(collection, "scoped", False) and _scoped_recent(store, latest)))\n'
             '        store_active = int(store.get("status") == "active" and store_current)\n'
             '        store_full_rows.append((\n'
             '            store_id, binary_uuid(sid), store.get("name"), store.get("city"),\n'
             '            store.get("locality"), store.get("latitude"), store.get("longitude"),\n'
             '            store.get("rating"), store.get("review_count"),\n'
             '            store_active,\n'
             '        ))\n'
             '        quick_store = [\n'
             '            store_id, store.get("name"), store.get("city"),\n'
             '            store.get("locality"), store.get("latitude"),\n'
             '            store.get("longitude"), store.get("rating"),\n'
             '            store.get("review_count"),\n'
             '            store_active,'),
            ('store.get("last_seen") == latest and item.get("last_seen") == latest',
             'store_current and item.get("last_seen") == store.get("last_seen")'),
            ('            searchable = (store.get("status") == "active"\n'
             '                          and item.get("status") == "active" and effective > 0\n'
             '                          and int(store.get("is_open") or 0) == 1\n'
             '                          and int(item.get("is_open") or 0) == 1)',
             '            searchable = (store_active == 1\n'
             '                          and item.get("status") == "active"\n'
             '                          and item.get("last_seen") == store.get("last_seen")\n'
             '                          and effective > 0\n'
             '                          and int(store.get("is_open") or 0) == 1\n'
             '                          and int(item.get("is_open") or 0) == 1)'),
            ('stock = json.loads(item.get("catalog_web") or "{}")',
             'stock = item.get("catalog_web") or {}\n            if isinstance(stock, str): stock = json.loads(stock)'),
        ])
        replace_file("src/menu_core.py", [
            ('                    # Product belongs to every native section where its UUID appears.\n'
             '                    section_uuid = sec.get("catalogSectionUUID") or it.get("sectionUuid")\n'
             '                    if isinstance(section_uuid, str) and section_uuid:\n'
             '                        converted_item["catalog_web"]["section_uuid"] = section_uuid',
             '                    # Preserve parent section_uuid (from item or group_key) and child subsection_uuid separately.\n'
             '                    item_sec = converted_item["catalog_web"].get("section_uuid")\n'
             '                    item_sub = converted_item["catalog_web"].get("subsection_uuid")\n'
             '                    sec_uuid = sec.get("catalogSectionUUID")\n'
             '                    if not item_sec:\n'
             '                        cand = group_key if isinstance(group_key, str) and len(group_key) == 36 else sec_uuid\n'
             '                        if isinstance(cand, str) and cand:\n'
             '                            converted_item["catalog_web"]["section_uuid"] = cand\n'
             '                    if not item_sub and isinstance(sec_uuid, str) and sec_uuid:\n'
             '                        converted_item["catalog_web"]["subsection_uuid"] = sec_uuid'),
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

        # Record only the returned, durably committed result at the CLI boundary.
        # The shared crawler stays byte-for-byte identical to the pinned FR.
        replace_file("src/batch_crawl.py", [
            ('        run(json.loads((ROOT/"config.json").read_text()),a.index,a.discovery_file)',
             '        receipt = None\n'
             '        if os.getenv("FR_RUNNER_POOL_REPLACEMENT") == "1" and os.getenv("RUNNER_TEMP"):\n'
             '            receipt = Path(os.environ["RUNNER_TEMP"])/"frt-crawl-slot-result"\n'
             '            receipt.unlink(missing_ok=True)\n'
             '        report = run(json.loads((ROOT/"config.json").read_text()),a.index,a.discovery_file)\n'
             '        if receipt is not None:\n'
             '            receipt.write_text(("uploaded" if report["committed"] > 0 else "no_work")+"\\n",encoding="utf-8")'),
        ])

        # FRT runner startup: allow delayed GitHub Artifact indexing and UDP
        # handshakes, without changing direct-only routing or lease semantics.
        # Fail fast when a direct-only coordinator or worker lands behind
        # Symmetric NAT (public_candidates > 1 across >= 2 STUN servers) so
        # wave handoff finishes in seconds instead of stalling 15 workers and
        # exhausting the GitHub Actions API rate limit.
        shutil.copy2(ROOT / "frt/db_precheck.py", ROOT / "src/runner_pool/precheck_db.py")
        replace_file("src/runner_pool/network.py", [
            ('    print("RUNNER_POOL_STUN="+json.dumps({"public_candidates":len(endpoints),"stun_services":len(servers)}),flush=True)',
             '    public_count,stun_count=len(endpoints),len(servers)\n'
             '    print("RUNNER_POOL_STUN="+json.dumps({"public_candidates":public_count,"stun_services":stun_count}),flush=True)'),
            ('    return sorted(endpoints),sorted(servers)',
             '    return sorted(endpoints),sorted(servers),public_count,stun_count'),
            ('        self.endpoints,self.stun_addrs=stun(self.sock)',
             '        _stun=stun(self.sock)\n'
             '        if len(_stun)==4:\n'
             '            self.endpoints,self.stun_addrs,self.public_candidates,self.stun_services=_stun\n'
             '        else:\n'
             '            self.endpoints,self.stun_addrs=_stun\n'
             '            self.public_candidates,self.stun_services=len(self.endpoints),len(self.stun_addrs)'),
            ('        self.secret=X25519PrivateKey.generate()',
             '        _kf=os.getenv("FR_RUNNER_POOL_KEY_FILE")\n'
             '        self.secret=X25519PrivateKey.from_private_bytes(Path(_kf).read_bytes()) if _kf and Path(_kf).is_file() else X25519PrivateKey.generate()'),
        ])
        replace_file("src/runner_pool/service.py", [
            ('        reporter.baseline(pool.status())\n        c.start()',
             '        reporter.baseline(pool.status())\n'
             '        _node=getattr(c,"node",None)\n'
             '        if (getattr(_node,"direct_only",False) is True\n'
             '                and isinstance(getattr(_node,"stun_services",None),int)\n'
             '                and isinstance(getattr(_node,"public_candidates",None),int)\n'
             '                and _node.stun_services>=2 and _node.public_candidates>1):\n'
             '            mark_wave_stop(prefix,"drain")\n'
             '            save(pool,prefix,"checkpoint-000001")\n'
             '            diagnostic("RUNNER_POOL_STARTUP_HANDOFF="+json.dumps({"phase":phase,"reason":"symmetric_nat","public_candidates":_node.public_candidates,"stun_services":_node.stun_services}),\n'
             '                       "中央伺服器位於對稱式 NAT 後方無法直連，立即保存工作池並交由下一輪接手。")\n'
             '            handoff_saved=True\n'
             '            return\n'
             '        c.start()'),
            ('if now-last_jobs>=10:', 'if now-last_jobs>=30:'),
        ])
        replace_file("src/runner_pool/replacement.py", [
            ("self.stop.wait(3)", "self.stop.wait(6)"),
            ('        self.node=Peer(self.physical,self.scope,Path(tempfile.mkdtemp(prefix="fr-replace-worker-")))\n        publish_signal(self.prefix,self.physical,self.node.dir)',
             '        _rt=os.environ.get("RUNNER_TEMP")\n'
             '        _kp=Path(_rt)/f"{self.prefix}-peer-{self.physical}.key" if _rt else None\n'
             '        _ep=Path(_rt)/f"{self.prefix}-peer-{self.physical}.endpoints.json" if _rt else None\n'
             '        _prechecked=bool(_kp and _kp.is_file())\n'
             '        _saved_eps=None\n'
             '        if _prechecked:\n'
             '            os.environ["FR_RUNNER_POOL_KEY_FILE"]=str(_kp)\n'
             '            if _ep and _ep.is_file():\n'
             '                try:_saved_eps=[tuple(x) for x in json.loads(_ep.read_text(encoding="utf-8"))]\n'
             '                except (OSError,ValueError):_saved_eps=None\n'
             '        try:\n'
             '            self.node=Peer(self.physical,self.scope,Path(tempfile.mkdtemp(prefix="fr-replace-worker-")))\n'
             '        finally:\n'
             '            if _prechecked:\n'
             '                os.environ.pop("FR_RUNNER_POOL_KEY_FILE",None)\n'
             '                _kp.unlink(missing_ok=True)\n'
             '            if _ep:_ep.unlink(missing_ok=True)\n'
             '        if (getattr(self.node,"direct_only",False) is True\n'
             '                and isinstance(getattr(self.node,"stun_services",None),int)\n'
             '                and isinstance(getattr(self.node,"public_candidates",None),int)\n'
             '                and self.node.stun_services>=2 and self.node.public_candidates>1):\n'
             '            raise RuntimeError(f"Worker behind symmetric NAT ({self.node.public_candidates}/{self.node.stun_services}); requesting replacement")\n'
             '        if not _prechecked:publish_signal(self.prefix,self.physical,self.node.dir)'),
            ("(900 if recovery else 60)", "(900 if recovery else 180)"),
            ('        while time.monotonic()<deadline:\n'
             '            try:\n'
             '                if recover_signal(self.prefix,0,self.node.dir):break\n'
             '            except (OSError,RuntimeError,subprocess.TimeoutExpired):pass\n'
             '            time.sleep(2)',
             '        while time.monotonic()<deadline:\n'
             '            if pool_draining(self.prefix):raise RuntimeError("Wave stopped for whole-pool restart")\n'
             '            if pool_empty(self.prefix):return False\n'
             '            try:\n'
             '                if recover_signal(self.prefix,0,self.node.dir):break\n'
             '            except (OSError,RuntimeError,subprocess.TimeoutExpired):pass\n'
             '            time.sleep(5)'),
            ("timeout=20 if i==0 else 6", "timeout=20 if i==0 else 15"),
            ('timeout=8)\n        if a.get("terminal")', 'timeout=30)\n        if a.get("terminal")'),
        ])
        replace_file("scripts/load_runner_pool.py", [
            ('def load(phase,source,output,kind,wave=None):\n'
             '    if not source.isdecimal():raise ValueError("Invalid source run")\n'
             '    repo=os.environ["GITHUB_REPOSITORY"]\n'
             '    raw=subprocess.check_output(["gh","api",f"repos/{repo}/actions/runs/{source}/artifacts?per_page=100",\n'
             '                                  "--paginate","--jq",".artifacts[]"],text=True)\n'
             '    rows=[json.loads(line) for line in raw.splitlines() if line.strip()]\n'
             '    chosen=choose(rows,phase,kind,wave)\n'
             '    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)\n'
             '    with tempfile.TemporaryDirectory() as tmp:\n'
             '        for retry in range(5):\n'
             '            try:\n'
             '                subprocess.run(["gh","run","download",source,"--repo",repo,"-n",chosen["name"],"-D",tmp],check=True,timeout=180)\n'
             '                break',
             'def _runtime_helper():\n'
             '    helper=Path(__file__).resolve().parents[1]/".github/actions/fr-dynamic-crawl/artifact.cjs"\n'
             '    return helper if os.environ.get("ACTIONS_RUNTIME_TOKEN") and helper.is_file() else None\n'
             '\n'
             'def _list_runtime():\n'
             '    helper=_runtime_helper()\n'
             '    if not helper:return None\n'
             '    p=subprocess.run(["node",str(helper),"list","","."],capture_output=True,text=True,timeout=120)\n'
             '    if p.returncode:return None\n'
             '    for line in reversed(p.stdout.splitlines()):\n'
             '        if line.startswith("FR_ARTIFACT_RESULT="):\n'
             '            return json.loads(line.split("=",1)[1])\n'
             '    return None\n'
             '\n'
             'def _download_runtime(name,tmp):\n'
             '    helper=_runtime_helper()\n'
             '    if not helper:return False\n'
             '    p=subprocess.run(["node",str(helper),"recover",name,str(tmp)],capture_output=True,text=True,timeout=180)\n'
             '    if p.returncode:return False\n'
             '    for line in reversed(p.stdout.splitlines()):\n'
             '        if line.startswith("FR_ARTIFACT_RESULT="):\n'
             '            return json.loads(line.split("=",1)[1]) is not None\n'
             '    return False\n'
             '\n'
             'def load(phase,source,output,kind,wave=None):\n'
             '    if not source.isdecimal():raise ValueError("Invalid source run")\n'
             '    repo=os.environ["GITHUB_REPOSITORY"]\n'
             '    same_run=source==os.environ.get("GITHUB_RUN_ID","")\n'
             '    rows=_list_runtime() if same_run else None\n'
             '    if rows is None:\n'
             '        for _retry in range(4):\n'
             '            try:\n'
             '                raw=subprocess.check_output(["gh","api",f"repos/{repo}/actions/runs/{source}/artifacts?per_page=100",\n'
             '                                              "--paginate","--jq",".artifacts[]"],text=True)\n'
             '                break\n'
             '            except (subprocess.CalledProcessError,subprocess.TimeoutExpired):\n'
             '                if _retry==3:raise\n'
             '                time.sleep(5*(2**_retry))\n'
             '        rows=[json.loads(line) for line in raw.splitlines() if line.strip()]\n'
             '    chosen=choose(rows,phase,kind,wave)\n'
             '    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)\n'
             '    with tempfile.TemporaryDirectory() as tmp:\n'
             '        for retry in range(5):\n'
             '            try:\n'
             '                if same_run and _download_runtime(chosen["name"],tmp):\n'
             '                    break\n'
             '                subprocess.run(["gh","run","download",source,"--repo",repo,"-n",chosen["name"],"-D",tmp],check=True,timeout=180)\n'
             '                break'),
        ])
        # A bad or truncated worker input is re-downloaded from the exact
        # original Artifact and checked against the seeded plan before use.
        shutil.copy2(ROOT / "frt/db_input_repair.py", ROOT / "src/fr_db/frt_db_input_repair.py")
        replace_file("src/fr_db/dynamic_input.py", [
            ('    if not path.is_relative_to(INPUT_ROOT.resolve()) or not path.is_file():\n'
             '        raise FileNotFoundError("Missing verified local input: "+str(path))\n'
             '    if item.get("bytes") is not None and path.stat().st_size!=item["bytes"]:\n'
             '        raise ValueError("Local input size mismatch")\n'
             '    if verify and digest(path)!=item["sha256"]:\n'
             '        raise ValueError("Local input checksum mismatch")',
             '    if not path.is_relative_to(INPUT_ROOT.resolve()):\n'
             '        raise ValueError("Invalid local input path: "+str(path))\n'
             '    error = None\n'
             '    if not path.is_file():\n'
             '        error = FileNotFoundError("Missing verified local input: "+str(path))\n'
             '    elif item.get("bytes") is not None and path.stat().st_size!=item["bytes"]:\n'
             '        error = ValueError("Local input size mismatch: "+str(relative))\n'
             '    elif verify and digest(path)!=item["sha256"]:\n'
             '        error = ValueError("Local input checksum mismatch: "+str(relative))\n'
             '    if error is not None:\n'
             '        if os.getenv("FRT_DB_REPAIR_ENABLED") == "1":\n'
             '            from frt_db_input_repair import repair_input\n'
             '            return repair_input(INPUT_ROOT, item)\n'
             '        raise error'),
        ])
        replace_file("src/runner_pool/runtime.py", [
            ('    if p.returncode:raise RuntimeError("Runner pool signaling Artifact operation failed")',
             '    if p.returncode:\n'
             '        _detail=(p.stderr or p.stdout or "").strip().splitlines()\n'
             '        _msg=_detail[-1][:300] if _detail else f"exit {p.returncode}"\n'
             '        raise RuntimeError(f"Runner pool signaling Artifact operation failed: {_msg}")'),
        ])
        shutil.copy2(ROOT / "frt/wait_retry.cjs", ROOT / ".github/actions/fr-dynamic-crawl/wait_retry.cjs")
        replace_file(".github/actions/fr-dynamic-crawl/action.yml", [
            ("runs:\n  using: node20\n",
             "outputs:\n"
             "  empty:\n"
             "    description: Pool already empty\n"
             "  retry:\n"
             "    description: Whether to spawn next replacement attempt\n"
             "runs:\n"
             "  using: node20\n"),
        ])
        replace_file(".github/actions/fr-dynamic-crawl/main.cjs", [
            ("const {spawn}=require('node:child_process');\n"
             "const index=process.env.INPUT_INDEX,phase=process.env.INPUT_PHASE;\n"
             "if (!/^\\d+$/.test(index||'') || !['crawl','db','pool-crawl','pool-db'].includes(phase)) throw Error('Invalid worker inputs');\n"
             "const coordinator=phase.startsWith('pool-');\n"
             "const env={...process.env};\n"
             "if(env.FR_RUNNER_POOL_REPLACEMENT==='1' && !coordinator && !/^[1-9]\\d*$/.test(env.FR_RUNNER_POOL_GENERATION||'')) throw Error('Missing Runner generation');\n"
             "if (env.FR_QUEUE_BACKEND==='runner' && !coordinator) env.FR_RUNNER_POOL_WORKER=String(phase==='crawl'?Number(index)+1:Number(index));\n"
             "if (coordinator) env.PYTHONPATH='src'+(env.PYTHONPATH?':'+env.PYTHONPATH:'');\n"
             "const args=coordinator ? ['-m','runner_pool.service','--phase',phase.slice(5),'--pool',env.FR_RUNNER_POOL_FILE||'data/pool.sqlite'] : phase==='crawl' ? ['src/batch_crawl.py','live','--index',index,'--discovery-file','data/discovery/worker-roster.json.zst'] : ['src/fr_db/db_worker.py','live','--index',index,'--plan','data/frt-input/frt-db-plan.json'];",
             "const {spawn}=require('node:child_process');\n"
             "const index=process.env.INPUT_INDEX,phase=process.env.INPUT_PHASE;\n"
             "if (phase==='wait-retry') { require('./wait_retry.cjs'); return; }\n"
             "if (!/^\\d+$/.test(index||'') || !['crawl','db','db-precheck','load-pool','pool-crawl','pool-db'].includes(phase)) throw Error('Invalid worker inputs');\n"
             "const coordinator=phase.startsWith('pool-');\n"
             "const utility=phase==='load-pool';\n"
             "const env={...process.env};\n"
             "if(env.FR_RUNNER_POOL_REPLACEMENT==='1' && !coordinator && !utility && !/^[1-9]\\d*$/.test(env.FR_RUNNER_POOL_GENERATION||'')) throw Error('Missing Runner generation');\n"
             "if (env.FR_QUEUE_BACKEND==='runner' && !coordinator && !utility) env.FR_RUNNER_POOL_WORKER=String(phase==='crawl'?Number(index)+1:Number(index));\n"
             "if (coordinator) env.PYTHONPATH='src'+(env.PYTHONPATH?':'+env.PYTHONPATH:'');\n"
             "if (phase==='db-precheck') env.PYTHONPATH='src:src/fr_db'+(env.PYTHONPATH?':'+env.PYTHONPATH:'');\n"
             "let args;\n"
             "if (coordinator) args=['-m','runner_pool.service','--phase',phase.slice(5),'--pool',env.FR_RUNNER_POOL_FILE||'data/pool.sqlite'];\n"
             "else if (phase==='db-precheck') args=['-m','runner_pool.precheck_db','--plan','data/frt-input/frt-db-plan.json','--index',index];\n"
             "else if (phase==='load-pool') {\n"
             "  args=['scripts/load_runner_pool.py','--phase',env.FR_LOAD_POOL_PHASE||'db','--output',env.FR_LOAD_POOL_OUTPUT||'data/pool.sqlite'];\n"
             "  if (env.FR_LOAD_POOL_WAVE) args.push('--wave',env.FR_LOAD_POOL_WAVE);\n"
             "  if (env.FR_LOAD_POOL_SOURCE_RUN) args.push('--source-run',env.FR_LOAD_POOL_SOURCE_RUN);\n"
             "  if (env.FR_LOAD_POOL_KIND) args.push('--kind',env.FR_LOAD_POOL_KIND);\n"
             "  if (env.FR_LOAD_POOL_OPTIONAL==='1') args.push('--optional');\n"
             "  if (env.FR_LOAD_POOL_FALLBACK_SOURCE) args.push('--fallback-source',env.FR_LOAD_POOL_FALLBACK_SOURCE);\n"
             "} else if (phase==='crawl') args=['src/batch_crawl.py','live','--index',index,'--discovery-file','data/discovery/worker-roster.json.zst'];\n"
             "else args=['src/fr_db/db_worker.py','live','--index',index,'--plan','data/frt-input/frt-db-plan.json'];"),
        ])
        replace_file(".github/actions/fr-pool-worker/action.yml", [
            ("    - name: 下載歷史 DB Artifact\n"
             "      if: ${{ inputs.phase == 'db' }}\n",
             "    - name: 下載大檔前先確認能直連中央伺服器\n"
             "      if: ${{ inputs.phase == 'db' }}\n"
             "      id: db_precheck\n"
             "      uses: ./.github/actions/fr-dynamic-crawl\n"
             "      with:\n"
             "        phase: db-precheck\n"
             "        index: ${{ inputs.index }}\n"
             "    - name: 下載歷史 DB Artifact\n"
             "      if: ${{ inputs.phase == 'db' && steps.db_precheck.outputs.empty != 'true' }}\n"),
            ("      if: ${{ !cancelled() && inputs.phase == 'db' && steps.db_history_first.outcome != 'success' }}\n",
             "      if: ${{ !cancelled() && inputs.phase == 'db' && steps.db_precheck.outcome == 'success' && steps.db_precheck.outputs.empty != 'true' && steps.db_history_first.outcome != 'success' }}\n"),
            ("      if: ${{ inputs.phase == 'db' && inputs.has_current_raw == 'true' }}\n",
             "      if: ${{ inputs.phase == 'db' && steps.db_precheck.outputs.empty != 'true' && inputs.has_current_raw == 'true' }}\n"),
            ("      if: ${{ inputs.phase == 'db' && inputs.has_legacy_index == 'true' }}\n",
             "      if: ${{ inputs.phase == 'db' && steps.db_precheck.outputs.empty != 'true' && inputs.has_legacy_index == 'true' }}\n"),
            ("    - name: 單店動態領取、處理、持久化成果\n"
             "      env:\n",
             "    - name: 單店動態領取、處理、持久化成果\n"
             "      if: ${{ steps.db_precheck.outputs.empty != 'true' }}\n"
             "      env:\n"),
            ("        FOODRADAR_STORE_RETRIES: '5'\n",
             "        FOODRADAR_STORE_RETRIES: '5'\n"
             "        FRT_DB_REPAIR_ENABLED: '1'\n"
             "        FRT_DB_REPAIR_HISTORY_RUN: ${{ inputs.history_run }}\n"
             "        FRT_DB_REPAIR_RAW_RUN: ${{ inputs.raw_run }}\n"),
        ])
        # Preserve the direct runner transport; no external worker or relay.
        replace_file("src/export_static_snapshots.py", [
            ("hub-google/UberEat", settings["hf_repo_id"]),
        ])
        replace_file("web/config.js", [("SINGLE_POINT: true", "SINGLE_POINT: false")])
        replace_file("scripts/cleanup_artifacts.py", [
            ("## FoodRadar 03｜儲存空間清理", "## FRT 03｜儲存空間清理"),
            # The shared core used the old job display title. Identify the
            # actual running handoff step instead; the exact parent, successful
            # DB16 and completed writers are still required by the shared guard.
            ('    gates=[j for j in jobs if j.get("name")=="01｜SB 正式 SQL 完成後才啟動網站 02"]',
             '    gates=[j for j in jobs if any(s.get("name") in ("FRT_HANDOFF｜觸發 02 網站部署", "FRT_HANDOFF｜交接 02 網站及 03 清理", "本 Run SQL 驗證及發布成功才進行 Pages") and s.get("status")=="in_progress" for s in (j.get("steps") or []))]'),
            ('    merges=[j for j in jobs if j.get("name")=="DB 16｜驗收、合併、直接發布 SB"]',
             '    merges=[j for j in jobs if j.get("name") in ("DB 16｜驗收、合併、直接產出靜態分片", "DB 16｜驗收、合併、直接發布 SB")]'),
            ('    pages = sorted((r for rid, r in runs.items() if completed_main(r) and workflow(r)==PAGES\n'
             '                    and any(re.fullmatch(r"frt?-hf-sqlite-\\d+", a["name"])\n'
             '                            and a.get("size_in_bytes",0)>0 for a in by_run.get(rid, []))),\n'
             '                   key=lambda r:r["created_at"],reverse=True)\n'
             '    published=next((r for r in pages if step_ok(get_jobs(r["id"]),"正式部署")),None)',
             '    pages_recent = (api("/actions/workflows/pages.yml/runs?branch=main&status=completed&per_page=30") or {}).get("workflow_runs", [])\n'
             '    pages = sorted({r["id"]: r for r in list(runs.values()) + pages_recent if completed_main(r) and workflow(r)==PAGES}.values(),\n'
             '                   key=lambda r:r["created_at"],reverse=True)\n'
             '    published=next((r for r in pages if step_ok(get_jobs(r["id"]),"資料站驗收通過後提交 HF State/current 指標") or step_ok(get_jobs(r["id"]),"正式部署")),None)'),
            ('                   and any(s.get("name")=="驗證 SQLite 完整性、HF Range，原子啟用 SQLite 與增量 State"',
             '                   and any(s.get("name") in ("DB16 直接產出靜態地理分片", "驗證 SQLite 完整性、HF Range，原子啟用 SQLite 與增量 State")'),
            ('"frt-national-plan","fr-db-source","fr-published-batch","frt-publish-report","foodradar-static-source"',
             '"frt-national-plan","fr-db-source","fr-published-batch","frt-publish-report","foodradar-static-source","fr-db-historical-metadata","frt-static-shards","frt-db16-verification","frt-crawl-scope-audit","frt-workload","frt-failed-stores"'),
        ])

        replace_file("scripts/cleanup_artifacts.py", [
            ('    runs = {rid: api(f"/actions/runs/{rid}") for rid in ids}',
             '    with ThreadPoolExecutor(max_workers=4) as readers:\n        runs = dict(zip(ids, readers.map(lambda rid: api(f"/actions/runs/{rid}"), ids)))'),
            ('    remaining = [a for a in paginated("/actions/artifacts", "artifacts") if not a["expired"]]',
             '    remaining = artifacts if dry else [a for a in paginated("/actions/artifacts", "artifacts") if not a["expired"]]'),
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
        # A project adapter may change deployment and coordinates, never crawl
        # capture, coverage, or product lifecycle logic.
        shared_catalog_files = (
            "src/catalog_complete.py", "src/raw_capture.py",
            "src/distributed_crawl.py", "src/live_crawl_worker.py",
            "src/serving_state.py",
        )
        for path in shared_catalog_files:
            if (ROOT / path).read_bytes() != (old / path).read_bytes():
                raise RuntimeError(f"FRT catalog core diverged from pinned FR: {path}")
        print("FRT_SHARED_CATALOG_CORE=PASS", flush=True)

        # FR native configuration is the authoritative structure; only FRT
        # scanning coordinates and storage identity are overlaid.
        frconfig = json.loads((old / "config.json").read_text(encoding="utf-8"))
        frconfig.update(
            project=settings["project"],
            fr_core_sha=settings["fr_core_sha"],
            fr_web_sha=settings.get("fr_web_sha", sha),
            crawl_hours_tw=settings["crawl_hours_tw"],
            large_store_weight_threshold=settings["large_store_weight_threshold"],
            fr_reader_sha=settings.get("fr_reader_sha",sha),
            catalog_grouping=settings.get("catalog_grouping",False),
            crawl_rate=settings.get("crawl_rate"),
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
