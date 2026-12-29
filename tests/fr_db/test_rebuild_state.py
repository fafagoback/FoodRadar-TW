"""Historical rebuild routing and per-batch price preservation."""
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
import sys

import zstandard

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "frt/sql-serving"))

import rebuild_state as rebuild
from test_db_store_result import PID, document
from verified_prices import quote_from_native_item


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
            assert private == (bucket != "test/rebuild")
            assert bucket not in buckets and not exist_ok
            buckets[bucket] = {}

        def batch_bucket_files(self, bucket, *, add):
            for source, destination in add:
                buckets[bucket][destination] = source.read_bytes()

        def download_bucket_files(self, bucket, *, files, raise_on_missing_files):
            assert raise_on_missing_files
            for source, destination in files:
                destination.write_bytes(buckets[bucket][source])

        def delete_bucket(self, bucket):
            assert bucket == "test/frt-state-raw-123-1"
            del buckets[bucket]

    monkeypatch.setattr(rebuild, "HfApi", lambda **kwargs: LocalBucketAPI())

    start = datetime(2026, 11, 20, 13)
    times = [start + timedelta(days=day) for day in range(32)]
    times.insert(1, start + timedelta(hours=2))
    batches = [time.strftime("%Y%m%d%H%M%S") for time in times]
    missing = batches[5]
    chunks = [batches[i:i + 4] for i in range(0, len(batches), 4)]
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

    rebuild.work(0, prepare=True)
    assert restored == batches
    assert len(buckets["test/frt-state-raw-123-1"]) == len(chunks) * 3

    for worker, sid in stores.items():
        if worker:
            rebuild.work(worker)
        output = Path(f"rebuild-worker-{worker}")
        index = rebuild.read_index((output / "stores.index.json.zst").read_bytes())
        assert set(index) == {sid}
        pack = (output / "stores.pack.zst").read_bytes()
        shop = rebuild.load_shop(sid, index, lambda offset, size: pack[offset:offset + size])
        expected = [batch for batch in batches if worker != 0 or batch != missing]
        assert [quote[0] for quote in shop[2]] == expected
        assert {quote[4] for quote in shop[2]} == {10000}

    rebuild.merge()
    assert list(buckets) == ["test/rebuild"]
    receipt = rebuild.read(Path("rebuild-result/receipt.json"))
    assert receipt["source_batches"] == batches
    assert "live/State/computed/receipt.json" in buckets["test/rebuild"]
