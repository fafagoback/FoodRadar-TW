//! Isolated STATE -> CF candidate. NO network, workflow, release, or production entry points.
mod legacy_base;
mod legacy_chunks;
mod legacy_index;
mod legacy_io;
mod products;
mod source;
mod writer;
use anyhow::{ensure, Context, Result};
use rayon::prelude::*;
use serde_json::{json, Map, Value as V};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, HashMap},
    fs::{self, File},
    io::{Read, Seek, SeekFrom, Write},
    path::{Path, PathBuf},
    process::Command,
    time::Instant,
};
type Obj = Map<String, V>;
const LIMIT: usize = 25 * 1024 * 1024;
fn load(p: &Path) -> Result<V> {
    Ok(serde_json::from_reader(
        File::open(p).with_context(|| format!("open {}", p.display()))?,
    )?)
}
fn a(v: &V) -> Result<&Vec<V>> {
    v.as_array().context("expected an array")
}
fn sval<'a>(v: &'a V) -> Result<&'a str> {
    v.as_str().context("expected text")
}
fn nat(v: &V) -> Result<usize> {
    v.as_u64()
        .map(|x| x as usize)
        .context("expected unsigned integer")
}
fn f(v: &V) -> Result<f64> {
    v.as_f64()
        .filter(|x| x.is_finite())
        .context("expected finite coordinate")
}
fn jsnum(v: &V) -> V {
    if let Some(x) = v.as_f64() {
        if x.fract() == 0. && x.abs() < 9_007_199_254_740_992. {
            return json!(x as i64);
        }
    }
    v.clone()
}
fn canonical(v: &V) -> V {
    match v {
        V::Object(o) => {
            let mut k = o.keys().collect::<Vec<_>>();
            k.sort_unstable();
            V::Object(
                k.into_iter()
                    .map(|k| (k.clone(), canonical(&o[k])))
                    .collect(),
            )
        }
        V::Array(x) => V::Array(x.iter().map(canonical).collect()),
        _ => v.clone(),
    }
}
fn morton(lat: f64, lon: f64) -> u64 {
    let (y, x) = (
        ((lat + 90.) * 10000.) as u64,
        ((lon + 180.) * 10000.) as u64,
    );
    (0..22).fold(0, |z, i| {
        z | (((x >> i) & 1) << (2 * i)) | (((y >> i) & 1) << (2 * i + 1))
    })
}
fn points(roster: &V, state: &source::State, plan: &V) -> Result<Vec<V>> {
    ensure!(
        roster["format"] == "delivery-roster-v1"
            && roster["source"]["batch_id"] == plan["batch_id"]
            && roster["source"]["source_run_id"] == plan["source_run_id"],
        "delivery source/plan mismatch"
    );
    let mut r = roster.clone();
    let hash = r
        .as_object_mut()
        .context("roster object required")?
        .shift_remove("sha256")
        .context("missing roster SHA")?;
    ensure!(
        hex::encode(Sha256::digest(writer::json_bytes(&canonical(&r))?)) == sval(&hash)?,
        "roster hash mismatch"
    );
    let im: HashMap<&str, usize> = state
        .ids
        .iter()
        .enumerate()
        .map(|(i, s)| (s.as_str(), i + 1))
        .collect();
    let mut rows = vec![];
    let mut seen = std::collections::HashSet::new();
    for p in a(&roster["points"])? {
        let id = sval(&p[0])?;
        ensure!(seen.insert(id), "duplicate delivery point");
        let (lat, lon) = (f(&p[1])?, f(&p[2])?);
        ensure!(
            lat.abs() <= 90. && lon.abs() <= 180.,
            "invalid delivery coordinate"
        );
        let mut ids = vec![];
        let mut last = None;
        for s in a(&p[3])? {
            let k = sval(s)?;
            ensure!(
                uuid::Uuid::parse_str(k)?.to_string() == k && last.map_or(true, |l| l < k),
                "unsorted or invalid coverage"
            );
            last = Some(k);
            if let Some(i) = im.get(k) {
                ids.push(*i)
            }
        }
        ids.sort_unstable();
        rows.push((morton(lat, lon), json!([id, p[1], p[2], ids])));
    }
    rows.sort_by_key(|p| p.0);
    Ok(rows.into_iter().map(|p| p.1).collect())
}
fn bridge(
    repo: &Path,
    tmp: &Path,
    state: &source::State,
    g: &source::Globals,
    plan: &V,
    roster: &V,
) -> Result<V> {
    let inp = tmp.join("projection-in.json");
    let out = tmp.join("projection-result.json");
    // Metadata only: no Golden search, links, history, dictionary or item rows.
    serde_json::to_writer(
        File::create(&inp)?,
        &json!({"meta":g.store_meta,"times":g.tokens["ts"],"points":points(roster,state,plan)?}),
    )?;
    ensure!(
        Command::new("node")
            .arg(repo.join("frt/rust-shard-builder/project-metadata.mjs"))
            .arg(&inp)
            .arg(&out)
            .status()?
            .success(),
        "JS metadata projection failed"
    );
    let v = load(&out)?;
    ensure!(
        a(&v["stores"])?.len() == state.ids.len(),
        "incomplete JS store projection"
    );
    Ok(v)
}
// Only store one bucket's history in memory per writer. The spool contains length-delimited
// public history bytes, not duplicated native search/detail/UUID/history tables.
struct HistSpool {
    path: PathBuf,
    spans: Vec<(usize, u64, usize)>,
    size: u64,
}
impl HistSpool {
    fn push(&mut self, sid: usize, v: &V) -> Result<()> {
        if v.as_object()
            .context("history must be an object")?
            .is_empty()
        {
            return Ok(());
        }
        let b = serde_json::to_vec(v)?;
        let mut out = fs::OpenOptions::new()
            .append(true)
            .create(true)
            .open(&self.path)?;
        out.write_all(&b)?;
        self.spans.push((sid, self.size, b.len()));
        self.size += b.len() as u64;
        Ok(())
    }
    fn finish(mut self, dir: &Path, i: usize, cap: usize) -> Result<(usize, usize, usize)> {
        let mut o = Obj::new();
        if !self.spans.is_empty() {
            let mut file = File::open(&self.path)?;
            self.spans.sort_by_key(|x| x.0);
            for (sid, off, n) in self.spans {
                file.seek(SeekFrom::Start(off))?;
                let mut b = vec![0; n];
                file.read_exact(&mut b)?;
                o.insert(sid.to_string(), serde_json::from_slice(&b)?);
            }
        }
        writer::write_hist_bucket(dir, i, &o, cap)
    }
}
fn intern(s: &str, ids: &mut HashMap<String, usize>, vals: &mut Vec<String>) -> usize {
    if let Some(&i) = ids.get(s) {
        i
    } else {
        let i = vals.len();
        ids.insert(s.to_owned(), i);
        vals.push(s.to_owned());
        i
    }
}
fn run() -> Result<()> {
    let mut args = std::env::args().skip(1);
    let mut opt = HashMap::new();
    while let Some(k) = args.next() {
        ensure!(
            [
                "--state",
                "--plan",
                "--roster",
                "--out",
                "--repo-root",
                "--max-file-bytes",
                "--threads",
                "--tmp",
                "--identity-audit"
            ]
            .contains(&k.as_str()),
            "unknown argument: {k}"
        );
        let value = args
            .next()
            .with_context(|| format!("value required for {k}"))?;
        ensure!(opt.insert(k.clone(), value).is_none(), "duplicate {k}")
    }
    let req = |k: &str| -> Result<PathBuf> {
        Ok(PathBuf::from(
            opt.get(k).with_context(|| format!("required {k}"))?,
        ))
    };
    let state_dir = req("--state")?;
    let plan = load(&req("--plan")?)?;
    let roster = load(&req("--roster")?)?;
    let out = req("--out")?;
    let parent = out
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    fs::create_dir_all(parent)?;
    ensure!(!out.exists(), "output must not already exist");
    let tmp_root = opt.get("--tmp").map(Path::new).unwrap_or(parent);
    fs::create_dir_all(tmp_root)?;
    let tmp = tempfile::Builder::new()
        .prefix("frt-rust-private-")
        .tempdir_in(tmp_root)?;
    let staging = tempfile::Builder::new()
        .prefix(".frt-shards-")
        .tempdir_in(parent)?;
    let t0 = Instant::now();
    let mut ts = Obj::new();
    let time = |k: &str, prev: Instant, t: &mut Obj| {
        t.insert(k.into(), json!(prev.elapsed().as_secs_f64()));
        Instant::now()
    };
    let cap = opt
        .get("--max-file-bytes")
        .map(|s| s.parse())
        .transpose()?
        .unwrap_or(LIMIT);
    ensure!(cap >= 1024 && cap <= LIMIT, "invalid file cap");
    let workers: usize = opt
        .get("--threads")
        .map(|s| s.parse())
        .transpose()?
        .unwrap_or(4);
    ensure!((1..=4).contains(&workers), "use 1 to 4 threads");
    rayon::ThreadPoolBuilder::new()
        .num_threads(workers)
        .build_global()?;
    let st = source::State::open(&state_dir, &plan)?;
    let g = source::Globals::build(&st)?;
    let mut prev = time("verify_and_globals", t0, &mut ts);
    let batch = sval(&st.manifest["metadata"]["latest_batch"])?;
    ensure!(
        batch.len() == 14 && batch.bytes().all(|b| b.is_ascii_digit()),
        "invalid batch"
    );
    let (sha, mode, searchable_sid) = {
        // Hash the legacy native representation without constructing any intermediate file.
        // These independent serializers supply real offsets, counts and exact MessagePack bytes.
        let chunks = legacy_chunks::build(&st, &g)?;
        let (index, index_bytes, searchable) = legacy_index::indexes_from_summaries(
            &st,
            &g,
            &roster,
            &chunks.coords,
            chunks.index_rows,
        )?;
        let v = legacy_base::build(
            &st,
            &g,
            &roster,
            fs::metadata(state_dir.join("stores.pack.zst"))?.len(),
            index_bytes as u64,
            searchable,
            nat(&chunks.shop["rows"])?,
            nat(&chunks.hist["rows"])?,
        )?;
        let mut tables: BTreeMap<String, V> = v
            .as_object()
            .context("invalid base hash tables")?
            .clone()
            .into_iter()
            .collect();
        tables.insert("shop_chunks".into(), chunks.shop);
        tables.insert("history_chunks".into(), chunks.hist);
        tables.insert("relational_frontend_index".into(), index);
        let h = legacy_io::freeze(&tables)?;
        if let Some(audit) = opt.get("--identity-audit") {
            let f = fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(audit)?;
            serde_json::to_writer_pretty(f, &json!({"sha256":h,"tables":tables}))?;
        }
        (h, "independent-eight-table-stream", chunks.product_counts)
    };
    prev = time("legacy_identity", prev, &mut ts);
    let generation = format!("{batch}_{}", &sha[..16]);
    let data = staging.path().join("data").join(&generation);
    let repo = opt
        .get("--repo-root")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            Path::new(env!("CARGO_MANIFEST_DIR"))
                .ancestors()
                .nth(2)
                .unwrap()
                .to_path_buf()
        });
    let proj = bridge(&repo, tmp.path(), &st, &g, &plan, &roster)?;
    prev = time("metadata_js_projection", prev, &mut ts);
    let mut groups: BTreeMap<String, Vec<usize>> = BTreeMap::new();
    let mut store_cell = Obj::new();
    let mut by_uuid = Obj::new();
    for (i, m) in g.store_meta.iter().enumerate() {
        if m[5] != true || m[3].is_null() || m[4].is_null() {
            continue;
        }
        let k = format!(
            "{}_{}",
            (f(&m[3])? / 0.04).floor() as i64,
            (f(&m[4])? / 0.04).floor() as i64
        );
        groups.entry(k.clone()).or_default().push(i);
        store_cell.insert((i + 1).to_string(), json!(k));
        by_uuid.insert(st.ids[i].clone(), json!(i + 1));
    }
    let mut cells_meta = Obj::new();
    let mut hist = (0..256)
        .map(|i| HistSpool {
            path: tmp.path().join(format!("hist-{i}.spool")),
            spans: vec![],
            size: 0,
        })
        .collect::<Vec<_>>();
    let mut link_ids = Obj::new();
    let mut sizes: Vec<usize> = vec![];
    let mut buf = vec![];
    let mut est = 0;
    let mut cell_bytes = 0usize;
    let mut product_count = 0;
    let mut stage_encode = 0.;
    let mut stage_cell = 0.;
    let link_target = 1_500_000.min((cap / 2).max(1024));
    let flush = |buf: &mut Vec<(u64, Vec<writer::Link>)>,
                 sizes: &mut Vec<usize>,
                 ids: &mut Obj|
     -> Result<()> {
        let (n, m) = writer::write_link_batch(&data.join("links"), sizes.len(), buf, cap)?;
        sizes.extend(n);
        ids.extend(m);
        buf.clear();
        Ok(())
    };
    // At most two accumulated cells are handed to the same four-thread Rayon pool.
    // Finish in lexical key order, independent of compression completion order.
    let completed = rayon::in_place_scope(|scope| -> Result<BTreeMap<String, (V, Obj, f64)>> {
        let (send, recv) = std::sync::mpsc::channel::<Result<(String, V, Obj, f64)>>();
        let mut outstanding = 0usize;
        let mut completed = BTreeMap::new();
        let collect = |results: &mut BTreeMap<String, (V, Obj, f64)>| -> Result<()> {
            let (k, m, sc, t) = recv
                .recv()
                .context("cell compression worker terminated")??;
            results.insert(k, (m, sc, t));
            Ok(())
        };
        for (ck, indices) in groups {
            let mut ns = vec![];
            let mut ds = vec![];
            let mut ni = HashMap::new();
            let mut di = HashMap::new();
            let mut rows = vec![];
            let mut items = Obj::new();
            for block in indices.chunks(workers) {
                let start = Instant::now();
                let enc = block
                    .par_iter()
                    .map(|&i| {
                        let shop = st.shop(i)?;
                        products::encode(&st, &g, i + 1, &shop)
                    })
                    .collect::<Result<Vec<_>>>()?;
                stage_encode += start.elapsed().as_secs_f64();
                for (&i, mut e) in block.iter().zip(enc) {
                    let sid = i + 1;
                    let id = sid.to_string();
                    ensure!(nat(&e.geo[0])? == sid, "encoding wrong store");
                    e.store_row[9] = proj["stores"][i][0].clone();
                    e.store_row[10] = proj["stores"][i][1].clone();
                    // The real Node projection serializes geo numbers with JSON.stringify.
                    for (j, k) in [
                        (5, 1),
                        (6, 2),
                        (7, 12),
                        (11, 4),
                        (12, 5),
                        (13, 6),
                        (14, 7),
                        (15, 8),
                        (16, 9),
                        (17, 10),
                        (18, 11),
                    ] {
                        e.store_row[j] = jsnum(&e.geo[k]);
                    }
                    rows.push(e.store_row);
                    product_count += e.items.len();
                    if !e.items.is_empty() {
                        for row in &mut e.items {
                            row[1] = json!(intern(sval(&row[1])?, &mut ni, &mut ns));
                            row[10] = if row[10].is_null() {
                                json!(-1)
                            } else if row[10] == "" {
                                json!(-2)
                            } else {
                                json!(intern(sval(&row[10])?, &mut di, &mut ds))
                            };
                        }
                        items.insert(id, V::Array(e.items));
                    }
                    hist[sid % 256].push(sid, &e.history)?;
                    if !e.links.is_empty() {
                        est += 18 * e.links.len() + 8;
                        buf.push((sid as u64, e.links));
                        if est >= link_target {
                            flush(&mut buf, &mut sizes, &mut link_ids)?;
                            est = 0;
                        }
                    }
                }
            }
            if outstanding >= workers.min(2) {
                collect(&mut completed)?;
                outstanding -= 1;
            }
            let tx = send.clone();
            let dir = data.join("cells");
            scope.spawn(move |_| {
                let st = Instant::now();
                let result = writer::write_cell(&dir, &ck, &ns, &ds, &rows, &items, cap)
                    .map(|(m, sc)| (ck, m, sc, st.elapsed().as_secs_f64()));
                let _ = tx.send(result);
            });
            outstanding += 1;
        }
        drop(send);
        while outstanding > 0 {
            collect(&mut completed)?;
            outstanding -= 1;
        }
        Ok(completed)
    })?;
    for (ck, (m, sc, t)) in completed {
        stage_cell += t;
        cell_bytes += nat(&m["bytes"])?;
        store_cell.extend(sc);
        cells_meta.insert(ck, m);
    }
    flush(&mut buf, &mut sizes, &mut link_ids)?;
    prev = time("per_cell_processing_wall", prev, &mut ts);
    ts.insert("of_which_encode_wall".into(), json!(stage_encode));
    ts.insert("cell_gzip_task_seconds_overlap".into(), json!(stage_cell));
    let hist_spool_bytes: u64 = hist.iter().map(|x| x.size).sum();
    let mut hp = Obj::new();
    let mut hist_bytes = 0;
    for (i, n, p) in hist
        .into_par_iter()
        .enumerate()
        .map(|(i, h)| h.finish(&data.join("hist"), i, cap))
        .collect::<Result<Vec<_>>>()?
    {
        hist_bytes += n;
        if p > 1 {
            hp.insert(i.to_string(), json!(p));
        }
    }
    prev = time("history_gzip", prev, &mut ts);
    let mut dp = Obj::new();
    for r in a(&proj["points"])? {
        let kept = a(&r[3])?
            .iter()
            .filter(|id| {
                id.as_u64().is_some_and(|n| {
                    n > 0
                        && g.store_meta.get(n as usize - 1).is_some_and(|m| {
                            m[5] == true
                                || searchable_sid.get(&(n as usize)).copied().unwrap_or(0) > 0
                        })
                })
            })
            .collect::<Vec<_>>();
        dp.insert(nat(&r[0])?.to_string(), json!([r[1], r[2], kept]));
    }
    let mut manifest = json!({"format":"cf-static-shards-v1","generation":generation,"batch":batch,"sha256":sha,"grid_deg":0.04,"hist_buckets":256,"link_blocks":sizes.len(),"meta":canonical(&st.manifest["metadata"]),"crawl_batches":st.manifest["batches"],"batch_keys":st.manifest["batch_keys"],"tokens":g.tokens,"prices":g.prices,"categories":g.categories,"times":proj["times"],"delivery_triangles":proj["triangles"],"delivery_points":dp,"cells":cells_meta,"store_cell":store_cell,"store_link_block":link_ids,"store_uuid_to_id":by_uuid});
    if !hp.is_empty() {
        manifest["hist_parts"] = V::Object(hp);
    }
    let manifest_bytes = writer::write_json_gz(&data.join("manifest.json.gz"), &manifest, cap)?;
    fs::write(
        staging.path().join("data/latest.json"),
        writer::json_bytes(
            &json!({"generation":generation,"batch":batch,"sha256":sha,"manifest":format!("data/{generation}/manifest.json.gz")}),
        )?,
    )?;
    fs::write(staging.path().join("_headers"),"/*\n  Access-Control-Allow-Origin: *\n/data/:gen/*\n  Cache-Control: public, max-age=31536000, immutable\n/data/latest.json\n  Cache-Control: no-store\n")?;
    let link_bytes: usize = sizes.iter().sum();
    time("manifest", prev, &mut ts);
    fs::rename(staging.path(), &out)?;
    println!(
        "FRT_RUST_SHARDS={}",
        json!({"generation":generation,"sha256":sha,"identity_mode":mode,"stores":store_cell.len(),"products":product_count,"cells":cells_meta.len(),"cell_bytes":cell_bytes,"link_bytes":link_bytes,"hist_bytes":hist_bytes,"manifest_bytes":manifest_bytes,"total_bytes":manifest_bytes+link_bytes+cell_bytes+hist_bytes,"history_spool_bytes":hist_spool_bytes,"stages":ts,"wall_seconds":t0.elapsed().as_secs_f64(),"threads":workers})
    );
    Ok(())
}
fn main() {
    if let Err(e) = run() {
        eprintln!("{e:#}");
        std::process::exit(2)
    }
}
