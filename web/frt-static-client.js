/**
 * FRT Cloudflare Pages Static Geo-Grid Shard Client (Plan 2).
 * Zero Supabase traffic, unlimited Cloudflare Pages CDN bandwidth, < 20ms local search.
 * Drop-in replacement for frt/sql-serving/catalog-client.js.
 */
const DEFAULT_DATA_BASE = "https://discount-data.monsterport.com/";
function dataUrl(rel) {
  const base = ((typeof window !== "undefined" && window.FRT_DATA_BASE) || DEFAULT_DATA_BASE).replace(/\/+$/, "") + "/";
  return new URL(String(rel).replace(/^\/+/, ""), base).href;
}

const collator = new Intl.Collator("zh-Hant-TW", { numeric: true, sensitivity: "base" });
let manifestPromise = null;
const MAX_CELL_CACHE = 24;
const MAX_LINK_CACHE = 12;
const MAX_HIST_CACHE = 8;
const MAX_SCOPE_CACHE = 4;
const MAX_SEARCH_CACHE = 8;
const cellCache = new Map();
const linkCache = new Map();
const histCache = new Map();
const scopeCache = new Map();
const searchCache = new Map();

function lruGet(map, key) {
  if (!map.has(key)) return undefined;
  const val = map.get(key);
  map.delete(key);
  map.set(key, val);
  return val;
}

function lruSet(map, key, val, limit) {
  if (map.has(key)) map.delete(key);
  map.set(key, val);
  while (map.size > limit) {
    map.delete(map.keys().next().value);
  }
  return val;
}

export function resetGeneration() {
  manifestPromise = null;
  cellCache.clear();
  linkCache.clear();
  histCache.clear();
  scopeCache.clear();
  searchCache.clear();
}

function normText(v) {
  return String(v ?? "").normalize("NFKC").toLowerCase().trim();
}

function kmDistance(a, b, c, d) {
  const rad = Math.PI / 180;
  const s1 = Math.sin(((c - a) * rad) / 2);
  const s2 = Math.sin(((d - b) * rad) / 2);
  const v = s1 * s1 + Math.cos(a * rad) * Math.cos(c * rad) * s2 * s2;
  return 12742 * Math.asin(Math.min(1.0, Math.sqrt(v)));
}

async function fetchGzBytes(url) {
  const res = await fetch(url, { signal: AbortSignal.timeout(25000) });
  if (!res.ok) throw Error(`Static shard HTTP ${res.status}: ${url}`);
  const buf = await res.arrayBuffer();
  const bytes = new Uint8Array(buf);
  if (bytes.length >= 2 && bytes[0] === 0x1f && bytes[1] === 0x8b) {
    const decompressed = new Blob([buf]).stream().pipeThrough(new DecompressionStream("gzip"));
    return new Uint8Array(await new Response(decompressed).arrayBuffer());
  }
  return bytes;
}

async function fetchGzJson(url) {
  const bytes = await fetchGzBytes(url);
  return JSON.parse(new TextDecoder().decode(bytes));
}

function bytesToUuid(bytes, offset) {
  let hex = "";
  for (let i = 0; i < 16; i++) hex += bytes[offset + i].toString(16).padStart(2, "0");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function decodeLinkBlock(bytes) {
  if (bytes.length < 5 || bytes[0] !== 0x46 || bytes[1] !== 0x52 || bytes[2] !== 0x54 || bytes[3] !== 0x4c || bytes[4] !== 1) {
    throw Error("Invalid FRTL link block header");
  }
  let pos = 5;
  const readVarint = () => {
    let result = 0, shift = 0;
    while (pos < bytes.length) {
      const b = bytes[pos++];
      result += (b & 0x7f) * (2 ** shift);
      if (!(b & 0x80)) return result;
      shift += 7;
    }
    throw Error("Truncated varint in FRTL link block");
  };
  const uuidCount = readVarint();
  const uuidBase = pos;
  pos += uuidCount * 16;
  const uuidStrs = new Array(uuidCount);
  const getUuid = (idx) => {
    if (idx < 0 || idx >= uuidCount) return null;
    let s = uuidStrs[idx];
    if (s === undefined) {
      s = bytesToUuid(bytes, uuidBase + idx * 16);
      uuidStrs[idx] = s;
    }
    return s;
  };
  const storeCount = readVarint();
  const stores = new Map();
  for (let si = 0; si < storeCount; si++) {
    const sid = readVarint();
    const entryCount = readVarint();
    const entries = new Map();
    let ord0 = 0;
    for (let ei = 0; ei < entryCount; ei++) {
      ord0 += readVarint();
      const secIdx = readVarint();
      const subIdx = readVarint();
      const itemOffset = pos;
      pos += 16;
      entries.set(ord0, [itemOffset, secIdx, subIdx]);
    }
    stores.set(sid, entries);
  }
  return { bytes, getUuid, stores };
}

function lookupBlockLink(block, sid, ord0) {
  const rec = block?.stores?.get(sid)?.get(ord0);
  if (!rec) return null;
  const itemUuid = bytesToUuid(block.bytes, rec[0]);
  const sectionUuid = block.getUuid(rec[1]);
  const subsectionUuid = block.getUuid(rec[2]);
  if (!itemUuid || !sectionUuid || !subsectionUuid) return null;
  return { itemUuid, sectionUuid, subsectionUuid };
}

async function getManifest() {
  if (!manifestPromise) {
    manifestPromise = (async () => {
      const latestRes = await fetch(dataUrl("data/latest.json") + "?t=" + Date.now(), {
        cache: "no-store",
        signal: AbortSignal.timeout(10000),
      });
      if (!latestRes.ok) throw Error("Static catalog latest.json HTTP " + latestRes.status);
      const latest = await latestRes.json();
      if (typeof window !== "undefined") window.analytics?.setGeneration(latest.generation);
      const m = await fetchGzJson(dataUrl(latest.manifest));
      const times = (m.crawl_batches || []).map(x => x[1]).filter(Boolean).sort();
      m._latestTime = times.length ? times[times.length - 1] : "";
      m._baselineTime = times.length ? times[0] : "";
      if (m._latestTime) {
        const latestDate = new Date(m._latestTime.slice(0, 10) + "T00:00:00Z");
        const cutoff = new Date(latestDate.getTime() - 6 * 86400000).toISOString().slice(0, 10);
        const top = m._latestTime.slice(0, 10);
        m._sevenDays = [...new Set(times.map(t => t.slice(0, 10)).filter(d => d >= cutoff && d <= top))].sort();
      } else {
        m._sevenDays = [];
      }
      m._catNorms = (m.categories || []).map(normText);
      m._leafMeta = new Map();
      for (const [ck, info] of Object.entries(m.cells || {})) {
        if (Array.isArray(info?.sub)) {
          for (const leaf of info.sub) m._leafMeta.set(leaf.k, leaf);
        } else if (info) {
          m._leafMeta.set(ck, info);
        }
      }
      return m;
    })().catch(err => {
      manifestPromise = null;
      throw err;
    });
  }
  return manifestPromise;
}

function mergeCellParts(parts) {
  const names = [];
  const descs = [];
  const stores = [];
  const seenStore = new Set();
  const items = {};
  for (const part of parts) {
    const nameOff = names.length;
    const descOff = descs.length;
    if (part.names) for (const n of part.names) names.push(n);
    if (part.descs) for (const d of part.descs) descs.push(d);
    if (part.stores) {
      for (const st of part.stores) {
        if (!seenStore.has(st[0])) {
          seenStore.add(st[0]);
          stores.push(st);
        }
      }
    }
    if (part.items) {
      for (const [sidStr, list] of Object.entries(part.items)) {
        const dest = items[sidStr] || (items[sidStr] = []);
        for (const it of list) {
          if (nameOff || descOff) {
            const copy = it.slice();
            copy[1] += nameOff;
            if (copy[10] >= 0) copy[10] += descOff;
            dest.push(copy);
          } else {
            dest.push(it);
          }
        }
      }
    }
  }
  return { names, descs, stores, items };
}

function loadCell(m, ck) {
  const meta = m._leafMeta?.get(ck) || m.cells?.[ck];
  if (!meta) return Promise.resolve(null);
  const fullKey = m.generation + ":" + ck;
  const cached = lruGet(cellCache, fullKey);
  if (cached) return cached;
  const parts = meta.parts || 1;
  const req = parts > 1
    ? Promise.all(
        Array.from({ length: parts }, (_, i) =>
          fetchGzJson(dataUrl(`data/${m.generation}/cells/${ck}_p${i}.json.gz`))
        )
      ).then(mergeCellParts)
    : fetchGzJson(dataUrl(`data/${m.generation}/cells/${ck}.json.gz`));
  const p = req.then(cell => {
    cell._nameNorms = (cell.names || []).map(normText);
    cell._storeMap = new Map(cell.stores.map(s => [s[0], s]));
    return cell;
  }).catch(e => {
    cellCache.delete(fullKey);
    throw e;
  });
  return lruSet(cellCache, fullKey, p, MAX_CELL_CACHE);
}

function loadLinkBlock(m, blockIdx) {
  const fullKey = `${m.generation}:l:${blockIdx}`;
  const cached = lruGet(linkCache, fullKey);
  if (cached) return cached;
  const pad = String(blockIdx).padStart(3, "0");
  const p = fetchGzBytes(dataUrl(`data/${m.generation}/links/${pad}.bin.gz`))
    .then(decodeLinkBlock)
    .catch(e => {
      linkCache.delete(fullKey);
      throw e;
    });
  return lruSet(linkCache, fullKey, p, MAX_LINK_CACHE);
}

async function loadLinksForStores(m, sids) {
  const blocks = new Map();
  const map = m.store_link_block;
  if (!map) return blocks;
  const needed = new Set();
  for (const sid of sids) {
    const bi = map[String(sid)];
    if (bi != null) needed.add(bi);
  }
  if (!needed.size) return blocks;
  const arr = [...needed];
  const loaded = await Promise.all(arr.map(bi => loadLinkBlock(m, bi).catch(() => null)));
  for (let i = 0; i < arr.length; i++) {
    if (loaded[i]) blocks.set(arr[i], loaded[i]);
  }
  return blocks;
}

function resolveStoreItemLink(m, linkBlocks, sid, ord0, legacyLinkInfo) {
  if (legacyLinkInfo) return legacyLinkInfo;
  const bi = m.store_link_block?.[String(sid)];
  if (bi == null) return null;
  return lookupBlockLink(linkBlocks?.get(bi), sid, ord0);
}

function loadHistBucket(m, bucket) {
  const fullKey = `${m.generation}:h:${bucket}`;
  const cached = lruGet(histCache, fullKey);
  if (cached) return cached;
  const pad = String(bucket).padStart(3, "0");
  const parts = m.hist_parts?.[String(bucket)] || 1;
  const req = parts > 1
    ? Promise.all(
        Array.from({ length: parts }, (_, i) =>
          fetchGzJson(dataUrl(`data/${m.generation}/hist/${pad}_p${i}.json.gz`))
        )
      ).then(chunks => Object.assign({}, ...chunks))
    : fetchGzJson(dataUrl(`data/${m.generation}/hist/${pad}.json.gz`));
  const p = req.catch(e => {
    histCache.delete(fullKey);
    throw e;
  });
  return lruSet(histCache, fullKey, p, MAX_HIST_CACHE);
}

function findContainingTriangle(m, a, b) {
  for (const t of m.delivery_triangles || []) {
    const [i, j, k, x, y, u, v, w, z] = t;
    if (a < Math.min(x, u, w) - 1e-10 || a > Math.max(x, u, w) + 1e-10) continue;
    if (b < Math.min(y, v, z) - 1e-10 || b > Math.max(y, v, z) + 1e-10) continue;
    const c1 = (v - y) * (a - x) - (u - x) * (b - y);
    const c2 = (z - v) * (a - u) - (w - u) * (b - v);
    const c3 = (y - z) * (a - w) - (x - w) * (b - z);
    if ((c1 >= -1e-10 && c2 >= -1e-10 && c3 >= -1e-10) || (c1 <= 1e-10 && c2 <= 1e-10 && c3 <= 1e-10)) {
      return [i, j, k];
    }
  }
  return null;
}

async function resolveScope(m, loc) {
  const a = Number(loc?.latitude), b = Number(loc?.longitude), r = Number(loc?.radiusKm);
  if (!loc?.enabled || !Number.isFinite(a) || !Number.isFinite(b) || !Number.isFinite(r) || r < 0.1 || r > 5) {
    throw Error("invalid_location");
  }
  const scopeKey = `${m.generation}|${a}|${b}|${r}`;
  const cached = lruGet(scopeCache, scopeKey);
  if (cached) return cached;

  const p = (async () => {
    const g = m.grid_deg;
    const dLat = r / 110.0;
    const dLon = r / (111.32 * Math.max(0.1, Math.cos((a * Math.PI) / 180)));
    const latMin = a - dLat, latMax = a + dLat;
    const lonMin = b - dLon, lonMax = b + dLon;
    const rMin = Math.floor(latMin / g), rMax = Math.floor(latMax / g);
    const cMin = Math.floor(lonMin / g), cMax = Math.floor(lonMax / g);

    const cellKeys = new Set();
    for (let ri = rMin; ri <= rMax; ri++) {
      for (let ci = cMin; ci <= cMax; ci++) {
        const ck = `${ri}_${ci}`;
        const info = m.cells[ck];
        if (!info) continue;
        if (Array.isArray(info.sub)) {
          for (const leaf of info.sub) {
            const [lLat0, lLat1, lLon0, lLon1] = leaf.b;
            if (lLat1 >= latMin && lLat0 <= latMax && lLon1 >= lonMin && lLon0 <= lonMax) {
              cellKeys.add(leaf.k);
            }
          }
        } else {
          cellKeys.add(ck);
        }
      }
    }

    // Delivery triangle observed stores
    const observedIds = new Set();
    const tri = findContainingTriangle(m, a, b);
    if (tri) {
      const counts = new Map();
      for (const pid of tri) {
        const pt = m.delivery_points[String(pid)];
        if (!pt) continue;
        for (const sid of pt[2]) counts.set(sid, (counts.get(sid) || 0) + 1);
      }
      for (const [sid, cnt] of counts) {
        if (cnt === 3) {
          observedIds.add(sid);
          const ck = m.store_cell[String(sid)];
          if (ck) cellKeys.add(ck);
        }
      }
    }

    const cells = (await Promise.all([...cellKeys].map(ck => loadCell(m, ck)))).filter(Boolean);
    const scopedStores = [];
    const seen = new Set();
    for (const cell of cells) {
      for (const st of cell.stores) {
        const sid = st[0];
        if (seen.has(sid)) continue;
        const dist = kmDistance(a, b, st[5], st[6]);
        const inRadius = dist <= r;
        if (inRadius || observedIds.has(sid)) {
          seen.add(sid);
          scopedStores.push({ st, cell, outside: !inRadius, dist });
        }
      }
    }
    return { a, b, r, scopeKey, scopedStores };
  })().catch(e => {
    scopeCache.delete(scopeKey);
    throw e;
  });

  return lruSet(scopeCache, scopeKey, p, MAX_SCOPE_CACHE);
}

function tok(m, kind, id) {
  if (id == null || id < 0) return null;
  const arr = m.tokens?.[kind];
  return arr && id < arr.length ? arr[id] : null;
}

function b64ToUuid(b64) {
  if (typeof b64 !== "string" || !b64) return null;
  try {
    const std = b64.replace(/-/g, "+").replace(/_/g, "/");
    const bin = atob(std + "=".repeat((4 - (std.length % 4)) % 4));
    if (bin.length !== 16) return null;
    let hex = "";
    for (let i = 0; i < 16; i++) hex += bin.charCodeAt(i).toString(16).padStart(2, "0");
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  } catch {
    return null;
  }
}

function buildItemOrderUrl(baseUrl, storeUuid, cell, linkInfo) {
  if (!baseUrl || !storeUuid || !linkInfo) return baseUrl || "";
  if (!/^https:\/\/(?:www\.)?ubereats\.com\/(?:[^/]+\/)?store\//i.test(baseUrl) || /[?&]mod=quickView(?:&|$)/i.test(baseUrl)) {
    return baseUrl;
  }
  let itemUuid, sectionUuid, subsectionUuid;
  if (Array.isArray(linkInfo)) {
    if (linkInfo.length < 3 || !Array.isArray(cell?.uuids)) return baseUrl;
    itemUuid = b64ToUuid(linkInfo[0]);
    sectionUuid = cell.uuids[linkInfo[1]];
    subsectionUuid = cell.uuids[linkInfo[2]];
  } else {
    itemUuid = linkInfo.itemUuid;
    sectionUuid = linkInfo.sectionUuid;
    subsectionUuid = linkInfo.subsectionUuid;
  }
  if (!itemUuid || !sectionUuid || !subsectionUuid) return baseUrl;
  const modctx = JSON.stringify({
    storeUuid,
    sectionUuid,
    subsectionUuid,
    itemUuid,
    showSeeDetailsCTA: true,
  });
  const sep = baseUrl.includes("?") ? "&" : "?";
  return `${baseUrl}${sep}mod=quickView&modctx=${encodeURIComponent(modctx)}&ps=1`;
}

function buildProductCard(m, st, cell, it, outside, dist, linkBlocks = null) {
  const [
    ord0, nameIdx, catId, priceId, flags, discPct, savAmt, _verPct, seenId, firstId, descIdx,
    price0, mqPrice, mqEff, eff, qty, mqQty, ptype, mqPtype, uOv, firstTsId, lastTsId,
    bf, evId, ref0, sdRef, sdPct, sdAmt, vdPctRaw, dispOrigCents, npromoId, availId, clabelId,
    smFirst, smLast, smActive, dealInfo, legacyLinkInfo
  ] = it;

  const sid = st[0], suid = st[1];
  const puid = `${sid}:${ord0}`;
  const latest = m._latestTime;
  const ev = tok(m, "ev", evId);
  const native = ev === "VERIFIED_MENU";
  const raw = mqPrice || price0 || 0;
  const verified = native ? (mqEff || 0) : 0;
  const effective = verified > 0 ? verified : raw;
  const storeLast = tok(m, "ts", smLast);
  const last0 = tok(m, "ts", lastTsId);
  const first0 = tok(m, "ts", firstTsId) || "";
  const storeFirst = tok(m, "ts", smFirst) || tok(m, "ts", st[19]) || "";
  const av = (bf >> 6) & 3, so = (bf >> 8) & 3;
  const isAvail = av === 1 ? true : av === 2 ? false : undefined;
  const isSoldOut = so === 1 ? true : so === 2 ? false : undefined;
  const retained = Boolean((flags & 8) && storeLast && storeLast === last0 && last0 < latest);
  const cur = Boolean((retained || (storeLast === latest && last0 === latest)) && smActive === 1 && ((bf >> 1) & 1) === 1 && native);
  const present = Boolean(cur && ((bf >> 2) & 1) === 1 && isSoldOut !== true && isAvail !== false && (price0 || 0) > 0);
  const refprice = sdRef || 0;
  const pct = cur ? (sdPct || 0) : 0;
  const drop0 = Boolean(cur && pct > 0 && refprice > effective);

  let vdPct = vdPctRaw;
  if (vdPct == null) {
    if (!native) vdPct = 0;
    else if (dispOrigCents > 0 && mqEff > 0 && mqEff < dispOrigCents / 100) vdPct = (((dispOrigCents / 100 - mqEff) * 100) / (dispOrigCents / 100));
    else if (price0 > 0 && eff > 0 && eff < price0) vdPct = ((price0 - eff) * 100) / price0;
    else vdPct = 0;
  }

  const desc0 = descIdx === -1 ? null : descIdx === -2 ? "" : (cell.descs[descIdx] ?? "");
  const resolvedLink = resolveStoreItemLink(m, linkBlocks, sid, ord0, legacyLinkInfo);
  const card = {
    product_id: puid, product_uuid: puid, store_id: suid, store_uuid: suid,
    store_name: st[2], product_name: cell.names[nameIdx] || "", category_name: m.categories[catId] || "",
    description: desc0,
    display_original_price: dispOrigCents != null ? dispOrigCents / 100 : null,
    category_uuids: [],
    price: raw > 0 ? raw : (price0 || 0),
    quantity: mqQty || qty || 1,
    promo_type: mqPtype || ptype || "",
    eff_price: verified || null, effective_price: verified || null,
    verified_discount_pct: native ? (vdPct || 0) : 0,
    price_evidence_status: ev,
    order_action_url: buildItemOrderUrl(uOv || st[23], suid, cell, resolvedLink),
    rating_value: st[7], review_count: st[8], locality: st[4], street_address: st[22], city: st[3],
    latitude: st[5], longitude: st[6],
    crawled_time: last0 || storeLast || null, first_seen: first0, listing_started_at: first0,
    store_first_seen: storeFirst,
    original_price: drop0 ? refprice : effective,
    reference_price: ref0 > 0 ? ref0 : null,
    seven_day_reference_price: refprice > 0 ? refprice : null,
    is_new_price_drop: present && ((bf >> 3) & 1) === 1 ? 1 : 0,
    is_verified_delivery_deal: drop0 && present,
    archive_reference_price: 0, archive_discount_pct: 0, archive_savings_amount: 0, archive_evidence_count: 0, archive_is_price_deal: 0,
    current_price: effective, price_direction: "unknown", price_change_amount: 0, price_change_percent: 0,
    is_price_drop: drop0 ? 1 : 0,
    discount_pct: drop0 ? pct : 0,
    savings_amount: drop0 ? (sdAmt || 0) : 0,
    is_price_deal: drop0 && ((bf >> 4) & 1) === 1 ? 1 : 0,
    is_current_price_observation: present, is_current_menu_observation: cur,
    is_menu_catalog_available: true, delivery_available: cur ? present : null,
    status: (bf & 1) === 1 ? "active" : "inactive", is_open: 1,
    distance_km: dist,
    delivery_observed_outside_radius: outside,
    delivery_observation_batch: outside ? m.batch : null,
  };
  if (npromoId >= 0) card.native_promo_type = tok(m, "npromo", npromoId);
  if (availId >= 0) card.availability_state = tok(m, "avail", availId);
  if (clabelId >= 0) card.cart_promo_label = tok(m, "clabel", clabelId);
  if (isAvail !== undefined) card.is_available = isAvail;
  if (isSoldOut !== undefined) card.is_sold_out = isSoldOut;
  if (dealInfo) card.discount_started_at = dealInfo[0];
  return card;
}

function buildDealCard(m, st, cell, it, outside, dist, linkBlocks = null) {
  const dealInfo = it[36];
  if (!dealInfo) return buildProductCard(m, st, cell, it, outside, dist, linkBlocks);
  const [ord0, nameIdx, catId, _priceId, _flags, discPct, savAmt, _verPct, _seenId, firstId] = it;
  const sid = st[0], suid = st[1], puid = `${sid}:${ord0}`;
  const resolvedLink = resolveStoreItemLink(m, linkBlocks, sid, ord0, it[37]);
  return {
    product_id: puid, product_uuid: puid, store_id: suid, store_uuid: suid,
    store_name: st[2], product_name: cell.names[nameIdx] || "", category_name: m.categories[catId] || "",
    city: st[3], locality: st[4], street_address: st[22], latitude: st[5], longitude: st[6],
    original_price: dealInfo[1], current_price: dealInfo[2], price: dealInfo[3],
    order_action_url: buildItemOrderUrl(dealInfo[4] || st[23], suid, cell, resolvedLink), crawled_time: dealInfo[5] || tok(m, "ts", it[21]) || null,
    quantity: dealInfo[6] || 1,
    first_seen: tok(m, "ts", firstId) || "",
    discount_pct: discPct, savings_amount: savAmt,
    discount_started_at: dealInfo[0],
    distance_km: dist,
    delivery_observed_outside_radius: outside,
    delivery_observation_batch: outside ? m.batch : null,
  };
}

export async function scopedOverview(location) {
  const m = await getManifest();
  const { scopedStores } = await resolveScope(m, location);
  let products = 0, currentCount = 0, refCount = 0, promos = 0, newStores = 0, newProducts = 0, deals = 0, maxSavings = 0, remote = 0;
  for (const { st, outside } of scopedStores) {
    products += st[11]; currentCount += st[12]; refCount += st[13]; promos += st[14];
    newStores += st[15]; newProducts += st[16]; deals += st[17];
    if (st[18] > maxSavings) maxSavings = st[18];
    if (outside) remote++;
  }
  const stores = scopedStores.length;
  return {
    meta: {
      ...m.meta,
      application: "Discount Monster",
      latest_batch: m.batch,
      latest_processed_at: m._latestTime,
      baseline_processed_at: m._baselineTime,
      seven_day_verified_dates: m._sevenDays,
      seven_day_history_incomplete: m._sevenDays.length < 7,
      source_counts: { stores, products },
      published_searchable_products: products,
      published_searchable_stores: stores,
      active_products: products,
      current_verified_products: currentCount,
      active_comparable_products: refCount,
      seven_day_reference_products: refCount,
      active_platform_promotions: promos,
      remote_observed_stores: remote,
      delivery_observation_batch: m.batch,
    },
    summary: { stores: newStores, newProducts, promotions: promos, maxSavings, deals },
  };
}

export const frScopedOverview = scopedOverview;
export async function metadata(location) { return (await scopedOverview(location)).meta; }
export async function fastSummary(location) { return (await scopedOverview(location)).summary; }

export async function searchStoresPage(opts = {}) {
  const m = await getManifest();
  const { scopedStores } = await resolveScope(m, opts.location);
  const newOnly = opts.newOnly !== false;
  const city = String(opts.city || "");
  const words = normText(opts.keyword || "").split(/\s+/).filter(Boolean);
  const sortRules = normalizeSortRules(opts.sort, "rating_desc");
  const page = Math.max(1, Number(opts.page) || 1);
  const pageSize = Math.min(50, Math.max(1, Number(opts.pageSize) || 50));

  const filtered = scopedStores.filter(({ st }) => {
    if (newOnly && !(st[15] > 0)) return false;
    if (!st[2]) return false;
    if (city && city !== "全部" && !st[3].includes(city)) return false;
    for (const w of words) if (!st[10].includes(w)) return false;
    return true;
  });

  filtered.sort((A, B) => compareStoreByRules(A.st, B.st, sortRules, m));

  const start = (page - 1) * pageSize;
  const rows = filtered.slice(start, start + pageSize).map(({ st, outside, dist }) => ({
    store_id: st[0], store_uuid: st[1], store_name: st[2], name: st[2],
    city: st[3], locality: st[4], rating_value: st[7], rating: st[7], review_count: st[8],
    total_menu_items: st[21], latitude: st[5], longitude: st[6],
    street_address: st[22], address: st[22], order_action_url: st[23],
    first_seen: tok(m, "ts", st[19]), last_seen: tok(m, "ts", st[20]),
    distance_km: dist, delivery_observed_outside_radius: outside,
    delivery_observation_batch: outside ? m.batch : null,
  }));
  return { total: filtered.length, rows, hasNext: start + pageSize < filtered.length };
}

const TAIWAN_UTC_OFFSET_MS = 8 * 60 * 60 * 1000;

export function parseDealDayKey(raw) {
  const s = String(raw || "").trim();
  if (!s) return null;
  const hasTz = /(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(s);
  if (!hasTz) {
    const m = s.match(/^(\d{4})-(\d{2})-(\d{2})/);
    if (m) return Number(m[1]) * 10000 + Number(m[2]) * 100 + Number(m[3]);
  }
  const ms = Date.parse(s);
  if (!Number.isFinite(ms)) return null;
  const tw = new Date(ms + TAIWAN_UTC_OFFSET_MS);
  return tw.getUTCFullYear() * 10000 + (tw.getUTCMonth() + 1) * 100 + tw.getUTCDate();
}

export function normalizeSortRules(sortInput, fallback) {
  const rawList = [];
  const pushOne = (entry) => {
    if (!entry) return;
    if (typeof entry === "string") {
      for (const part of entry.split(",")) {
        const trimmed = part.trim();
        if (trimmed) rawList.push(trimmed);
      }
      return;
    }
    if (typeof entry === "object" && entry.key) {
      const key = String(entry.key).trim();
      const dir = String(entry.dir || entry.direction || "desc").toLowerCase() === "asc" ? "asc" : "desc";
      if (key) rawList.push(`${key}_${dir}`);
    }
  };
  if (Array.isArray(sortInput)) {
    for (const item of sortInput) pushOne(item);
  } else {
    pushOne(sortInput);
  }
  const seenFields = new Set();
  const rules = [];
  for (const rule of rawList) {
    const field = rule.replace(/_(asc|desc)$/, "");
    if (seenFields.has(field)) continue;
    seenFields.add(field);
    rules.push(rule);
  }
  if (!rules.length && fallback) rules.push(fallback);
  return rules;
}

function cmpNull(a, b, desc) {
  if (a == null && b == null) return 0;
  if (a == null) return 1;
  if (b == null) return -1;
  return desc ? b - a : a - b;
}

export function compareStoreByRules(a, b, rules, m) {
  for (const rule of rules) {
    let d = 0;
    if (rule === "name_asc" || rule === "store_name_asc") d = a[9] - b[9];
    else if (rule === "store_name_desc") d = b[9] - a[9];
    else if (rule === "new_asc" || rule === "new_desc") d = cmpNull(parseTimestampMs(tok(m, "ts", a[19])), parseTimestampMs(tok(m, "ts", b[19])), rule.endsWith("_desc"));
    else if (rule === "items_asc" || rule === "items_desc") d = cmpNull(a[21], b[21], rule.endsWith("_desc"));
    else if (rule === "reviews_asc" || rule === "reviews_desc") d = cmpNull(a[8], b[8], rule.endsWith("_desc"));
    else if (rule === "rating_asc" || rule === "rating_desc") d = cmpNull(a[7], b[7], rule.endsWith("_desc"));
    if (d) return d;
  }
  return (rules.length === 1 && rules[0].startsWith("rating_") ? (b[8] || 0) - (a[8] || 0) : 0) || a[0] - b[0];
}

export function compareProductSortRule(a, b, sort) {
  if (sort === "store_first_asc" || sort === "store_first_desc") return cmpNull(a.storeFirstSort, b.storeFirstSort, sort.endsWith("_desc"));
  if (sort === "menu_price_asc" || sort === "menu_price_desc") return cmpNull(a.menuPrice, b.menuPrice, sort.endsWith("_desc"));
  if (sort === "price_asc") return cmpNull(a.unit, b.unit, false);
  if (sort === "price_desc") return cmpNull(a.unit, b.unit, true);
  if (sort === "discount_asc") return cmpNull(a.discountSort, b.discountSort, false);
  if (sort === "discount_desc") return cmpNull(a.discountSort, b.discountSort, true);
  if (sort === "savings_asc") return cmpNull(a.it[6], b.it[6], false);
  if (sort === "savings_desc") return cmpNull(a.it[6], b.it[6], true);
  if (sort === "new_asc") return cmpNull(a.dateSort, b.dateSort, false);
  if (sort === "new_desc") return cmpNull(a.dateSort, b.dateSort, true);
  if (sort === "discount_started_asc") return cmpNull(a.dealStartedDay, b.dealStartedDay, false);
  if (sort === "discount_started_desc") return cmpNull(a.dealStartedDay, b.dealStartedDay, true);
  if (sort === "rating_asc") return cmpNull(a.st[7] ?? null, b.st[7] ?? null, false);
  if (sort === "rating_desc") return cmpNull(a.st[7] ?? null, b.st[7] ?? null, true);
  if (sort === "promo_first") return ((b.it[4] & 64) - (a.it[4] & 64));
  if (sort === "store_name_asc") return a.st[9] - b.st[9];
  if (sort === "store_name_desc") return b.st[9] - a.st[9];
  if (sort === "name_asc" || sort === "product_name_asc") return collator.compare(a.cell.names[a.it[1]] || "", b.cell.names[b.it[1]] || "");
  if (sort === "product_name_desc") return collator.compare(b.cell.names[b.it[1]] || "", a.cell.names[a.it[1]] || "");
  return 0;
}

export function compareProductByRules(a, b, sortRules) {
  for (const rule of sortRules) {
    const d = compareProductSortRule(a, b, rule);
    if (d !== 0) return d;
  }
  return ((b.st[7] || 0) - (a.st[7] || 0)) || (a.st[0] - b.st[0]) || (a.it[0] - b.it[0]);
}

function parseTimestampMs(raw) {
  if (raw == null || raw === "") return null;
  if (typeof raw === "number") return Number.isFinite(raw) ? (raw < 1e12 ? raw * 1000 : raw) : null;
  const s = String(raw).trim();
  if (/^\d{14}$/.test(s)) {
    const ms = Date.parse(`${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}T${s.slice(8, 10)}:${s.slice(10, 12)}:${s.slice(12, 14)}+08:00`);
    return Number.isFinite(ms) ? ms : null;
  }
  const ms = Date.parse(s);
  return Number.isFinite(ms) ? ms : null;
}

async function runProductSearch(opts = {}) {
  const m = await getManifest();
  const { scopeKey, scopedStores } = await resolveScope(m, opts.location);
  const kind = opts.kind || "global";
  const defaultSort = kind === "discounts" ? "discount_desc" : kind === "newProducts" ? "new_desc" : "price_asc";
  const sortRules = normalizeSortRules(opts.sorts != null ? opts.sorts : opts.sort, defaultSort);
  const hasPromoOnly = sortRules.includes("promo_only");
  const promo = String(opts.promoType || "");
  const city = String(opts.city || "");
  const category = String(opts.category || "");
  const words = normText(opts.keyword || "").split(/\s+/).filter(Boolean);
  const dropOnly = kind === "discounts" || promo === "實質降價30";
  const parsedMinDiscount = opts.minDiscount != null && opts.minDiscount !== "" ? Number(opts.minDiscount) : NaN;
  const minDiscount = Number.isFinite(parsedMinDiscount) ? parsedMinDiscount : 30;
  const minSavings = Number(opts.minSavings) || 0;
  let priceLo = null, priceHi = null;
  const isNewOrGlobal = kind === "global" || kind === "newProducts";
  if (isNewOrGlobal && /^(0-100|100-200|200-500|500-)$/.test(opts.priceRange || "")) {
    const [lo, hi] = opts.priceRange.split("-");
    priceLo = Number(lo) * 100;
    priceHi = hi ? Number(hi) * 100 : null;
  }
  const parsedNewDays = isNewOrGlobal ? Number(opts.newDays) : 0;
  const newDays = Number.isFinite(parsedNewDays) && parsedNewDays > 0 ? parsedNewDays : 0;
  const newPromo = isNewOrGlobal ? String(opts.newPromo || "all") : "all";
  const groupDeals = kind === "discounts" && opts.groupDeals !== false;
  const searchKey = JSON.stringify([
    scopeKey, kind, sortRules, promo, city, category, words, dropOnly,
    minDiscount, minSavings, priceLo, priceHi, newDays, newPromo, groupDeals,
  ]);

  let list = lruGet(searchCache, searchKey);
  if (!list) {
    let firstSeenCutoffMs = null;
    if (newDays > 0) {
      const latestMs = parseTimestampMs(m._latestTime) ?? Date.now();
      firstSeenCutoffMs = latestMs - newDays * 86400000;
    }
    const needDealStarted = sortRules.includes("discount_started_desc") || sortRules.includes("discount_started_asc");
    const candidates = [];
    for (const { st, cell, outside, dist } of scopedStores) {
      if (city && city !== "全部" && !st[3].includes(city)) continue;
      const items = cell.items[String(st[0])];
      if (!items) continue;
      for (const it of items) {
        const flags = it[4];
        if (!(flags & 1)) continue;
        if (dropOnly) {
          if (!(flags & 2) || it[5] < minDiscount || it[6] < minSavings) continue;
        } else if (kind === "newProducts") {
          if (!(flags & 16)) continue;
        } else if (kind === "promos" || (kind === "global" && hasPromoOnly)) {
          if (!(flags & 64)) continue;
        }
        if (newPromo === "yes" && !(flags & 64)) continue;
        if (newPromo === "no" && (flags & 64)) continue;
        if (firstSeenCutoffMs != null) {
          const firstMs = parseTimestampMs(m.times?.[it[9]]);
          if (firstMs == null || firstMs < firstSeenCutoffMs) continue;
        }
        const pr = m.prices[String(it[3])];
        if (!pr) continue;
        if (kind === "promos" && promo) {
          if (promo === "平台優惠" && !(flags & 32)) continue;
          else if (promo === "買一送一" && (!(flags & 32) || !/^買\d+送\d+$/.test(pr[3]))) continue;
          else if (promo === "折" && (!(flags & 32) || pr[3] !== "直接折價")) continue;
          else if (["半價", "加1元", "多入"].includes(promo)) continue;
        }
        const unit = (flags & 128) && pr[1] > 0 ? pr[1] : null;
        if (priceLo != null && (unit == null || unit < priceLo || (priceHi != null && unit >= priceHi))) continue;
        if (category && category !== "全部" && !(m.categories[it[2]] || "").includes(category)) continue;
        if (words.length) {
          const nn = cell._nameNorms[it[1]] || "";
          const cn = m._catNorms[it[2]] || "";
          const sn = st[10] || "";
          let ok = true;
          for (const w of words) {
            if (!nn.includes(w) && !cn.includes(w) && !sn.includes(w)) { ok = false; break; }
          }
          if (!ok) continue;
        }
        const discountSort = dropOnly ? it[5] : Math.max(it[5], (flags & 32) ? it[7] : 0);
        const dateSort = m.times[kind === "newProducts" && !dropOnly ? it[9] : it[8]] ?? null;
        let dealStartedMs = null;
        let dealStartedDay = null;
        if (needDealStarted) {
          const dealStartedStr = it[36]?.[0] || "";
          if (dealStartedStr) {
            const dealStartedParsed = Date.parse(dealStartedStr);
            dealStartedMs = Number.isFinite(dealStartedParsed) ? dealStartedParsed : null;
            dealStartedDay = parseDealDayKey(dealStartedStr);
          }
        }
        const storeFirstSort = kind === "newProducts" ? parseTimestampMs(tok(m, "ts", it[33]) || tok(m, "ts", st[19])) : null;
        const menuPrice = kind === "promos" ? (it[12] || it[11] || null) : null;
        candidates.push({ st, cell, it, outside, dist, unit, discountSort, dateSort, dealStartedMs, dealStartedDay, pr, storeFirstSort, menuPrice });
      }
    }

    // Group deals for discounts tab (applied before countOnly so discountCount matches rendered total)
    list = candidates;
    if (groupDeals) {
      const groups = new Map();
      for (const c of candidates) {
        const name = c.cell.names[c.it[1]] || "";
        const di = c.it[36];
        const key = di
          ? `${name}|${di[1]}|${di[2]}|${di[3]}|${di[6]}|${c.it[5]}|${c.it[6]}`
          : `${c.st[0]}:${c.it[0]}`;
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(c);
      }
      list = [];
      const dealStartRule = sortRules.find(r => r === "discount_started_desc" || r === "discount_started_asc");
      const tieBreak = (a, b) => (b.st[7] || 0) - (a.st[7] || 0) || a.st[0] - b.st[0] || a.it[0] - b.it[0];
      for (const members of groups.values()) {
        if (dealStartRule) {
          const desc = dealStartRule === "discount_started_desc";
          members.sort((a, b) => (
            cmpNull(a.dealStartedDay, b.dealStartedDay, desc)
            || cmpNull(a.dealStartedMs, b.dealStartedMs, desc)
            || compareProductByRules(a, b, sortRules)
          ));
        } else if (sortRules.length > 1) {
          members.sort((a, b) => compareProductByRules(a, b, sortRules));
        } else {
          members.sort(tieBreak);
        }
        const rep = { ...members[0], _members: members.length > 1 ? members : null };
        list.push(rep);
      }
    }

    if (opts.countOnly) return { total: list.length, rows: [], hasNext: false };

    list.sort((a, b) => compareProductByRules(a, b, sortRules));
    lruSet(searchCache, searchKey, list, MAX_SEARCH_CACHE);
  } else if (opts.countOnly) {
    return { total: list.length, rows: [], hasNext: false };
  }

  const page = Math.max(1, Number(opts.page) || 1);
  const pageSize = Math.min(50, Math.max(1, Number(opts.pageSize) || 50));
  const start = (page - 1) * pageSize;
  let pageSlice;
  if (opts.expandGroup && opts.groupKey) {
    const exact = list.find(c => `${c.st[1]}|${c.st[0]}:${c.it[0]}` === opts.groupKey);
    pageSlice = exact ? [exact] : list.slice(start, start + pageSize);
  } else {
    pageSlice = list.slice(start, start + pageSize);
  }
  const neededSids = new Set();
  for (const c of pageSlice) {
    neededSids.add(c.st[0]);
    if (c._members) {
      const limit = opts.expandGroup ? c._members.length : 3;
      for (const x of c._members.slice(0, limit)) neededSids.add(x.st[0]);
    }
  }
  const linkBlocks = await loadLinksForStores(m, neededSids);
  const rows = pageSlice.map((c, idx) => {
    const card = kind === "discounts"
      ? buildDealCard(m, c.st, c.cell, c.it, c.outside, c.dist, linkBlocks)
      : buildProductCard(m, c.st, c.cell, c.it, c.outside, c.dist, linkBlocks);
    if (c._members) {
      const limit = opts.expandGroup ? c._members.length : 3;
      card.group_count = c._members.length;
      card.group_store_names = c._members.map(x => x.st[2]);
      card.group_members = c._members.slice(0, limit).map(x => {
        const mc = buildDealCard(m, x.st, x.cell, x.it, x.outside, x.dist, linkBlocks);
        return {
          store_name: mc.store_name, store_uuid: mc.store_uuid, product_uuid: mc.product_uuid,
          city: mc.city, locality: mc.locality, street_address: mc.street_address,
          order_action_url: mc.order_action_url, discount_started_at: mc.discount_started_at,
          delivery_observed_outside_radius: mc.delivery_observed_outside_radius,
        };
      });
      if (c._members.length > 3 && !opts.expandGroup) {
        card.group_lookup = {
          ...opts,
          page: start + idx + 1,
          pageSize: 1,
          expandGroup: true,
          groupKey: `${c.st[1]}|${c.st[0]}:${c.it[0]}`,
        };
      }
    }
    return card;
  });
  return { total: list.length, rows, hasNext: start + pageSize < list.length };
}

export async function searchProductsPage(opts = {}) {
  const { onCount, shouldCount, isCurrent, ...safe } = opts;
  const checkCurrent = () => {
    if (typeof isCurrent === "function" && !isCurrent()) {
      const err = new Error("Stale product search request");
      err.name = "FRTStaleProductRequest";
      throw err;
    }
  };
  checkCurrent();
  const res = await runProductSearch(safe);
  checkCurrent();
  if (typeof onCount === "function" && (!shouldCount || shouldCount())) onCount(res.total);
  return res;
}

export async function loadSQLProductPage(_invoke, opts = {}) {
  return runProductSearch(opts);
}

export async function expandDiscountGroup(lookup) {
  const res = await runProductSearch({ ...lookup, expandGroup: true });
  return res.rows[0] || null;
}

export async function discountCount(opts = {}) {
  const res = await runProductSearch({ ...opts, kind: "discounts", countOnly: true });
  return res.total;
}

export async function packedCurrentProduct(storeUuid, productUuid) {
  const m = await getManifest();
  const match = String(productUuid || "").match(/^(\d+):(\d+)$/);
  const sid = match ? Number(match[1]) : m.store_uuid_to_id[String(storeUuid).toLowerCase()];
  if (!sid) return null;
  const ck = m.store_cell[String(sid)];
  if (!ck) return null;
  const [cell, linkBlocks] = await Promise.all([loadCell(m, ck), loadLinksForStores(m, [sid])]);
  const st = cell?._storeMap?.get(sid);
  const items = cell?.items?.[String(sid)];
  if (!st || !items) return null;
  const ord0 = match ? Number(match[2]) : -1;
  const it = items.find(x => x[0] === ord0);
  if (!it) return null;
  return buildProductCard(m, st, cell, it, false, null, linkBlocks);
}

export async function packedHistory(storeUuid, productUuid) {
  const m = await getManifest();
  const match = String(productUuid || "").match(/^(\d+):(\d+)$/);
  if (!match) return [];
  const sid = Number(match[1]), ord0 = Number(match[2]);
  const bucket = await loadHistBucket(m, sid % m.hist_buckets);
  const variants = bucket?.[String(sid)]?.[String(ord0)];
  if (!variants) return [];
  const events = [];
  for (const [maskHex, menu, kind0, buy0, free0, received, payable] of variants) {
    const stateObj = {
      price: menu / 100,
      quantity: received,
      promo_type: kind0 === 0 ? "無" : kind0 === 1 ? `買${buy0}送${free0}` : "直接折價",
      effective_price: payable / (100 * received),
      price_evidence_status: "VERIFIED_MENU",
      menu_quote_valid: true,
      price_valid: false,
      delivery_available: false,
    };
    const stateStr = JSON.stringify(stateObj);
    const nBytes = maskHex.length / 2;
    for (let bi = 0; bi < nBytes; bi++) {
      const byteVal = parseInt(maskHex.slice(bi * 2, bi * 2 + 2), 16);
      if (!byteVal) continue;
      for (let bit = 0; bit < 8; bit++) {
        if (!(byteVal & (1 << bit))) continue;
        const obs = m.batch_keys[bi * 8 + bit];
        if (obs && obs[1]) {
          events.push({ event_time: obs[1], event_type: "MENU_QUOTE", new_state: stateStr, parsed_state: stateObj });
        }
      }
    }
  }
  events.sort((a, b) => (a.event_time < b.event_time ? -1 : a.event_time > b.event_time ? 1 : 0));
  return events;
}

export async function checkLatestGeneration() {
  if (!manifestPromise) return false;
  try {
    const current = await manifestPromise;
    const res = await fetch(dataUrl("data/latest.json") + "?t=" + Date.now(), {
      cache: "no-store",
      signal: AbortSignal.timeout(5000),
    });
    if (!res.ok) return false;
    const latest = await res.json();
    const nextGen = latest?.generation || latest?.manifest;
    const curGen = latest?.generation ? current?.generation : current?.manifest;
    return Boolean(nextGen && curGen && nextGen !== curGen);
  } catch {
    return false;
  }
}

export function __getCacheStats() {
  return {
    cells: cellCache.size,
    links: linkCache.size,
    hist: histCache.size,
    scopes: scopeCache.size,
    searches: searchCache.size,
  };
}

