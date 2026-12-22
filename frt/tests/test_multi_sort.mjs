import assert from 'node:assert/strict';
import {
  parseDealDayKey,
  normalizeSortRules,
  compareProductByRules,
} from '../cf-static/static-catalog-client.js';

// 1. Day-level Taiwan date parsing across formats
assert.equal(parseDealDayKey(''), null);
assert.equal(parseDealDayKey(null), null);
assert.equal(parseDealDayKey('2026-12-21'), 20261221);
assert.equal(parseDealDayKey('2026-12-21 08:15:30'), 20261221);
assert.equal(parseDealDayKey('2026-12-21 23:59:59'), 20261221);
assert.equal(parseDealDayKey('2026-12-21T00:05:00+08:00'), 20261221);
assert.equal(parseDealDayKey('2026-12-20T16:05:00Z'), 20261221); // 00:05 Taiwan next day
assert.equal(parseDealDayKey('2026-12-21T15:59:59Z'), 20261221); // 23:59 Taiwan same day
assert.equal(parseDealDayKey('2026-12-21T16:00:00Z'), 20261222); // 00:00 Taiwan next day

// 2. Sort rule normalization (single string, comma string, array, object, dedupe, fallback)
assert.deepEqual(normalizeSortRules('discount_desc', 'price_asc'), ['discount_desc']);
assert.deepEqual(normalizeSortRules('discount_started_desc, discount_desc', 'price_asc'), [
  'discount_started_desc',
  'discount_desc',
]);
assert.deepEqual(
  normalizeSortRules(
    [
      { key: 'discount_started', dir: 'desc' },
      { key: 'discount', dir: 'desc' },
      { key: 'discount', dir: 'asc' }, // duplicate field ignored
    ],
    'price_asc'
  ),
  ['discount_started_desc', 'discount_desc']
);
assert.deepEqual(normalizeSortRules('', 'discount_desc'), ['discount_desc']);
assert.deepEqual(normalizeSortRules([], 'discount_desc'), ['discount_desc']);

// 3. Multi-column sort: same day (different timestamps) falls through to 2nd rule (discount_desc)
const makeItem = ({ id, sid = 1, dayStr, discount, savings = 10, price = 100, rating = 4.5 }) => ({
  st: [sid, 0, 'Store', '', 0, 0, 0, rating, 0, sid],
  cell: { names: ['Item'] },
  it: [id, 0, 0, 0, 1, discount, savings],
  unit: price,
  discountSort: discount,
  dateSort: 0,
  dealStartedDay: parseDealDayKey(dayStr),
});

const items = [
  makeItem({ id: 1, dayStr: '2026-12-21T09:30:00+08:00', discount: 35, savings: 30 }),
  makeItem({ id: 2, dayStr: '2026-12-21T08:05:00+08:00', discount: 60, savings: 50 }),
  makeItem({ id: 3, dayStr: '2026-12-20T22:00:00+08:00', discount: 80, savings: 120 }),
  makeItem({ id: 4, dayStr: '2026-12-21T14:00:00+08:00', discount: 60, savings: 90 }),
  makeItem({ id: 5, dayStr: '', discount: 90, savings: 200 }),
];

const rules = normalizeSortRules(['discount_started_desc', 'discount_desc', 'savings_desc'], 'discount_desc');
const sorted = [...items].sort((a, b) => compareProductByRules(a, b, rules));

// Expected order:
// 12/21 with 60% off & $90 savings (id 4)
// 12/21 with 60% off & $50 savings (id 2)
// 12/21 with 35% off (id 1)
// 12/20 with 80% off (id 3)
// null date always last (id 5)
assert.deepEqual(sorted.map((x) => x.it[0]), [4, 2, 1, 3, 5]);

// Reversing primary to asc puts 12/20 first, then 12/21 sorted by discount_desc, null still last
const rulesAsc = normalizeSortRules('discount_started_asc,discount_desc', 'discount_desc');
const sortedAsc = [...items].sort((a, b) => compareProductByRules(a, b, rulesAsc));
assert.deepEqual(sortedAsc.map((x) => x.it[0]), [3, 2, 4, 1, 5]);

console.log('Multi-sort data layer PASS');
