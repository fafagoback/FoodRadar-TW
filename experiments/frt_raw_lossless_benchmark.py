"""Read-only lossless benchmark. No HF writes, no source data in artifacts."""
import hashlib, gzip, lzma, bz2, json, os, re, shutil, struct, tarfile, tempfile, time
from pathlib import Path
from collections import Counter
from contextlib import contextmanager
import zstandard as z
from huggingface_hub import HfApi, hf_hub_download

REPO = "hub-google/Foodradar-TW"
BATCHES = ["20261126072649", "20261126172115", "20261127071423", "20261130191406"]
UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
HEADER = struct.Struct("<BIIQ32s")
BLOCK = 1024 * 1024
NOREF = 0xffffffff

def sha(data):
    return hashlib.sha256(data).hexdigest()

def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(BLOCK), b""):
            h.update(block)
    return h.hexdigest()

def sample_key(name):
    if name.startswith("feed/"):
        p = name.split("/")
        return "feed", p[2] if len(p) > 3 else name, 128
    m = UUID.search(name)
    return ("store", m.group().lower(), 512) if m else ("other", name, 128)

def selected(name):
    category, key, modulus = sample_key(name)
    return int(sha(key.encode())[:16], 16) % modulus == 0

def read_exact(f, n):
    b = f.read(n)
    if len(b) != n:
        raise ValueError("truncated record")
    return b

def logical_key(name):
    return re.sub(r"^feed/shard-\d+/", "feed/", name)

def collect(root, batch, revision, token):
    with tempfile.TemporaryDirectory(dir=root) as cache:
        manifest_file = hf_hub_download(REPO, f"Raw/{batch}/manifest.json", repo_type="dataset", revision=revision, token=token, cache_dir=cache)
        manifest = json.loads(Path(manifest_file).read_bytes())
        expected = manifest["responses"]
        archive = Path(hf_hub_download(REPO, manifest["archive_path"], repo_type="dataset", revision=revision, token=token, cache_dir=cache))
        archive_bytes = archive.stat().st_size
        if sha_file(archive) != manifest["archive_sha256"]:
            raise ValueError("source archive SHA256 mismatch")
        tarpath = root / (batch + ".tar")
        rows, counts, full_counts = [], Counter(), Counter()
        seen = set()
        with tarfile.open(archive, "r|gz") as src, tarfile.open(tarpath, "w") as out:
            for m in src:
                if not m.isfile():
                    continue
                name = m.name
                if name in seen or name not in expected:
                    raise ValueError("source member inventory mismatch")
                seen.add(name)
                cat, key, _ = sample_key(name)
                full_counts[cat + "_bytes"] += m.size
                full_counts[cat + "_bodies"] += 1
                if not selected(name):
                    continue
                data = src.extractfile(m).read()
                if sha(data) != expected[name]:
                    raise ValueError("sample body SHA256 mismatch")
                ix = len(rows)
                path = root / f"{batch}-{ix}.body"
                path.write_bytes(data)
                member = tarfile.TarInfo(name)
                member.size = len(data)
                member.mode, member.mtime = 0o644, 0
                import io
                out.addfile(member, io.BytesIO(data))
                rows.append((batch, name, path, expected[name]))
                counts[cat + "_bytes"] += len(data)
                counts[cat + "_bodies"] += 1
        if seen != set(expected):
            raise ValueError("source manifest member set mismatch")
        if not rows or not counts["store_bodies"] or not counts["feed_bodies"]:
            raise ValueError("sample missing required categories")
        info = dict(batch=batch, archive_bytes=archive_bytes, manifest_bytes=Path(manifest_file).stat().st_size,
                    source_counts=dict(full_counts), sample_counts=dict(counts),
                    sample_tar_bytes=tarpath.stat().st_size,
                    source_sha256_verified=True)
        print("FRT_RAW_SOURCE=" + json.dumps(info), flush=True)
        return tarpath, rows, info

def codec(name, level, src, dest):
    start = time.perf_counter()
    with open(src, "rb") as inp:
        if name == "gzip":
            with gzip.open(dest, "wb", compresslevel=level) as out:
                shutil.copyfileobj(inp, out, BLOCK)
        elif name == "zstd":
            with open(dest, "wb") as out:
                z.ZstdCompressor(level=level, threads=2).copy_stream(inp, out)
        elif name == "xz":
            with lzma.open(dest, "wb", preset=level) as out:
                shutil.copyfileobj(inp, out, BLOCK)
        elif name == "bzip2":
            with bz2.open(dest, "wb", compresslevel=level) as out:
                shutil.copyfileobj(inp, out, BLOCK)
    enc = time.perf_counter() - start
    size = dest.stat().st_size
    start = time.perf_counter()
    h = hashlib.sha256()
    if name == "zstd":
        with open(dest, "rb") as source, z.ZstdDecompressor().stream_reader(source) as dec:
            for block in iter(lambda: dec.read(BLOCK), b""):
                h.update(block)
    else:
        opener = {"gzip":gzip.open, "xz":lzma.open, "bzip2":bz2.open}[name]
        with opener(dest, "rb") as dec:
            for block in iter(lambda: dec.read(BLOCK), b""):
                h.update(block)
    dec = time.perf_counter() - start
    if h.hexdigest() != sha_file(src):
        raise ValueError("codec roundtrip mismatch " + name)
    dest.unlink()
    return size, enc, dec

def dict_for(data):
    return z.ZstdCompressionDict(data[-4*1024*1024:], dict_type=z.DICT_TYPE_RAWCONTENT)

def record_benchmark(rows, root, delta=False, chunk=False):
    # A self-contained record stream. No references outside this archive.
    # Includes all original member names, body hashes, references and payloads.
    # On decode references must resolve only to already restored records.
    dest = root / "records.bin"
    start = time.perf_counter()
    seen = {}
    previous = {}
    chunks = {}
    modes = Counter()
    comp = z.ZstdCompressor(level=9)
    with open(dest, "wb") as f:
        f.write(b"FRTRAW2\0")
        for i, (batch, name, path, digest) in enumerate(rows):
            data = path.read_bytes()
            key = logical_key(name)
            n = (batch + "/" + name).encode()
            ref = NOREF
            if digest in seen:
                mode, payload, ref = 1, b"", seen[digest]
            else:
                mode, payload = 0, comp.compress(data)
                if delta and key in previous:
                    pi = previous[key]
                    prev = rows[pi][2].read_bytes()
                    if prev:
                        d = z.ZstdCompressor(level=9, dict_data=dict_for(prev)).compress(data)
                        if len(d) < len(payload):
                            mode, payload, ref = 2, d, pi
                if chunk and data:
                    # Fixed-size block content dedup, including references
                    # to previously stored blocks, then zstd-compress stream.
                    import io
                    buf = io.BytesIO()
                    pending = {}
                    for offset in range(0, len(data), 65536):
                        block = data[offset:offset+65536]
                        bh = sha(block)
                        if bh in chunks:
                            ri, off, length = chunks[bh]
                            buf.write(struct.pack("<BIII", 1, ri, off, length))
                        else:
                            buf.write(struct.pack("<BI", 0, len(block)))
                            buf.write(block)
                            pending[bh] = (i, offset, len(block))
                    candidate = comp.compress(buf.getvalue())
                    if len(candidate) < len(payload):
                        mode, payload, ref = 3, candidate, NOREF
                    for offset in range(0, len(data), 65536):
                        block = data[offset:offset+65536]
                        chunks.setdefault(sha(block), (i, offset, len(block)))
            f.write(HEADER.pack(mode, len(n), ref, len(payload), bytes.fromhex(digest)))
            f.write(n)
            f.write(payload)
            seen.setdefault(digest, i)
            previous[key] = i
            modes[str(mode)] += 1
    enc = time.perf_counter() - start
    size = dest.stat().st_size
    start = time.perf_counter()
    with tempfile.TemporaryDirectory(dir=root) as restore, open(dest, "rb") as f:
        if read_exact(f, 8) != b"FRTRAW2\0":
            raise ValueError("bad record header")
        restored = Path(restore)
        for i, (batch, name, _, digest) in enumerate(rows):
            mode, n, ref, plen, original_hash = HEADER.unpack(read_exact(f, HEADER.size))
            if read_exact(f, n).decode() != batch + "/" + name:
                raise ValueError("restored path mismatch")
            payload = read_exact(f, plen)
            if mode == 0:
                data = z.ZstdDecompressor().decompress(payload)
            elif mode == 1:
                if ref >= i:
                    raise ValueError("invalid dedup reference")
                data = (restored / str(ref)).read_bytes()
            elif mode == 2:
                if ref >= i:
                    raise ValueError("invalid delta reference")
                prev = (restored / str(ref)).read_bytes()
                data = z.ZstdDecompressor(dict_data=dict_for(prev)).decompress(payload)
            elif mode == 3:
                import io
                buf = io.BytesIO(z.ZstdDecompressor().decompress(payload))
                out = bytearray()
                while buf.tell() < len(buf.getbuffer()):
                    tag = read_exact(buf, 1)[0]
                    if tag == 0:
                        length, = struct.unpack("<I", read_exact(buf, 4))
                        out.extend(read_exact(buf, length))
                    elif tag == 1:
                        ri, off, length = struct.unpack("<III", read_exact(buf, 12))
                        if ri >= i:
                            raise ValueError("invalid chunk reference")
                        with open(restored / str(ri), "rb") as old:
                            old.seek(off)
                            out.extend(read_exact(old, length))
                    else:
                        raise ValueError("invalid chunk type")
                data = bytes(out)
            else:
                raise ValueError("unknown record type")
            if sha(data) != digest or original_hash.hex() != digest:
                raise ValueError("record roundtrip SHA256 mismatch")
            (restored / str(i)).write_bytes(data)
        if f.read(1):
            raise ValueError("extra records")
    dec = time.perf_counter() - start
    dest.unlink()
    return {"bytes":size, "encode_s":round(enc,2), "decode_s":round(dec,2),
            "verified":True, "records_by_mode":dict(modes)}

def main():
    token = os.environ["HF_TOKEN"]
    revision = HfApi(token=token).repo_info(REPO, repo_type="dataset").sha
    report = {"repo":REPO, "revision":revision, "method":"deterministic complete-store/point sample; source archives independently hashed; all sampled body bytes verified", "batches":[], "results":{}}
    out = Path("benchmark-report.json")
    def save():
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    with tempfile.TemporaryDirectory(dir=os.environ.get("RUNNER_TEMP")) as d:
        root = Path(d)
        tars, rows = [], []
        for batch in BATCHES:
            tar, new_rows, info = collect(root, batch, revision, token)
            tars.append(tar)
            rows.extend(new_rows)
            report["batches"].append(info)
            save()
        for name, level in [("gzip",3),("gzip",6),("gzip",9),("zstd",3),("zstd",9),("zstd",15),("zstd",19),("xz",3),("xz",6),("bzip2",9)]:
            results = [codec(name,level,t,root/"encoded") for t in tars]
            result = {"bytes":sum(r[0] for r in results),"encode_s":round(sum(r[1] for r in results),2),"decode_s":round(sum(r[2] for r in results),2),"verified":True}
            report["results"][f"{name}-{level}"] = result
            print("FRT_RAW_BENCH="+json.dumps({f"{name}-{level}":result}),flush=True)
            save()
        for name, delta, chunk in [("exact-dedup-zstd9",False,False),("cross-batch-delta-zstd9",True,False),("dedup-chunk-delta-zstd9",True,True)]:
            result = record_benchmark(rows, root, delta=delta, chunk=chunk)
            report["results"][name] = result
            print("FRT_RAW_BENCH="+json.dumps({name:result}),flush=True)
            save()
        base = report["results"]["gzip-3"]["bytes"]
        for result in report["results"].values():
            result["reduction_pct"] = round(100*(1-result["bytes"]/base),3)
        report["sample_members"] = len(rows)
        report["source_archive_bytes"] = sum(b["archive_bytes"] for b in report["batches"])
        report["complete"] = True
        save()
        print("FRT_RAW_BENCH_COMPLETE="+json.dumps(report),flush=True)
        with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as f:
            f.write("## Lossless Raw benchmark (sample, not full corpus)\n\n")
            f.write(f"HF archive bytes: {report['source_archive_bytes']:,}; sampled members: {len(rows):,}\n\n")
            f.write("| Method | Bytes | Reduction vs gzip-3 | Encode s | Decode s | SHA256 |\n|---|---:|---:|---:|---:|---|\n")
            for name,r in sorted(report["results"].items(), key=lambda p:p[1]["bytes"]):
                f.write(f"| {name} | {r['bytes']:,} | {r['reduction_pct']}% | {r['encode_s']} | {r['decode_s']} | PASS |\n")

if __name__ == "__main__":
    main()
