//! Offline reader for verified DB16 State. No network or persistent State writes.
//! We decompress one independently addressable JSON frame per worker, check its
//! raw SHA-256, then release it. The first pass skips quote materialization.
use anyhow::{anyhow, ensure, Context, Result};
use chrono::{DateTime, Duration, FixedOffset, NaiveDate, NaiveDateTime, TimeZone};
use rayon::prelude::*;
use serde::de::{IgnoredAny, SeqAccess, Visitor};
use serde::{Deserialize, Deserializer};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeSet, HashMap, HashSet};
use std::fmt;
use std::fs::File;
use std::io::{BufReader, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

#[derive(Debug)]
pub struct Shop {
    pub store: Value,
    pub products: Vec<Value>,
    pub quotes: Vec<Value>,
}
#[derive(Deserialize)]
struct Frame<Q> {
    store_uuid: String,
    shop: (Value, Vec<Value>, Q),
}
#[derive(Debug)]
struct Count(usize);
impl<'de> Deserialize<'de> for Count {
    fn deserialize<D: Deserializer<'de>>(de: D) -> std::result::Result<Self, D::Error> {
        struct C;
        impl<'de> Visitor<'de> for C {
            type Value = Count;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("an observations array")
            }
            fn visit_seq<A: SeqAccess<'de>>(
                self,
                mut seq: A,
            ) -> std::result::Result<Count, A::Error> {
                let mut n = 0;
                while seq.next_element::<IgnoredAny>()?.is_some() {
                    n += 1
                }
                Ok(Count(n))
            }
        }
        de.deserialize_seq(C)
    }
}
#[derive(Debug)]
struct Span {
    at: u64,
    size: u64,
    sha: [u8; 32],
}
#[derive(Debug)]
pub struct State {
    pack: PathBuf,
    spans: Vec<Span>,
    pub ids: Vec<String>,
    pub manifest: Value,
    pub scoped: bool,
    pub latest: String,
    end: Option<DateTime<FixedOffset>>,
}
fn zjson(path: &Path) -> Result<Value> {
    let f = File::open(path).with_context(|| format!("open {}", path.display()))?;
    Ok(serde_json::from_reader(BufReader::new(
        zstd::stream::read::Decoder::new(f)?,
    ))?)
}
fn truth(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(v) => *v,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Object(o) => !o.is_empty(),
        Value::Array(a) => !a.is_empty(),
    }
}
fn as_num(v: &Value) -> Option<f64> {
    v.as_f64().or_else(|| v.as_str()?.parse().ok())
}
fn int(v: &Value) -> Option<i64> {
    v.as_i64()
        .or_else(|| v.as_str()?.parse().ok())
        .or_else(|| v.as_f64().map(|n| n.trunc() as i64))
}
fn text(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        Value::Null => "None".into(),
        _ => v.to_string(),
    }
}
fn scoped_for_plan(p: &Value) -> bool {
    let batch = p["batch_id"].as_str().unwrap_or("");
    if let Some(scoped) = p["staged"][batch].get("scoped") {
        return truth(scoped);
    }
    if let Some(scoped) = p["previous"]["metadata"].get("scoped") {
        return matches!(
            text(scoped).to_ascii_lowercase().as_str(),
            "1" | "true" | "yes"
        );
    }
    if !truth(&p["selected_batches"]) && truth(&p["previous"]) {
        let stores = int(&p["stores"])
            .filter(|n| *n != 0)
            .unwrap_or_else(|| p["weights"].as_object().map_or(0, |o| o.len() as i64));
        if let Some(row) = p["previous"]["batches"].as_array().and_then(|a| a.last()) {
            return stores != 0 && int(&row[2]).unwrap_or(0) < stores;
        }
    }
    false
}
fn taipei() -> FixedOffset {
    FixedOffset::east_opt(8 * 3600).unwrap()
}
fn observed(s: &str) -> Option<DateTime<FixedOffset>> {
    let s = s.trim();
    if let Ok(v) = DateTime::parse_from_rfc3339(s) {
        return Some(v);
    }
    // fromisoformat accepts a space instead of T and undelimited offsets.
    for fmt in [
        "%Y-%m-%d %H:%M:%S%.f%:z",
        "%Y-%m-%dT%H:%M:%S%.f%z",
        "%Y-%m-%d %H:%M:%S%.f%z",
    ] {
        if let Ok(v) = DateTime::parse_from_str(s, fmt) {
            return Some(v);
        }
    }
    for fmt in [
        "%Y-%m-%dT%H:%M:%S%.f",
        "%Y-%m-%d %H:%M:%S%.f",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M",
    ] {
        if let Ok(v) = NaiveDateTime::parse_from_str(s, fmt) {
            return taipei().from_local_datetime(&v).single();
        }
    }
    NaiveDate::parse_from_str(s, "%Y-%m-%d")
        .ok()?
        .and_hms_opt(0, 0, 0)
        .and_then(|v| taipei().from_local_datetime(&v).single())
}
impl State {
    pub fn open(dir: &Path, plan: &Value) -> Result<Self> {
        let manifest = zjson(&dir.join("verified.json.zst"))?;
        let idx = zjson(&dir.join("stores.index.json.zst"))?;
        ensure!(
            manifest["format"] == "frt-db16-verified-state-v1"
                && idx["format"] == "frt-store-state-pack-v1",
            "unsupported State format"
        );
        ensure!(
            plan.get("source_run_id").is_some()
                && manifest["source_run_id"] == plan["source_run_id"]
                && manifest["metadata"]["latest_batch"].as_str().is_some()
                && manifest["metadata"]["latest_batch"] == plan["batch_id"],
            "verified source provenance mismatch"
        );
        let map = idx["stores"]
            .as_object()
            .context("State index stores missing")?;
        ensure!(
            manifest["counts"]["stores"].as_u64() == Some(map.len() as u64),
            "Store count mismatch"
        );
        let weights = plan["weights"]
            .as_object()
            .context("plan weights missing")?;
        let mut ids: Vec<_> = map.keys().cloned().collect();
        ids.sort_unstable();
        let mut spans = Vec::with_capacity(ids.len());
        for sid in &ids {
            ensure!(weights.contains_key(sid), "unplanned store {sid}");
            let x = &map[sid];
            ensure!(x.as_array().map(Vec::len) == Some(3), "invalid store index");
            let size = x[1].as_u64().context("invalid frame size")?;
            ensure!(size > 0, "zero-length store frame");
            let mut sha = [0; 32];
            hex::decode_to_slice(x[2].as_str().context("missing frame SHA")?, &mut sha)?;
            spans.push(Span {
                at: x[0].as_u64().context("invalid frame offset")?,
                size,
                sha,
            });
        }
        let mut spans_by_at: Vec<_> = spans.iter().collect();
        spans_by_at.sort_unstable_by_key(|x| x.at);
        let mut cursor = 0u64;
        for span in spans_by_at {
            ensure!(span.at == cursor, "noncontiguous store index");
            cursor = cursor
                .checked_add(span.size)
                .context("State pack length overflow")?
        }
        let pack = dir.join("stores.pack.zst");
        ensure!(
            std::fs::metadata(&pack)?.len() == cursor,
            "State pack length mismatch"
        );
        let latest = manifest["batches"]
            .as_array()
            .context("batches missing")?
            .iter()
            .filter_map(|r| r[1].as_str())
            .filter(|s| !s.is_empty())
            .max()
            .context("no verified source date")?
            .to_owned();
        if let Some(ret) = plan["retention_at"].as_str() {
            let cutoff = observed(ret)
                .context("invalid retention_at")?
                .with_timezone(&taipei())
                - Duration::days(60);
            ensure!(
                manifest["metadata"]["price_history_cutoff"].as_str()
                    == Some(&cutoff.to_rfc3339_opts(chrono::SecondsFormat::Secs, false)),
                "60-day retention provenance mismatch"
            );
        }
        let end = observed(&latest);
        Ok(Self {
            pack,
            spans,
            ids,
            manifest,
            scoped: scoped_for_plan(plan),
            latest,
            end,
        })
    }
    fn frame<Q: for<'de> Deserialize<'de>>(&self, i: usize) -> Result<Frame<Q>> {
        let span = self.spans.get(i).context("store index out of range")?;
        let sid = &self.ids[i];
        let mut file = File::open(&self.pack)?;
        file.seek(SeekFrom::Start(span.at))?;
        let mut decoder = zstd::stream::read::Decoder::new(file.take(span.size))?;
        let mut bytes = Vec::new();
        decoder.read_to_end(&mut bytes)?;
        ensure!(
            &Sha256::digest(&bytes)[..] == span.sha,
            "State frame SHA mismatch for {sid}"
        );
        let mut frame: Frame<Q> = serde_json::from_slice(&bytes)
            .with_context(|| format!("invalid State frame for {sid}"))?;
        let (store, products, _) = &mut frame.shop;
        ensure!(
            frame.store_uuid == *sid && store["store_uuid"].as_str() == Some(sid),
            "cross-store State identity"
        );
        if !store["latitude"].is_null() && !store["longitude"].is_null() {
            ensure!(
                as_num(&store["latitude"]).is_some_and(|n| (-90.0..=90.0).contains(&n))
                    && as_num(&store["longitude"]).is_some_and(|n| (-180.0..=180.0).contains(&n)),
                "invalid coordinates for {sid}"
            )
        }
        for p in products.iter_mut() {
            ensure!(
                p["product_uuid"].as_str().is_some_and(|x| !x.is_empty())
                    && p["store_uuid"].as_str() == Some(sid),
                "missing/cross-store SKU in {sid}"
            );
            if !p["catalog_web"].is_object() {
                let cw = match p["catalog_web"].as_str() {
                    Some(s) if !s.is_empty() => serde_json::from_str(s)?,
                    _ => json!({}),
                };
                ensure!(cw.is_object(), "catalog_web is not an object");
                p["catalog_web"] = cw;
            }
        }
        products
            .sort_unstable_by(|a, b| a["product_uuid"].as_str().cmp(&b["product_uuid"].as_str()));
        ensure!(
            !products
                .windows(2)
                .any(|w| w[0]["product_uuid"] == w[1]["product_uuid"]),
            "duplicate store SKU"
        );
        Ok(frame)
    }
    pub fn shop(&self, i: usize) -> Result<Shop> {
        let Frame {
            shop: (store, products, quotes),
            ..
        } = self.frame::<Vec<Value>>(i)?;
        Ok(Shop {
            store,
            products,
            quotes,
        })
    }
    /// Header/SKU-only pass: verify the same compressed span, uncompressed SHA
    /// and identities as shop(), but skip observations without materializing
    /// them. The returned empty quotes vector is deliberate; never use this
    /// accessor for history encoding or observation counts.
    pub fn shop_without_quotes(&self, i: usize) -> Result<Shop> {
        let Frame {
            shop: (store, products, _),
            ..
        } = self.frame::<IgnoredAny>(i)?;
        Ok(Shop {
            store,
            products,
            quotes: Vec::new(),
        })
    }
    pub fn current(&self, s: &Value) -> bool {
        let last = s["last_seen"].as_str();
        if last == Some(self.latest.as_str()) {
            return true;
        }
        if !self.scoped || truth(&s["missing_streak"]) {
            return false;
        }
        match (last.and_then(observed), self.end) {
            (Some(a), Some(b)) => b - Duration::hours(23) <= a && a < b,
            _ => false,
        }
    }
    pub fn active(&self, s: &Value) -> bool {
        s["status"] == "active" && self.current(s)
    }
    pub fn searchable(&self, s: &Value, p: &Value) -> bool {
        self.active(s) && searchable_if_active(s, p)
    }
    pub fn new_item(&self, s: &Value, p: &Value) -> bool {
        // V10 public search uses original first_seen, not overlay listing_started_at.
        match (
            s["first_seen"].as_str().and_then(observed),
            p["first_seen"].as_str().and_then(observed),
            self.end,
        ) {
            (Some(a), Some(b), Some(end)) => {
                let cutoff = end - Duration::days(7);
                a <= cutoff && cutoff < b && b <= end
            }
            _ => false,
        }
    }
}
fn searchable_if_active(s: &Value, p: &Value) -> bool {
    if !(p["status"] == "active"
        && p["last_seen"] == s["last_seen"]
        && int(&s["is_open"]) == Some(1)
        && int(&p["is_open"]) == Some(1))
    {
        return false;
    }
    let verified = if p["price_evidence_status"] == "VERIFIED_MENU" {
        as_num(&p["menu_quote_effective_price"]).unwrap_or(0.)
    } else {
        0.
    };
    let raw = if truth(&p["menu_quote_price"]) {
        as_num(&p["menu_quote_price"])
    } else {
        as_num(&p["price"])
    };
    verified > 0. || raw.unwrap_or(0.) > 0.
}

// Decimal(str(value))*100, ROUND_HALF_UP. Never use the host's binary
// floating-point rounding for half-cent inputs (1.005 is 101 cents).
fn cents(v: &Value) -> Result<i64> {
    if v.is_null() {
        return Ok(0);
    }
    if let Some(i) = v.as_i64() {
        return i.checked_mul(100).context("price overflow");
    }
    if let Some(n) = v.as_f64().filter(|n| n.fract() == 0.0 && n.abs() < 9.0e15) {
        return Ok((n as i64) * 100);
    }
    let s = if let Some(s) = v.as_str() {
        s.trim().to_owned()
    } else {
        v.to_string()
    };
    let (n, exp) = if let Some((n, e)) = s.split_once(['e', 'E']) {
        (n, e.parse::<i32>()?)
    } else {
        (s.as_str(), 0)
    };
    let neg = n.starts_with('-');
    let n = n.trim_start_matches(['-', '+']);
    let (int, frac) = n.split_once('.').unwrap_or((n, ""));
    ensure!(
        !(int.is_empty() && frac.is_empty())
            && int.bytes().chain(frac.bytes()).all(|b| b.is_ascii_digit()),
        "invalid decimal price"
    );
    let digits = format!("{int}{frac}");
    let cut = (int.len() as i64) + 2 + i64::from(exp);
    let abs = if cut < 0 {
        0i128
    } else {
        let end = (cut as usize).min(digits.len());
        let mut k = 0i128;
        for d in digits[..end].bytes() {
            k = k
                .checked_mul(10)
                .and_then(|k| k.checked_add((d - b'0') as i128))
                .context("price overflow")?
        }
        if (cut as usize) > digits.len() && k > 0 {
            let shift = cut as usize - digits.len();
            ensure!(shift < 38, "price overflow");
            k = k
                .checked_mul(10i128.pow(shift as u32))
                .context("price overflow")?;
        }
        if digits
            .as_bytes()
            .get(cut as usize)
            .is_some_and(|v| *v >= b'5')
        {
            k = k.checked_add(1).context("price overflow")?
        }
        k
    };
    i64::try_from(if neg { -abs } else { abs }).context("price cents out of range")
}
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
struct Price(i64, i64, i64, String);
fn price(p: &Value) -> Result<Price> {
    Ok(Price(
        cents(&p["price"])?,
        cents(&p["effective_price"])?,
        if truth(&p["quantity"]) {
            int(&p["quantity"]).context("invalid quantity")?
        } else {
            1
        },
        if truth(&p["promo_type"]) {
            text(&p["promo_type"])
        } else {
            String::new()
        },
    ))
}
const POOLS: [&str; 10] = [
    "product_name",
    "category",
    "ts",
    "ptype",
    "ev",
    "pdir",
    "avail",
    "npromo",
    "clabel",
    "rprices",
];

#[derive(Debug)]
pub struct Globals {
    pub store_meta: Vec<Value>,
    /// Exact native relational_store rows in stable State ID order.
    pub legacy_store_rows: Vec<Value>,
    /// Unique retained product definitions, prior to public visibility filters.
    pub legacy_definitions_count: usize,
    pub names: Vec<String>,
    pub categories: Vec<String>,
    pub shared_descs: Vec<String>,
    pub tokens: Value,
    pub prices: Value,
    pub batch_index: HashMap<(String, String), usize>,
    ids: HashMap<&'static str, HashMap<String, i64>>,
    price_ids: HashMap<Price, u64>,
}

struct PartialPools {
    store_meta: Value,
    legacy_store_row: Value,
    definitions: Vec<[u32; 3]>,
    words: [HashSet<String>; 10],
    freqs: HashMap<Price, (u64, usize)>, // count and first original ordinal
    first_price: Option<Price>,
    rating: f64,
    nprod: usize,
    nquotes: usize,
}
impl Globals {
    pub fn build(st: &State) -> Result<Self> {
        let mut words: [BTreeSet<String>; 10] = Default::default();
        let mut freqs: HashMap<Price, (u64, (f64, usize, usize))> = HashMap::new();
        let mut first_price = None;
        let mut nprod = 0usize;
        let mut nquotes = 0usize;
        let mut store_meta = Vec::with_capacity(st.ids.len());
        let mut legacy_store_rows = Vec::with_capacity(st.ids.len());
        let mut definitions = HashSet::<[u32; 3]>::new();
        let def_fields = ["product_name", "category", "description"];
        let mut verified: [HashMap<&str, u32>; 3] = Default::default();
        for (f, field) in def_fields.iter().enumerate() {
            let a = st.manifest["tokens"][field]
                .as_array()
                .context("missing checkpoint token list")?;
            for (i, v) in a.iter().enumerate() {
                let index = u32::try_from(i)?;
                ensure!(index != u32::MAX, "checkpoint token ID overflow");
                // Same token lookup semantics as the native legacy definition inventory.
                verified[f].insert(v.as_str().context("non-string checkpoint token")?, index);
            }
        }
        // Reduce bounded batches, not a whole Vec<per-store statistics>:
        // memory is global dictionaries plus at most four decoded shops.
        for base in (0..st.ids.len()).step_by(4) {
            let part = (base..(base + 4).min(st.ids.len()))
                .into_par_iter()
                .map(|i| -> Result<PartialPools> {
                    let Frame {
                        shop: (s, ps, Count(nquotes)),
                        ..
                    } = st.frame::<Count>(i)?;
                    let nprod = ps.len();
                    let mut definitions = Vec::with_capacity(nprod);
                    let active = st.active(&s);
                    let mut words: [HashSet<String>; 10] = Default::default();
                    let mut freqs = HashMap::<Price, (u64, usize)>::new();
                    let mut first_price = None;
                    let rating = as_num(&s["rating"]).unwrap_or(0.);
                    ensure!(rating.is_finite(), "invalid rating");
                    for k in ["first_seen", "last_seen"] {
                        if !s[k].is_null() {
                            words[2].insert(text(&s[k]));
                        }
                    }
                    for (ord, p) in ps.iter().enumerate() {
                        let mut def = [u32::MAX; 3];
                        for (j, f) in def_fields.iter().enumerate() {
                            let token = p[*f].as_str().unwrap_or("");
                            if let Some(&v) = verified[j].get(token) {
                                def[j] = v;
                            } else {
                                ensure!(token.is_empty(), "missing checkpoint token: {f}");
                            }
                        }
                        definitions.push(def);
                        if first_price.is_none() {
                            first_price = Some(price(p)?);
                        }
                        if !active || !searchable_if_active(&s, p) {
                            continue;
                        }
                        let f = freqs.entry(price(p)?).or_insert((0, ord));
                        f.0 += 1;
                        for (i, k) in [
                            (0, "product_name"),
                            (1, "category"),
                            (4, "price_evidence_status"),
                            (5, "price_direction"),
                            (9, "recent_prices"),
                            (2, "listing_started_at"),
                            (2, "first_seen"),
                            (2, "last_seen"),
                            (3, "menu_quote_promo_type"),
                            (3, "promo_type"),
                        ] {
                            if !p[k].is_null() {
                                words[i].insert(text(&p[k]));
                            }
                        }
                        // Overlay puts str(product.listing_started_at or product.first_seen or "") and
                        // str(menu_quote_promo_type or promo_type or "") into non-null quick columns.
                        let list = if truth(&p["listing_started_at"]) {
                            &p["listing_started_at"]
                        } else {
                            &p["first_seen"]
                        };
                        words[2].insert(if truth(list) {
                            text(list)
                        } else {
                            String::new()
                        });
                        let promo = if truth(&p["menu_quote_promo_type"]) {
                            &p["menu_quote_promo_type"]
                        } else {
                            &p["promo_type"]
                        };
                        words[3].insert(if truth(promo) {
                            text(promo)
                        } else {
                            String::new()
                        });
                        for (i, k) in [
                            (6, "availability_state"),
                            (7, "native_promo_type"),
                            (8, "cart_promo_label"),
                        ] {
                            let x = &p["catalog_web"][k];
                            if !x.is_null() {
                                words[i].insert(text(x));
                            }
                        }
                    }
                    let store_meta = json!([
                        s["name"],
                        s["locality"],
                        s["address"],
                        s["latitude"],
                        s["longitude"],
                        active
                    ]);
                    let u = uuid::Uuid::parse_str(&st.ids[i])?.simple().to_string();
                    let legacy_store_row = json!({
                        "id":i+1, "uuid":format!("\\x{u}"), "name":s["name"], "city":s["city"],
                        "locality":s["locality"], "lat":s["latitude"], "lon":s["longitude"],
                        "rating":s["rating"], "review_count":s["review_count"], "active":u8::from(active)
                    });
                    Ok(PartialPools {
                        store_meta,
                        legacy_store_row,
                        definitions,
                        words,
                        freqs,
                        first_price,
                        rating,
                        nprod,
                        nquotes,
                    })
                })
                .collect::<Result<Vec<_>>>()?;
            for (j, part) in part.into_iter().enumerate() {
                nprod += part.nprod;
                nquotes += part.nquotes;
                store_meta.push(part.store_meta);
                legacy_store_rows.push(part.legacy_store_row);
                definitions.extend(part.definitions);
                if first_price.is_none() {
                    first_price = part.first_price;
                }
                for (target, source) in words.iter_mut().zip(part.words) {
                    target.extend(source)
                }
                for (key, (cnt, ord)) in part.freqs {
                    let order = (-part.rating, base + j, ord);
                    let e = freqs.entry(key).or_insert((0, order));
                    e.0 += cnt;
                    if order < e.1 {
                        e.1 = order
                    }
                }
            }
        }
        ensure!(
            st.manifest["counts"]["products"].as_u64() == Some(nprod as u64)
                && st.manifest["counts"]["observations"].as_u64() == Some(nquotes as u64),
            "verified State counts mismatch"
        );
        let legacy_definitions_count = definitions.len();
        // Drop the globally interned definition triplets before subsequent encoding passes.
        drop(definitions);
        drop(verified);
        let mut prices: Vec<_> = freqs.into_iter().collect();
        prices.sort_unstable_by(|a, b| {
            b.1 .0
                .cmp(&a.1 .0)
                .then_with(|| a.1 .1.partial_cmp(&b.1 .1).unwrap())
        });
        if prices.is_empty() {
            if let Some(p) = first_price {
                prices.push((p, (0, (0.0, 0, 0))));
            }
        }
        let mut price_ids = HashMap::new();
        let mut price_object = Map::new();
        for (i, (p, _)) in prices.into_iter().enumerate() {
            let id = (i + 1) as u64;
            price_object.insert(id.to_string(), json!([p.0, p.1, p.2, p.3]));
            price_ids.insert(p, id);
        }
        let mut ids = HashMap::new();
        let mut tokens = Map::new();
        let mut names = vec![];
        let mut categories = vec![];
        for (field, wordset) in POOLS.into_iter().zip(words) {
            let a: Vec<_> = wordset.into_iter().collect();
            ids.insert(
                field,
                a.iter()
                    .enumerate()
                    .map(|(i, s)| (s.clone(), i as i64))
                    .collect(),
            );
            if field == "product_name" {
                names = a;
            } else if field == "category" {
                categories = a;
            } else if field != "rprices" {
                tokens.insert(field.into(), json!(a));
            }
        }
        // Native direct_dictionary uses this precise insertion order.
        let mut ordered_tokens = Map::new();
        for name in ["ts", "ptype", "ev", "pdir", "avail", "npromo", "clabel"] {
            ordered_tokens.insert(name.into(), tokens.remove(name).unwrap());
        }
        let mut batch_index = HashMap::new();
        for (i, key) in st.manifest["batch_keys"]
            .as_array()
            .context("State missing batch_keys")?
            .iter()
            .enumerate()
        {
            ensure!(key.as_array().map(Vec::len) == Some(2), "invalid batch key");
            let k = (
                key[0].as_str().context("bad batch id")?.to_owned(),
                key[1].as_str().context("bad date")?.to_owned(),
            );
            ensure!(batch_index.insert(k, i).is_none(), "duplicate batch key");
        }
        // static_columns disables shared_desc collection in pinned _pack_v3_records.
        Ok(Self {
            store_meta,
            legacy_store_rows,
            legacy_definitions_count,
            names,
            categories,
            shared_descs: vec![],
            tokens: Value::Object(ordered_tokens),
            prices: Value::Object(price_object),
            batch_index,
            ids,
            price_ids,
        })
    }
    pub fn token(&self, field: &str, v: &Value) -> i64 {
        if v.is_null() {
            return -1;
        }
        let k;
        let s = if let Some(s) = v.as_str() {
            s
        } else {
            k = text(v);
            k.as_str()
        };
        self.ids
            .get(field)
            .and_then(|m| m.get(s))
            .copied()
            .unwrap_or(-1)
    }
    pub fn price_id(&self, p: &Value) -> Result<u64> {
        self.price_ids
            .get(&price(p)?)
            .copied()
            .ok_or_else(|| anyhow!("unknown global price term"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn half_up() {
        for (s, c) in [
            ("1.005", 101),
            ("-1.005", -101),
            ("5e-3", 1),
            ("4.9e-3", 0),
            ("3.4e+2", 34000),
            ("0", 0),
        ] {
            assert_eq!(cents(&json!(s)).unwrap(), c)
        }
    }
    #[test]
    fn scopes() {
        assert!(scoped_for_plan(
            &json!({"batch_id":"a","staged":{"a":{"scoped":true}}})
        ));
        assert!(!scoped_for_plan(
            &json!({"batch_id":"a","staged":{"a":{"scoped":false}},"previous":{"metadata":{"scoped":"yes"}}})
        ));
        assert!(scoped_for_plan(
            &json!({"weights":{"x":1,"y":1},"previous":{"batches":[["a","t",1]]}})
        ));
    }
    #[test]
    fn taiwan_time() {
        assert_eq!(
            observed("2026-12-20 09:00:00"),
            observed("2026-12-20T01:00:00Z")
        );
    }
}

#[cfg(test)]
mod frame_tests {
    use super::*;
    const SAMPLE_ID: &str = "00000000-0000-0000-0000-000000000001";
    fn state_dir(inner: &str, corrupt: bool) -> (tempfile::TempDir, Value) {
        state_dir_with_quotes(inner, corrupt, json!([]))
    }
    fn state_dir_with_quotes(
        inner: &str,
        corrupt: bool,
        quotes: Value,
    ) -> (tempfile::TempDir, Value) {
        let dir = tempfile::tempdir().unwrap();
        let sid = SAMPLE_ID;
        let at = "2026-12-24T08:00:00+08:00";
        let raw = serde_json::to_vec(
            &json!({"store_uuid":sid,"shop":[{"store_uuid":inner,"last_seen":at},[],quotes]}),
        )
        .unwrap();
        let compressed = zstd::stream::encode_all(&raw[..], 1).unwrap();
        let sha = if corrupt {
            "00".repeat(32)
        } else {
            hex::encode(Sha256::digest(&raw))
        };
        std::fs::write(dir.path().join("stores.pack.zst"), &compressed).unwrap();
        for (filename, data) in [
            (
                "stores.index.json.zst",
                json!({"format":"frt-store-state-pack-v1","stores":{sid:[0,compressed.len(),sha]}}),
            ),
            (
                "verified.json.zst",
                json!({"format":"frt-db16-verified-state-v1","source_run_id":"R","metadata":{"latest_batch":"B"},"counts":{"stores":1,"products":0,"observations":0},"batches":[["B",at,1]],"batch_keys":[],"tokens":{"product_name":[],"category":[],"description":[]}}),
            ),
        ] {
            let raw = serde_json::to_vec(&data).unwrap();
            std::fs::write(
                dir.path().join(filename),
                zstd::stream::encode_all(&raw[..], 1).unwrap(),
            )
            .unwrap();
        }
        (
            dir,
            json!({"source_run_id":"R","batch_id":"B","staged":{"B":{"scoped":true}},"weights":{sid:1}}),
        )
    }
    #[test]
    fn raw_frame_sha_and_cross_store() {
        for (inner, bad, err) in [
            (SAMPLE_ID, true, "SHA mismatch"),
            ("another", false, "cross-store State identity"),
        ] {
            let (d, p) = state_dir(inner, bad);
            let st = State::open(d.path(), &p).unwrap();
            assert!(st.shop(0).unwrap_err().to_string().contains(err));
            assert!(st
                .shop_without_quotes(0)
                .unwrap_err()
                .to_string()
                .contains(err));
        }
    }
    #[test]
    fn header_pass_skips_nonempty_observations() {
        let (d, p) = state_dir_with_quotes(
            SAMPLE_ID,
            false,
            json!([[
                "B",
                "sample",
                "sku",
                "2026-12-24T08:00:00+08:00",
                100,
                "NONE",
                1,
                0,
                1,
                100,
                100,
                ""
            ]]),
        );
        let st = State::open(d.path(), &p).unwrap();
        let full = st.shop(0).unwrap();
        let head = st.shop_without_quotes(0).unwrap();
        assert_eq!(head.store, full.store);
        assert_eq!(head.products, full.products);
        assert_eq!(full.quotes.len(), 1);
        assert!(head.quotes.is_empty());
    }
    #[test]
    fn one_byte_gap_and_provenance_rejected() {
        let (d, mut p) = state_dir(SAMPLE_ID, false);
        p["source_run_id"] = json!("wrong");
        assert!(State::open(d.path(), &p).is_err());
        p["source_run_id"] = json!("R");
        let mut f = std::fs::OpenOptions::new()
            .append(true)
            .open(d.path().join("stores.pack.zst"))
            .unwrap();
        std::io::Write::write_all(&mut f, &[0]).unwrap();
        assert!(State::open(d.path(), &p)
            .unwrap_err()
            .to_string()
            .contains("length mismatch"));
    }
    #[test]
    fn cutoff_and_empty_dictionary() {
        let (d, p) = state_dir(SAMPLE_ID, false);
        let st = State::open(d.path(), &p).unwrap();
        assert!(st.active(&json!({"status":"active","last_seen":"2026-12-23T09:00:00+08:00"})));
        assert!(!st.active(&json!({"status":"active","last_seen":"2026-12-23T08:59:59+08:00"})));
        assert!(!st.active(
            &json!({"status":"active","last_seen":"2026-12-23T09:00:00+08:00","missing_streak":1})
        ));
        let g = Globals::build(&st).unwrap();
        assert_eq!(g.legacy_definitions_count, 0);
        assert_eq!(
            g.legacy_store_rows[0]["uuid"],
            "\\x00000000000000000000000000000001"
        );
        assert_eq!(g.prices, json!({}));
        assert_eq!(g.tokens["ts"], json!(["2026-12-24T08:00:00+08:00"]));
    }
}
