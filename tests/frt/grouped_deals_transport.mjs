// FRT grouped deal transport: only the discounts tab opts in; lazy expansion
// addresses the exact group in the globally sorted result, not the visible page.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
globalThis.window=new EventTarget();
const source=await readFile(new URL('../../frt/sql-serving/catalog-client.js',import.meta.url),'utf8');
const {loadSQLProductPage}=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
let seen;
const invoke=async(method,opts)=>{assert.equal(method,'searchProductsPage');seen=opts;return {total:22,rows:[{group_count:5},{group_count:2}]}};
const page=await loadSQLProductPage(invoke,{kind:'discounts',page:3,pageSize:10,sort:'discount_desc'});
assert.equal(seen.groupDeals,true);
assert.equal(page.rows[0].group_lookup.page,21);
assert.equal(page.rows[0].group_lookup.pageSize,1);
assert.equal(page.rows[0].group_lookup.expandGroup,true);
assert.equal(page.rows[1].group_lookup,undefined);
await loadSQLProductPage(invoke,{kind:'global',page:3,pageSize:10});
assert.equal(seen.groupDeals,undefined);
console.log('Grouped discount transport PASS');
