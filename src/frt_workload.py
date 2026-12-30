"""FRT-only workload ledger and daily roster. No HTTP response bodies are read."""
import csv
import hashlib
import json
import os
import time
from urllib.parse import unquote, urlsplit
from datetime import datetime, timedelta, timezone
from pathlib import Path

import zstandard as zstd

TW = timezone(timedelta(hours=8))
INDEX = "Workload/stores-v1.json.zst"
SLOTS = ("morning", "noon", "evening")


def pack(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return zstd.ZstdCompressor(level=4).compress(raw)


def unpack(data):
    return json.loads(zstd.ZstdDecompressor().decompress(data))


def summary(message):
    print(message, flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as f:
            print(message, file=f)


def slot(config, now):
    requested = os.getenv("FRT_SLOT", "auto")
    raw_dispatch = os.getenv("FRT_DISPATCHED_AT")
    dispatched = datetime.fromisoformat(raw_dispatch.replace("Z", "+00:00")).astimezone(TW) if raw_dispatch else now
    if requested == "auto":
        requested = min(SLOTS, key=lambda s: abs(dispatched.hour*60 + dispatched.minute - config["crawl_hours_tw"][s]*60))
    if requested not in SLOTS:
        raise ValueError("Unknown crawl slot")
    return {"day": dispatched.date().isoformat(), "slot": requested, "started_at": now.isoformat()}


def status(s):
    if s.get("success") is not True:
        return "failed"
    return "complete" if s.get("catalog_complete") is True and not s.get("catalog_partial") else "partial"


def observe(rows, stores, batch, threshold):
    from distributed_crawl import workload_weight
    counts = dict(complete=0, partial=0, failed=0, promoted=0, demoted=0, added=0, retained=0)
    fallback = datetime.strptime(batch, "%Y%m%d%H%M%S").replace(tzinfo=TW).isoformat(timespec="microseconds")
    for s in stores:
        sid = s["store_uuid"]
        state = status(s)
        counts[state] += 1
        ts = datetime.fromisoformat(s.get("captured_at") or fallback).astimezone(TW).isoformat(timespec="microseconds")
        row = rows.setdefault(sid, {})
        if (ts, batch) <= (row.get("last_attempt_at", ""), row.get("attempt_batch", "")):
            continue
        row.update(last_attempt_at=ts, attempt_batch=batch, capture_status=state)
        if state == "failed":
            counts["retained"] += 1
            continue
        row["last_observation_at"] = ts
        for key in ("store_url", "crawl_elapsed_ms", "crawl_api_requests", "catalog_section_count"):
            if s.get(key) is not None:
                row[key] = s[key]
        if s.get("catalog_unique_skus") is not None:
            row["product_count"] = s["catalog_unique_skus"]
            row["product_batch"] = batch
        if s.get("catalog_responses") is not None:
            row["catalog_page_count"] = len(s["catalog_responses"])
        if state != "complete" or not any(s.get(k) for k in (
                "crawl_elapsed_ms", "crawl_api_requests", "catalog_responses", "catalog_section_count")):
            counts["retained"] += 1
            continue
        old = row.get("workload_weight")
        weight = workload_weight(s)
        counts["added"] += old is None
        counts["promoted"] += (old or 400) < threshold <= weight
        counts["demoted"] += weight < threshold <= (old or 400)
        row.update(workload_weight=weight, last_success_at=ts, source_batch=batch,
                   is_large_store=weight >= threshold)
    return counts


def seen(rows, stores, started_at):
    for s in stores:
        row = rows.setdefault(s["store_uuid"], {})
        if started_at > row.get("last_seen_at", ""):
            row["last_seen_at"] = started_at
            for key in ("name", "store_url", "store_lat", "store_lon"):
                if s.get(key) not in (None, ""):
                    row[key] = s[key]


def freeze(rows, day, threshold):
    return dict(day=day, threshold=threshold, large=sorted(
        sid for sid, row in rows.items() if row.get("workload_weight", 400) >= threshold))


def select(discovered, snapshot, plan):
    if snapshot["day"] != plan["day"] or plan["slot"] not in SLOTS:
        raise ValueError("Wrong daily workload snapshot")
    large = set(snapshot["large"])
    found = set(discovered)
    selected = found & large if plan["slot"] == "noon" else found - large
    if not selected:
        raise ValueError("No scheduled tasks. Keep current release")
    return dict(**plan, threshold=snapshot["threshold"], snapshot=hashlib.sha256(pack(snapshot)).hexdigest(),
                large_total=len(large), large_found=len(found & large), discovered=len(found),
                excluded=sorted(found - selected))


def export(rows, output, threshold):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    fields = ["store_uuid", "name", "store_slug", "store_url", "store_lat", "store_lon", "workload_weight",
              "is_large_store", "product_count", "product_batch", "catalog_section_count", "catalog_page_count",
              "crawl_api_requests", "crawl_elapsed_ms", "capture_status", "source_batch",
              "last_seen_at", "last_success_at", "last_observation_at", "attempt_batch"]
    ordered = sorted(rows, key=lambda sid: (-rows[sid].get("workload_weight", 400), sid))
    for label in ("all", "large"):
        with (output / (label + ".csv")).open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fields, extrasaction="ignore")
            writer.writeheader()
            for sid in ordered:
                r = rows[sid]
                large = r.get("workload_weight", 400) >= threshold
                if label == "large" and not large:
                    continue
                name = r.get("name", "")
                parts = urlsplit(r.get("store_url","")).path.strip("/").split("/")
                slug = unquote(parts[-2]) if len(parts) > 1 else ""
                def safe(value):
                    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value
                writer.writerow(dict(r, store_uuid=sid, is_large_store=large,
                                     name=safe(name), store_slug=safe(slug)))
    weights = [r.get("workload_weight", 400) for r in rows.values()]
    with (output / "thresholds.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["threshold", "stores", "store_fraction", "weight_fraction"])
        for n in sorted({5000, 10000, threshold, 30000, 50000}):
            group = [w for w in weights if w >= n]
            writer.writerow([n, len(group), len(group)/len(rows), sum(group)/sum(weights)])


class Ledger:
    def __init__(self, config):
        from huggingface_hub import HfApi
        self.api = HfApi(token=os.environ["HF_TOKEN"])
        self.config = config
        self.repo = str(os.environ.get("HF_REPO_ID") or config.get("hf_repo_id") or "").strip()
        self.threshold = config["large_store_weight_threshold"]
        self.refresh()

    def refresh(self):
        import hf_storage
        self.rev = hf_storage.head_rev(self.api, cfg=self.config)

    def read(self, path):
        import hf_storage
        if not hf_storage.file_exists(self.api, path, rev=self.rev, cfg=self.config):
            return None
        return hf_storage.download_file(self.api, path, rev=self.rev, cfg=self.config, force_refresh=True)

    def commit(self, changes):
        import hf_storage
        hf_storage.upload_files(
            self.api,
            [(pack(v), k) for k, v in changes.items()],
            commit_message="Update FRT workload observations",
            parent_commit=self.rev,
            cfg=self.config,
        )

    def load(self):
        existing = self.read(INDEX)
        if existing:
            rows = unpack(existing.read_bytes())
            if not rows:
                raise ValueError("Empty workload index")
            return rows
        rows = {}
        for pointer in ("Raw/latest.json", "Raw/latest-partial.json"):
            path = self.read(pointer)
            if path:
                raw = json.loads(path.read_bytes())
                if raw.get("crawl_scope"):
                    raise ValueError("Missing workload history after split")
                observe(rows, raw["stores"], raw["batch_id"], self.threshold)
                del raw
        if not any("workload_weight" in r for r in rows.values()):
            raise ValueError("No valid workload history")
        return rows

    def prepare(self, plan, stores):
        key = "Workload/large_stores/" + plan["day"] + ".json.zst"
        for attempt in range(5):
            if attempt:
                time.sleep(min(15, 2 * attempt))
                self.refresh()
            rows = self.load()
            path = self.read(key)
            if path:
                snapshot = unpack(path.read_bytes())
                break
            snapshot = freeze(rows, plan["day"], self.threshold)
            try:
                self.commit({key: snapshot, INDEX: rows})
                break
            except Exception as exc:
                if attempt == 4 or ("412" not in str(exc) and "Precondition" not in str(exc) and "conflict" not in str(exc).lower()):
                    raise
        schedule = select(stores, snapshot, plan)
        summary(f"### {plan['day']} {plan['slot']}\n探索 {len(stores):,} 家，大型清單 {len(snapshot['large']):,} 家，"
                f"本輪大型 {schedule['large_found']:,} 家，一般 {len(stores)-schedule['large_found']:,} 家，"
                f"排除 {len(schedule['excluded']):,} 家，應爬 {len(stores)-len(schedule['excluded']):,} 家。")
        weights = {sid: rows.get(sid, {}).get("workload_weight") for sid in stores}
        excluded = set(schedule["excluded"])
        new_store_priority = 1 + max(
            (weight for sid, weight in weights.items() if sid not in excluded and weight is not None),
            default=400,
        )
        # This priority is for the task pool only. The daily roster uses the ledger.
        return schedule, {
            sid: new_store_priority if weight is None else weight
            for sid, weight in weights.items()
        }

    def finish(self, schedule, discovered, stores, batch, responses=()):
        started = time.monotonic()
        if not schedule:
            return
        from discovery_evidence import scheduled_ids
        if set(scheduled_ids(sorted(discovered), schedule)) != {s["store_uuid"] for s in stores}:
            raise ValueError("Capture roster mismatch")
        key = "Workload/runs/" + batch + ".json.zst"
        for attempt in range(5):
            if attempt:
                time.sleep(min(15, 2 * attempt))
            self.refresh()
            rows = self.load()
            previous = self.read(key)
            if previous:
                report = unpack(previous.read_bytes())
                if report["schedule"] != schedule:
                    raise ValueError("Batch already recorded with different schedule")
                break
            seen(rows, discovered.values(), schedule["started_at"])
            counts = observe(rows, stores, batch, self.threshold)
            counts["catalog_partial"] = sum(s.get("catalog_partial") is True for s in stores)
            counts["http_403"] = sum("-status-403." in path for path in responses)
            counts["http_429"] = sum("-status-429." in path for path in responses)
            counts["requests"] = sum(s.get("crawl_api_requests") or 0 for s in stores)
            counts["observed_products"] = sum(s.get("catalog_unique_skus") or 0 for s in stores)
            counts["unknown_product_counts"] = sum(s.get("catalog_unique_skus") is None for s in stores)
            report = dict(schedule=schedule, counts=counts, finished_at=datetime.now(TW).isoformat(),
                          results={s["store_uuid"]: status(s) for s in stores})
            try:
                self.commit({INDEX: rows, key: report})
                break
            except Exception as exc:
                if attempt == 4 or ("412" not in str(exc) and "Precondition" not in str(exc) and "conflict" not in str(exc).lower()):
                    raise
        counts = report["counts"]
        summary("### 工作量更新\n" + "、".join(f"{title} {counts[key]:,}" for key,title in [
            ("complete","完整"),("partial","不完整"),("failed","失敗"),("added","首次有效權重"),
            ("promoted","升級"),("demoted","降級"),("retained","保留分類"),
            ("requests","店家 API 請求"),("observed_products","已知不重複商品合計"),
            ("unknown_product_counts","商品數未知店家")]))
        n = report["counts"]["catalog_partial"]
        summary(f"商品部分成功 {n:,} 家，占全台探索 {n/schedule['discovered']:.2%}，占當批 {n/len(stores):.2%}。")
        summary(f"原始回應留存的 HTTP 403 至少 {counts.get('http_403','未知')} 次，429 至少 {counts.get('http_429','未知')} 次。")
        export(rows, "data/workload", self.threshold)
        summary(f"工作量更新與統計匯出耗時 {time.monotonic()-started:.1f} 秒。")
