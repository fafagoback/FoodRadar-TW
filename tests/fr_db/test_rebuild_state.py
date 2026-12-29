"""Historical rebuild routing and per-batch price preservation."""
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
import sys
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
    groups = [{"batches": [batch], "archives": [], "raw": [batch]} for batch in batches]
    rebuild.dump(rebuild.PLAN, {
        "batches": batches, "chunks": chunks, "groups": groups, "expected": batches, "through": batches[-1],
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

    # Simulate original HF files. Each is fetched exactly once before any replay.
    source = tmp_path / "source"
    for batch in batches:
        directory = source / batch
        directory.mkdir(parents=True)
        _, tasks = restore(None, {}, {}, batch, directory)
        rebuild.dump(directory / rebuild.FILES[1], tasks)
    fetched = []
    def fetch_live(batch, name, dest):
        fetched.append((batch, name))
        dest.write_bytes((source / batch / name).read_bytes())
    def read_restored(plan, batch, directory):
        return {}, rebuild.read(directory / rebuild.FILES[1])
    monkeypatch.setattr(rebuild, "read_restored_batch", read_restored)
    monkeypatch.setattr(rebuild, "decode_store_task", decode)

    artifacts = tmp_path / "artifacts"
    def upload(name, folder):
        pack_paths([str(folder)], artifacts / name)
    monkeypatch.setattr(rebuild, "send_artifact", upload)
    plan = rebuild.read(rebuild.PLAN)
    inventory = rebuild.shared_input.publish_inputs(plan, rebuild.digest(rebuild.PLAN),
        lambda *a: pytest.fail("unexpected archive read"), fetch_live, upload)
    assert restored == batches
    assert Counter(fetched) == Counter((batch, name) for batch in batches for name in rebuild.FILES)
    assert not buckets  # No HF staging writes/readbacks, even by producer.

    downloads = []
    def download(run, name, dest, **kwargs):
        assert run == "123"
        downloads.append(name)
        unpack_bundle(artifacts / name, dest)
    monkeypatch.setattr(rebuild, "download_and_unpack", download)

    for worker, sid in stores.items():
        rebuild.work(worker)
        output = Path(f"rebuild-worker-{worker}")
        index = rebuild.read_index((output / "stores.index.json.zst").read_bytes())
        assert set(index) == {sid}
        pack = (output / "stores.pack.zst").read_bytes()
        shop = rebuild.load_shop(sid, index, lambda offset, size: pack[offset:offset + size])
        expected = [batch for batch in batches if worker != 0 or batch != missing]
        assert [quote[0] for quote in shop[2]] == expected
        assert {quote[4] for quote in shop[2]} == {10000}

    assert Counter(downloads) == Counter(
        name for name in {rec["artifact"] for rec in inventory["files"].values()}
        for worker in range(rebuild.WORKERS))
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


def test_compact_archive_routes_shared_bodies_once(tmp_path, monkeypatch):
    import json
    import struct
    from rebuild_archive_input import source_groups, route_archive, load_group, archive_batch

    b1, b2, b3 = ["20261126072649", "20261126182649", "20261127072649"]
    ledger = {"archives": {"a": {"prefix": "archives/a/", "verified": True,
                                 "manifest_sha256": "top", "batches": [b1, b3]}}}
    groups = source_groups([b1, b2, b3], ledger)
    assert len(groups) == 1 and groups[0]["raw"] == [b2]
    source = groups[0]["archives"][0]
    bodies = [b"shared archived menu", b"second page"]
    hashes = [sha256(body).hexdigest() for body in bodies]
    responses = {"catalog/shared.body": hashes[0], "catalog/second.body": hashes[1]}
    manifest = {"format": "foodradar-immutable-http-body-v2", "responses": responses}
    mock = rebuild.archive_input
    monkeypatch.setattr(mock, "raw_manifest_should_replay", lambda *a: True)
    def tasks(m):
        return {"s0": {"captures": [{"catalog_responses": [{"path": "catalog/shared.body"}]}]},
                "s1": {"captures": [{"catalog_responses": [{"path": p} for p in responses]}]}}, set(responses)
    monkeypatch.setattr(mock, "manifest_tasks", tasks)
    monkeypatch.setattr(mock, "archive_manifests", lambda *a: iter(
        (b, {**manifest, "batch_id": b}, "manifest-" + b) for b in [b1, b3]))
    top = {"shards": [{"shard_id": 0, "meta_filename": "meta", "meta_sha256": "m",
                       "pack_filename": "pack", "pack_sha256": "p"}]}
    monkeypatch.setattr(mock.archive, "_load_remote_archive_manifest", lambda *a: top)
    meta = {"shard_id": 0, "batch_mappings": {b1: responses, b3: responses},
            "unique_bodies": [[h, len(body)] for h, body in zip(hashes, bodies)]}
    encoded = zstandard.ZstdCompressor().compress(b"".join(struct.pack("<I", len(b)) + b for b in bodies))
    downloads = []
    def download(api, bucket, remote, dest, checksum):
        downloads.append(remote)
        dest.write_bytes(zstandard.ZstdCompressor().compress(json.dumps(meta).encode()) if remote.endswith("meta") else encoded)
        return dest
    monkeypatch.setattr(mock.archive, "_download_verified_bucket_file", download)
    folders = {w: tmp_path / str(w) for w in range(4)}
    for d in folders.values():
        d.mkdir()
    root = tmp_path / "archive"
    root.mkdir()
    deliveries = []
    parts = route_archive(None, "archive", source, root, folders, lambda sid: int(sid[1:]),
                          {"expected": [b1, b3], "through": b3}, 0, 0,
                          lambda g, w, part, folder: deliveries.append((w, part)))
    assert downloads == ["archives/a/meta", "archives/a/pack"]
    assert deliveries == [(0, "0-0"), (1, "0-0")]
    for worker in range(2):
        pack, maps = load_group(folders[worker], parts[worker])
        assert maps[b1]["catalog/shared.body"] == maps[b3]["catalog/shared.body"]
        with pack.ranges() as ranges:
            for batch in [b1, b3]:
                summary = archive_batch(folders[worker], batch, maps)
                task = summary["tasks"][f"s{worker}"]
                for name, frame in task["responses"].items():
                    assert sha256(zstandard.ZstdDecompressor().decompress(ranges(*frame[:2]))).hexdigest() == responses[name]
        assert not maps


def test_group_artifact_uploads_and_worker_downloads(tmp_path, monkeypatch):
    """Shared archives are fetched once and replayed by the four assigned owners."""
    import json, struct
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FRT_DATA_KEY", "local-test-key-not-for-production")
    batch = "20261126072649"
    bodies = [b"same body", b"second body"]
    hashes = [sha256(b).hexdigest() for b in bodies]
    responses = {"menu-a": hashes[0], "menu-b": hashes[1]}
    pack = zstandard.ZstdCompressor().compress(b"".join(struct.pack("<I",len(b))+b for b in bodies))
    def packed(value):
        return zstandard.ZstdCompressor().compress(json.dumps(value).encode())
    manifest = {"batch_id": batch, "format": "foodradar-immutable-http-body-v2", "responses": responses}
    manifest_raw = json.dumps(manifest).encode()
    manifest_zst = zstandard.ZstdCompressor().compress(manifest_raw)
    meta = packed({"shard_id": 0, "batch_mappings": {batch: responses},
                   "unique_bodies": [[h,len(b)] for h,b in zip(hashes,bodies)]})
    top = packed({"batches": [{"batch_id":batch, "manifest_member":"manifest-one.zst",
                               "manifest_stored_sha256":sha256(manifest_zst).hexdigest(),
                               "manifest_sha256":sha256(manifest_raw).hexdigest()}],
                  "shards":[{"shard_id":0,"meta_filename":"meta.zst","meta_sha256":sha256(meta).hexdigest(),
                             "pack_filename":"pack.zst","pack_sha256":sha256(pack).hexdigest()}]})
    files = {"manifest.json.zst":top, "manifest-one.zst":manifest_zst, "meta.zst":meta, "pack.zst":pack}
    plan = {"run_id":"123","run_attempt":"1","batches":[batch],"expected":[batch],"through":batch,
            "groups":[{"batches":[batch],"archives":[{"prefix":"source/","batches":[batch],
                       "manifest_sha256":sha256(top).hexdigest()}],"raw":[]}]}
    rebuild.dump(rebuild.PLAN,plan)
    archive_input = rebuild.archive_input
    monkeypatch.setattr(archive_input,"raw_manifest_should_replay",lambda *a: True)
    monkeypatch.setattr(archive_input,"manifest_tasks",lambda m: (
        {"0":{"captures":[{"catalog_responses":[{"path":"menu-a"}]}]},
         "1":{"captures":[{"catalog_responses":[{"path":"menu-a"},{"path":"menu-b"}]}]}}, set(responses)))
    monkeypatch.setattr(rebuild,"owner",int)
    fetched, uploaded, downloaded = [], [], []
    artifacts = tmp_path / "artifacts"
    def fetch_archive(key, dest, sha):
        fetched.append(key)
        dest.write_bytes(files[key.removeprefix("source/")])
    def upload(name, folder):
        uploaded.append(name)
        pack_paths([str(folder)], artifacts / name)
    def download(run, name, directory, **kwargs):
        downloaded.append(name)
        unpack_bundle(artifacts / name, directory)
    monkeypatch.setattr(rebuild,"download_and_unpack",download)
    inventory = rebuild.shared_input.publish_inputs(plan,rebuild.digest(rebuild.PLAN),fetch_archive,
        lambda *a: pytest.fail("unexpected RAW read"),upload)
    assert Counter(fetched) == Counter("source/"+name for name in files)
    assert len(inventory["files"]) == 4
    pack_volume = inventory["files"]["archive/0/0/pack.zst"]["artifact"]
    for worker in range(4):
        before = len(downloaded)
        seen = []
        for received, summary, virtual_pack in rebuild.worker_batches(plan,worker):
            seen.append(received)
            assert set(summary["tasks"]) == ({str(worker)} if worker < 2 else set())
            with rebuild.evidence_ranges(virtual_pack) as ranges:
                for task in summary["tasks"].values():
                    for name, frame in task["responses"].items():
                        assert sha256(zstandard.ZstdDecompressor().decompress(ranges(*frame[:2]))).hexdigest() == responses[name]
        assert seen == [batch]
        assert (pack_volume in downloaded[before:]) == (worker < 2)
    assert len(set(uploaded)) == len(uploaded)
