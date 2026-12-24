//! Streaming native table-identity oracle; accepts independent Rust rows, never Python rows.
//! Bytes use the private marker {"$bin":"<hex>"} in memory only, never on the wire.
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value as V};
use sha2::{Digest, Sha256};

fn header(
    out: &mut Vec<u8>,
    n: usize,
    fix: (usize, u8),
    u8_tag: Option<u8>,
    t16: u8,
    t32: u8,
) -> Result<()> {
    if fix.0 > 0 && n < fix.0 {
        out.push(fix.1 | n as u8);
    } else if n <= 255 && u8_tag.is_some() {
        out.extend([u8_tag.unwrap(), n as u8]);
    } else if n <= 65535 {
        out.push(t16);
        out.extend((n as u16).to_be_bytes());
    } else {
        ensure!(n <= u32::MAX as usize, "MessagePack container too large");
        out.push(t32);
        out.extend((n as u32).to_be_bytes());
    }
    Ok(())
}
fn pack(o: &V, b: &mut Vec<u8>) -> Result<()> {
    match o {
        V::Null => b.push(0xc0),
        V::Bool(x) => b.push(if *x { 0xc3 } else { 0xc2 }),
        V::Number(x) if x.is_f64() => {
            b.push(0xcb);
            b.extend(x.as_f64().unwrap().to_be_bytes());
        }
        V::Number(x) if x.as_u64().is_some() => {
            let v = x.as_u64().unwrap();
            if v < 128 {
                b.push(v as u8)
            } else if v <= 255 {
                b.extend([0xcc, v as u8])
            } else if v <= 65535 {
                b.push(0xcd);
                b.extend((v as u16).to_be_bytes())
            } else if v <= u32::MAX as u64 {
                b.push(0xce);
                b.extend((v as u32).to_be_bytes())
            } else {
                b.push(0xcf);
                b.extend(v.to_be_bytes())
            }
        }
        V::Number(x) => {
            let v = x.as_i64().context("invalid negative integer")?;
            if v >= -32 {
                b.push(v as i8 as u8)
            } else if v >= -128 {
                b.extend([0xd0, v as i8 as u8])
            } else if v >= -32768 {
                b.push(0xd1);
                b.extend((v as i16).to_be_bytes())
            } else if v >= i32::MIN as i64 {
                b.push(0xd2);
                b.extend((v as i32).to_be_bytes())
            } else {
                b.push(0xd3);
                b.extend(v.to_be_bytes())
            }
        }
        V::String(x) => {
            header(b, x.len(), (32, 0xa0), Some(0xd9), 0xda, 0xdb)?;
            b.extend(x.as_bytes())
        }
        V::Array(a) => {
            header(b, a.len(), (16, 0x90), None, 0xdc, 0xdd)?;
            for v in a {
                pack(v, b)?
            }
        }
        V::Object(o) if o.len() == 1 && o.contains_key("$bin") => {
            let v = hex::decode(
                o["$bin"]
                    .as_str()
                    .context("invalid private binary payload")?,
            )?;
            header(b, v.len(), (0, 0), Some(0xc4), 0xc5, 0xc6)?;
            b.extend(v)
        }
        V::Object(o) => {
            header(b, o.len(), (16, 0x80), None, 0xde, 0xdf)?;
            for (k, v) in o {
                pack(&V::String(k.clone()), b)?;
                pack(v, b)?
            }
        }
    }
    Ok(())
}
pub fn mp(v: &V) -> Result<Vec<u8>> {
    let mut b = Vec::new();
    pack(v, &mut b)?;
    Ok(b)
}
pub struct Table {
    binary_mode: bool,
    rows: usize,
    offset: usize,
    h: Sha256,
    blob: Sha256,
}
impl Table {
    pub fn new(payload: bool) -> Self {
        Self {
            binary_mode: payload,
            rows: 0,
            offset: 0,
            h: Sha256::new(),
            blob: Sha256::new(),
        }
    }
    pub fn row(&mut self, row: &V) -> Result<()> {
        ensure!(row.is_object(), "legacy table row must be object");
        let b = crate::writer::json_bytes(&crate::canonical(row))?;
        self.h.update(b);
        self.h.update(b"\n");
        self.rows += 1;
        Ok(())
    }
    pub fn binary(&mut self, key: V, key_col: &str, bytes: &[u8]) -> Result<()> {
        ensure!(self.binary_mode, "binary on text table");
        self.row(&json!({(key_col):key,"payload":[self.offset,bytes.len()]}))?;
        self.blob.update(bytes);
        self.offset += bytes.len();
        Ok(())
    }
    pub fn finish(self) -> V {
        let mut o = json!({"rows":self.rows,"sha256":hex::encode(self.h.finalize())});
        if self.binary_mode {
            o["payload_bytes"] = json!(self.offset);
            o["payload_sha256"] = json!(hex::encode(self.blob.finalize()));
        }
        o
    }
}
pub fn freeze(t: &std::collections::BTreeMap<String, V>) -> Result<String> {
    let required = [
        "dictionary",
        "history_chunks",
        "relational_frontend_index",
        "relational_meta",
        "relational_prices",
        "relational_stores",
        "shop_chunks",
        "uuid_chunks",
    ];
    ensure!(
        t.keys().map(String::as_str).eq(required),
        "incomplete native identity table inventory"
    );
    let mut h = Sha256::new();
    for (k, v) in t {
        h.update(k.as_bytes());
        h.update([0]);
        for n in ["sha256", "payload_sha256"] {
            if let Some(s) = v[n].as_str() {
                let d = hex::decode(s)?;
                ensure!(d.len() == 32, "table digest must be SHA256");
                h.update(d)
            } else {
                ensure!(n != "sha256", "no row hash")
            }
        }
    }
    Ok(hex::encode(h.finalize()))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn msgpack_python_types() -> Result<()> {
        let v = json!([null,true,"你好",{"$bin":"0001ff"},-33,-129,-32769,-2147483649i64,128,256,65536,4294967296u64,1.0]);
        assert_eq!(hex::encode(mp(&v)?),"9dc0c3a6e4bda0e5a5bdc4030001ffd0dfd1ff7fd2ffff7fffd3ffffffff7fffffffcc80cd0100ce00010000cf0000000100000000cb3ff0000000000000");
        Ok(())
    }
    #[test]
    fn reject_partial() {
        assert!(freeze(&Default::default()).is_err());
    }
}
