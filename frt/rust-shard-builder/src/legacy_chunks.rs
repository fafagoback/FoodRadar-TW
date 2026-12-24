//! Identical legacy table inputs to write_native()'s identity SHA, streamed in chunk order.
//! No old native JSONL, Search, Golden manifest, or Python encoder is consulted.
use crate::legacy_index::{self, IndexRow};
use crate::{
    legacy_io::{mp, Table},
    products::{self, compact, encoded, i, n, seq, Variants},
    source::{Globals, Shop, State},
};
use anyhow::{Context, Result};
use rayon::prelude::*;
use serde_json::{json, Value as V};
use std::collections::{BTreeSet, HashMap};

fn bin(b: &[u8]) -> V {
    json!({"$bin":hex::encode(b)})
}
fn compact_ex(v: &V, expected: &V) -> V {
    if seq(v, expected) {
        json!(0)
    } else {
        json!([compact(v)])
    }
}
fn ex(v: &V, expected: &V) -> V {
    if seq(v, expected) {
        json!(0)
    } else {
        json!([v])
    }
}
fn native_col(v: Vec<V>) -> V {
    let Some(x) = v.first() else {
        return json!([0, []]);
    };
    if (x.is_null() || x.is_string() || x.is_i64() || x.is_u64() || x.get("$bin").is_some())
        && !x.is_f64()
    {
        let mut exceptions = vec![];
        let mut ix = vec![];
        let mut n = 0;
        for (j, y) in v.iter().enumerate() {
            if seq(x, y) {
                n += 1
            }
            if x != y || x.is_f64() != y.is_f64() {
                ix.push(j);
                exceptions.push(y)
            }
        }
        if ix.is_empty() {
            return json!([1, x]);
        }
        if v.len() > 12 && n * 8 >= v.len() * 7 {
            return json!([6, [x, ix, exceptions]]);
        }
    }
    if let Some(raw) = v
        .iter()
        .map(|v| v.as_u64().and_then(|z| u8::try_from(z).ok()))
        .collect::<Option<Vec<_>>>()
    {
        return json!([5, bin(&raw)]);
    }
    V::Array(vec![json!(0), V::Array(v)])
}
fn short(v: &V) -> V {
    const PREFIX: &str = "https://www.ubereats.com/tw/store/";
    let Some(t) = v.as_str() else { return V::Null };
    if t == "" {
        json!("")
    } else if let Some(slug) = t
        .strip_prefix(PREFIX)
        .filter(|s| !s.is_empty() && !s.starts_with('!'))
    {
        json!(slug)
    } else {
        json!(format!("!{t}"))
    }
}

#[derive(Default)]
struct HistRec {
    ids: Vec<usize>,
    offsets: Vec<usize>,
    masks: Vec<V>,
    lookup: HashMap<Vec<u8>, usize>,
    mids: Vec<V>,
    menus: Vec<V>,
    exm: Vec<V>,
    exp: Vec<V>,
    buy: Vec<V>,
    free: Vec<V>,
    raw: Vec<V>,
    ones: Vec<usize>,
    twos: Vec<usize>,
    threes: Vec<usize>,
    both: Vec<usize>,
}
impl HistRec {
    fn visit(&mut self, ord: usize, vs: &Variants, now: &V) {
        self.ids.push(ord);
        for ([menu, kind, buy, free, received, orig, pay], mask) in vs {
            let id = *self.lookup.entry(mask.clone()).or_insert_with(|| {
                let j = self.masks.len();
                self.masks.push(bin(mask));
                j
            });
            self.mids.push(json!(id));
            let idx = self.menus.len();
            let mval = if now.as_i64() == Some(*menu) {
                V::Null
            } else {
                compact(&json!(menu))
            };
            let code = if *kind == 0
                && *buy == 1
                && *free == 0
                && *received == 1
                && *orig == *menu
                && *pay == *menu
            {
                mval
            } else if *kind == 1
                && *received == *buy + *free
                && *orig == *menu * *received
                && *pay == *menu * *buy
            {
                self.exm.push(mval);
                self.buy.push(json!(buy));
                self.free.push(json!(free));
                json!(-1)
            } else if *kind == 2 && *buy == 1 && *free == 0 && *received == 1 && *orig == *menu {
                self.exm.push(mval);
                self.exp.push(compact(&json!(pay)));
                json!(-2)
            } else {
                self.raw
                    .push(json!([menu, kind, buy, free, received, orig, pay]));
                json!(-3)
            };
            match code.as_i64() {
                Some(-1) => {
                    self.ones.push(idx);
                    self.both.push(idx)
                }
                Some(-2) => {
                    self.twos.push(idx);
                    self.both.push(idx)
                }
                Some(-3) => self.threes.push(idx),
                _ => (),
            }
            self.menus.push(code);
        }
        self.offsets.push(self.menus.len());
    }
    fn finish(self) -> Option<V> {
        if self.ids.is_empty() {
            None
        } else {
            let mut off = vec![0];
            off.extend(self.offsets);
            Some(json!([
                self.ids,
                off,
                native_col(self.mids),
                native_col(self.menus),
                self.masks,
                self.ones,
                self.twos,
                self.threes,
                self.both,
                native_col(self.exm),
                native_col(self.exp),
                native_col(self.buy),
                native_col(self.free),
                self.raw
            ]))
        }
    }
}
struct ShopRecord {
    sid: usize,
    count: usize,
    st: V,
    cols: Vec<V>,
    desc: Vec<i64>,
    hist: Option<V>,
}
fn one(
    st: &State,
    g: &Globals,
    sid: usize,
    shop: &Shop,
    dict: &HashMap<&str, i64>,
) -> Result<(Option<ShopRecord>, IndexRow)> {
    let mut deals = vec![];
    let mut desc = vec![];
    let store = &shop.store;
    let mut cols: Vec<Vec<V>> = (0..44).map(|_| vec![]).collect();
    let mut hist = HistRec::default();
    let result = products::encode_traced::<false, _>(st, g, sid, shop, |p, r, vars| {
        legacy_index::add_deal(store, p, r, &mut deals)?;
        let cw = &p["catalog_web"];
        let cp = encoded(&p["price"]);
        let cm = encoded(&p["menu_quote_price"]);
        let ce = encoded(&p["menu_quote_effective_price"]);
        let pr = &g.prices[i(&r[3]).to_string()];
        let has = i(&r[4]) & 128 != 0;
        let ord = i(&r[0]) as usize;
        if let Some(vs) = vars {
            hist.visit(ord, vs, &cp)
        }
        let me = if has { &pr[1] } else { &V::Null };
        let mq = if has { &pr[2] } else { &V::Null };
        desc.push(match &p["description"] {
            V::Null => -1,
            V::String(t) if t.is_empty() => -2,
            V::String(t) => *dict.get(t.as_str()).context("missing global description")?,
            _ => anyhow::bail!("invalid description"),
        });
        cols[4].push(compact_ex(&cp, &pr[0]));
        cols[5].push(compact_ex(&cm, &cp));
        cols[6].push(compact_ex(&ce, me));
        let e = &p["effective_price"];
        cols[7].push(if seq(e, &p["price"]) {
            json!(0)
        } else if e.is_null() {
            json!(-1)
        } else if seq(e, &p["menu_quote_effective_price"]) {
            json!(1)
        } else {
            json!([compact(&encoded(e))])
        });
        cols[8].push(ex(&p["quantity"], &pr[2]));
        cols[9].push(ex(&p["menu_quote_quantity"], mq));
        cols[10].push(if p["promo_type"] == pr[3] {
            json!(0)
        } else {
            json!([g.token("ptype", &p["promo_type"])])
        });
        cols[11].push(if p["menu_quote_promo_type"] == p["promo_type"] {
            json!(0)
        } else {
            json!([g.token("ptype", &p["menu_quote_promo_type"])])
        });
        let u = &p["order_url"];
        cols[12].push(if *u == store["order_url"] {
            V::Null
        } else if u.is_null() {
            json!([0])
        } else {
            short(u)
        });
        cols[13].push(ex(&r[9], &r[8]));
        cols[15].push(r[21].clone());
        cols[16].push(json!(i(&p["missing_streak"])));
        let rp = &p["recent_prices"];
        let recent = if rp.is_null() {
            json!(-1)
        } else if rp == "[]" {
            json!(1)
        } else {
            let scalar = crate::writer::json_bytes(&json!(n(&p["price"])))?;
            if !p["price"].is_null()
                && rp.as_str().is_some_and(|v| {
                    v.starts_with('[')
                        && v.ends_with(']')
                        && v.as_bytes().get(1..v.len() - 1) == Some(&scalar)
                })
            {
                json!(0)
            } else {
                rp.clone()
            }
        };
        cols[17].push(recent);
        cols[18].push(r[22].clone());
        cols[19].push(r[23].clone());
        let refr = encoded(&p["reference_price"]);
        let sd = encoded(&p["seven_day_reference_price"]);
        cols[20].push(if seq(&refr, &cp) {
            json!(-99)
        } else {
            compact(&refr)
        });
        cols[21].push(if seq(&sd, &refr) {
            json!(-99)
        } else if seq(&sd, &cp) {
            json!(-98)
        } else {
            compact(&sd)
        });
        let sd_pct = encoded(&p["seven_day_discount_pct"]);
        let sd_amt = encoded(&p["seven_day_discount_amount"]);
        cols[22].push(ex(&sd_pct, &encoded(&r[5])));
        cols[23].push(ex(&sd_amt, &encoded(&r[6])));
        cols[24].push(ex(
            &encoded(p.get("discount_pct").unwrap_or(&json!(0.))),
            &sd_pct,
        ));
        cols[25].push(ex(
            &encoded(p.get("discount_amount").unwrap_or(&json!(0.))),
            &sd_amt,
        ));
        cols[33].push(
            if !p["verified_discount_pct"].is_null() && r[28].is_null() {
                json!(0)
            } else {
                json!([encoded(&p["verified_discount_pct"])])
            },
        );
        cols[34].push(match cw.get("display_original_price_cents") {
            None => json!(-1),
            Some(V::Null) => json!(-2),
            Some(d) => json!([compact(d)]),
        });
        for (j, k) in [(35, 30), (36, 31), (37, 32)] {
            cols[j].push(r[k].clone())
        }
        Ok(())
    })?;
    let idx = legacy_index::summary(st, g, sid, shop, result.geo, deals)?;
    let count = desc.len();
    if count == 0 {
        return Ok((None, idx));
    }
    let mut cols = cols.into_iter().map(native_col).collect::<Vec<_>>();
    cols[0] = bin(&[]);
    cols[1] = json!([]);
    cols[2] = json!([1, 0]);
    cols[14] = json!([1, 0]);
    cols[26] = json!([1, -1]);
    for j in 27..=32 {
        cols[j] = json!([1, 0])
    }
    cols[38] = json!([1, -1]);
    cols[39] = json!([1, -1]);
    cols[40] = json!([-1]);
    cols[41] = json!([1, 0]);
    let st = json!([
        result.store_row[19],
        result.store_row[20],
        store.get("is_open").unwrap_or(&json!(1)),
        u8::from(store["status"] == "active"),
        i(&store["missing_streak"])
    ]);
    Ok((
        Some(ShopRecord {
            sid,
            count,
            st,
            cols,
            desc,
            hist: hist.finish(),
        }),
        idx,
    ))
}
fn flush_shop(t: &mut Table, id: usize, buf: &mut Vec<ShopRecord>, dict: &[V]) -> Result<()> {
    // Global State description IDs are shared across concurrent stores. Local
    // negative codes below are solely legacy wire aliases in canonical text order.
    let mut words = buf
        .iter()
        .flat_map(|r| r.desc.iter().copied().filter(|v| *v >= 0))
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect::<Vec<_>>();
    words.sort_by(|a, b| dict[*a as usize].as_str().cmp(&dict[*b as usize].as_str()));
    let ids = words
        .iter()
        .enumerate()
        .map(|(j, &d)| (d, -(j as i64) - 3))
        .collect::<HashMap<_, _>>();
    let descs = V::Array(
        words
            .into_iter()
            .map(|d| dict[d as usize].clone())
            .collect(),
    );
    let mut recs = vec![];
    for mut r in buf.drain(..) {
        r.cols[3] = native_col(
            r.desc
                .into_iter()
                .map(|v| json!(if v < 0 { v } else { ids[&v] }))
                .collect(),
        );
        recs.push(V::Array(vec![r.st, V::Array(r.cols), json!(0)]));
    }
    t.binary(
        json!(id),
        "id",
        &mp(&V::Array(vec![bin(&[]), bin(&[]), descs, V::Array(recs)]))?,
    )
}
pub struct ChunkTables {
    pub index_rows: Vec<IndexRow>,
    pub shop: V,
    pub hist: V,
    pub coords: HashMap<usize, [usize; 4]>,
    pub product_counts: HashMap<usize, usize>,
}
pub fn build(state: &State, g: &Globals) -> Result<ChunkTables> {
    let mut shop_t = Table::new(true);
    let mut hist_t = Table::new(true);
    let mut hbuf = vec![];
    let mut sbuf = vec![];
    let mut coords = HashMap::new();
    let mut product_counts = HashMap::new();
    let (mut sc, mut hc) = (1usize, 1usize);
    let descriptions = state.manifest["tokens"]["description"]
        .as_array()
        .context("missing description dictionary")?;
    let desc_map = descriptions
        .iter()
        .enumerate()
        .map(|(i, v)| Ok((v.as_str().context("invalid global description")?, i as i64)))
        .collect::<Result<HashMap<_, _>>>()?;
    let mut index_rows = Vec::with_capacity(state.ids.len());
    let mut order = (0..state.ids.len()).collect::<Vec<_>>();
    order.sort_by_key(|ix| {
        let m = &g.store_meta[*ix];
        legacy_index::order(&m[3], &m[4], ix + 1)
    });
    for pack in order.chunks(4) {
        let batch = pack
            .par_iter()
            .map(|&ix| -> Result<(Option<ShopRecord>, IndexRow)> {
                if g.store_meta[ix][5] != true {
                    let raw = state.shop_without_quotes(ix)?;
                    return Ok((
                        None,
                        legacy_index::inactive_summary(state, g, ix + 1, &raw)?,
                    ));
                }
                one(state, g, ix + 1, &state.shop(ix)?, &desc_map)
            })
            .collect::<Result<Vec<_>>>()?;
        for (rec, index_row) in batch {
            index_rows.push(index_row);
            let Some(mut rec) = rec else { continue };
            let mut pos = [sc, sbuf.len(), 0, 0];
            if let Some(h) = rec.hist.take() {
                pos[2] = hc;
                pos[3] = hbuf.len();
                hbuf.push(h);
                if hbuf.len() == 256 {
                    hist_t.binary(json!(hc), "id", &mp(&V::Array(std::mem::take(&mut hbuf)))?)?;
                    hc += 1;
                }
            }
            product_counts.insert(rec.sid, rec.count);
            coords.insert(rec.sid, pos);
            sbuf.push(rec);
            if sbuf.len() == if sc == 1 { 16 } else { 96 } {
                flush_shop(&mut shop_t, sc, &mut sbuf, descriptions)?;
                sc += 1;
            }
        }
    }
    if !sbuf.is_empty() {
        flush_shop(&mut shop_t, sc, &mut sbuf, descriptions)?;
    }
    if !hbuf.is_empty() {
        hist_t.binary(json!(hc), "id", &mp(&V::Array(hbuf))?)?;
    }
    Ok(ChunkTables {
        shop: shop_t.finish(),
        hist: hist_t.finish(),
        coords,
        product_counts,
        index_rows,
    })
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn typed_constants_sparse_and_binary_are_distinct() {
        assert_eq!(native_col(vec![]), json!([0, []]));
        assert_eq!(native_col(vec![json!(7), json!(7)]), json!([1, 7]));
        assert_eq!(
            native_col(vec![json!(7), json!(8)]),
            json!([5,{"$bin":"0708"}])
        );
        let mut sparse = vec![json!(7); 15];
        sparse[2] = json!(7.0); // numeric equality for frequency but distinct MessagePack type
        sparse[9] = V::Null;
        assert_eq!(native_col(sparse), json!([6, [7, [2, 9], [7.0, null]]]));
        assert_eq!(
            native_col(vec![json!(7.0), json!(7.0)]),
            json!([0, [7.0, 7.0]])
        );
    }
}
