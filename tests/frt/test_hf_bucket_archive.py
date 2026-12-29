"""Regression tests for FRT HF Storage Bucket archive, LPT sharding, Range reads, restore, and cleanup integration."""
from __future__ import annotations

from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "frt" / "sql-serving"))

from hf_bucket_archive import (
    DETERMINISTIC_SHARD_SCHEME,
    LocalRangeReader,
    LocalRawDirBatchSource,
    RemoteZipRangeReader,
    StagingZipBatchSource,
    assemble_archive_manifest,
    build_archive_shard,
    build_deterministic_raw_shard,
    compute_due_compact_windows,
    compute_due_tiered_compaction,
    deterministic_shard_id,
    empty_ledger,
    extract_legacy_archive_for_shards,
    merge_sorted_shard_packs,
    pack_manifest_bundle,
    pack_staging_zip,
    plan_archive_shards,
    restore_batch_from_archive_dir,
    select_expired_bucket_entries,
    select_stage_candidates,
    sha256_bytes,
    sha256_file,
    unpack_staging_zip,
    verified_archived_batches,
    verify_staging_zip,
    worker_shard_ids,
)
from raw_archive import FramedRawReader, FramedRawWriter
from cleanup import selection, STATE, COMPUTED, PENDING
import frt_crypto
import hf_bucket_archive as archive

TW = timezone(timedelta(hours=8))


def _make_raw_batch(
    root: Path,
    batch_id: str,
    stores_payloads: dict[str, list[tuple[str, bytes]]],
    *,
    non_db: list[tuple[str, bytes]] | None = None,
    extras: dict[str, bytes] | None = None,
) -> Path:
    batch_dir = root / batch_id
    batch_dir.mkdir(parents=True, exist_ok=True)
    writer = FramedRawWriter(batch_dir / "capture.frames.zst", batch_dir / "capture.index.json.zst")
    responses: dict[str, str] = {}
    for sid, items in stores_payloads.items():
        members = []
        for rname, body in items:
            sha = sha256_bytes(body)
            responses[rname] = sha
            members.append((rname, body, sha))
        writer.add_store_group(sid, members)
    for rname, body in non_db or []:
        sha = sha256_bytes(body)
        responses[rname] = sha
        writer.add_non_db(rname, body, sha)
    finfo = writer.finalize(batch_id=batch_id)
    manifest = {
        "format": "foodradar-immutable-http-body-v2",
        "batch_id": batch_id,
        "archive_path": f"Raw/{batch_id}/capture.frames.zst",
        "index_path": f"Raw/{batch_id}/capture.index.json.zst",
        "frames_sha256": finfo["frames_sha256"],
        "index_sha256": finfo["index_sha256"],
        "archive_sha256": finfo["frames_sha256"],
        "responses": responses,
    }
    (batch_dir / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    for rel, content in (extras or {}).items():
        p = batch_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    return batch_dir


class BucketArchiveTests(unittest.TestCase):
    def test_staging_zip_pack_verify_range_read_and_unpack(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sid = "11111111-1111-1111-1111-111111111111"
            body = json.dumps({"store": sid, "items": ["beef"] * 100}).encode("utf-8")
            raw_dir = _make_raw_batch(
                tmp_path / "raw",
                "20261226060000",
                {sid: [(f"store-{sid}.body", body)]},
                extras={"manifest-before-policy.json": b'{"legacy":true}'},
            )
            zpath = tmp_path / "20261226060000.frtraw.zip"
            meta = pack_staging_zip("20261226060000", raw_dir, zpath)
            self.assertEqual(meta["batch_id"], "20261226060000")
            verify_staging_zip(zpath)

            # Verify RemoteZipRangeReader can read index and frame sub-range without full unpack.
            with RemoteZipRangeReader(LocalRangeReader(zpath)) as rzr:
                self.assertIn("capture.frames.zst", rzr.members)
                self.assertIn("manifest.json.zst", rzr.members)
                self.assertIn("extras/manifest-before-policy.json.zst", rzr.members)

            unpacked = tmp_path / "unpacked"
            unpack_staging_zip(zpath, unpacked)
            for fname in ("manifest.json", "capture.frames.zst", "capture.index.json.zst", "manifest-before-policy.json"):
                self.assertEqual(sha256_file(raw_dir / fname), sha256_file(unpacked / fname))

    def test_lpt_sharding_cross_day_compact_and_bit_for_bit_restore_with_db16_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            shared_menu = [{"id": i, "name": f"Dish {i}", "price": 120 + i} for i in range(150)]
            big_store = "00000000-0000-0000-0000-000000000001"
            small_a = "00000000-0000-0000-0000-000000000002"
            small_b = "00000000-0000-0000-0000-000000000003"
            identical_body = json.dumps({"static": True, "menu": shared_menu[:40]}).encode("utf-8")

            batches = ["20261225060000", "20261226060000", "20261227060000"]
            zip_paths = {}
            raw_dirs = {}
            for idx, bid in enumerate(batches):
                big_body = json.dumps({"ts": idx, "menu": shared_menu * 4}).encode("utf-8")
                small_a_body = json.dumps({"ts": idx, "menu": shared_menu[:30]}).encode("utf-8")
                raw_dirs[bid] = _make_raw_batch(
                    tmp_path / "raw",
                    bid,
                    {
                        big_store: [(f"menu-{big_store}.body", big_body)],
                        small_a: [(f"menu-{small_a}.body", small_a_body)],
                        small_b: [(f"menu-{small_b}.body", identical_body)],
                    },
                    non_db=[("feed-01.body", b'{"feed":1}')],
                    extras={"manifest-before-policy.json": b'{"old":1}'} if idx == 0 else None,
                )
                zp = tmp_path / "staging" / f"{bid}.frtraw.zip"
                pack_staging_zip(bid, raw_dirs[bid], zp)
                zip_paths[bid] = zp

            # Build archive via StagingZipBatchSource (exercising RangeReader over ZIP_STORED).
            sources = [
                StagingZipBatchSource(bid, lambda p=zip_paths[bid]: LocalRangeReader(p))
                for bid in batches
            ]
            try:
                plan = plan_archive_shards(sources, num_shards=2)
                # LPT should separate big_store from the smaller stores across the 2 shards.
                self.assertEqual(len(plan["shard_estimated_raw_bytes"]), 2)
                self.assertTrue(all(x > 0 for x in plan["shard_estimated_raw_bytes"]))

                arch_dir = tmp_path / "archive"
                arch_dir.mkdir()
                shards = []
                for sid in range(2):
                    s = build_archive_shard(
                        sid, plan, sources,
                        arch_dir / f"pack-{sid:02d}.frtarc.zst",
                        arch_dir / f"shard-{sid:02d}.meta.json.zst",
                        work_dir=tmp_path,
                    )
                    shards.append(s)
                total_dedup = sum(s["dedup_hits"] for s in shards)
                self.assertGreaterEqual(total_dedup, 4)  # identical_body (2 hits) + feed-01 (2 hits)

                b_infos = []
                for src in sources:
                    mzst, msha, mbytes = src.read_manifest_zst()
                    mrel = f"manifests/{src.batch_id}.manifest.json.zst"
                    (arch_dir / mrel).parent.mkdir(parents=True, exist_ok=True)
                    (arch_dir / mrel).write_bytes(mzst)
                    ex_infos = []
                    for ex in src.list_extras():
                        erel = f"extras/{src.batch_id}/{ex['original_path']}.zst"
                        (arch_dir / erel).parent.mkdir(parents=True, exist_ok=True)
                        (arch_dir / erel).write_bytes(ex["data_zst"])
                        ex_infos.append({
                            "original_path": ex["original_path"],
                            "archive_member": erel,
                            "original_sha256": ex["original_sha256"],
                            "original_bytes": ex["original_bytes"],
                        })
                    b_infos.append({
                        "batch_id": src.batch_id,
                        "manifest_member": mrel,
                        "manifest_sha256": msha,
                        "manifest_bytes": mbytes,
                        "extras": ex_infos,
                    })
                assemble_archive_manifest("20261225-20261227", "2026-12-25", "2026-12-27", b_infos, shards, arch_dir / "manifest.json.zst")
            finally:
                for s in sources:
                    s.close()

            # Restore every batch with DB16 Raw rebuild and verify bit-for-bit equality against original!
            for bid in batches:
                out_dir = tmp_path / "restored" / bid
                res = restore_batch_from_archive_dir(arch_dir, bid, out_dir, rebuild_raw=True)
                self.assertEqual(res["restored_responses"], 4)
                self.assertEqual(sha256_file(raw_dirs[bid] / "manifest.json"), sha256_file(out_dir / "manifest.json"))
                if bid == batches[0]:
                    self.assertEqual(
                        sha256_file(raw_dirs[bid] / "manifest-before-policy.json"),
                        sha256_file(out_dir / "manifest-before-policy.json"),
                    )
                with FramedRawReader(raw_dirs[bid] / "capture.frames.zst", raw_dirs[bid] / "capture.index.json.zst") as orig_r, \
                     FramedRawReader(out_dir / "capture.frames.zst", out_dir / "capture.index.json.zst") as new_r:
                    self.assertEqual(set(orig_r.entries), set(new_r.entries))
                    for rname in orig_r.entries:
                        self.assertEqual(orig_r.extractfile(rname).read(), new_r.extractfile(rname).read())

            # Exercise the remote CLI with encrypted downloads and force the body spool onto disk.
            class LocalArchiveBucket:
                def download_bucket_files(self, bucket, *, files, raise_on_missing_files):
                    assert bucket == "local/archive" and raise_on_missing_files
                    for remote, destination in files:
                        frt_crypto.encrypt_file(arch_dir / remote.removeprefix("archives/test/"), destination,
                                                context="hf-archive")

            ledger = {"archives": {"test": {"prefix": "archives/test/", "batches": batches,
                                            "manifest_sha256": sha256_file(arch_dir / "manifest.json.zst")}}}
            destination = tmp_path / "remote-restored"
            output = io.StringIO()
            with (
                patch.object(archive, "_hf_api", return_value=LocalArchiveBucket()),
                patch.object(archive, "read_bucket_ledger", return_value=ledger),
                patch.object(archive, "RESTORE_SPOOL_MEMORY_BYTES", 1),
                patch.dict("os.environ", {"FRT_DATA_KEY": "local-test-key-not-for-production"}),
                redirect_stdout(output),
            ):
                archive.cmd_restore(SimpleNamespace(bucket_id="local/archive", batch=batches[0], out=destination,
                                                    local_archive_dir=None, rebuild_raw=True))
            for name in ("manifest.json", "capture.frames.zst", "capture.index.json.zst", "manifest-before-policy.json"):
                self.assertEqual((destination / name).read_bytes(),
                                 (tmp_path / "restored" / batches[0] / name).read_bytes())
            for phase in ("download", "decrypt", "checksum", "unpack-shard", "rebuild-shard", "finalize-raw"):
                self.assertIn(f"phase={phase} event=done", output.getvalue())

            # Fail-Closed tamper check: flipping 1 byte in pack-00 must raise ValueError.
            p0 = arch_dir / "pack-00.frtarc.zst"
            corrupted = bytearray(p0.read_bytes())
            corrupted[-1] ^= 0xFF
            p0.write_bytes(bytes(corrupted))
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                restore_batch_from_archive_dir(arch_dir, batches[0], tmp_path / "tampered", rebuild_raw=False)

    def test_watermark_batches_proof_schedule_anchor_and_180d_expiration(self):
        state = {
            "batch_id": "20261227060000",
            "batches": [
                ["20261226060000", "2026-12-26T06:00:00+08:00", 10, 10, 0, 0],
                ["20261227060000", "2026-12-27T06:00:00+08:00", 10, 10, 0, 0],
            ],
        }
        paths = [
            "Raw/20261225060000/manifest.json",  # not in state['batches'] -> must NOT be staged
            "Raw/20261225060000/capture.index.json.zst",
            "Raw/20261225060000/capture.frames.zst",
            "Raw/20261226060000/manifest.json",  # already staged -> skip
            "Raw/20261226060000/capture.index.json.zst",
            "Raw/20261226060000/capture.frames.zst",
            "Raw/20261227060000/manifest.json",  # eligible
            "Raw/20261227060000/capture.index.json.zst",
            "Raw/20261227060000/capture.frames.zst",
            "Raw/20261227120000/manifest.json",  # > watermark (running crawl) -> must NOT be staged
            "Raw/20261227120000/capture.index.json.zst",
            "Raw/20261227120000/capture.frames.zst",
        ]
        ledger = empty_ledger()
        ledger["staging"]["20261226060000"] = {
            "remote_path": "staging/20261226060000.frtraw.zip",
            "zip_sha256": "a" * 64,
            "verified": True,
        }
        self.assertEqual(select_stage_candidates(paths, state, ledger), ["20261227060000"])
        self.assertEqual(verified_archived_batches(ledger), {"20261226060000"})

        # Fixed 14-day TW anchor check: anchor=2026-12-28 -> window 2026-12-28..2027-01-10.
        ledger["staging"]["20261229060000"] = {
            "remote_path": "staging/20261229060000.frtraw.zip",
            "zip_sha256": "b" * 64,
            "verified": True,
        }
        # On 2027-01-10 00:00 TW, window 2026-12-28..2027-01-10 is NOT complete yet (only prior window 2026-12-14..2026-12-27 is).
        due_before = compute_due_compact_windows(ledger, datetime(2027, 1, 10, 0, 0, tzinfo=TW), anchor_date_tw="2026-12-28")
        self.assertEqual([w["archive_id"] for w in due_before], ["20261214-20261227"])
        # On 2027-01-11 00:00 TW, window 2026-12-28..2027-01-10 IS complete!
        due_after = compute_due_compact_windows(ledger, datetime(2027, 1, 11, 0, 0, tzinfo=TW), anchor_date_tw="2026-12-28")
        self.assertEqual([w["archive_id"] for w in due_after], ["20261214-20261227", "20261228-20270110"])

        # 180-day expiration check (uses window_end_tw and covers uncompacted staging).
        ledger["archives"]["history-20261126-20261227"] = {
            "window_start_tw": "2026-11-26",
            "window_end_tw": "2026-12-27",
            "batches": ["20261126060000", "20261227060000"],
            "manifest_sha256": "c" * 64,
            "verified": True,
        }
        now_180 = datetime(2027, 6, 25, 0, 0, tzinfo=TW)  # 2026-12-27 + 180 days = 2027-06-25 -> NOT expired yet
        exp_at_180 = select_expired_bucket_entries(ledger, "20270625060000", now_180, retention_days=180)
        self.assertEqual(exp_at_180["archives"], [])
        self.assertEqual(exp_at_180["staging"], ["20261226060000"])  # 181 days old

        now_181 = datetime(2027, 6, 26, 0, 0, tzinfo=TW)
        exp_at_181 = select_expired_bucket_entries(ledger, "20270626060000", now_181, retention_days=180)
        self.assertEqual(exp_at_181["archives"], ["history-20261126-20261227"])

    def test_cleanup_selection_retires_only_verified_and_proven_bucket_batches(self):
        st = {
            "format": "frt-incremental-state-v1",
            "retention_days": 60,
            "batch_id": "20261227060000",
            "batches": ["20261226060000", "20261227060000"],
            "db": {"backend": "cf-static", "batch": "20261227060000"},
            "state": {k: {"path": f"State/versions/20261227060000/1/{k}.zst"} for k in ("pack", "index")},
        }
        paths = {
            STATE,
            *[v["path"] for v in st["state"].values()],
            "Raw/20261225060000/manifest.json",  # archived in bucket, but NOT in state['batches'] -> keep!
            "Raw/20261226060000/manifest.json",  # archived + proven -> retire!
            "Raw/20261227060000/manifest.json",  # NOT archived yet -> keep!
            "Raw/20261227120000/manifest.json",  # > watermark -> keep!
        }
        now = datetime(2026, 12, 27, 14, 0, tzinfo=TW)
        targets = selection(
            paths,
            st,
            now,
            archived_batches={"20261225060000", "20261226060000", "20261227120000"},
        )
        self.assertEqual(targets, ["Raw/20261226060000/manifest.json"])

    def test_tiered_planner_one_shot_cascading_and_safety_holds(self):
        def raw_files(bid: str) -> list[str]:
            return [
                f"Raw/{bid}/manifest.json",
                f"Raw/{bid}/capture.index.json.zst",
                f"Raw/{bid}/capture.frames.zst",
            ]

        # 1) 2027-01-16 02:30 TW: L1 half-month covers 2027-01-01..2027-01-15 ONLY (never includes 01-16).
        ledger = empty_ledger()
        state_0116 = {
            "batch_id": "20270116060000",
            "batches": ["20270101060000", "20270115180000", "20270116060000"],
        }
        paths_0116 = raw_files("20270101060000") + raw_files("20270115180000") + raw_files("20270116060000")
        res = compute_due_tiered_compaction(ledger, paths_0116, state_0116, datetime(2027, 1, 16, 2, 30, tzinfo=TW))
        self.assertEqual(len(res["due"]), 1)
        w = res["due"][0]
        self.assertEqual((w["tier"], w["archive_id"]), ("L1", "L1-2027-01-H1"))
        self.assertEqual((w["window_start_tw"], w["window_end_tw"]), ("2027-01-01", "2027-01-15"))
        self.assertEqual(w["live_raw_batches"], ["20270101060000", "20270115180000"])

        # Safety hold: if 2027-01-15 18:00 is still crawling (> watermark), HOLD L1-2027-01-H1!
        state_late = {"batch_id": "20270115120000", "batches": ["20270101060000", "20270115120000"]}
        res_held = compute_due_tiered_compaction(ledger, paths_0116, state_late, datetime(2027, 1, 16, 2, 30, tzinfo=TW))
        self.assertEqual(res_held["due"], [])
        self.assertEqual(res_held["held"][0]["reason"], "pending_live_batches_in_window")

        # 2) 2027-02-01 02:30 TW: one-shot L2 monthly directly consumes L1-2027-01-H1 + live/Raw(01/16..01/31) (NO H2!).
        ledger["archives"]["L1-2027-01-H1"] = {
            "tier": "L1",
            "prefix": "archives/L1/2027-01-H1/",
            "window_start_tw": "2027-01-01",
            "window_end_tw": "2027-01-15",
            "batches": ["20270101060000", "20270115180000"],
            "manifest_sha256": "a" * 64,
            "verified": True,
        }
        state_0201 = {
            "batch_id": "20270131180000",
            "batches": ["20270116060000", "20270131180000"],
        }
        paths_0201 = raw_files("20270116060000") + raw_files("20270131180000")
        res_0201 = compute_due_tiered_compaction(ledger, paths_0201, state_0201, datetime(2027, 2, 1, 2, 30, tzinfo=TW))
        self.assertEqual(len(res_0201["due"]), 1)
        w2 = res_0201["due"][0]
        self.assertEqual((w2["tier"], w2["archive_id"]), ("L2", "L2-2027-01"))
        self.assertEqual((w2["window_start_tw"], w2["window_end_tw"]), ("2027-01-01", "2027-01-31"))
        self.assertEqual(w2["source_archives"], ["L1-2027-01-H1"])
        self.assertEqual(w2["live_raw_batches"], ["20270116060000", "20270131180000"])

        # 3) 2027-07-01 02:30 TW: one-shot L3 half-year consumes L2(01..05) + L1(06-H1) + live/Raw(06/16..06/30) (NO L2-06!).
        ledger_s1 = empty_ledger()
        for m in range(1, 6):
            ledger_s1["archives"][f"L2-2027-{m:02d}"] = {
                "tier": "L2",
                "prefix": f"archives/L2/2027-{m:02d}/",
                "batches": [f"2027{m:02d}01060000", f"2027{m:02d}28180000"],
                "manifest_sha256": "b" * 64,
                "verified": True,
            }
        ledger_s1["archives"]["L1-2027-06-H1"] = {
            "tier": "L1",
            "prefix": "archives/L1/2027-06-H1/",
            "batches": ["20270601060000", "20270615180000"],
            "manifest_sha256": "c" * 64,
            "verified": True,
        }
        state_0701 = {"batch_id": "20270630180000", "batches": ["20270616060000", "20270630180000"]}
        paths_0701 = raw_files("20270616060000") + raw_files("20270630180000")
        res_0701 = compute_due_tiered_compaction(ledger_s1, paths_0701, state_0701, datetime(2027, 7, 1, 2, 30, tzinfo=TW))
        self.assertEqual(len(res_0701["due"]), 1)
        w3 = res_0701["due"][0]
        self.assertEqual((w3["tier"], w3["archive_id"]), ("L3", "L3-2027-S1"))
        self.assertEqual((w3["window_start_tw"], w3["window_end_tw"]), ("2027-01-01", "2027-06-30"))
        self.assertEqual(len(w3["source_archives"]), 6)  # 5 monthly + 1 half-month
        self.assertEqual(w3["live_raw_batches"], ["20270616060000", "20270630180000"])

        # 4) 2028-01-01 02:30 TW: one-shot L4 yearly consumes L3-S1 + L2(07..11) + L1(12-H1) + live/Raw(12/16..12/31) (NO S2/L2-12!).
        ledger_y = empty_ledger()
        ledger_y["archives"]["L3-2027-S1"] = {
            "tier": "L3",
            "prefix": "archives/L3/2027-S1/",
            "batches": ["20270101060000", "20270630180000"],
            "manifest_sha256": "d" * 64,
            "verified": True,
        }
        for m in range(7, 12):
            ledger_y["archives"][f"L2-2027-{m:02d}"] = {
                "tier": "L2",
                "prefix": f"archives/L2/2027-{m:02d}/",
                "batches": [f"2027{m:02d}01060000", f"2027{m:02d}28180000"],
                "manifest_sha256": "e" * 64,
                "verified": True,
            }
        ledger_y["archives"]["L1-2027-12-H1"] = {
            "tier": "L1",
            "prefix": "archives/L1/2027-12-H1/",
            "batches": ["20271201060000", "20271215180000"],
            "manifest_sha256": "f" * 64,
            "verified": True,
        }
        state_2028 = {"batch_id": "20271231180000", "batches": ["20271216060000", "20271231180000"]}
        paths_2028 = raw_files("20271216060000") + raw_files("20271231180000")
        res_2028 = compute_due_tiered_compaction(ledger_y, paths_2028, state_2028, datetime(2028, 1, 1, 2, 30, tzinfo=TW))
        self.assertEqual(len(res_2028["due"]), 1)
        w4 = res_2028["due"][0]
        self.assertEqual((w4["tier"], w4["archive_id"]), ("L4", "L4-2027"))
        self.assertEqual((w4["window_start_tw"], w4["window_end_tw"]), ("2027-01-01", "2027-12-31"))
        self.assertEqual(len(w4["source_archives"]), 7)  # S1 + 5 monthly + 12-H1
        self.assertEqual(w4["live_raw_batches"], ["20271216060000", "20271231180000"])

    def test_tiered_planner_partial_2026_startup_compatibility_and_permanent_retention(self):
        # Simulate 2027-01-01 with ONLY legacy history-20261126-20261227 + 1 staging zip + 12/28..31 live/Raw!
        ledger = empty_ledger()
        ledger["archives"]["history-20261126-20261227"] = {
            "prefix": "archives/history-20261126-20261227/",
            "window_start_tw": "2026-11-26",
            "window_end_tw": "2026-12-27",
            "batches": ["20261126060000", "20261227180000"],
            "manifest_sha256": "a" * 64,
            "verified": True,
        }
        ledger["staging"]["20261228060534"] = {
            "remote_path": "staging/20261228060534.frtraw.zip",
            "zip_sha256": "b" * 64,
            "verified": True,
        }
        state = {
            "batch_id": "20261231180000",
            "batches": ["20261228060534", "20261229120000", "20261231180000"],
        }
        paths = [
            "Raw/20261229120000/manifest.json",
            "Raw/20261229120000/capture.index.json.zst",
            "Raw/20261229120000/capture.frames.zst",
            "Raw/20261231180000/manifest.json",
            "Raw/20261231180000/capture.index.json.zst",
            "Raw/20261231180000/capture.frames.zst",
        ]
        res = compute_due_tiered_compaction(ledger, paths, state, datetime(2027, 1, 1, 2, 30, tzinfo=TW))
        self.assertEqual(len(res["due"]), 1)
        w = res["due"][0]
        self.assertEqual((w["tier"], w["archive_id"]), ("L4", "L4-2026"))
        self.assertEqual((w["window_start_tw"], w["window_end_tw"]), ("2026-01-01", "2026-12-31"))
        self.assertEqual((w["actual_start_tw"], w["actual_end_tw"]), ("2026-11-26", "2026-12-31"))
        self.assertEqual(w["source_archives"], ["history-20261126-20261227"])
        self.assertEqual(w["staging_batches"], ["20261228060534"])
        self.assertEqual(w["live_raw_batches"], ["20261229120000", "20261231180000"])

        # Permanent retention guard: retention_days=0 must NEVER expire anything.
        exp_zero = select_expired_bucket_entries(ledger, "20281231180000", datetime(2029, 1, 1, tzinfo=TW), retention_days=0)
        self.assertEqual(exp_zero, {"archives": [], "staging": []})

    def test_end_to_end_kway_merge_legacy_upgrade_and_solid_manifest_bundle_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            num_shards = 4
            shared_menu = [{"id": i, "name": f"Noodle {i}", "price": 90 + i} for i in range(60)]
            stores = [f"00000000-0000-0000-0000-{i:012d}" for i in range(1, 7)]
            identical_body = json.dumps({"static": True, "menu": shared_menu[:25]}).encode("utf-8")

            # Create 3 batches: b0 (legacy LPT archive), b1 (deterministic L1 archive), b2 (new live/Raw).
            batches = ["20261226060000", "20261228060000", "20261231180000"]
            raw_dirs = {}
            for idx, bid in enumerate(batches):
                payloads = {
                    s: [(f"menu-{s}.body", identical_body if i % 2 == 0 else json.dumps({"ts": idx, "s": s, "m": shared_menu}).encode("utf-8"))]
                    for i, s in enumerate(stores)
                }
                raw_dirs[bid] = _make_raw_batch(
                    tmp_path / "raw",
                    bid,
                    payloads,
                    non_db=[("feed-01.body", b'{"feed":42}')],
                    extras={"manifest-before-policy.json": b'{"legacy_extra":true}'} if idx == 0 else None,
                )

            # 1. Build legacy 2-shard LPT archive for b0.
            leg_dir = tmp_path / "legacy_arch"
            leg_src = [LocalRawDirBatchSource(batches[0], raw_dirs[batches[0]])]
            leg_plan = plan_archive_shards(leg_src, num_shards=2)
            leg_shards = []
            for sid in range(2):
                pp = leg_dir / f"pack-{sid:02d}.frtarc.zst"
                mp = leg_dir / f"shard-{sid:02d}.meta.json.zst"
                build_archive_shard(sid, leg_plan, leg_src, pp, mp, work_dir=tmp_path)
                leg_shards.append((pp, mp))
            leg_src[0].close()

            # 2. Build deterministic 4-shard L1 archive for b1.
            l1_dir = tmp_path / "l1_arch"
            l1_src = [LocalRawDirBatchSource(batches[1], raw_dirs[batches[1]])]
            for sid in range(num_shards):
                build_deterministic_raw_shard(
                    sid, num_shards, l1_src,
                    l1_dir / f"pack-{sid:02d}.frtarc.zst",
                    l1_dir / f"shard-{sid:02d}.meta.json.zst",
                    work_dir=tmp_path,
                )
            l1_src[0].close()

            # 3. One-shot K-Way merge into L4 archive (legacy LPT + deterministic L1 + new raw b2) across 2 workers.
            l4_dir = tmp_path / "l4_arch"
            l4_dir.mkdir()
            l4_summaries = []
            b2_src = [LocalRawDirBatchSource(batches[2], raw_dirs[batches[2]])]
            for wid in range(2):
                my_shards = worker_shard_ids(wid, num_workers=2, num_shards=num_shards)
                leg_extracted = extract_legacy_archive_for_shards(leg_shards, my_shards, num_shards, tmp_path / f"w{wid}_leg")
                for sid in my_shards:
                    inputs = []
                    rp = tmp_path / f"w{wid}_raw_s{sid:02d}.frtarc.zst"
                    rm = tmp_path / f"w{wid}_raw_s{sid:02d}.meta.json.zst"
                    build_deterministic_raw_shard(sid, num_shards, b2_src, rp, rm, work_dir=tmp_path)
                    inputs.append((rp, rm))
                    if sid in leg_extracted:
                        inputs.append(leg_extracted[sid])
                    inputs.append((l1_dir / f"pack-{sid:02d}.frtarc.zst", l1_dir / f"shard-{sid:02d}.meta.json.zst"))
                    s_sum = merge_sorted_shard_packs(
                        sid, inputs,
                        l4_dir / f"pack-{sid:02d}.frtarc.zst",
                        l4_dir / f"shard-{sid:02d}.meta.json.zst",
                        num_shards=num_shards,
                    )
                    l4_summaries.append(s_sum)
            b2_src[0].close()

            # 4. Pack solid manifests-bundle.zst + extras + top manifest.json.zst.
            batches_info = []
            def _iter_m():
                for bid in batches:
                    plain = (raw_dirs[bid] / "manifest.json").read_bytes()
                    msha = sha256_bytes(plain)
                    ex_infos = []
                    ex_p = raw_dirs[bid] / "manifest-before-policy.json"
                    if ex_p.is_file():
                        ex_raw = ex_p.read_bytes()
                        erel = f"extras/{bid}/manifest-before-policy.json.zst"
                        (l4_dir / erel).parent.mkdir(parents=True, exist_ok=True)
                        import zstandard as zstd
                        (l4_dir / erel).write_bytes(zstd.ZstdCompressor(level=15).compress(ex_raw))
                        ex_infos.append({
                            "original_path": "manifest-before-policy.json",
                            "archive_member": erel,
                            "original_sha256": sha256_bytes(ex_raw),
                            "original_bytes": len(ex_raw),
                        })
                    batches_info.append({
                        "batch_id": bid,
                        "manifest_sha256": msha,
                        "manifest_bytes": len(plain),
                        "extras": ex_infos,
                    })
                    yield bid, plain, msha, len(plain)

            bundle_meta = pack_manifest_bundle(
                _iter_m(),
                l4_dir / "manifests-bundle.zst",
                l4_dir / "manifests-bundle.index.json.zst",
            )
            assemble_archive_manifest(
                "L4-2026", "2026-01-01", "2026-12-31",
                batches_info, l4_summaries, l4_dir / "manifest.json.zst",
                tier="L4", shard_scheme=DETERMINISTIC_SHARD_SCHEME,
                manifest_bundle=bundle_meta,
            )

            # 5. Verify 100% bit-for-bit restore + DB16 Raw rebuild for EVERY batch (from legacy, L1, and Raw)!
            for bid in batches:
                out_dir = tmp_path / "restored" / bid
                res = restore_batch_from_archive_dir(l4_dir, bid, out_dir, rebuild_raw=True)
                self.assertEqual(res["restored_responses"], 7)  # 6 stores + 1 non_db
                self.assertEqual(sha256_file(raw_dirs[bid] / "manifest.json"), sha256_file(out_dir / "manifest.json"))
                if bid == batches[0]:
                    self.assertEqual(
                        sha256_file(raw_dirs[bid] / "manifest-before-policy.json"),
                        sha256_file(out_dir / "manifest-before-policy.json"),
                    )
                with FramedRawReader(raw_dirs[bid] / "capture.frames.zst", raw_dirs[bid] / "capture.index.json.zst") as orig_r, \
                     FramedRawReader(out_dir / "capture.frames.zst", out_dir / "capture.index.json.zst") as new_r:
                    self.assertEqual(set(orig_r.entries), set(new_r.entries))
                    for rname in orig_r.entries:
                        self.assertEqual(orig_r.extractfile(rname).read(), new_r.extractfile(rname).read())


if __name__ == "__main__":
    unittest.main()
