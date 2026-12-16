"""Real worker State frame benchmark; use only downloaded historical test data."""
import hashlib,json,sys,time
from pathlib import Path
import zstandard as zstd

root=Path("data")
levels=(0,1,3,9)
def decode_frames():
    base=root/"real-worker"
    with (base/"stores.jsonl.zst").open("rb") as f:
        with zstd.ZstdDecompressor().stream_reader(f) as s:
            import io
            rows=[json.loads(line) for line in io.TextIOWrapper(s,encoding="utf-8")]
    spans=sorted((r["frame"] for r in rows if r["frame"]),key=lambda s:s[1])
    n=min(512,len(spans))
    if not n:raise ValueError("No real store frames")
    with (base/"state.frames.zst").open("rb") as f:
        for i in range(n):
            pos,size,rawsha,sha=spans[i*len(spans)//n]
            f.seek(pos);data=f.read(size)
            if hashlib.sha256(data).hexdigest()!=sha:raise ValueError("Frame identity mismatch")
            raw=zstd.ZstdDecompressor().decompress(data)
            if hashlib.sha256(raw).hexdigest()!=rawsha:raise ValueError("Raw identity mismatch")
            yield raw

def prepare():
    rows=list(decode_frames())
    baseline=hashlib.sha256()
    for row in rows:baseline.update(row)
    print("TRANSPORT_INPUT="+json.dumps({"stores":len(rows),"raw_bytes":sum(map(len,rows)),"sha256":baseline.hexdigest()}),flush=True)
    for level in levels:
        folder=root/"transport"/str(level);folder.mkdir(parents=True)
        compressor=zstd.ZstdCompressor(level=level) if level else None
        sizes=[];start=time.perf_counter()
        with (folder/"frames.bin").open("wb") as f:
            for row in rows:
                payload=compressor.compress(row) if compressor else row
                f.write(payload);sizes.append(len(payload))
        elapsed=time.perf_counter()-start
        (folder/"manifest.json").write_text(json.dumps({"sizes":sizes,"sha256":baseline.hexdigest()}))
        print("TRANSPORT_COMPRESS="+json.dumps({"level":level,"seconds":elapsed,"bytes":sum(sizes)}),flush=True)

def verify():
    for level in levels:
        folder=root/"received"/str(level)
        meta=json.loads((folder/"manifest.json").read_text())
        d=zstd.ZstdDecompressor()
        h=hashlib.sha256();start=time.perf_counter()
        with (folder/"frames.bin").open("rb") as f:
            for size in meta["sizes"]:
                data=f.read(size)
                if len(data)!=size:raise ValueError("Truncated transfer")
                h.update(d.decompress(data) if level else data)
            if f.read(1):raise ValueError("Extra bytes")
        elapsed=time.perf_counter()-start
        if h.hexdigest()!=meta["sha256"]:raise ValueError("Round trip mismatch")
        print("TRANSPORT_DECOMPRESS="+json.dumps({"level":level,"seconds":elapsed,"sha256":h.hexdigest()}),flush=True)

if __name__=="__main__":
    {"prepare":prepare,"verify":verify}[sys.argv[1]]()
