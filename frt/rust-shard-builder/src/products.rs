//! Pure per-store encoding from a verified State frame. No reference output,
//! former native JSONL tables, or search products are consumed here.
use crate::{
    source::{Globals, Shop, State},
    writer::Link,
};
use anyhow::{bail, ensure, Context, Result};
use chrono::{DateTime, FixedOffset, NaiveDate, NaiveDateTime, TimeZone};
use serde_json::{json, Map, Value as V};
use std::collections::{BTreeMap, HashMap};

pub struct EncodedStore {
    pub geo: V,
    /// 24 fields. Caller fills [9],[10] from the genuine JS projection.
    pub store_row: V,
    /// Fields [1] and [10] are uninterned text (description can be null).
    pub items: Vec<V>,
    pub links: Vec<Link>,
    pub history: V,
}

fn s(v: &V) -> &str {
    v.as_str().unwrap_or("")
}
pub(crate) fn n(v: &V) -> f64 {
    v.as_f64()
        .or_else(|| v.as_str().and_then(|v| v.parse().ok()))
        .unwrap_or(0.)
}
pub(crate) fn i(v: &V) -> i64 {
    v.as_i64()
        .or_else(|| v.as_f64().map(|x| x as i64))
        .or_else(|| v.as_str().and_then(|t| t.parse().ok()))
        .unwrap_or(0)
}
fn truth(v: &V) -> bool {
    match v {
        V::Null => false,
        V::Bool(x) => *x,
        V::Number(_) => n(v) != 0.,
        V::String(x) => !x.is_empty(),
        V::Array(a) => !a.is_empty(),
        V::Object(a) => !a.is_empty(),
    }
}
fn fallback<'a>(v: &'a V, w: &'a V) -> &'a V {
    if truth(v) {
        v
    } else {
        w
    }
}
pub(crate) fn seq(a: &V, b: &V) -> bool {
    a == b || (a.is_number() && b.is_number() && a.as_f64() == b.as_f64())
}
fn default_string(v: &V) -> V {
    if truth(v) {
        v.clone()
    } else {
        json!("")
    }
}
fn default_zero(v: &V) -> V {
    if truth(v) {
        v.clone()
    } else {
        json!(0)
    }
}

// compact_web_v2_codecs.num_enc preserves inputs not representable in exact cents.
pub(crate) fn encoded(v: &V) -> V {
    if v.is_null() {
        return V::Null;
    }
    let f = n(v);
    let cents = (f * 100.).round_ties_even();
    if cents.abs() <= i64::MAX as f64 && cents / 100. == f {
        json!(cents as i64)
    } else {
        json!([f])
    }
}
fn decoded(c: &V) -> V {
    if c.is_null() {
        V::Null
    } else if c.is_array() {
        json!(n(&c[0]))
    } else {
        json!(n(c) / 100.)
    }
}
pub(crate) fn compact(c: &V) -> V {
    if c.is_null() || c.is_array() {
        return c.clone();
    }
    let k = i(c);
    if k >= 0 && k % 100 == 0 {
        json!(k / 100)
    } else if k > 0 {
        json!(-k)
    } else {
        json!([k as f64 / 100.])
    }
}
fn from_compact(c: &V) -> V {
    if c.is_null() {
        V::Null
    } else if c.is_array() {
        json!(n(&c[0]))
    } else if n(c) >= 0. {
        json!(n(c))
    } else {
        json!(-n(c) / 100.)
    }
}
fn cents(c: &V) -> i64 {
    if c.is_array() {
        (n(&c[0]) * 100. + 0.5).floor() as i64
    } else if n(c) >= 0. {
        (n(c) * 100.).round_ties_even() as i64
    } else {
        -i(c)
    }
}
// SqlStoreWriter.search_number makes nonzero whole numbers integers. The Python
// cell builder's "or 0.0" turns zero back into a floating-point zero.
fn search_number(x: f64) -> V {
    if x != 0. && x.fract() == 0. && x.abs() < i64::MAX as f64 {
        json!(x as i64)
    } else {
        json!(x)
    }
}
fn time(v: &V) -> Option<i64> {
    let t = s(v).trim().replace(' ', "T");
    if let Ok(d) = DateTime::parse_from_rfc3339(&t) {
        return Some(d.timestamp_micros());
    }
    let d = NaiveDateTime::parse_from_str(&t, "%Y-%m-%dT%H:%M:%S%.f")
        .ok()
        .or_else(|| NaiveDateTime::parse_from_str(&t, "%Y-%m-%dT%H:%M").ok())
        .or_else(|| {
            NaiveDate::parse_from_str(&t, "%Y-%m-%d")
                .ok()?
                .and_hms_opt(0, 0, 0)
        })?;
    FixedOffset::east_opt(8 * 3600)?
        .from_local_datetime(&d)
        .single()
        .map(|x| x.timestamp_micros())
}
fn bxgy(t: &str) -> bool {
    t.strip_prefix('買')
        .and_then(|p| p.split_once('送'))
        .is_some_and(|(a, b)| {
            !a.is_empty() && !b.is_empty() && a.bytes().chain(b.bytes()).all(|c| c.is_ascii_digit())
        })
}
fn cw_flag(o: &V, k: &str) -> i64 {
    match o.get(k) {
        None => 0,
        Some(V::Bool(true)) => 1,
        Some(V::Bool(false)) => 2,
        _ => 3,
    }
}
fn opt_tok(g: &Globals, o: &V, k: &str, field: &str) -> i64 {
    match o.get(k) {
        None => -1,
        Some(V::Null) => -2,
        Some(v) => g.token(field, v),
    }
}
fn ptype(g: &Globals, v: &V) -> Result<V> {
    let p = g.tokens["ptype"]
        .as_array()
        .context("invalid promo dictionary")?;
    let idx = g.token("ptype", v);
    p.get(if idx == -1 {
        p.len().checked_sub(1).context("empty promo dictionary")?
    } else {
        usize::try_from(idx)?
    })
    .cloned()
    .context("invalid promo index")
}
fn uid(v: &V) -> Option<[u8; 16]> {
    uuid::Uuid::parse_str(s(v)).ok().map(|u| *u.as_bytes())
}
fn link(ord: usize, p: &V, cw: &V) -> Option<Link> {
    let secs: Vec<_> = cw["section_uuids"]
        .as_array()?
        .iter()
        .filter_map(uid)
        .collect();
    let sec = *secs.first()?;
    let mut subs = cw["subsection_uuids"].as_array()?.iter().filter_map(uid);
    let first = subs.next()?;
    let sub = if first == sec && secs.len() == 1 {
        subs.find(|u| u != &sec).unwrap_or(first)
    } else {
        first
    };
    Some(Link {
        ord: ord as u64,
        item: uid(&p["product_uuid"])?,
        section: sec,
        subsection: sub,
    })
}
type Variant = [i64; 7];
pub(crate) type Variants = BTreeMap<Variant, Vec<u8>>;
fn group_history(g: &Globals, shop: &Shop) -> Result<HashMap<usize, Variants>> {
    let sku_idx: HashMap<_, _> = shop
        .products
        .iter()
        .enumerate()
        .map(|(k, p)| (s(&p["product_uuid"]), k))
        .collect();
    ensure!(sku_idx.len() == shop.products.len(), "duplicate store SKU");
    let mut groups: HashMap<usize, Variants> = HashMap::new();
    // Batch keys repeat for every SKU. A store-local *lookup* index into the
    // immutable globally assigned batch IDs avoids two clones per observation.
    let mut used_batches: HashMap<(&str, &str), usize> = HashMap::new();
    for q in &shop.quotes {
        ensure!(
            q.as_array().is_some_and(|a| a.len() == 12) && q[1] == shop.store["store_uuid"],
            "invalid observation"
        );
        let ord = *sku_idx.get(s(&q[2])).context("observation SKU missing")?;
        let kind = match s(&q[5]) {
            "NONE" => 0,
            "SAME_SKU_BXGY" => 1,
            "DIRECT_DISCOUNT" => 2,
            _ => bail!("unknown observation type"),
        };
        let fields = [
            i(&q[4]),
            kind,
            i(&q[6]),
            i(&q[7]),
            i(&q[8]),
            i(&q[9]),
            i(&q[10]),
        ];
        let pair = (s(&q[0]), s(&q[3]));
        let bit = if let Some(&b) = used_batches.get(&pair) {
            b
        } else {
            let b = *g
                .batch_index
                .get(&(pair.0.to_owned(), pair.1.to_owned()))
                .context("unknown history batch")?;
            used_batches.insert(pair, b);
            b
        };
        let bits = groups.entry(ord).or_default().entry(fields).or_default();
        if bits.len() <= bit / 8 {
            bits.resize(bit / 8 + 1, 0)
        }
        let m = 1u8 << (bit % 8);
        ensure!(
            bits[bit / 8] & m == 0,
            "duplicate verified historical observation"
        );
        bits[bit / 8] |= m;
    }
    Ok(groups)
}
fn started(vars: Option<&Variants>, batch_keys: &V, current: f64, latest: &str) -> Result<V> {
    if latest.is_empty() || current <= 0. {
        return Ok(V::Null);
    }
    let mut prices = BTreeMap::new();
    if let Some(vars) = vars {
        for (f, mask) in vars {
            if f[0] <= 0 || f[4] <= 0 || f[6] <= 0 {
                continue;
            }
            for (byte, &bits) in mask.iter().enumerate() {
                let mut m = bits;
                while m != 0 {
                    let j = byte * 8 + m.trailing_zeros() as usize;
                    m &= m - 1;
                    let at = s(&batch_keys
                        .get(j)
                        .context("history batch index out of range")?[1]);
                    if !at.is_empty() && at <= latest {
                        prices.insert(at, f[6] as f64 / (100. * f[4] as f64));
                    }
                }
            }
        }
    }
    if prices
        .get(latest)
        .is_some_and(|v| (v - current).abs() >= 0.005)
    {
        return Ok(V::Null);
    }
    prices.insert(latest, current);
    let mut earliest = latest;
    for (k, v) in prices.into_iter().rev() {
        if (v - current).abs() < 0.005 {
            earliest = k
        } else {
            return Ok(if v > current {
                json!(earliest)
            } else {
                V::Null
            });
        }
    }
    Ok(V::Null)
}

pub fn encode(state: &State, g: &Globals, sid: usize, shop: &Shop) -> Result<EncodedStore> {
    encode_traced::<true, _>(state, g, sid, shop, |_, _, _| Ok(()))
}
/// Identity-only traces borrow the very same public row and verified variants. No native files are read.
pub(crate) fn encode_traced<const PUBLIC: bool, F>(
    state: &State,
    g: &Globals,
    sid: usize,
    shop: &Shop,
    mut visit: F,
) -> Result<EncodedStore>
where
    F: FnMut(&V, &[V], Option<&Variants>) -> Result<()>,
{
    let st = &shop.store;
    let active = state.active(st);
    let current = state.current(st);
    let mut sorted: Vec<_> = shop
        .products
        .iter()
        .enumerate()
        .filter(|(_, p)| active && state.searchable(st, p))
        .map(|(k, p)| {
            (
                g.token("category", &p["category"]),
                g.token("product_name", &p["product_name"]),
                k,
            )
        })
        .collect();
    sorted.sort_unstable();
    let table = if sorted.is_empty() {
        HashMap::new()
    } else {
        group_history(g, shop)?
    };
    let now = time(&json!(state.latest)).context("invalid latest date")?;
    let new_store = active
        && time(&st["first_seen"]).is_some_and(|t| t > now - 7 * 86400 * 1_000_000 && t <= now);
    let st_first = g.token("ts", &st["first_seen"]);
    let st_last = g.token("ts", &st["last_seen"]);
    let store_url = default_string(&st["order_url"]);
    let total = sorted.len();
    let mut items = Vec::with_capacity(if PUBLIC { total } else { 0 });
    let (mut links, mut history) = (Vec::new(), Map::new());
    let (mut n_curr, mut n_ref, mut n_promo, mut n_new, mut n_deal, mut max_sav) =
        (0, 0, 0, 0, 0, 0f64);
    for (ord, (cat, _name, old)) in sorted.into_iter().enumerate() {
        let p = &shop.products[old];
        let cw = &p["catalog_web"];
        let native = s(&p["price_evidence_status"]) == "VERIFIED_MENU";
        let open_menu = current
            && p["last_seen"] == st["last_seen"]
            && i(&st["is_open"]) == 1
            && i(&p["is_open"]) == 1
            && native;
        let verified = open_menu
            && i(&p["delivery_available"]) == 1
            && cw["is_available"].as_bool() != Some(false)
            && cw["is_sold_out"].as_bool() != Some(true);
        let price_current = verified && n(&p["price"]) > 0.;
        let raw = n(fallback(&p["menu_quote_price"], &p["price"]));
        let mv = n(&p["menu_quote_effective_price"]);
        let eff = if native && mv > 0. { mv } else { raw };
        let drops = open_menu
            && n(&p["seven_day_discount_pct"]) > 0.
            && n(&p["seven_day_reference_price"]) > eff;
        let d_pct = if drops {
            n(&p["seven_day_discount_pct"])
        } else {
            0.
        };
        let d_amt = if drops {
            n(&p["seven_day_discount_amount"])
        } else {
            0.
        };
        let promo = s(fallback(&p["menu_quote_promo_type"], &p["promo_type"]));
        let platform =
            native && n(&p["verified_discount_pct"]) > 0. && (promo == "直接折價" || bxgy(promo));
        let pr_valid = native && mv > 0.;
        let new = state.new_item(st, p);
        let deal = drops && price_current && truth(&p["seven_day_is_price_deal"]);
        let promo_any = (platform || drops) && price_current;
        let f = 1
            | ((deal as i64) << 1)
            | (((drops && price_current) as i64) << 2)
            | ((price_current as i64) << 3)
            | ((new as i64) << 4)
            | (((platform && price_current) as i64) << 5)
            | ((promo_any as i64) << 6)
            | ((pr_valid as i64) << 7);
        let listed = fallback(&p["listing_started_at"], &p["first_seen"]);
        let listed = if truth(listed) {
            listed.clone()
        } else {
            json!("")
        };
        let seen_id = g.token("ts", &listed);
        let first_id = g.token("ts", &p["first_seen"]);
        let pid = g.price_id(p)?;
        let pr = g.prices.get(pid.to_string()).context("unknown price ID")?;
        let enc_p = encoded(&p["price"]);
        let enc_mq = encoded(&p["menu_quote_price"]);
        let enc_me = encoded(&p["menu_quote_effective_price"]);
        let price0 = if seq(&enc_p, &pr[0]) {
            json!(n(&pr[0]) / 100.)
        } else {
            from_compact(&compact(&enc_p))
        };
        let mq_price = if seq(&enc_mq, &enc_p) {
            price0.clone()
        } else {
            from_compact(&compact(&enc_mq))
        };
        let me_default = if pr_valid { pr[1].clone() } else { V::Null };
        let mq_eff = if seq(&enc_me, &me_default) {
            if f & 128 != 0 && i(&pr[1]) > 0 {
                json!(n(&pr[1]) / 100.)
            } else {
                V::Null
            }
        } else {
            from_compact(&compact(&enc_me))
        };
        let eff0 = if seq(&p["effective_price"], &p["price"]) {
            price0.clone()
        } else if p["effective_price"].is_null() {
            V::Null
        } else if seq(&p["effective_price"], &p["menu_quote_effective_price"]) {
            mq_eff.clone()
        } else {
            from_compact(&compact(&encoded(&p["effective_price"])))
        };
        let qty = if seq(&p["quantity"], &pr[2]) {
            pr[2].clone()
        } else {
            ensure!(!p["quantity"].is_null(), "null quantity exception");
            json!(i(&p["quantity"]))
        };
        let mq_default = if pr_valid { pr[2].clone() } else { V::Null };
        let mq_qty = if seq(&mq_default, &p["menu_quote_quantity"]) {
            if f & 128 != 0 && i(&pr[1]) > 0 {
                pr[2].clone()
            } else {
                V::Null
            }
        } else {
            ensure!(
                !p["menu_quote_quantity"].is_null(),
                "null menu quantity exception"
            );
            json!(i(&p["menu_quote_quantity"]))
        };
        let pt = if p["promo_type"] == pr[3] {
            pr[3].clone()
        } else {
            ptype(g, &p["promo_type"])?
        };
        let mpt = if p["promo_type"] == p["menu_quote_promo_type"] {
            pt.clone()
        } else {
            ptype(g, &p["menu_quote_promo_type"])?
        };
        let url = if p["order_url"] == st["order_url"] || p["order_url"] == store_url {
            V::Null
        } else {
            p["order_url"].clone()
        };
        let bf = 1
            | ((i(&p["is_open"]) == 1) as i64) << 1
            | ((i(&p["delivery_available"]) == 1) as i64) << 2
            | ((i(&p["is_price_drop"]) == 1) as i64) << 3
            | ((i(&p["seven_day_is_price_deal"]) == 1) as i64) << 4
            | ((i(&p["archive_is_price_deal"]) == 1) as i64) << 5
            | cw_flag(cw, "is_available") << 6
            | cw_flag(cw, "is_sold_out") << 8
            | ((i(&p["is_price_deal"]) == 1) as i64) << 10
            | ((i(&p["price_novel_vs_previous_3"]) == 1) as i64) << 11;
        let enc_ref = encoded(&p["reference_price"]);
        let enc_sd = encoded(&p["seven_day_reference_price"]);
        let rc = if seq(&enc_ref, &enc_p) {
            json!(-99)
        } else {
            compact(&enc_ref)
        };
        let ref0 = if rc.as_i64() == Some(-99) {
            price0.clone()
        } else {
            from_compact(&rc)
        };
        let sc = if seq(&enc_sd, &enc_ref) {
            json!(-99)
        } else if seq(&enc_sd, &enc_p) {
            json!(-98)
        } else {
            compact(&enc_sd)
        };
        let sd_ref = match sc.as_i64() {
            Some(-99) => ref0.clone(),
            Some(-98) => price0.clone(),
            _ => from_compact(&sc),
        };
        let disc = search_number(d_pct);
        let sav = search_number(d_amt);
        let ver = search_number(if platform && price_current {
            n(&p["verified_discount_pct"])
        } else {
            0.
        });
        let sd_pct = if encoded(&p["seven_day_discount_pct"]) == encoded(&json!(d_pct)) {
            disc.clone()
        } else {
            decoded(&encoded(&p["seven_day_discount_pct"]))
        };
        let sd_amt = if encoded(&p["seven_day_discount_amount"]) == encoded(&json!(d_amt)) {
            sav.clone()
        } else {
            decoded(&encoded(&p["seven_day_discount_amount"]))
        };
        let disp = &cw["display_original_price_cents"];
        let raw_p = n(&p["price"]);
        let raw_eff = n(&p["effective_price"]);
        let predicted = if !native {
            0.0
        } else if n(disp) > 0. && mv > 0. {
            let d = n(disp) / 100.;
            (d - mv) * 100. / d
        } else if raw_p > 0. && raw_eff > 0. && raw_eff < raw_p {
            (raw_p - raw_eff) * 100. / raw_p
        } else {
            0.
        };
        let vd = if !p["verified_discount_pct"].is_null()
            && n(&p["verified_discount_pct"]) == predicted
        {
            V::Null
        } else {
            decoded(&encoded(&p["verified_discount_pct"]))
        };
        let disp_out = if disp.is_null() {
            V::Null
        } else {
            json!(cents(&compact(disp)))
        };
        let mut row = vec![
            json!(ord),
            default_string(&p["product_name"]),
            json!(cat),
            json!(pid),
            json!(f),
            disc,
            sav,
            ver,
            json!(seen_id),
            json!(first_id),
            p["description"].clone(),
            price0.clone(),
            mq_price,
            mq_eff,
            eff0,
            qty,
            mq_qty,
            pt,
            mpt,
            url,
            json!(first_id),
            json!(g.token("ts", &p["last_seen"])),
            json!(bf),
            json!(g.token("ev", &p["price_evidence_status"])),
            ref0,
            sd_ref,
            sd_pct,
            sd_amt,
            vd,
            disp_out,
            json!(opt_tok(g, cw, "native_promo_type", "npromo")),
            json!(opt_tok(g, cw, "availability_state", "avail")),
            json!(opt_tok(g, cw, "cart_promo_label", "clabel")),
            json!(st_first),
            json!(st_last),
            st.get("is_open").cloned().unwrap_or(json!(1)),
        ];
        let vars = table.get(&old);
        if deal {
            let card = if mv > 0. { mv } else { raw };
            let at = s(fallback(&p["last_seen"], &json!(state.latest))).to_owned();
            let date = started(vars, &state.manifest["batch_keys"], card, &at)?;
            let u = if p["order_url"] == st["order_url"] {
                json!("")
            } else {
                default_string(&p["order_url"])
            };
            let cnt = i(fallback(&p["menu_quote_quantity"], &p["quantity"]));
            let cnt = if cnt == 0 { 1 } else { cnt };
            row.push(json!([
                date,
                n(&p["seven_day_reference_price"]),
                card,
                raw,
                u,
                default_string(&p["last_seen"]),
                cnt
            ]));
        }
        visit(p, &row, vars)?;
        if PUBLIC {
            items.push(V::Array(row));
            if let Some(l) = link(ord, p, cw) {
                links.push(l)
            }
            if let Some(vars) = vars {
                let mut records = Vec::new();
                let current_cents = (n(&price0) * 100. + 0.5).floor() as i64;
                for (v, mask) in vars {
                    let [menu, kind, buy, free, received, original, payable] = *v;
                    let normal = kind == 0
                        && buy == 1
                        && free == 0
                        && received == 1
                        && original == menu
                        && payable == menu;
                    let bx = kind == 1
                        && received == buy + free
                        && original == menu * received
                        && payable == menu * buy;
                    let direct =
                        kind == 2 && buy == 1 && free == 0 && received == 1 && original == menu;
                    let replace = (normal || bx || direct) && enc_p.as_i64() == Some(menu);
                    let m = if replace { current_cents } else { menu };
                    let pay = if normal {
                        m
                    } else if bx {
                        m * buy
                    } else {
                        payable
                    };
                    if m > 0 && received > 0 && pay > 0 {
                        records.push(json!([
                            hex::encode(mask),
                            m,
                            kind,
                            buy,
                            free,
                            received,
                            pay
                        ]));
                    }
                }
                if !records.is_empty() {
                    history.insert(ord.to_string(), V::Array(records));
                }
            }
        }
        n_curr += price_current as u64;
        n_ref += (d_pct > 0.) as u64;
        n_promo += promo_any as u64;
        n_new += new as u64;
        n_deal += deal as u64;
        max_sav = max_sav.max(d_amt);
    }
    let geo = json!([
        sid,
        st["latitude"],
        st["longitude"],
        active as u8,
        total,
        n_curr,
        n_ref,
        n_promo,
        new_store as u8,
        n_new,
        n_deal,
        max_sav,
        st["rating"]
    ]);
    let store_row = json!([
        sid,
        st["store_uuid"],
        st["name"],
        default_string(&st["city"]),
        default_string(&st["locality"]),
        st["latitude"],
        st["longitude"],
        st["rating"],
        default_zero(&st["review_count"]),
        V::Null,
        V::Null,
        total,
        n_curr,
        n_ref,
        n_promo,
        new_store as u8,
        n_new,
        n_deal,
        search_number(max_sav),
        st_first,
        st_last,
        shop.products.len(),
        default_string(&st["address"]),
        store_url
    ]);
    Ok(EncodedStore {
        geo,
        store_row,
        items,
        links,
        history: V::Object(history),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn compact_round_trip_does_not_round_raw_subcents() {
        for v in [
            json!(12.34567),
            json!(-0.01),
            json!(22.12),
            json!(0.),
            json!(45.),
        ] {
            assert_eq!(from_compact(&compact(&encoded(&v))).as_f64(), v.as_f64());
        }
        assert_eq!(encoded(&V::Null), V::Null);
        assert_eq!(compact(&encoded(&json!(22.12))), json!(-2212));
        assert_eq!(compact(&encoded(&json!(100))), json!(100));
        assert!(search_number(0.).is_f64());
        assert!(search_number(1.).is_i64());
    }
    #[test]
    fn deals_require_prior_higher_verified_observation() {
        let keys = json!([
            ["a", "2026-12-20"],
            ["b", "2026-12-21"],
            ["c", "2026-12-22"]
        ]);
        let curr = [6000, 0, 1, 0, 1, 6000, 6000];
        let prev = [8000, 0, 1, 0, 1, 8000, 8000];
        let mut v = Variants::from([(curr, vec![6])]);
        assert_eq!(
            started(Some(&v), &keys, 60., "2026-12-22").unwrap(),
            V::Null
        );
        v.insert(prev, vec![1]);
        assert_eq!(
            started(Some(&v), &keys, 60., "2026-12-22").unwrap(),
            "2026-12-21"
        );
        assert_eq!(
            started(Some(&v), &keys, 65., "2026-12-22").unwrap(),
            V::Null
        );
        v.insert(prev, vec![8]);
        assert!(started(Some(&v), &keys, 60., "2026-12-22").is_err());
    }
    #[test]
    fn catalog_three_state_null_and_invalid_links() {
        let sec = "11111111-1111-1111-1111-111111111111";
        let sub = "22222222-2222-2222-2222-222222222222";
        let p = json!({"product_uuid":sec});
        let cw = json!({"section_uuids":["invalid",sec],"subsection_uuids":[sec,sub],"is_sold_out":null});
        let l = link(13, &p, &cw).unwrap();
        assert_eq!(l.ord, 13);
        assert_eq!(l.section, uid(&json!(sec)).unwrap());
        assert_eq!(l.subsection, uid(&json!(sub)).unwrap());
        assert!(link(0, &p, &json!({"section_uuids":[sec]})).is_none());
        assert_eq!(cw_flag(&cw, "is_sold_out"), 3);
        assert_eq!(cw_flag(&cw, "is_available"), 0);
        assert_eq!(cw_flag(&json!({"b":false}), "b"), 2);
        assert!(bxgy("買12送2"));
        assert!(!bxgy("買１２送２"));
        assert!(!bxgy("買1送1特價"));
    }
}
