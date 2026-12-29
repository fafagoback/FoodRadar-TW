"""Historical rebuild routing and per-batch price preservation."""
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
import sys
import shutil
from collections import Counter

import pytest

import zstandard

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "frt/sql-serving"))

import rebuild_state as rebuild
from test_db_store_result import PID, document
from verified_prices import quote_from_native_item
from artifact_vault import pack_paths, unpack_bundle


def test_rebuild_routes_each_batch_once_and_preserves_same_price_observations(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HF_TOKEN", "test")
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("FRT_DATA_KEY", "local-test-key-not-for-production")
    monkeypatch.setattr(rebuild.hf_storage, "load_storage_config", dict)
    monkeypatch.setattr(rebuild, "target_bucket", lambda cfg, **kwargs: "test/rebuild")
    monkeypatch.setattr(rebuild.hf_storage, "live_bucket_id", lambda cfg: "test/live")
    monkeypatch.setattr(rebuild.hf_storage, "archive_bucket_id", lambda cfg: "test/archive")
    buckets = {}

    class LocalBucketAPI:
        def create_bucket(self, bucket, *, private, exist_ok):
            assert bucket == "test/rebuild" and private is False
            assert bucket not in buckets and not exist_ok
            buckets[bucket] = {}

        def batch_bucket_files(self, bucket, *, add):
            for source, destination in add:
                buckets[bucket][destination] = source.read_bytes()

        def download_bucket_files(self, bucket, *, files, raise_on_missing_files):
            assert raise_on_missing_files
            for source, destination in files:
                destination.write_bytes(buckets[bucket][source])


    monkeypatch.setattr(rebuild, "HfApi", lambda **kwargs: LocalBucketAPI())

    start = datetime(2026, 11, 20, 13)
    times = [start + timedelta(days=day) for day in range(32)]
    times.insert(1, start + timedelta(hours=2))
    batches = [time.strftime("%Y%m%d%H%M%S") for time in times]
    missing = batches[5]
    chunks = [[batch] for batch in batches]
    rebuild.dump(rebuild.PLAN, {
        "batches": batches, "chunks": chunks, "expected": batches, "through": batches[-1],
        "run_id": "123", "run_attempt": "1", "target": "test/rebuild",
    })

    stores = {}
    for number in range(1, 100):
        sid = f"ffffffff-ffff-4fff-8fff-{number:012x}"
        stores.setdefault(rebuild.owner(sid), sid)
        if len(stores) == rebuild.WORKERS:
            break
    assert len(stores) == rebuild.WORKERS
    restored = []
    compressor = zstandard.ZstdCompressor()

    def restore(api, cfg, plan, batch, directory):
        restored.append(batch)
        rebuild.dump(directory / rebuild.FILES[0], {"batch_id": batch})
        tasks = {}
        with (directory / rebuild.FILES[2]).open("wb") as stream:
            for sid in stores.values():
                if batch == missing and sid == stores[0]:
                    continue
                payload = f"{batch}:{sid}".encode()
                compressed = compressor.compress(payload)
                frame = [stream.tell(), len(compressed), 0, len(payload), sha256(payload).hexdigest()]
                stream.write(compressed)
                tasks[sid] = {"sid": sid, "batch": batch, "responses": {"menu": frame}}
        return {}, tasks

    def decode(task, read_range):
        offset, size, _, _, _ = task["responses"]["menu"]
        assert zstandard.ZstdDecompressor().decompress(read_range(offset, size)) == (
            f"{task['batch']}:{task['sid']}".encode()
        )
        doc = document(task["sid"], [PID])
        item = doc["hasMenu"]["hasMenuSection"][0]["hasMenuItem"][0]
        item["verified_price"] = quote_from_native_item({
            "uuid": PID, "title": item["name"], "price": 10000,
            "catalogItemAnalyticsData": {"promoType": None},
        })
        return doc, False

    monkeypatch.setattr(rebuild, "restore_batch", restore)
    monkeypatch.setattr(rebuild, "decode_store_task", decode)

    artifacts = tmp_path / "artifacts"
    for chunk in range(len(chunks)):
        root = tmp_path / "prepare"
        root.mkdir()
        rebuild.prepare_chunk(chunk, root)
        for worker in range(rebuild.WORKERS):
            name = rebuild.raw_artifact_name(chunk, worker)
            pack_paths([str(root / f"rebuild-raw-{worker}")], artifacts / name)
        shutil.rmtree(root)
    assert restored == batches
    assert not buckets  # No HF staging writes/readbacks, even by producer.

    downloads = []
    def download(run, name, dest, **kwargs):
        assert run == "123"
        downloads.append(name)
        unpack_bundle(artifacts / name, dest)
    monkeypatch.setattr(rebuild, "download_and_unpack", download)

    for worker, sid in stores.items():
        output = Path(f"rebuild-worker-{worker}")
        for stage in range(rebuild.replay_stage_count(rebuild.read(rebuild.PLAN))):
            rebuild.work(worker, stage)
            if (output / "checkpoint.json").exists():
                bundle = pack_paths([str(output)], artifacts / f"checkpoint-{stage}-{worker}")
                shutil.rmtree(output)
                unpack_bundle(bundle, output)
        output = Path(f"rebuild-worker-{worker}")
        index = rebuild.read_index((output / "stores.index.json.zst").read_bytes())
        assert set(index) == {sid}
        pack = (output / "stores.pack.zst").read_bytes()
        shop = rebuild.load_shop(sid, index, lambda offset, size: pack[offset:offset + size])
        expected = [batch for batch in batches if worker != 0 or batch != missing]
        assert [quote[0] for quote in shop[2]] == expected
        assert {quote[4] for quote in shop[2]} == {10000}

    assert Counter(downloads) == Counter(rebuild.raw_artifact_name(chunk, worker)
                                         for chunk in range(len(chunks)) for worker in range(rebuild.WORKERS))
    rebuild.merge()
    assert list(buckets) == ["test/rebuild"]
    receipt = rebuild.read(Path("rebuild-result/receipt.json"))
    assert receipt["source_batches"] == batches
    assert "live/State/computed/receipt.json" in buckets["test/rebuild"]



def test_restore_resolves_verified_paths_across_index_groups(tmp_path, monkeypatch):
    batch = "20261126072649"
    a, b = "store-a", "store-b"
    frames = {
        "catalog/shared.body": [0, 5, 0, 3, "sha-a"],
        "catalog/non-db.body": [5, 5, 0, 3, "sha-b"],
    }
    manifest = {"batch_id": batch, "format": "foodradar-immutable-http-body-v2",
                "responses": {name: frame[4] for name, frame in frames.items()}}
    index = {"batch_id": batch, "stores": {a: {}, b: {"catalog/shared.body": frames["catalog/shared.body"]}},
             "non_db_responses": {"catalog/non-db.body": frames["catalog/non-db.body"]}}
    tasks = {a: {"captures": [{"catalog_responses": [{"path": name} for name in frames]}]},
             b: {"captures": []}}

    def restore(args):
        rebuild.dump(tmp_path / rebuild.FILES[0], manifest)
        (tmp_path / rebuild.FILES[1]).touch()
    monkeypatch.setattr(rebuild.archive, "cmd_restore", restore)
    monkeypatch.setattr(rebuild.hf_storage, "archive_bucket_id", lambda cfg: "test/archive")
    monkeypatch.setattr(rebuild, "raw_manifest_should_replay", lambda *args: True)
    monkeypatch.setattr(rebuild, "read_raw_index", lambda stream: index)
    monkeypatch.setattr(rebuild, "manifest_tasks", lambda manifest: (tasks, set(frames)))
    plan = {"live": [], "archived": [batch]}
    _, restored = rebuild.restore_batch(None, {}, plan, batch, tmp_path)
    assert restored[a]["responses"] == frames
    assert restored[b]["responses"] == {}

    # Bad archive hash and duplicate paths still fail closed.
    index["non_db_responses"]["catalog/non-db.body"] = [5, 5, 0, 3, "wrong"]
    with pytest.raises(ValueError, match="member hashes differ"):
        rebuild.restore_batch(None, {}, plan, batch, tmp_path)
    index["non_db_responses"]["catalog/non-db.body"] = frames["catalog/non-db.body"]
    index["stores"][a]["catalog/shared.body"] = frames["catalog/shared.body"]
    with pytest.raises(ValueError, match="Invalid restored RAW member"):
        rebuild.restore_batch(None, {}, plan, batch, tmp_path)
