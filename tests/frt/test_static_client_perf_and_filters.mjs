import assert from 'node:assert/strict';
import {
  resetGeneration,
  loadSQLProductPage,
  searchProductsPage,
  searchStoresPage,
  expandDiscountGroup,
  packedHistory,
  __getCacheStats,
} from '../../web/frt-static-client.js';

const NOW_ISO = '2026-12-21T12:00:00+08:00';
const NOW_MS = Date.parse(NOW_ISO);
const DAY_MS = 86400000;

// Build a minimal in-memory manifest + cell + hist fixture served via mocked global fetch
const makeItem = (ord0, nameIdx, flags, firstTimeIdx, dealStarted = null) => [
  ord0, nameIdx, 0, 0, flags, 50, 60, 0, 0, firstTimeIdx, -1,
  120, 120, 60, 60, 1, 1, '', '', '', 0, 0,
  3, 0, 120, 120, 50, 60, 50, null, -1, -1, -1,
  0, 0, 1,
  dealStarted ? [dealStarted, 120, 60, 120, '', NOW_ISO, 1] : null,
  null,
];

const cells = {};
const cellPayloads = {};
const oldPromo = makeItem(3, 2, 1 | 2 | 16 | 64 | 128, 2);
oldPromo[5] = 70;

// Primary cell containing 4 stores (for grouped deals > 3 members) and items with varied age/promo
const mainCellKey = '625_3039';
cells[mainCellKey] = { parts: 1 };
cellPayloads[`data/gen1/cells/${mainCellKey}.json.gz`] = {
  names: ['Fresh Promo', 'Fresh Plain', 'Old Promo', 'Grouped Deal'],
  descs: [],
  stores: [
    [1, 'suid-1', 'Store 1', '台北市', '大安區', 25.033, 121.565, 4.8, 100, 1, 'store 1', 4, 4, 4, 2, 1, 2, 1, 60, 0, 0, 10, 'Addr 1', 'https://www.ubereats.com/tw/store/s1'],
    [2, 'suid-2', 'Store 2', '台北市', '大安區', 25.0331, 121.5651, 4.7, 80, 2, 'store 2', 1, 1, 1, 1, 0, 0, 1, 60, 0, 0, 10, 'Addr 2', 'https://www.ubereats.com/tw/store/s2'],
    [3, 'suid-3', 'Store 3', '台北市', '大安區', 25.0332, 121.5652, 4.6, 60, 3, 'store 3', 1, 1, 1, 1, 0, 0, 1, 60, 0, 0, 10, 'Addr 3', 'https://www.ubereats.com/tw/store/s3'],
    [4, 'suid-4', 'Store 4', '台北市', '大安區', 25.0333, 121.5653, 4.5, 40, 4, 'store 4', 1, 1, 1, 1, 0, 0, 1, 60, 0, 0, 10, 'Addr 4', 'https://www.ubereats.com/tw/store/s4'],
  ],
  items: {
    '1': [
      // ord 1: new + promo, 12 hours old (within 1 day)
      makeItem(1, 0, 1 | 16 | 32 | 64 | 128, 0),
      // ord 2: new + no promo, 2 days old (within 3 days, outside 1 day)
      makeItem(2, 1, 1 | 16 | 128, 1),
      // ord 3: new + promo, 5 days old (within 7 days, outside 3 days)
      oldPromo,
      // ord 4: grouped discount item across 4 stores
      makeItem(4, 3, 1 | 2 | 64 | 128, 0, '2026-12-21T08:00:00+08:00'),
    ],
    '2': [makeItem(1, 3, 1 | 2 | 64 | 128, 0, '2026-12-21T09:00:00+08:00')],
    '3': [makeItem(1, 3, 1 | 2 | 64 | 128, 0, '2026-12-21T10:00:00+08:00')],
    '4': [makeItem(1, 3, 1 | 2 | 64 | 128, 0, '2026-12-21T11:00:00+08:00')],
  },
};

// Extra 30 cells to verify LRU eviction limit (MAX_CELL_CACHE = 24)
for (let i = 0; i < 30; i++) {
  const lat = 22.0 + i * 0.05;
  const lon = 120.5;
  const ck = `${Math.floor(lat / 0.04)}_${Math.floor(lon / 0.04)}`;
  cells[ck] = { parts: 1 };
  cellPayloads[`data/gen1/cells/${ck}.json.gz`] = {
    names: [`Item ${i}`],
    descs: [],
    stores: [[100 + i, `suid-${100 + i}`, `Extra ${i}`, '高雄市', '前鎮區', lat, lon, 4.5, 10, 100 + i, `extra ${i}`, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 1, 'Addr', 'https://www.ubereats.com/tw/store/x']],
    items: { [String(100 + i)]: [makeItem(1, 0, 1 | 128, 0)] },
  };
}

const manifest = {
  generation: 'gen1',
  batch: '20261221120000',
  grid_deg: 0.04,
  hist_buckets: 1,
  crawl_batches: [['b1', NOW_ISO]],
  batch_keys: [['b1', NOW_ISO]],
  categories: ['便當'],
  tokens: { ev: ['VERIFIED_MENU'], ts: [NOW_ISO], npromo: [], avail: [], clabel: [] },
  prices: { '0': [12000, 6000, 1, ''] },
  times: [NOW_MS - 0.5 * DAY_MS, NOW_MS - 2 * DAY_MS, NOW_MS - 5 * DAY_MS],
  cells,
  delivery_triangles: [],
  delivery_points: {},
  store_cell: { '1': mainCellKey },
  store_link_block: {},
  meta: {},
};

const histPayload = {
  '1': {
    '1': [['01', 12000, 2, 0, 0, 1, 6000]],
  },
};

const fetchCounts = new Map();
globalThis.window = { FRT_DATA_BASE: 'https://data.example.test/' };
globalThis.fetch = async (url) => {
  const path = new URL(url).pathname.replace(/^\/+/, '');
  fetchCounts.set(path, (fetchCounts.get(path) || 0) + 1);
  let body = null;
  if (path === 'data/latest.json') body = { generation: 'gen1', manifest: 'data/gen1/manifest.json.gz' };
  else if (path === 'data/gen1/manifest.json.gz') body = manifest;
  else if (path === 'data/gen1/hist/000.json.gz') body = histPayload;
  else if (cellPayloads[path]) body = cellPayloads[path];
  if (!body) return new Response('Not found', { status: 404 });
  const encoded = new TextEncoder().encode(JSON.stringify(body));
  return new Response(encoded, { status: 200 });
};

resetGeneration();
const loc = { enabled: true, latitude: 25.033, longitude: 121.565, radiusKm: 1 };

// 1. newDays filter works on newProducts
const d1 = await searchProductsPage({ kind: 'newProducts', location: loc, newDays: 1, newPromo: 'all' });
assert.deepEqual(d1.rows.map(r => r.product_name), ['Fresh Promo']);

const d3 = await searchProductsPage({ kind: 'newProducts', location: loc, newDays: 3, newPromo: 'all' });
assert.deepEqual(d3.rows.map(r => r.product_name).sort(), ['Fresh Plain', 'Fresh Promo']);

const d7 = await searchProductsPage({ kind: 'newProducts', location: loc, newDays: 7, newPromo: 'all' });
assert.equal(d7.total, 3);

// 2. newPromo filter works on newProducts and global
const promoYes = await searchProductsPage({ kind: 'newProducts', location: loc, newDays: 7, newPromo: 'yes' });
assert.deepEqual(promoYes.rows.map(r => r.product_name).sort(), ['Fresh Promo', 'Old Promo']);

const promoNo = await searchProductsPage({ kind: 'newProducts', location: loc, newDays: 7, newPromo: 'no' });
assert.deepEqual(promoNo.rows.map(r => r.product_name), ['Fresh Plain']);

const globalNoPromo = await searchProductsPage({ kind: 'global', location: loc, newDays: 0, newPromo: 'no' });
assert.deepEqual(globalNoPromo.rows.map(r => r.product_name), ['Fresh Plain']);

// New multi-column sorting must operate on the complete filtered result before pagination.
const stores1 = await searchStoresPage({ location: loc, newOnly: false, sort: 'items_desc,reviews_asc', pageSize: 2 });
const stores2 = await searchStoresPage({ location: loc, newOnly: false, sort: 'items_desc,reviews_asc', pageSize: 2, page: 2 });
assert.deepEqual([...stores1.rows, ...stores2.rows].map(r=>r.store_name), ['Store 4','Store 3','Store 2','Store 1']);
const storesRev = await searchStoresPage({ location: loc, newOnly: false, sort: 'items_desc,reviews_desc' });
assert.deepEqual(storesRev.rows.map(r=>r.store_name), ['Store 1','Store 2','Store 3','Store 4']);
const newSorted = await searchProductsPage({kind:'newProducts',location:loc,sort:'price_asc,new_asc'});
assert.deepEqual(newSorted.rows.map(r=>r.product_name), ['Old Promo','Fresh Plain','Fresh Promo']);
const promoSorted = await searchProductsPage({kind:'promos',location:loc,sort:'price_asc,store_name_desc'});
assert.ok(promoSorted.rows.length>1);
assert.deepEqual(promoSorted.rows.map(r=>r.store_name), [...promoSorted.rows.map(r=>r.store_name)].sort().reverse());

// 3. Pagination hits searchCache and expandDiscountGroup resolves all 4 members via groupKey
const discOptions = { kind: 'discounts', location: loc, sort: 'discount_desc', pageSize: 1 };
const discPage1 = await loadSQLProductPage(null, { ...discOptions, page: 1 });
assert.equal(discPage1.total, 2);
assert.equal(discPage1.rows[0].product_name, 'Old Promo');
assert.equal(discPage1.rows[0].group_lookup, undefined);

const discPage2 = await loadSQLProductPage(null, { ...discOptions, page: 2 });
const group = discPage2.rows[0];
assert.equal(group.group_count, 4);
assert.equal(group.group_members.length, 3);
assert.equal(group.group_lookup.page, 2);
assert.equal(group.group_lookup.pageSize, 1);
assert.ok(group.group_lookup.groupKey);

const expanded = await expandDiscountGroup(group.group_lookup);
assert.equal(expanded.product_name, 'Grouped Deal');
assert.deepEqual(expanded.group_members.map(member => member.store_name), ['Store 1', 'Store 2', 'Store 3', 'Store 4']);
const global = await loadSQLProductPage(null, { kind: 'global', location: loc, keyword: 'Grouped Deal' });
assert.equal(global.total, 4);
assert.ok(global.rows.every(row => row.group_lookup === undefined));
assert.equal(fetchCounts.get(`data/gen1/cells/${mainCellKey}.json.gz`), 1, 'main cell should be fetched only once');

// 4. packedHistory attaches parsed_state to avoid double JSON.parse
const events = await packedHistory('suid-1', '1:1');
assert.equal(events.length, 1);
assert.equal(events[0].parsed_state.effective_price, 60);
assert.equal(events[0].parsed_state.price_evidence_status, 'VERIFIED_MENU');

// 5. LRU eviction bounds cellCache to <= 24
for (let i = 0; i < 30; i++) {
  await searchProductsPage({
    kind: 'global',
    location: { enabled: true, latitude: 22.0 + i * 0.05, longitude: 120.5, radiusKm: 0.5 },
  });
}
const stats = __getCacheStats();
assert.ok(stats.cells <= 24, `expected cellCache <= 24, got ${stats.cells}`);
assert.ok(stats.scopes <= 4, `expected scopeCache <= 4, got ${stats.scopes}`);
assert.ok(stats.searches <= 8, `expected searchCache <= 8, got ${stats.searches}`);

console.log('Static client filters, caching, groupKey expansion & LRU PASS', stats);
