#!/usr/bin/env node
// Pure local Node 22 helper for DB16: computes FRT delivery triangles,
// zh-TW stroke-order store name ranks, normalized search text, and parsed timestamps.
// Zero upstream git fetch, zero npm install, zero V10 block decoding.
import fs from 'node:fs';
import { loadFRTSeed, validatedFRTTriangles, normalizeFRTPoints } from '../sql-serving/seed_mesh.mjs';

const [inputPath, outputPath] = process.argv.slice(2);
if (!inputPath || !outputPath) {
  throw Error('Usage: node frt/cf-static/geo_rank.mjs <input.json> <output.json>');
}

const data = JSON.parse(fs.readFileSync(inputPath, 'utf8'));
const { regions: seedRegions } = loadFRTSeed();

// Exact great-circle formula matching seed_mesh.mjs and upstream v10Primitives.distance
function distanceKm(a, b, c, d) {
  if (![a, b, c, d].every(Number.isFinite)) return Infinity;
  const r = Math.PI / 180;
  const lat = (c - a) * r;
  const lon = (d - b) * r;
  return 12742 * Math.asin(Math.min(1, Math.sqrt(Math.sin(lat / 2) ** 2 + Math.cos(a * r) * Math.cos(c * r) * Math.sin(lon / 2) ** 2)));
}

// Exact text normalization matching upstream v10Primitives.norm
function norm(value) {
  return String(value ?? '').normalize('NFKC').toLowerCase().replace(/\s+/g, ' ').trim();
}

// Exact ISO timestamp parser matching upstream v10Primitives.observedTime
function observedTime(value) {
  if (!value) return null;
  const t = Date.parse(String(value));
  return Number.isFinite(t) ? t / 1000 : null;
}

const collator = new Intl.Collator('zh-TW-u-co-stroke', { numeric: true, sensitivity: 'base' });
function computeRanks(values) {
  const sorted = [...new Set(['', ...values.map((v) => String(v ?? ''))])].sort(collator.compare);
  const map = new Map();
  let rank = 0;
  let prev = null;
  for (const v of sorted) {
    if (prev !== null && collator.compare(prev, v) !== 0) rank++;
    map.set(v, rank);
    prev = v;
  }
  if (map.get('') !== 0) throw Error('Missing text rank contract');
  return map;
}

// Validate & project delivery points + triangles
const normalizedPoints = normalizeFRTPoints(data.delivery_points, seedRegions);
const triangles = validatedFRTTriangles(normalizedPoints, seedRegions, distanceKm);
console.log('FRT_DELIVERY_TRIANGLES', triangles.length);

// Compute zh-TW stroke-order name_rank & search_norm for all stores
const storeRanks = computeRanks(data.stores.map((s) => s[1]));
const storeSearch = {};
for (const [sid, name, locality, address] of data.stores) {
  storeSearch[sid] = [
    storeRanks.get(String(name ?? '')),
    norm([name, locality, address].join(' ')),
  ];
}

const times = data.timestamps.map((t) => observedTime(t));

fs.writeFileSync(
  outputPath,
  JSON.stringify({
    points: normalizedPoints,
    triangles,
    store_search: storeSearch,
    times,
  }),
);
