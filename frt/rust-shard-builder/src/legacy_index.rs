//! Recompute the original relational_frontend_index identity from verified State.
//! The rows are hashed in canonical native key order, but no transitional
//! JSONL or binary index is emitted. Actual Chinese ranking and delivery
//! triangle projection remain in the pinned JavaScript modules.
use crate::{
    legacy_io::{mp, Table},
    source::{Globals, Shop, State},
};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value as V};
use std::collections::{BTreeMap, HashMap, HashSet};

const HEADER_STORES: usize = 128;
const URL_PREFIX: &str = "https://www.ubereats.com/tw/store/";
type Payloads = BTreeMap<String, Vec<u8>>;

fn morton(a: &V, b: &V) -> Option<u64> {
    let parse = |v: &V| {
        v.as_f64()
            .or_else(|| v.as_str()?.parse().ok())
            .filter(|n| n.is_finite())
    };
    let y = ((parse(a)? + 90.) * 10000.) as i64;
    let x = ((parse(b)? + 180.) * 10000.) as i64;
    Some((0..22).fold(0, |z, i| {
        z | (((x as u64 >> i) & 1) << (2 * i)) | (((y as u64 >> i) & 1) << (2 * i + 1))
    }))
}
pub(crate) fn order(a: &V, b: &V, sid: usize) -> (bool, u64, usize) {
    match morton(a, b) {
        Some(z) => (false, z, sid),
        None => (true, 0, sid),
    }
}
fn nonzero(v: &V) -> bool {
    match v {
        V::Null => false,
        V::Bool(x) => *x,
        V::Number(a) => a.as_f64() != Some(0.),
        V::String(s) => !s.is_empty(),
        V::Array(s) => !s.is_empty(),
        V::Object(s) => !s.is_empty(),
    }
}
fn numeric(v: &V) -> f64 {
    v.as_f64()
        .or_else(|| v.as_str()?.parse().ok())
        .unwrap_or(0.)
}
fn num_enc(v: &V) -> V {
    let n = numeric(v);
    let cents = (n * 100.).round_ties_even();
    if cents >= i64::MIN as f64 && cents < i64::MAX as f64 && cents / 100. == n {
        json!(cents as i64)
    } else {
        json!([n])
    }
}
fn short_url(v: &V) -> V {
    if v.is_null() {
        return V::Null;
    }
    let t = v.as_str().unwrap_or_default();
    if t.is_empty() {
        return json!("");
    }
    if let Some(rest) = t.strip_prefix(URL_PREFIX) {
        if !rest.is_empty() && !rest.starts_with('!') {
            return json!(rest);
        }
    }
    json!(format!("!{t}"))
}
fn b64(raw: &[u8]) -> String {
    const DICT: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    let mut out = String::new();
    let (mut val, mut bits) = (0u32, 0u8);
    for c in raw {
        val = (val << 8) | u32::from(*c);
        bits += 8;
        while bits >= 6 {
            bits -= 6;
            out.push(DICT[((val >> bits) & 63) as usize] as char);
        }
    }
    if bits > 0 {
        out.push(DICT[((val << (6 - bits)) & 63) as usize] as char);
    }
    out
}
fn percent_decode(s: &str) -> String {
    let mut v = Vec::new();
    let mut k = 0;
    while k < s.len() {
        let b = s.as_bytes()[k];
        if b == b'%' && k + 2 < s.len() {
            let mut n = [0u8; 1];
            if hex::decode_to_slice(&s.as_bytes()[k + 1..k + 3], &mut n).is_ok() {
                v.push(n[0]);
                k += 3;
                continue;
            }
        }
        v.push(b);
        k += 1;
    }
    String::from_utf8_lossy(&v).into_owned()
}
fn percent_encode(t: &str) -> String {
    const HEX: &[u8] = b"0123456789ABCDEF";
    let mut out = String::new();
    for &b in t.as_bytes() {
        if b.is_ascii_alphanumeric() || b"-._~!'()*".contains(&b) {
            out.push(b as char)
        } else {
            out.push('%');
            out.push(HEX[(b >> 4) as usize] as char);
            out.push(HEX[(b & 15) as usize] as char);
        }
    }
    out
}
fn store_url(url: &V, name: &V, sid: &str) -> Result<V> {
    if let Some(rest) = url.as_str().and_then(|u| u.strip_prefix(URL_PREFIX)) {
        if let Some((slug, token)) = rest.rsplit_once('/') {
            let expected = b64(uuid::Uuid::parse_str(sid)?.as_bytes());
            if token == expected {
                let plain = percent_decode(slug);
                if percent_encode(&plain) == slug {
                    return Ok(if plain == name.as_str().unwrap_or_default() {
                        V::Null
                    } else {
                        json!(plain)
                    });
                }
            }
        }
    }
    Ok(json!([short_url(url)]))
}
fn leb(val: usize, b: &mut Vec<u8>) {
    let mut x = val;
    while x >= 128 {
        b.push(((x & 127) as u8) | 128);
        x >>= 7;
    }
    b.push(x as u8);
}
fn add(out: &mut Payloads, key: String, data: &V) -> Result<()> {
    ensure!(
        out.insert(key, mp(data)?).is_none(),
        "duplicate frontend index row"
    );
    Ok(())
}
fn native_delivery(st: &State, roster: &V, out: &mut Payloads) -> Result<()> {
    // Mirror build_delivery_index's UUID -> this State's integer ID mapping.
    // Do not filter active/geocoded here: membership/triangles belong to JS.
    ensure!(
        roster["format"] == "delivery-roster-v1"
            && roster["source"]["batch_id"] == st.manifest["metadata"]["latest_batch"]
            && roster["source"]["source_run_id"] == st.manifest["source_run_id"],
        "delivery evidence identity"
    );
    let mut raw = roster.clone();
    let want = raw
        .as_object_mut()
        .context("roster object")?
        .shift_remove("sha256")
        .context("missing roster sha")?;
    use sha2::{Digest, Sha256};
    ensure!(
        want.as_str()
            == Some(&hex::encode(Sha256::digest(crate::writer::json_bytes(
                &crate::canonical(&raw)
            )?))),
        "delivery roster checksum mismatch"
    );
    let ids: HashMap<&str, usize> = st
        .ids
        .iter()
        .enumerate()
        .map(|(i, s)| (s.as_str(), i + 1))
        .collect();
    let points = roster["points"].as_array().context("delivery points")?;
    ensure!(!points.is_empty(), "missing delivery observations");
    let mut sorted = Vec::with_capacity(points.len());
    let mut seen = HashSet::new();
    let mut missing = HashSet::new();
    for p in points {
        ensure!(
            p.as_array().is_some_and(|a| a.len() == 4),
            "malformed delivery point"
        );
        let pid = p[0].as_str().context("point ID")?;
        ensure!(
            pid.len() <= 80
                && !pid.is_empty()
                && pid
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
                && seen.insert(pid),
            "invalid delivery point"
        );
        ensure!(
            p[1].as_f64().is_some_and(|x| x.abs() <= 90.)
                && p[2].as_f64().is_some_and(|x| x.abs() <= 180.),
            "invalid point coordinates"
        );
        let z = morton(&p[1], &p[2]).context("delivery point coordinates")?;
        let mut members = Vec::new();
        let mut last = None;
        for item in p[3].as_array().context("delivery roster")? {
            let u = item.as_str().context("delivery UUID")?;
            ensure!(
                uuid::Uuid::parse_str(u)?.to_string() == u && last.is_none_or(|s| s < u),
                "noncanonical point membership"
            );
            last = Some(u);
            if let Some(n) = ids.get(u) {
                members.push(*n);
            } else {
                missing.insert(u);
            }
        }
        members.sort_unstable();
        sorted.push((z, p, members));
    }
    // Python stable sort retains original point order on Morton ties.
    sorted.sort_by_key(|e| e.0);
    let mut directory = Vec::with_capacity(sorted.len());
    for (i, chunk) in sorted.chunks(16).enumerate() {
        let key = format!("delivery:{i:06}");
        let mut rows = Vec::new();
        for (_, p, ids) in chunk {
            let mut b = Vec::new();
            let mut prev = 0;
            for n in ids {
                leb(n - prev, &mut b);
                prev = *n;
            }
            rows.push(json!([p[0],ids.len(),{"$bin":hex::encode(b)}]));
            directory.push(json!([p[0], p[1], p[2], key]));
        }
        add(out, key, &json!(rows))?;
    }
    add(
        out,
        "delivery_points".to_owned(),
        &json!({
            "source":roster["source"],
            "roster_sha256":roster["sha256"],
            "unmapped_store_count":missing.len(),
            "points":directory,
        }),
    )
}
/// Small, detached metadata made in the same pass as each legacy chunk.
/// A store contributes only one geo/header row and its sparse SQL deal bytes.
pub(crate) struct IndexRow {
    pub sid: usize,
    pub geo: V,
    pub header: V,
    pub deals: Option<Vec<u8>>,
    pub count: usize,
}
pub(crate) fn add_deal(store: &V, raw: &V, row: &[V], deals: &mut Vec<V>) -> Result<()> {
    if row[4].as_u64().context("search flags")? & 2 == 0 {
        return Ok(());
    }
    let card = row.get(36).context("missing deal card")?;
    // Public cells replace a same-store URL with an empty string; the SQL
    // legacy row stores null and includes the original product UUID.
    let qty = if nonzero(&raw["menu_quote_quantity"]) {
        raw["menu_quote_quantity"].clone()
    } else if nonzero(&raw["quantity"]) {
        raw["quantity"].clone()
    } else {
        json!(1)
    };
    let url = if raw["order_url"] == store["order_url"] {
        V::Null
    } else {
        raw["order_url"].clone()
    };
    deals.push(json!([
        row[0],
        card[0],
        [
            raw["product_uuid"],
            num_enc(&card[1]),
            num_enc(&card[2]),
            num_enc(&card[3]),
            url,
            raw["last_seen"],
            qty
        ]
    ]));
    Ok(())
}
pub(crate) fn summary(
    st: &State,
    g: &Globals,
    sid: usize,
    shop: &Shop,
    geo: V,
    deals: Vec<V>,
) -> Result<IndexRow> {
    let s = &shop.store;
    ensure!(
        geo[0].as_u64() == Some(sid as u64),
        "index summary store mismatch"
    );
    let count = geo[4].as_u64().context("geo product count")? as usize;
    let header = json!([
        sid,
        g.token("ts", &s["first_seen"]),
        g.token("ts", &s["last_seen"]),
        shop.products.len(),
        s["address"],
        store_url(&s["order_url"], &s["name"], &st.ids[sid - 1])?,
        0,
        0,
        0,
        0,
        count
    ]);
    Ok(IndexRow {
        sid,
        geo,
        header,
        deals: if deals.is_empty() {
            None
        } else {
            Some(mp(&json!(deals))?)
        },
        count,
    })
}
pub(crate) fn inactive_summary(
    st: &State,
    g: &Globals,
    sid: usize,
    shop: &Shop,
) -> Result<IndexRow> {
    let s = &shop.store;
    ensure!(
        !st.active(s),
        "inactive index summary received an active store"
    );
    summary(
        st,
        g,
        sid,
        shop,
        json!([
            sid,
            s["latitude"],
            s["longitude"],
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0.0,
            s["rating"]
        ]),
        vec![],
    )
}
#[cfg(test)]
fn separate_row(st: &State, g: &Globals, sid: usize, shop: &Shop) -> Result<IndexRow> {
    let mut deals = vec![];
    let encoded = crate::products::encode_traced::<false, _>(st, g, sid, shop, |raw, row, _| {
        add_deal(&shop.store, raw, row, &mut deals)
    })?;
    summary(st, g, sid, shop, encoded.geo, deals)
}
fn payloads_from_summaries(
    st: &State,
    g: &Globals,
    roster: &V,
    coords: &HashMap<usize, [usize; 4]>,
    mut summaries: Vec<IndexRow>,
) -> Result<(Payloads, usize)> {
    ensure!(
        st.ids.len() == g.store_meta.len() && summaries.len() == st.ids.len(),
        "incomplete global store inventory"
    );
    let mut sorted = (1..=st.ids.len()).collect::<Vec<_>>();
    sorted.sort_by_key(|&sid| {
        let s = &g.store_meta[sid - 1];
        order(&s[3], &s[4], sid)
    });
    ensure!(
        summaries.iter().map(|r| r.sid).eq(sorted),
        "misordered/duplicate index summaries"
    );
    let mut out = Payloads::new();
    native_delivery(st, roster, &mut out)?;
    let mut geos = Vec::with_capacity(summaries.len());
    let mut hdr_dir = Vec::new();
    let mut total = 0;
    for (i, group) in summaries.chunks_mut(HEADER_STORES).enumerate() {
        let mut headers = Vec::with_capacity(group.len());
        let mut members = Vec::with_capacity(group.len());
        for row in group {
            geos.push(std::mem::take(&mut row.geo));
            total += row.count;
            members.push(row.sid);
            let pos = *coords.get(&row.sid).unwrap_or(&[0; 4]);
            ensure!(
                (row.count > 0) == (pos[0] > 0),
                "shop chunk and index count mismatch"
            );
            for (i, x) in pos.into_iter().enumerate() {
                row.header[6 + i] = json!(x)
            }
            headers.push(std::mem::take(&mut row.header));
            if let Some(b) = row.deals.take() {
                ensure!(
                    out.insert(format!("sql-deal:{}", row.sid), b).is_none(),
                    "duplicate deal row"
                );
            }
        }
        let key = format!("store_headers:{i:06}");
        members.sort_unstable();
        hdr_dir.push(json!([key, members]));
        add(&mut out, key, &json!(headers))?;
    }
    add(&mut out, "geo_stores".to_owned(), &json!(geos))?;
    add(
        &mut out,
        "geo_manifest".to_owned(),
        &json!({"products":[],"headers":hdr_dir}),
    )?;
    Ok((out, total))
}
fn hash_payloads(rows: Payloads, total: usize) -> Result<(V, usize, usize)> {
    let mut table = Table::new(true);
    let mut bytes = 0;
    for (k, b) in rows {
        bytes += b.len();
        table.binary(json!(k), "key", &b)?;
    }
    Ok((table.finish(), bytes, total))
}
pub(crate) fn indexes_from_summaries(
    st: &State,
    g: &Globals,
    roster: &V,
    coords: &HashMap<usize, [usize; 4]>,
    summaries: Vec<IndexRow>,
) -> Result<(V, usize, usize)> {
    let (rows, total) = payloads_from_summaries(st, g, roster, coords, summaries)?;
    hash_payloads(rows, total)
}
#[cfg(test)]
fn payloads(
    st: &State,
    g: &Globals,
    roster: &V,
    coords: &HashMap<usize, [usize; 4]>,
) -> Result<(Payloads, usize)> {
    use rayon::prelude::*;
    let mut sorted = (1..=st.ids.len()).collect::<Vec<_>>();
    sorted.sort_by_key(|&sid| {
        let s = &g.store_meta[sid - 1];
        order(&s[3], &s[4], sid)
    });
    let mut rows = Vec::with_capacity(sorted.len());
    for block in sorted.chunks(4) {
        rows.extend(
            block
                .par_iter()
                .map(|&sid| -> Result<IndexRow> { separate_row(st, g, sid, &st.shop(sid - 1)?) })
                .collect::<Result<Vec<_>>>()?,
        );
    }
    payloads_from_summaries(st, g, roster, coords, rows)
}
#[cfg(test)]
pub(crate) fn indexes(
    st: &State,
    g: &Globals,
    roster: &V,
    coords: &HashMap<usize, [usize; 4]>,
) -> Result<(V, usize, usize)> {
    let (rows, total) = payloads(st, g, roster, coords)?;
    hash_payloads(rows, total)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn urls_and_morton() {
        let id = "00000000-0000-0000-0000-000000000000";
        let name = "咖啡/屋 淡水";
        let u = format!(
            "{}{}{}{}",
            URL_PREFIX,
            percent_encode(name),
            "/",
            b64(uuid::Uuid::parse_str(id).unwrap().as_bytes())
        );
        assert_eq!(store_url(&json!(u), &json!(name), id).unwrap(), V::Null);
        assert_eq!(
            store_url(&json!(u), &json!("別名"), id).unwrap(),
            json!(name)
        );
        assert_eq!(
            store_url(&json!("https://example.invalid"), &V::Null, id).unwrap(),
            json!(["!https://example.invalid"])
        );
        assert_eq!(store_url(&V::Null, &V::Null, id).unwrap(), json!([null]));
        assert!(order(&V::Null, &V::Null, 1) > order(&json!(25.), &json!(121.), 999));
        let mut v = vec![];
        leb(128, &mut v);
        assert_eq!(v, vec![128, 1]);
        assert_eq!(num_enc(&json!(1.005)), json!([1.005]));
    }
    #[test]
    fn golden_rows_from_state() -> Result<()> {
        // This optional test reads the Python oracle *only after* computing
        // all Rust payloads. Coordinates come from Rust iteration/eligibility.
        let Some(fixture) = std::env::var_os("FRT_INDEX_FIXTURE") else {
            return Ok(());
        };
        let golden = std::env::var_os("FRT_INDEX_GOLDEN").context("set golden native directory")?;
        let dir = std::path::PathBuf::from(fixture);
        let load = |name: &str| -> Result<V> {
            Ok(serde_json::from_slice(&std::fs::read(dir.join(name))?)?)
        };
        let st = State::open(&dir.join("state"), &load("plan.json")?)?;
        let g = Globals::build(&st)?;
        let mut sorted = (1..=st.ids.len()).collect::<Vec<_>>();
        sorted.sort_by_key(|&sid| {
            let s = &g.store_meta[sid - 1];
            order(&s[3], &s[4], sid)
        });
        let (mut active, mut hist) = (0usize, 0usize);
        let mut coords = HashMap::new();
        for sid in sorted {
            let shop = st.shop(sid - 1)?;
            let eligible = shop
                .products
                .iter()
                .filter(|p| st.searchable(&shop.store, p))
                .map(|p| p["product_uuid"].as_str().unwrap())
                .collect::<HashSet<_>>();
            if eligible.is_empty() {
                continue;
            }
            let (c, j) = if active < 16 {
                (1, active)
            } else {
                (2 + (active - 16) / 96, (active - 16) % 96)
            };
            active += 1;
            let has_hist = shop
                .quotes
                .iter()
                .any(|q| q[2].as_str().is_some_and(|s| eligible.contains(s)));
            let (h, k) = if has_hist {
                let x = (1 + hist / 256, hist % 256);
                hist += 1;
                x
            } else {
                (0, 0)
            };
            coords.insert(sid, [c, j, h, k]);
        }
        let roster = load("roster.json")?;
        let (control, total) = payloads(&st, &g, &roster, &coords)?;
        let shared = crate::legacy_chunks::build(&st, &g)?;
        ensure!(
            shared.coords == coords,
            "shared chunk coords differ from raw State control"
        );
        let (actual, shared_total) =
            payloads_from_summaries(&st, &g, &roster, &shared.coords, shared.index_rows)?;
        ensure!(
            actual == control && shared_total == total,
            "shared index summaries differ from separate pass"
        );
        let path = std::path::PathBuf::from(golden);
        let raw = std::fs::read(path.join("relational_frontend_index.bin"))?;
        let mut count = 0;
        for line in std::fs::read_to_string(path.join("relational_frontend_index.jsonl"))?.lines() {
            let row: V = serde_json::from_str(line)?;
            let key = row["key"].as_str().unwrap();
            let n = row["payload"][0].as_u64().unwrap() as usize;
            let sz = row["payload"][1].as_u64().unwrap() as usize;
            let b = actual
                .get(key)
                .with_context(|| format!("missing index row {key}"))?;
            ensure!(
                b == &raw[n..n + sz],
                "index row {key} mismatch: actual len {}, expected {}, first diff {:?}",
                b.len(),
                sz,
                b.iter().zip(&raw[n..n + sz]).position(|(a, b)| a != b)
            );
            count += 1;
        }
        ensure!(count == actual.len(), "extra Rust index rows");
        let (rec, bytes, searchable) = indexes(&st, &g, &load("roster.json")?, &coords)?;
        let manifest: V = serde_json::from_slice(&std::fs::read(path.join("manifest.json"))?)?;
        ensure!(
            rec == manifest["tables"]["relational_frontend_index"],
            "frontend index identity mismatch"
        );
        assert_eq!(bytes, raw.len());
        assert_eq!(searchable, total);
        eprintln!(
            "FRT_LEGACY_INDEX_PARITY={}",
            json!({"rows":count,"bytes":bytes,"searchable":total,"manifest_record":rec})
        );
        Ok(())
    }
}
