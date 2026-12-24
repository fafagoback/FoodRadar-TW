//! CF static shards, version 1. The mapping here is a port of the existing
//! build_shards.py writers. Caller supplies records in the legacy order.
//! HashMaps are used only for lookups; iteration never determines output order.
use anyhow::{anyhow, ensure, Context, Result};
use flate2::{Compression, GzBuilder};
use rayon::prelude::*;
use serde::{
    ser::{SerializeMap, SerializeSeq},
    Serialize, Serializer,
};
use serde_json::{json, Map, Value};
use std::{
    collections::HashMap,
    fs,
    io::{self, BufWriter, Write},
    path::Path,
};

pub const MAX_FILE_BYTES: usize = 25 * 1024 * 1024;
const LINK_TARGET: usize = 1_500_000;
const GRID: f64 = 0.04;
const QUAD_DEPTH: u32 = 3;
type Obj = Map<String, Value>;

// Use the shortest round-trip mantissa but Python's fixed/exponent cutovers,
// explicit exponent sign and exponent width. Keep 10.0 different from 10.
// serde_json already uses Python-compatible compact UTF-8 string escaping.
struct PythonJson;
impl serde_json::ser::Formatter for PythonJson {
    fn write_f64<W: ?Sized + Write>(&mut self, w: &mut W, v: f64) -> io::Result<()> {
        if !v.is_finite() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "nonfinite float",
            ));
        }
        if v == 0.0 {
            return w.write_all(if v.is_sign_negative() {
                b"-0.0"
            } else {
                b"0.0"
            });
        }
        if v.abs() < 1e16 && v.fract() == 0.0 {
            return write!(w, "{}.0", v as i64);
        }
        // std::fmt::Debug uses a different tie rule for a few binary64
        // values (e.g. 0x42a00e3832d59220). serde_json's shortest formatter
        // selects the same nearest/even decimal as CPython. Use a fixed stack
        // buffer, then adjust just Python's exponent display convention.
        let mut buf = [0u8; 64];
        let mut cursor = io::Cursor::new(&mut buf[..]);
        serde_json::to_writer(&mut cursor, &v).map_err(io::Error::other)?;
        let n = cursor.position() as usize;
        let text = std::str::from_utf8(&buf[..n]).map_err(io::Error::other)?;
        let fixed = v.abs() >= 1e-4 && v.abs() < 1e16;
        if !text.contains('e') && fixed {
            return w.write_all(text.as_bytes());
        }
        if let Some((m, e)) = text.split_once('e') {
            if !fixed {
                let k: i32 = e.parse().map_err(io::Error::other)?;
                return write!(w, "{m}e{k:+03}");
            }
        }
        let s = text.strip_prefix('-').unwrap_or(text);
        if v < 0.0 {
            w.write_all(b"-")?;
        }
        let (m, e) = s.split_once('e').unwrap_or((s, "0"));
        let dot = m.find('.').unwrap_or(m.len()) as i32;
        let mut digits = [0u8; 40];
        let mut len = 0;
        for c in m.bytes().filter(|c| *c != b'.') {
            digits[len] = c;
            len += 1;
        }
        let mut lo = 0;
        while lo < len && digits[lo] == b'0' {
            lo += 1;
        }
        while len > lo + 1 && digits[len - 1] == b'0' {
            len -= 1;
        }
        let ds = &digits[lo..len];
        let k = e.parse::<i32>().map_err(io::Error::other)? + dot - lo as i32 - 1;
        if !fixed {
            w.write_all(&ds[..1])?;
            if ds.len() > 1 {
                w.write_all(b".")?;
                w.write_all(&ds[1..])?;
            }
            return write!(w, "e{k:+03}");
        }
        if k < 0 {
            w.write_all(b"0.")?;
            for _ in 0..(-k - 1) {
                w.write_all(b"0")?;
            }
            return w.write_all(ds);
        }
        let integer = k as usize + 1;
        if integer >= ds.len() {
            w.write_all(ds)?;
            for _ in ds.len()..integer {
                w.write_all(b"0")?;
            }
            return w.write_all(b".0");
        }
        w.write_all(&ds[..integer])?;
        w.write_all(b".")?;
        w.write_all(&ds[integer..])
    }
}
fn serialize<T: Serialize + ?Sized, W: Write>(v: &T, w: W) -> Result<()> {
    Ok(v.serialize(&mut serde_json::Serializer::with_formatter(w, PythonJson))?)
}
pub fn json_bytes(obj: &Value) -> Result<Vec<u8>> {
    let mut v = Vec::new();
    serialize(obj, &mut v)?;
    Ok(v)
}
fn gzip<F: FnOnce(&mut dyn Write) -> Result<()>>(fill: F) -> Result<Vec<u8>> {
    // Matching Python 3.11/3.12 on Ubuntu/Linux using the system zlib backend:
    // gzip.compress(compresslevel=9, mtime=0) emits XFL=2 and OS=3.
    let mut encoder = GzBuilder::new()
        .mtime(0)
        .operating_system(3)
        .write(Vec::new(), Compression::best());
    {
        let mut w = BufWriter::with_capacity(128 * 1024, &mut encoder);
        fill(&mut w)?;
        // into_inner drains the buffer without GzEncoder::flush (Z_SYNC_FLUSH).
        // An extra sync-flush here changes bytes and can change split branches.
        w.into_inner().map_err(|e| e.into_error())?;
    }
    Ok(encoder.finish()?)
}
fn gzobj<T: Serialize + ?Sized>(obj: &T) -> Result<Vec<u8>> {
    gzip(|w| serialize(obj, w))
}
fn persist(path: &Path, bytes: &[u8]) -> Result<usize> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    fs::write(path, bytes).with_context(|| format!("write {}", path.display()))?;
    Ok(bytes.len())
}
fn cap_ok(cap: usize) -> Result<()> {
    ensure!(
        cap > 0 && cap <= MAX_FILE_BYTES,
        "cap must be 1..={MAX_FILE_BYTES}"
    );
    Ok(())
}
pub fn write_json_gz(path: &Path, obj: &Value, cap: usize) -> Result<usize> {
    cap_ok(cap)?;
    let data = gzobj(obj)?;
    ensure!(
        data.len() < cap,
        "{}: {} bytes meet/exceed {cap}",
        path.display(),
        data.len()
    );
    persist(path, &data)
}

fn varint(mut n: u64, w: &mut Vec<u8>) {
    while n >= 128 {
        w.push((n as u8) | 128);
        n >>= 7;
    }
    w.push(n as u8);
}
#[derive(Clone, Debug)]
pub struct Link {
    pub ord: u64,
    pub item: [u8; 16],
    pub section: [u8; 16],
    pub subsection: [u8; 16],
}
type StoreLinks = (u64, Vec<Link>);
pub fn encode_link_block(stores: &[StoreLinks]) -> Result<Vec<u8>> {
    let mut uuid_indices = HashMap::new();
    let mut raw_uuids = Vec::new();
    // Two bounded scans to avoid a second per-item structure for the block.
    for (_, links) in stores {
        for l in links {
            for u in [l.section, l.subsection] {
                uuid_indices.entry(u).or_insert_with(|| {
                    let i = raw_uuids.len();
                    raw_uuids.push(u);
                    i
                });
            }
        }
    }
    let mut b = Vec::new();
    b.extend_from_slice(b"FRTL\x01");
    varint(raw_uuids.len() as u64, &mut b);
    for u in raw_uuids {
        b.extend_from_slice(&u);
    }
    varint(
        stores.iter().filter(|(_, ls)| !ls.is_empty()).count() as u64,
        &mut b,
    );
    for (sid, ls) in stores.iter().filter(|(_, ls)| !ls.is_empty()) {
        varint(*sid, &mut b);
        varint(ls.len() as u64, &mut b);
        let mut prev = 0;
        for l in ls {
            varint(
                l.ord
                    .checked_sub(prev)
                    .ok_or_else(|| anyhow!("nonmonotone ordinal {sid}"))?,
                &mut b,
            );
            prev = l.ord;
            varint(uuid_indices[&l.section] as u64, &mut b);
            varint(uuid_indices[&l.subsection] as u64, &mut b);
            b.extend_from_slice(&l.item);
        }
    }
    Ok(b)
}
fn link_parts(
    stores: &[StoreLinks],
    cap: usize,
    output: &mut Vec<(Vec<u8>, Vec<u64>)>,
) -> Result<()> {
    let raw = encode_link_block(stores)?;
    let gz = gzip(|w| {
        w.write_all(&raw)?;
        Ok(())
    })?;
    if gz.len() < cap {
        output.push((gz, stores.iter().map(|(s, _)| *s).collect()));
        return Ok(());
    }
    ensure!(
        stores.len() > 1,
        "single store {} link block meets/exceeds {cap}",
        stores[0].0
    );
    let (a, b) = stores.split_at(stores.len() / 2);
    link_parts(a, cap, output)?;
    link_parts(b, cap, output)
}
/// Write a single caller-bounded group. If necessary, split only between
/// stores, preserving the original global block numbering and ordering.
pub fn write_link_batch(
    dir: &Path,
    first_index: usize,
    stores: &[(u64, Vec<Link>)],
    cap: usize,
) -> Result<(Vec<usize>, Obj)> {
    cap_ok(cap)?;
    if stores.is_empty() {
        return Ok((Vec::new(), Obj::new()));
    }
    ensure!(
        stores.iter().all(|(_, ls)| !ls.is_empty()),
        "empty store link set"
    );
    let mut encoded = Vec::new();
    link_parts(stores, cap, &mut encoded)?;
    let mut sizes = Vec::new();
    let mut by_store = Obj::new();
    for (gz, ids) in encoded {
        let ix = first_index + sizes.len();
        sizes.push(persist(&dir.join(format!("{ix:03}.bin.gz")), &gz)?);
        for sid in ids {
            by_store.insert(sid.to_string(), Value::from(ix));
        }
    }
    Ok((sizes, by_store))
}
/// Input is nonempty stores in lexicographic cell and ascending store order.
/// Up to four independently compressible groups are outstanding at a time.
/// Result sizes/indexes follow input order, never completion order.
pub fn write_links(dir: &Path, stores: &[StoreLinks], cap: usize) -> Result<(Vec<usize>, Obj)> {
    cap_ok(cap)?;
    let threshold = LINK_TARGET.min(1024usize.max(cap / 2));
    let mut spans = Vec::new();
    let (mut start, mut estimated) = (0, 0);
    for (i, (_, ls)) in stores.iter().enumerate() {
        ensure!(!ls.is_empty(), "unexpected empty store link set");
        estimated += ls.len() * 18 + 8;
        if estimated >= threshold {
            spans.push(start..i + 1);
            start = i + 1;
            estimated = 0;
        }
    }
    if start < stores.len() {
        spans.push(start..stores.len());
    }
    let mut sizes = Vec::new();
    let mut by_store = Obj::new();
    for window in spans.chunks(4) {
        let completed: Result<Vec<_>> = window
            .par_iter()
            .map(|range| {
                let mut files = Vec::new();
                link_parts(&stores[range.clone()], cap, &mut files)?;
                Ok(files)
            })
            .collect();
        for (gz, ids) in completed?.into_iter().flatten() {
            let ix = sizes.len();
            sizes.push(persist(&dir.join(format!("{ix:03}.bin.gz")), &gz)?);
            for sid in ids {
                by_store.insert(sid.to_string(), Value::from(ix));
            }
        }
    }
    Ok((sizes, by_store))
}

#[derive(Clone, Copy)]
struct Record<'a> {
    sid: u64,
    lat: f64,
    lon: f64,
    row: &'a Value,
    items: &'a [Value],
}
fn cells_json<
    N: Serialize + ?Sized,
    D: Serialize + ?Sized,
    S: Serialize + ?Sized,
    I: Serialize + ?Sized,
>(
    names: &N,
    descs: &D,
    stores: &S,
    items: &I,
) -> Result<Vec<u8>> {
    gzip(|w| {
        w.write_all(b"{\"names\":")?;
        serialize(names, &mut *w)?;
        w.write_all(b",\"descs\":")?;
        serialize(descs, &mut *w)?;
        w.write_all(b",\"stores\":")?;
        serialize(stores, &mut *w)?;
        w.write_all(b",\"items\":")?;
        serialize(items, &mut *w)?;
        w.write_all(b"}")?;
        Ok(())
    })
}
fn intern<'a>(s: &'a str, dict: &mut Vec<&'a str>, ids: &mut HashMap<&'a str, usize>) -> usize {
    *ids.entry(s).or_insert_with(|| {
        let i = dict.len();
        dict.push(s);
        i
    })
}
// Oversized cells may split more than once. Borrow the complete, immutable
// item and replace just two indexes during serialization, rather than cloning
// every variable-length row and its strings into a second serde_json tree.
struct Reindexed<'a> {
    row: &'a [Value],
    name: usize,
    desc: Option<usize>,
}
impl Serialize for Reindexed<'_> {
    fn serialize<S: Serializer>(&self, s: S) -> std::result::Result<S::Ok, S::Error> {
        let mut seq = s.serialize_seq(Some(self.row.len()))?;
        for (i, v) in self.row.iter().enumerate() {
            match (i, self.desc) {
                (1, _) => seq.serialize_element(&self.name)?,
                (10, Some(d)) => seq.serialize_element(&d)?,
                _ => seq.serialize_element(v)?,
            }
        }
        seq.end()
    }
}
struct ItemGroups<'a>(Vec<(u64, Vec<Reindexed<'a>>)>);
impl Serialize for ItemGroups<'_> {
    fn serialize<S: Serializer>(&self, s: S) -> std::result::Result<S::Ok, S::Error> {
        let mut map = s.serialize_map(Some(self.0.len()))?;
        for (id, rows) in &self.0 {
            map.serialize_entry(&id.to_string(), rows)?;
        }
        map.end()
    }
}
fn repack(names: &[String], descs: &[String], records: &[Record]) -> Result<Vec<u8>> {
    let (mut ns, mut ds, mut nsid, mut dsid) =
        (Vec::new(), Vec::new(), HashMap::new(), HashMap::new());
    let mut sts = Vec::with_capacity(records.len());
    let mut its = ItemGroups(Vec::with_capacity(records.len()));
    for r in records {
        sts.push(r.row);
        if r.items.is_empty() {
            continue;
        }
        let mut rows = Vec::with_capacity(r.items.len());
        for item in r.items {
            let row = item.as_array().context("cell item row is not an array")?;
            ensure!(row.len() > 10, "short cell item");
            let n = row[1].as_u64().context("name ref")? as usize;
            let name = intern(
                names.get(n).context("name out of range")?,
                &mut ns,
                &mut nsid,
            );
            let d = row[10].as_i64().context("description ref")?;
            let desc = if d >= 0 {
                Some(intern(
                    descs.get(d as usize).context("description out of range")?,
                    &mut ds,
                    &mut dsid,
                ))
            } else {
                None
            };
            rows.push(Reindexed { row, name, desc });
        }
        its.0.push((r.sid, rows));
    }
    cells_json(&ns, &ds, &sts, &its)
}

/// If the encounter-order dictionaries and store map already have the exact
/// repacked form, a known oversized gzip need not be recomputed. If anything
/// is noncanonical (including retained empty store keys), take the old path.
fn already_repacked(names: &[String], descs: &[String], rs: &[Record], items: &Obj) -> bool {
    use std::collections::HashSet;
    if names.iter().collect::<HashSet<_>>().len() != names.len()
        || descs.iter().collect::<HashSet<_>>().len() != descs.len()
    {
        return false;
    }
    let (mut next_name, mut next_desc) = (0usize, 0usize);
    let mut keys = items.keys();
    for r in rs {
        if r.items.is_empty() {
            continue;
        }
        if !keys.next().is_some_and(|k| k == &r.sid.to_string()) {
            return false;
        }
        for row in r.items {
            let Some(n) = row.get(1).and_then(Value::as_u64) else {
                return false;
            };
            if n > next_name as u64 {
                return false;
            }
            if n == next_name as u64 {
                next_name += 1;
            }
            let Some(d) = row.get(10).and_then(Value::as_i64) else {
                return false;
            };
            if d >= 0 {
                if d > next_desc as i64 {
                    return false;
                }
                if d == next_desc as i64 {
                    next_desc += 1;
                }
            }
        }
    }
    keys.next().is_none() && next_name == names.len() && next_desc == descs.len()
}

/// The root representation has already been compressed by the caller. The first
/// fitting part remains in memory only until the second confirms multipart;
/// subsequent parts are consumed immediately rather than collecting all blobs.
fn bisect_cell<F: FnMut(Vec<u8>) -> Result<()>>(
    ns: &[String],
    ds: &[String],
    rs: &[Record],
    cap: usize,
    known_large: bool,
    emit: &mut F,
) -> Result<()> {
    if !known_large {
        let gz = repack(ns, ds, rs)?;
        if gz.len() < cap {
            return emit(gz);
        }
    }
    if rs.len() > 1 {
        let (a, b) = rs.split_at(rs.len() / 2);
        bisect_cell(ns, ds, a, cap, false, emit)?;
        return bisect_cell(ns, ds, b, cap, false, emit);
    }
    let r = rs.first().context("empty oversize cell")?;
    ensure!(
        r.items.len() > 1,
        "single item in store {} meets/exceeds {cap}",
        r.sid
    );
    let (a, b) = r.items.split_at(r.items.len() / 2);
    bisect_cell(ns, ds, &[Record { items: a, ..*r }], cap, false, emit)?;
    bisect_cell(ns, ds, &[Record { items: b, ..*r }], cap, false, emit)
}
fn multiparts(
    dir: &Path,
    key: &str,
    ns: &[String],
    ds: &[String],
    rs: &[Record],
    cap: usize,
) -> Result<(usize, usize)> {
    let mut sorted = rs.to_vec();
    sorted.sort_by_key(|r| r.sid);
    let (mut first, mut count, mut bytes) = (None::<Vec<u8>>, 0, 0);
    bisect_cell(
        ns,
        ds,
        &sorted,
        cap,
        rs.windows(2).all(|r| r[0].sid <= r[1].sid),
        &mut |gz| {
            bytes += gz.len();
            if count == 0 {
                first = Some(gz);
            } else {
                if let Some(old) = first.take() {
                    persist(&dir.join(format!("{key}_p0.json.gz")), &old)?;
                }
                persist(&dir.join(format!("{key}_p{count}.json.gz")), &gz)?;
            }
            count += 1;
            Ok(())
        },
    )?;
    if let Some(one) = first {
        persist(&dir.join(format!("{key}.json.gz")), &one)?;
    }
    Ok((count, bytes))
}
fn split_cell(
    dir: &Path,
    key: &str,
    b: [f64; 4],
    ns: &[String],
    ds: &[String],
    rs: &[Record],
    cap: usize,
    depth: u32,
    known_large: bool,
    leaves: &mut Vec<Value>,
    updates: &mut Obj,
) -> Result<()> {
    let gz = if known_large {
        None
    } else {
        Some(repack(ns, ds, rs)?).filter(|g| g.len() < cap)
    };
    let (bytes, parts) = if let Some(gz) = gz {
        (persist(&dir.join(format!("{key}.json.gz")), &gz)?, 1)
    } else {
        if depth < QUAD_DEPTH && rs.len() > 1 {
            let [la, lb, oa, ob] = b;
            let lm = (la + lb) / 2.;
            let om = (oa + ob) / 2.;
            let bounds = [
                [la, lm, oa, om],
                [la, lm, om, ob],
                [lm, lb, oa, om],
                [lm, lb, om, ob],
            ];
            let mut q: [Vec<Record>; 4] = Default::default();
            for &r in rs {
                q[2 * (r.lat >= lm) as usize + (r.lon >= om) as usize].push(r);
            }
            if q.iter().filter(|a| !a.is_empty()).count() >= 2 {
                for (i, sub) in q.iter().enumerate().filter(|(_, s)| !s.is_empty()) {
                    split_cell(
                        dir,
                        &format!("{key}_q{i}"),
                        bounds[i],
                        ns,
                        ds,
                        sub,
                        cap,
                        depth + 1,
                        false,
                        leaves,
                        updates,
                    )?;
                }
                return Ok(());
            }
        }
        let (p, n) = multiparts(dir, key, ns, ds, rs, cap)?;
        (n, p)
    };
    let bounds = b.map(|v| (v * 1e6).round() / 1e6);
    let mut leaf = json!({"k":key,"b":bounds,"stores":rs.len(),"products":rs.iter().map(|r|r.items.len()).sum::<usize>(),"bytes":bytes});
    if parts > 1 {
        leaf["parts"] = Value::from(parts);
    }
    leaves.push(leaf);
    for r in rs {
        updates.insert(r.sid.to_string(), Value::from(key));
    }
    Ok(())
}
pub fn write_cell(
    dir: &Path,
    key: &str,
    names: &[String],
    descs: &[String],
    stores: &[Value],
    items: &Obj,
    cap: usize,
) -> Result<(Value, Obj)> {
    cap_ok(cap)?;
    let (ri, ci) = key.split_once('_').context("invalid cell key")?;
    let (ri, ci) = (ri.parse::<i64>()?, ci.parse::<i64>()?);
    let gz = cells_json(names, descs, stores, items)?;
    let products = items.values().try_fold(0usize, |n, v| {
        Ok::<_, anyhow::Error>(n + v.as_array().context("bad items")?.len())
    })?;
    if gz.len() < cap {
        let bytes = persist(&dir.join(format!("{key}.json.gz")), &gz)?;
        return Ok((
            json!({"stores":stores.len(),"products":products,"bytes":bytes}),
            Obj::new(),
        ));
    }
    drop(gz);
    let mut rows = Vec::with_capacity(stores.len());
    for row in stores {
        let sid = row[0].as_u64().context("store id")?;
        let (lat, lon) = (
            row[5].as_f64().context("store lat")?,
            row[6].as_f64().context("store lon")?,
        );
        let owned = items.get(&sid.to_string());
        let slice = match owned {
            Some(v) => v.as_array().context("store item list")?.as_slice(),
            None => &[],
        };
        rows.push(Record {
            sid,
            lat,
            lon,
            row,
            items: slice,
        });
    }
    let (lat, lon) = (ri as f64 * GRID, ci as f64 * GRID);
    let (mut leaves, mut updates) = (Vec::new(), Obj::new());
    split_cell(
        dir,
        key,
        [lat, lat + GRID, lon, lon + GRID],
        names,
        descs,
        &rows,
        cap,
        0,
        already_repacked(names, descs, &rows, items),
        &mut leaves,
        &mut updates,
    )?;
    let bytes = leaves
        .iter()
        .map(|l| l["bytes"].as_u64().unwrap())
        .sum::<u64>();
    let mut meta = json!({"stores":stores.len(),"products":products,"bytes":bytes});
    if leaves.len() == 1 && leaves[0]["k"] == key {
        if let Some(n) = leaves[0].get("parts") {
            meta["parts"] = n.clone();
        }
        return Ok((meta, Obj::new()));
    }
    meta["sub"] = Value::Array(leaves);
    Ok((meta, updates))
}
fn hist_subset(rows: &[(i64, &str, &Value)]) -> Result<Vec<u8>> {
    gzip(|w| {
        w.write_all(b"{")?;
        for (i, (_, key, val)) in rows.iter().enumerate() {
            if i != 0 {
                w.write_all(b",")?;
            }
            serialize(key, &mut *w)?;
            w.write_all(b":")?;
            serialize(*val, &mut *w)?;
        }
        w.write_all(b"}")?;
        Ok(())
    })
}
fn hist_parts<F: FnMut(Vec<u8>) -> Result<()>>(
    rows: &[(i64, &str, &Value)],
    cap: usize,
    emit: &mut F,
) -> Result<()> {
    let gz = hist_subset(rows)?;
    if gz.len() < cap {
        return emit(gz);
    }
    ensure!(rows.len() > 1, "single store history meets/exceeds {cap}");
    drop(gz);
    let (a, b) = rows.split_at(rows.len() / 2);
    hist_parts(a, cap, emit)?;
    hist_parts(b, cap, emit)
}
pub fn write_hist_bucket(
    dir: &Path,
    bi: usize,
    entries: &Obj,
    cap: usize,
) -> Result<(usize, usize, usize)> {
    ensure!(bi < 256, "history bucket id must be 0..255");
    cap_ok(cap)?;
    let gz = gzobj(entries)?;
    if gz.len() < cap {
        return Ok((bi, persist(&dir.join(format!("{bi:03}.json.gz")), &gz)?, 1));
    }
    drop(gz);
    let mut sorted = entries
        .iter()
        .map(|(s, v)| Ok((s.parse::<i64>()?, s.as_str(), v)))
        .collect::<Result<Vec<_>>>()?;
    sorted.sort_by_key(|r| r.0);
    let (mut parts, mut bytes) = (0, 0);
    hist_parts(&sorted, cap, &mut |gz| {
        bytes += persist(&dir.join(format!("{bi:03}_p{parts}.json.gz")), &gz)?;
        parts += 1;
        Ok(())
    })?;
    Ok((bi, bytes, parts))
}

#[cfg(test)]
mod writer_tests {
    use super::*;
    use std::{
        path::PathBuf,
        process::Command,
        sync::atomic::{AtomicU64, Ordering},
        time::Instant,
    };
    static NUM: AtomicU64 = AtomicU64::new(0);
    struct Temp(PathBuf);
    impl Temp {
        fn new() -> Self {
            let base = std::env::temp_dir();
            loop {
                let d = base.join(format!(
                    "frt-rust-writer-{}-{}",
                    std::process::id(),
                    NUM.fetch_add(1, Ordering::Relaxed)
                ));
                match fs::create_dir(&d) {
                    Ok(()) => return Self(d),
                    Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {}
                    Err(e) => panic!("{e}"),
                }
            }
        }
    }
    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }
    fn root() -> PathBuf {
        std::env::var_os("FRT_REF_ROOT")
            .map(PathBuf::from)
            .unwrap_or_else(|| Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
    }
    fn reference(code: &str, t: &Temp) {
        let run = Command::new(std::env::var_os("PYTHON").unwrap_or_else(|| "python3".into()))
            .args(["-c", code])
            .arg(&t.0)
            .arg(root())
            .output()
            .unwrap();
        assert!(
            run.status.success(),
            "Python reference: {}",
            String::from_utf8_lossy(&run.stderr)
        );
        if !run.stdout.is_empty() {
            print!("{}", String::from_utf8_lossy(&run.stdout));
        }
    }
    fn save(t: &Temp, name: &str, v: &Value) {
        fs::write(t.0.join(name), json_bytes(v).unwrap()).unwrap();
    }
    fn rev_check(t: &Temp) {
        reference(
            r#"
import gzip,json,pathlib,sys
d=pathlib.Path(sys.argv[1]); a=d/'expected';b=d/'actual'
files=lambda root:{str(p.relative_to(root)):p for p in root.rglob('*') if p.is_file()}
ca,cb=files(a),files(b)
assert ca.keys()==cb.keys(),(ca.keys()-cb.keys(),cb.keys()-ca.keys())
for k,p in ca.items():
    x,y=p.read_bytes(),cb[k].read_bytes()
    if k.endswith('.gz'):
        assert gzip.decompress(x)==gzip.decompress(y),f'payload mismatch: {k}'
        assert x[:3]==y[:3]==b'\x1f\x8b\x08' and x[4:8]==y[4:8]==b'\0'*4,k
        assert x[8]==y[8]==2,k
        assert len(x)==len(y),(k,len(x),len(y))
        # The OS header byte may differ across CPython versions. Test the
        # compression stream, header fields and trailer, independently of OS.
        assert x[:9]+x[10:]==y[:9]+y[10:],f'gzip bitstream mismatch: {k}'
    else:assert json.loads(x)==json.loads(y),k
"#,
            t,
        )
    }
    #[test]
    fn python_float_escapes_and_strict_filename_gate() {
        let t = Temp::new();
        let obj = json!([
            "台灣\u{0000}\u{0001}\u{0008}\n\r\t/💫\u{2028}\u{007f}",
            100,
            100.0,
            -0.0,
            0.00001,
            0.0001,
            0.00000123,
            1e16,
            1e30,
            123.45678901234568
        ]);
        save(&t, "rust.json", &obj);
        reference(
            r#"
import json,sys,pathlib
s=(pathlib.Path(sys.argv[1])/'rust.json').read_bytes()
assert json.dumps(json.loads(s),ensure_ascii=False,separators=(',',':')).encode()==s,(s,json.loads(s))
"#,
            &t,
        );
        let n = gzobj(&obj).unwrap().len();
        assert!(write_json_gz(&t.0.join("cut.gz"), &obj, n).is_err());
        assert!(!t.0.join("cut.gz").exists());
        assert_eq!(write_json_gz(&t.0.join("pass.gz"), &obj, n + 1).unwrap(), n);
        assert!(write_json_gz(&t.0.join("too-large.gz"), &obj, MAX_FILE_BYTES + 1).is_err());
    }
    #[test]
    fn float_tokens_match_cpython_across_binary64() {
        let t = Temp::new();
        let mut f = BufWriter::new(fs::File::create(t.0.join("floats")).unwrap());
        let mut bits = 0x7e3122493abcd12fu64;
        for _ in 0..100_000 {
            bits ^= bits << 13;
            bits ^= bits >> 7;
            bits ^= bits << 17;
            let v = f64::from_bits(bits);
            if v.is_finite() {
                write!(&mut f, "{bits:016x} ").unwrap();
                serialize(&v, &mut f).unwrap();
                writeln!(&mut f).unwrap();
            }
        }
        f.flush().unwrap();
        reference(
            r#"
import pathlib,struct,sys
with (pathlib.Path(sys.argv[1])/'floats').open() as f:
    for line in f:
        h,s=line.split(); expected=repr(struct.unpack('>d',bytes.fromhex(h))[0])
        assert s==expected,(h,s,expected)
"#,
            &t,
        );
    }
    #[test]
    fn cell_split_frtl_and_history_match_python_and_client() {
        let t = Temp::new();
        let out = t.0.join("actual");
        reference(
            r#"
import pathlib,sys,json,gzip,uuid
d=pathlib.Path(sys.argv[1]); src=pathlib.Path(sys.argv[2]); sys.path.insert(0,str(src/'frt/cf-static'))
import build_shards as b
e=d/'expected';e.mkdir()
coords=[(25.005,121.525),(25.005,121.555),(25.035,121.525),(25.035,121.555)]
names=[f'UniqueProductName_{i}_'+'X'*24 for i in range(40)]
descs=[f'UniqueDesc_{i}_'+'Y'*30 for i in range(40)]
def store(i,la,lo):
    return [i,'55555555-5555-4555-8555-555555555555',f'Shop {i}','台北市','大安區',la,lo,4.8,100,i,f'shop {i}',10,10,10,0,0,0,0,0,0,0,10,'addr','https://www.ubereats.com/tw/store/s/abc']
items={str(i):[[j,(i-1)*10+j,0,1,1,0,0,0,0,0,(i-1)*10+j,100,100,None,100,1,None,'','',None,0,0,3,0,100,100,0,0,None,None,-1,-1,-1,0,0,1] for j in range(10)] for i in range(1,5)}
key=b.cell_key(*coords[0])
sets=[('flat',5000,[store(i,*c) for i,c in enumerate(coords,1)]),('quad',600,[store(i,*c) for i,c in enumerate(coords,1)]),('same',600,[store(i,*coords[0]) for i in range(1,5)])]
hist={str(i):{str(j):[[f'{i:02x}{j:02x}',10000+i*100+j,0,1,0,1,10000+i*100+j]] for j in range(20)} for i in range(1,9)}
meta={}
for k,cap,sts in sets:
    meta[k]=b.write_cell_shard(e/k,key,names,descs,sts,items,cap)
assert 'sub' in meta['quad'][0] and meta['same'][0]['parts']>1
meta['hist']=b.write_hist_bucket(e/'hist',7,hist,600)
assert meta['hist'][2]>1
meta['empty']=b.write_hist_bucket(e/'hist',255,{},600)
ls=[(101,[(0,bytes([51])*16,bytes([17])*16,bytes([34])*16),(135,bytes([68])*16,bytes([17])*16,bytes([34])*16)]),(217,[(255,bytes([85])*16,bytes([34])*16,bytes([17])*16)])]
raw=b.encode_link_block(ls);(e/'links').mkdir();(e/'links/000.bin.gz').write_bytes(gzip.compress(raw,compresslevel=9,mtime=0))
meta['links']=[[len((e/'links/000.bin.gz').read_bytes())],{'101':0,'217':0}]
(d/'fixture').write_text(json.dumps([key,sets,names,descs,items,hist]))
(e/'meta').write_text(json.dumps(meta))
"#,
            &t,
        );
        let x: Value = serde_json::from_slice(&fs::read(t.0.join("fixture")).unwrap()).unwrap();
        let names: Vec<String> = serde_json::from_value(x[2].clone()).unwrap();
        let descs: Vec<String> = serde_json::from_value(x[3].clone()).unwrap();
        let mut meta = Obj::new();
        for cfg in x[1].as_array().unwrap() {
            let k = cfg[0].as_str().unwrap();
            let result = write_cell(
                &out.join(k),
                x[0].as_str().unwrap(),
                &names,
                &descs,
                cfg[2].as_array().unwrap(),
                x[4].as_object().unwrap(),
                cfg[1].as_u64().unwrap() as usize,
            )
            .unwrap();
            meta.insert(k.into(), json!(result));
        }
        meta.insert(
            "hist".into(),
            json!(write_hist_bucket(&out.join("hist"), 7, x[5].as_object().unwrap(), 600).unwrap()),
        );
        meta.insert(
            "empty".into(),
            json!(write_hist_bucket(&out.join("hist"), 255, &Obj::new(), 600).unwrap()),
        );
        let ls = vec![
            (
                101,
                vec![
                    Link {
                        ord: 0,
                        item: [51; 16],
                        section: [17; 16],
                        subsection: [34; 16],
                    },
                    Link {
                        ord: 135,
                        item: [68; 16],
                        section: [17; 16],
                        subsection: [34; 16],
                    },
                ],
            ),
            (
                217,
                vec![Link {
                    ord: 255,
                    item: [85; 16],
                    section: [34; 16],
                    subsection: [17; 16],
                }],
            ),
        ];
        meta.insert(
            "links".into(),
            json!(write_links(&out.join("links"), &ls, 600).unwrap()),
        );
        fs::write(out.join("meta"), json_bytes(&Value::Object(meta)).unwrap()).unwrap();
        rev_check(&t);
        let code = r#"
import fs from 'node:fs';import path from 'node:path';import zlib from 'node:zlib';import assert from 'node:assert/strict';
const [out,root]=process.argv.slice(1);
const src=fs.readFileSync(path.join(root,'web/frt-static-client.js'),'utf8');
const {decodeLinkBlock,lookupBlockLink,mergeCellParts}=new Function(src.replace(/^export\s+/gm,'')+'\nreturn {decodeLinkBlock,lookupBlockLink,mergeCellParts};')();
const links=decodeLinkBlock(zlib.gunzipSync(fs.readFileSync(path.join(out,'links/000.bin.gz'))));
assert.equal(lookupBlockLink(links,101,134),null);assert.equal(lookupBlockLink(links,101,135).itemUuid,'44444444-4444-4444-4444-444444444444');
const dir=path.join(out,'same');const cs=fs.readdirSync(dir).sort().map(n=>JSON.parse(zlib.gunzipSync(fs.readFileSync(path.join(dir,n)))));
const c=mergeCellParts(cs);assert.equal(c.stores.length,4);let n=0;
for(const [sid,rows] of Object.entries(c.items))for(const it of rows){assert.ok(c.names[it[1]].startsWith('UniqueProductName_'+((+sid-1)*10+it[0])+'_'));assert.ok(c.descs[it[10]].startsWith('UniqueDesc_'+((+sid-1)*10+it[0])+'_'));n++;}
assert.equal(n,40);
"#;
        let node = Command::new("node")
            .args(["--input-type=module", "-e", code])
            .arg(&out)
            .arg(root())
            .output()
            .unwrap();
        assert!(
            node.status.success(),
            "Node client: {}",
            String::from_utf8_lossy(&node.stderr)
        );
    }
    #[test]
    fn oversized_individual_history_link_or_item_rejects() {
        let t = Temp::new();
        let mut h = Obj::new();
        h.insert("5".into(), json!(["nonsplittable"]));
        assert!(write_hist_bucket(&t.0, 5, &h, 1).is_err());
        let ls = vec![(
            5,
            vec![Link {
                ord: 34,
                item: [4; 16],
                section: [2; 16],
                subsection: [3; 16],
            }],
        )];
        assert!(write_links(&t.0, &ls, 1).is_err());
        let mut items = Obj::new();
        items.insert("5".into(), json!([[0, 0, 0, 0, 0, 0, 0, 0, 0, 0, -1]]));
        assert!(write_cell(
            &t.0,
            "0_0",
            &["name".into()],
            &[],
            &[json!([5, null, null, null, null, 0.001, 0.001])],
            &items,
            1
        )
        .is_err());
        assert!(fs::read_dir(t.0.as_path()).unwrap().next().is_none());
    }
    // Also run explicitly with --ignored --nocapture. This is a real cap
    // stress test of both writers (not a scaled cap and not a full State run).
    #[test]
    #[ignore = "~38 MB generated JSON and repeated level-9 compression"]
    fn real_25_mib_splits_one_store_and_matches_python() {
        let t = Temp::new();
        let n = 28000;
        let mut x = 123456789u64;
        let alphabet = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
        let descs: Vec<String> = (0..n)
            .map(|_| {
                let v: Vec<u8> = (0..1320)
                    .map(|_| {
                        x ^= x << 13;
                        x ^= x >> 7;
                        x ^= x << 17;
                        alphabet[(x >> 58) as usize]
                    })
                    .collect();
                String::from_utf8(v).unwrap()
            })
            .collect();
        let names = vec!["same".to_owned()];
        let stores = vec![json!([5, "uuid", "name", "", "", 25.011, 121.51])];
        let mut it = Obj::new();
        it.insert(
            "5".into(),
            Value::Array(
                (0..n)
                    .map(|i| json!([i, 0, 0, 0, 1, 0, 0, 0, 0, 0, i]))
                    .collect(),
            ),
        );
        let full = cells_json(&names, &descs, &stores, &it).unwrap().len();
        assert!(full >= MAX_FILE_BYTES);
        let begin = Instant::now();
        let (meta, u) = write_cell(
            &t.0.join("actual"),
            "625_3037",
            &names,
            &descs,
            &stores,
            &it,
            MAX_FILE_BYTES,
        )
        .unwrap();
        assert!(meta["parts"].as_u64().unwrap() > 1 && u.is_empty());
        let elapsed = begin.elapsed();
        fs::write(t.0.join("actual/meta"), json_bytes(&meta).unwrap()).unwrap();
        let mut f = BufWriter::new(fs::File::create(t.0.join("fixture")).unwrap());
        serialize(&(&names, &descs, &stores, &it), &mut f).unwrap();
        f.flush().unwrap();
        reference(
            r#"
import json,pathlib,sys,time
d=pathlib.Path(sys.argv[1]);sys.path.insert(0,str(pathlib.Path(sys.argv[2])/'frt/cf-static'))
import build_shards as b
with open(d/'fixture') as f:names,descs,stores,items=json.load(f)
t=time.monotonic();m,u=b.write_cell_shard(d/'expected','625_3037',names,descs,stores,items,b.MAX_FILE_BYTES);elapsed=time.monotonic()-t
assert m['parts']>=2 and not u and all(p.stat().st_size<b.MAX_FILE_BYTES for p in (d/'expected').glob('*.gz'))
print('FRT_WRITER_REAL_CAP_PYTHON='+json.dumps({'seconds':elapsed,**m},separators=(',',':')))
(d/'expected/meta').write_text(json.dumps(m))
"#,
            &t,
        );
        rev_check(&t);
        println!(
            "FRT_WRITER_REAL_CAP_RUST={}",
            json!({"uncut_gzip_bytes":full,"seconds":elapsed.as_secs_f64(),"meta":meta})
        );
    }
}
