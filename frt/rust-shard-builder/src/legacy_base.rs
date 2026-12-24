//! Reproduce five of the pinned native.py write_native table identities from State.
//! No native JSONL or bin reference files are read by this code. Golden files are
//! used only in an explicitly ignored offline unit test as comparison oracles.
use crate::{
    canonical,
    legacy_io::{mp, Table},
    source::{Globals, State},
    writer::json_bytes,
};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value as V};
#[cfg(test)]
use std::collections::{HashMap, HashSet};
#[cfg(test)]
use uuid::Uuid;

const PRODUCT_COLUMNS: [&str; 13] = [
    "store_id",
    "ordinal",
    "name",
    "category",
    "price_id",
    "flags",
    "discount",
    "saving",
    "listed",
    "first_seen",
    "platform_discount",
    "discount_started_at",
    "deal_card",
];
const DICT_SEGMENT: usize = 2048;
#[cfg(test)]
const DEFS: [&str; 3] = ["product_name", "category", "description"];

/// Python's inner relational_meta string uses default delimiters (comma-space
/// and colon-space), recursively sorted keys, ensure_ascii=False. The outer row
/// uses compact sorted JSON; delimiters inside quoted strings must be untouched.
fn spaced(v: &V) -> Result<String> {
    let compact = json_bytes(&canonical(v))?;
    let mut ws = Vec::with_capacity(compact.len() + compact.len() / 10);
    let mut quoted = false;
    let mut escaped = false;
    for b in compact {
        ws.push(b);
        if quoted {
            if escaped {
                escaped = false;
            } else if b == b'\\' {
                escaped = true;
            } else if b == b'"' {
                quoted = false;
            }
        } else if b == b'"' {
            quoted = true;
        } else if b == b',' || b == b':' {
            ws.push(b' ');
        }
    }
    Ok(String::from_utf8(ws)?)
}
fn dictionary(st: &State, g: &Globals) -> Result<V> {
    // Preserve Python's lexical table key order and precisely ordered __tokens
    // MessagePack map. Hash at most one segment at a time; avoid constructing
    // another copy of all the global names/categories as JSON.
    let mut t = Table::new(true);
    let mut row = |key: &str, val: &V| t.binary(json!(key), "key", &mp(val)?);
    row("__batch_keys", &st.manifest["batch_keys"])?;
    row("__crawl_batches", &st.manifest["batches"])?;
    let meta = st.manifest["metadata"]
        .as_object()
        .context("missing State metadata")?;
    let mut keys = meta.keys().collect::<Vec<_>>();
    keys.sort_unstable();
    row(
        "__metadata",
        &json!(keys
            .into_iter()
            .map(|k| json!([k, meta[k]]))
            .collect::<Vec<_>>()),
    )?;
    row("__tokens", &g.tokens)?;
    for (field, strings) in [("category", &g.categories), ("product_name", &g.names)] {
        // 6-digit fixed-width segments fit the actual format's max count.
        ensure!(
            strings.len() / DICT_SEGMENT < 1_000_000,
            "native dictionary segment overflow"
        );
        for (i, seg) in strings.chunks(DICT_SEGMENT).enumerate() {
            row(&format!("{field}:{i:06}"), &json!(seg))?;
        }
    }
    row("shared_descs", &json!(g.shared_descs))?;
    Ok(t.finish())
}

fn price_table(g: &Globals) -> Result<V> {
    let prices = g
        .prices
        .as_object()
        .context("Global prices must be a dictionary")?;
    let mut t = Table::new(false);
    for id in 1..=prices.len() {
        let r = prices.get(&id.to_string()).context("Missing price ID")?;
        ensure!(
            r.as_array().is_some_and(|a| a.len() == 4),
            "Invalid global price row"
        );
        t.row(&json!({"id":id,"original_cents":r[0],"effective_cents":r[1],"quantity":r[2],"promotion":r[3]}))?;
    }
    Ok(t.finish())
}

/// Exact definitions count is across all retained State products, including
/// inactive shops and removed products (NOT the active public dictionary).
/// Store a compact three-u32 token tuple per unique definition; reserve MAX for
/// the Python sentinel -1. This retains no per-product text copies.
#[cfg(test)]
fn stores_and_defs(st: &State) -> Result<(V, usize, u64)> {
    let mut maps: [HashMap<&str, u32>; 3] = Default::default();
    for (i, k) in DEFS.iter().enumerate() {
        for (j, v) in st.manifest["tokens"][k]
            .as_array()
            .context("Missing verified tokens")?
            .iter()
            .enumerate()
        {
            let id = u32::try_from(j)?;
            ensure!(id != u32::MAX, "Token ID exceeds invariant");
            maps[i].insert(v.as_str().context("Invalid verified token")?, id);
        }
    }
    let mut unique = HashSet::<[u32; 3]>::new();
    let mut t = Table::new(false);
    let mut links = 0u64;
    for (i, sid) in st.ids.iter().enumerate() {
        let shop = st.shop_without_quotes(i)?;
        let s = &shop.store;
        for p in &shop.products {
            let mut def = [u32::MAX; 3];
            for (j, k) in DEFS.iter().enumerate() {
                let token = p[k].as_str().unwrap_or("");
                if let Some(&v) = maps[j].get(token) {
                    def[j] = v;
                } else {
                    ensure!(token.is_empty(), "Missing verified token: {k}");
                }
            }
            unique.insert(def);
        }
        links += shop.products.len() as u64;
        let u = Uuid::parse_str(sid)?.simple().to_string();
        t.row(&json!({"id":i+1,"uuid":format!("\\x{u}"),"name":s["name"],"city":s["city"],"locality":s["locality"],
                      "lat":s["latitude"],"lon":s["longitude"],"rating":s["rating"],"review_count":s["review_count"],"active":u8::from(st.active(s))}))?;
    }
    ensure!(
        Some(links) == st.manifest["counts"]["products"].as_u64(),
        "Definitions pass link count mismatch"
    );
    Ok((t.finish(), unique.len(), links))
}

/// Return the five native inventory rows. frontend_index payload size,
/// searchable links and the actual two chunk counts are supplied by their
/// respective *independent encoders*. The searchable count includes State
/// stores without coordinates which have no final geographic cell.
pub fn build(
    st: &State,
    g: &Globals,
    roster: &V,
    original_bytes: u64,
    index_bytes: u64,
    searchable: usize,
    shop_chunks: usize,
    history_chunks: usize,
) -> Result<V> {
    // Globals' bounded first scan verified and assembled these exact rows.
    // Do not decode every State frame a second time merely to count definitions.
    ensure!(
        g.legacy_store_rows.len() == st.ids.len(),
        "Legacy store inventory mismatch"
    );
    let mut store_table = Table::new(false);
    for row in &g.legacy_store_rows {
        store_table.row(row)?;
    }
    let stores = store_table.finish();
    let defs = g.legacy_definitions_count;
    let links = st.manifest["counts"]["products"]
        .as_u64()
        .context("Missing verified product count")?;
    let prices = price_table(g)?;
    let dictionary = dictionary(st, g)?;
    // Pinned _pack_v3_records(..., static_columns=...) skips UUID sharing.
    let uuid_chunks = Table::new(true).finish();
    let counts = json!({"definitions":defs,"frontend_index_bytes":index_bytes,
                   "history_chunks":history_chunks,"links":links,
                   "observations":st.manifest["counts"]["observations"],
                   "prices":prices["rows"],"searchable_links":searchable,
                   "shop_chunks":shop_chunks,"stores":st.ids.len(),"uuid_chunks":0});
    let meta = canonical(
        &json!({"batch":st.manifest["metadata"]["latest_batch"],"counts":counts,
                    "delivery_source":roster["source"],"dictionary_segment":DICT_SEGMENT,
                    "format":"foodradar-relational-overlay-v10","inventory_materialized":false,
                    "inventory_source":"compact-web-v10-candidate","original_bytes":original_bytes,
                    "product_columns":PRODUCT_COLUMNS,"source_codec":"compact-original-v3"}),
    );
    let mut t = Table::new(false);
    for (key, val) in meta.as_object().unwrap() {
        t.row(&json!({"key":key,"value":spaced(val)?}))?;
    }
    Ok(
        json!({"dictionary":dictionary,"relational_stores":stores,"relational_prices":prices,"uuid_chunks":uuid_chunks,"relational_meta":t.finish()}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn python_default_inner_json() -> Result<()> {
        assert_eq!(
            spaced(&json!({"b":2,"a":["臺北 ☕", "x\\\"a : b,c", {"j":true}]}))?,
            r#"{"a": ["臺北 ☕", "x\\\"a : b,c", {"j": true}], "b": 2}"#
        );
        Ok(())
    }
    /// This test compares exact SHA/size/rows per table. The external counts
    /// are the contract between independent encoders; this five-table unit
    /// test supplies them from known fixture measurements (not a production
    /// input). Full integration must independently compute them.
    #[test]
    #[ignore]
    fn golden_tables() -> Result<()> {
        use std::{fs, path::PathBuf};
        let fixture = PathBuf::from(std::env::var("FRT_GOLD_FIXTURE")?);
        let reference = PathBuf::from(std::env::var("FRT_GOLD_NATIVE")?);
        let plan: V = serde_json::from_slice(&fs::read(fixture.join("plan.json"))?)?;
        let roster: V = serde_json::from_slice(&fs::read(fixture.join("roster.json"))?)?;
        let expected: V = serde_json::from_slice(&fs::read(reference.join("manifest.json"))?)?;
        let st = State::open(&fixture.join("state"), &plan)?;
        let g = Globals::build(&st)?;
        let size = fs::metadata(fixture.join("state/stores.pack.zst"))?.len();
        let expected = &expected["tables"];
        let rows = fs::read_to_string(reference.join("relational_meta.jsonl"))?;
        let row: V = rows
            .lines()
            .map(|l| serde_json::from_str::<V>(l).unwrap())
            .find(|v| v["key"] == "counts")
            .context("Missing expected counts")?;
        let counts: V = serde_json::from_str(row["value"].as_str().unwrap())?;
        let built = build(
            &st,
            &g,
            &roster,
            size,
            counts["frontend_index_bytes"].as_u64().unwrap(),
            counts["searchable_links"].as_u64().unwrap() as usize,
            counts["shop_chunks"].as_u64().unwrap() as usize,
            counts["history_chunks"].as_u64().unwrap() as usize,
        )?;
        // Independent test-only traversal guards first-scan reduction changes.
        let (old_stores, old_defs, old_links) = stores_and_defs(&st)?;
        assert_eq!(built["relational_stores"], old_stores);
        assert_eq!(g.legacy_definitions_count, old_defs);
        assert_eq!(st.manifest["counts"]["products"].as_u64(), Some(old_links));
        let mut bad = Vec::new();
        for (key, row) in built.as_object().unwrap() {
            let ok = *row == expected[key];
            eprintln!("{key} match={ok} actual={row} expected={}", expected[key]);
            if !ok {
                bad.push(key);
            }
        }
        ensure!(bad.is_empty(), "Native table mismatch: {bad:?}");
        Ok(())
    }
}
