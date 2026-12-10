import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
const endpoint='https://test.supabase.co/rest/v1/rpc/frt_catalog_read_rpc';
const a='20261203063000_aaaaaaaaaaaaaaaa',b='20261203183000_bbbbbbbbbbbbbbbb';
globalThis.window=new EventTarget();
window.UBER_RADAR_CONFIG={FRT_SQL_ENABLED:true,FRT_SQL_ENDPOINT:endpoint};
let active=a,versionCalls=0,events=[],block=null;
window.addEventListener('frt-catalog-generation-changed',e=>events.push(e.detail));
globalThis.fetch=async(_url,opts)=>{
 const q=JSON.parse(opts.body);
 if(q.method==='version'){
  versionCalls++;
  return new Response(JSON.stringify({generation:active,batch:active.slice(0,14),data:{reader_format:'native-indexed-v2',sha256:active.slice(15).repeat(4)}}));
 }
 if(q.generation!==active)return new Response(JSON.stringify({error:'catalog_version_changed',generation:active}));
 if(block){const waiting=block;block=null;await waiting;}
 return new Response(JSON.stringify({generation:q.generation,data:{total:0,rows:[]}}));
};
const source=await readFile(new URL('../sql-serving/catalog-client.js',import.meta.url),'utf8');
const client=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
await client.scopedOverview({});assert.equal(versionCalls,1);
active=b;
await assert.rejects(client.scopedOverview({}),/資料版本已更新/);
assert.deepEqual(events,[b]);
client.resetGeneration();
await client.scopedOverview({});assert.equal(versionCalls,2);assert.equal(window.__FRT_SQL_RELEASE__.generation,b);
let release;
block=new Promise(r=>release=r);
const pending=client.scopedOverview({});
await new Promise(r=>setImmediate(r));
client.resetGeneration();release();
await assert.rejects(pending,/Obsolete SQL request/);
await client.scopedOverview({});assert.equal(versionCalls,3);
console.log('FRT SQL generation regression PASS');

// Both replicas may have valid local generations, but only the route can choose.
const routeURL='https://db1.supabase.co/rest/v1/rpc/frt_catalog_route_rpc';
const projects=Object.fromEntries(['db1','db2'].map(ref=>[ref,{read_endpoint:'https://'+ref+'.supabase.co/rest/v1/rpc/frt_catalog_read_rpc',publishable_key:'public-'+ref}]));
window.UBER_RADAR_CONFIG.FRT_SQL_ROTATION={enabled:true,route_endpoint:routeURL,projects};
let currentRef='db1',currentGen=a,requests=[];
globalThis.fetch=async(url,opts)=>{
 const path=String(url),q=JSON.parse(opts.body);requests.push(path);
 if(path===routeURL)return new Response(JSON.stringify({mode:'dual-v1',project_ref:currentRef,batch:currentGen.slice(0,14),generation:currentGen,sha256:currentGen.slice(15).repeat(4),reader_format:'native-indexed-v2'}));
 const ref=new URL(path).hostname.split('.')[0];
 assert.equal(opts.headers.apikey,'public-'+ref);
 if(ref!==currentRef)return new Response(JSON.stringify({error:'catalog_not_ready'}));
 if(q.method==='version')return new Response(JSON.stringify({generation:currentGen,batch:currentGen.slice(0,14),data:{sha256:currentGen.slice(15).repeat(4),reader_format:'native-indexed-v2'}}));
 return new Response(JSON.stringify({generation:currentGen,data:{total:0,rows:[]}}));
};
client.resetGeneration();await client.scopedOverview({});assert.equal(window.__FRT_SQL_RELEASE__.project_ref,'db1');
currentRef='db2';currentGen=b;
await assert.rejects(client.scopedOverview({}),/catalog_not_ready/);
assert.equal(events.at(-1),b);
client.resetGeneration();await client.scopedOverview({});assert.equal(window.__FRT_SQL_RELEASE__.project_ref,'db2');
assert.equal(window.__FRT_SQL_RELEASE__.generation,b);
assert.equal(requests.at(-1),projects.db2.read_endpoint);
console.log('FRT dual catalog routing regression PASS');
const normalRouteFetch=globalThis.fetch;
currentRef='db1';currentGen=a;let raced=false;
globalThis.fetch=async(url,opts)=>{
 if(String(url)===projects.db1.read_endpoint&&JSON.parse(opts.body).method==='version'&&!raced){
  raced=true;currentRef='db2';currentGen=b;
  return new Response(JSON.stringify({error:'catalog_not_ready'}));
 }
 return normalRouteFetch(url,opts);
};
client.resetGeneration();await client.scopedOverview({});
assert.equal(window.__FRT_SQL_RELEASE__.generation,b);assert.equal(raced,true);
globalThis.fetch=normalRouteFetch;

// A failed route service may read only the last verified, still available replica.
const healthyFetch=globalThis.fetch;
globalThis.fetch=async(url,opts)=>{
 if(String(url)===routeURL)throw Error("route service unavailable");
 return healthyFetch(url,opts);
};
client.resetGeneration();await client.scopedOverview({});
assert.equal(window.__FRT_SQL_RELEASE__.project_ref,'db2');
assert.equal(window.__FRT_SQL_RELEASE__.route_recovery,true);
currentGen=a;client.resetGeneration();
await assert.rejects(client.scopedOverview({}),/route service unavailable/);
currentGen=b;globalThis.fetch=healthyFetch;client.resetGeneration();
await client.scopedOverview({});
const newer='20261204183000_cccccccccccccccc';
currentGen=newer;window.location={href:'https://example.test/FoodRadar-TW/'};
globalThis.fetch=async(url,opts)=>{
 if(String(url)===routeURL)throw Error('route service unavailable');
 if(String(url)==='https://example.test/FoodRadar-TW/version.json')return new Response(JSON.stringify({storage:'supabase-sql',rotation_reader:'dual-v1',generation:newer,batch:newer.slice(0,14),db_sha256:newer.slice(15).repeat(4),project_ref:'db2'}));
 return healthyFetch(url,opts);
};
client.resetGeneration();await client.scopedOverview({});
assert.equal(window.__FRT_SQL_RELEASE__.generation,newer);
assert.equal(window.__FRT_SQL_RELEASE__.route_recovery,true);
const freshClient=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64')+'#fresh');
await freshClient.scopedOverview({});
assert.equal(window.__FRT_SQL_RELEASE__.generation,newer);
// The production site's static receipt may be older than the main deployment.
window.location={href:'https://discount.monsterport.com/'};
globalThis.fetch=async(url,opts)=>{
 if(String(url)===routeURL)throw Error('route unavailable');
 if(String(url)==='https://discount.monsterport.com/version.json')return new Response(JSON.stringify({storage:'supabase-sql',rotation_reader:'dual-v1',generation:b,batch:b.slice(0,14),db_sha256:b.slice(15).repeat(4),project_ref:'db2'}));
 if(String(url)==='https://fafagoback.github.io/FoodRadar-TW/version.json')return new Response(JSON.stringify({storage:'supabase-sql',rotation_reader:'dual-v1',generation:newer,batch:newer.slice(0,14),db_sha256:newer.slice(15).repeat(4),project_ref:'db2'}));
 return healthyFetch(url,opts);
};
const productionClient=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64')+'#production');
await productionClient.scopedOverview({});
assert.equal(window.__FRT_SQL_RELEASE__.generation,newer);
currentGen=b;globalThis.fetch=healthyFetch;client.resetGeneration();await client.scopedOverview({});

// Synthetic browser transport. Never use a real catalog endpoint.
const seen=[],running=new Map(),counts=[];
let activePanel='global',latestIntent=0,together=0,maxTogether=0;
globalThis.fetch=async(url,opts)=>{
 const q=JSON.parse(opts.body);
 if(String(url)===routeURL)return new Response(JSON.stringify({mode:'dual-v1',project_ref:'db2',batch:currentGen.slice(0,14),generation:currentGen,sha256:currentGen.slice(15).repeat(4),reader_format:'native-indexed-v2'}));
 if(q.method==='version')return new Response(JSON.stringify({generation:currentGen,batch:currentGen.slice(0,14),data:{sha256:currentGen.slice(15).repeat(4),reader_format:'native-indexed-v2'}}));
 if(q.method==='packedHistory')return new Response(JSON.stringify({generation:q.generation,data:{history:[]}}));
 assert.equal(q.method,'searchProductsPage');
 const {keyword,isCurrent,shouldCount,onCount}=q.args[0];
 assert.equal(isCurrent,undefined);assert.equal(shouldCount,undefined);assert.equal(onCount,undefined);
 seen.push({keyword,generation:q.generation,kind:q.args[0].kind,page:q.args[0].page});
 maxTogether=Math.max(maxTogether,++together);
 try{
  return await new Promise((resolve,reject)=>{
    running.set(keyword,(failure=false)=>{
      running.delete(keyword);
      if(failure)reject(new DOMException('test fetch timeout','TimeoutError'));
      else resolve(new Response(JSON.stringify({generation:q.generation,data:{total:q.args[0].page,rows:[{keyword}]}})));
    });
  });
 }finally{together--;}
};
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(pred){
 for(let i=0;i<100;i++){if(pred())return;await wait(10);}
 assert.ok(pred(),'expected network event did not arrive');
}
function query(kind,keyword,page=1){
 const intent=++latestIntent;
 return client.searchProductsPage({kind,keyword,page,pageSize:1,isCurrent:()=>activePanel===kind&&latestIntent===intent,onCount:()=>counts.push(keyword)})
  .then(result=>result.rows[0]?.keyword,error=>error.name);
}
const blank=query('global','');
await wait(40);
const chicken=query('global','雞');
await until(()=>running.has('雞'));
assert.deepEqual(seen.map(x=>x.keyword),['雞']);
running.get('雞')();
assert.equal(await blank,'FRTStaleProductRequest');
assert.equal(await chicken,'雞');
assert.deepEqual(counts,['雞']);
// Blank browsing still works when the user leaves the input blank.
const open=query('global','');
await until(()=>running.has(''));
running.get('')();
assert.equal(await open,'');

// An obsolete on-wire result cannot publish rows/counts or start a hidden request.
const slow=query('global','slow');
await until(()=>running.has('slow'));
activePanel='discounts';
const hidden=query('discounts','hidden');
activePanel='promos';
const recent=query('promos','recent',2);
assert.deepEqual(await client.packedHistory('x','y'),{history:[]});
await until(()=>running.has('recent'));
assert.ok(!seen.some(x=>x.keyword==='hidden'));
assert.ok(running.has('slow')); // newest search must not wait for obsolete SQL
running.get('slow')(true);
running.get('recent')();
assert.equal(await slow,'FRTStaleProductRequest');
assert.equal(await hidden,'FRTStaleProductRequest');
assert.equal(await recent,'recent');
assert.equal(seen.find(x=>x.keyword==='recent').page,2);
assert.equal(maxTogether,2);
assert.ok(!counts.includes('slow'));

// Fresh generation discards waiting work and does not reuse an old response.
activePanel='global';
const old=query('global','old');
await until(()=>running.has('old'));
const waiting=query('global','waiting');
currentGen=a;
client.resetGeneration();
const fresh=query('global','fresh');
assert.equal(await waiting,'FRTStaleProductRequest');
running.get('old')();
await until(()=>running.has('fresh'));
running.get('fresh')();
assert.equal(await old,'FRTStaleProductRequest');
assert.equal(await fresh,'fresh');
assert.equal(seen.find(x=>x.keyword==='fresh').generation,a);
assert.ok(!seen.some(x=>x.keyword==='waiting'));

// Timeout of a still-active page is an error, not an empty result; retry can succeed.
const timeout=query('global','timeout');
await until(()=>running.has('timeout'));
running.get('timeout')(true);
assert.equal(await timeout,'TimeoutError');
const retry=query('global','timeout');
await until(()=>running.has('timeout'));
running.get('timeout')();
assert.equal(await retry,'timeout');
assert.equal(maxTogether,2);
console.log('FRT visible product request coalescing and bounded latest-intent regression PASS');

 // Complete discount snapshots: bounded SQL batches, then local sorting and paging.
 window.UBER_RADAR_CONFIG={FRT_SQL_ENABLED:true,FRT_SQL_ENDPOINT:endpoint};
 const snapshotClient=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64')+'#snapshot');
 const items=Array.from({length:503},(_,i)=>({
  store_uuid:'s'+i,product_uuid:'p'+i,store_name:'Store '+i,product_name:'Product '+(503-i),
  current_price:i+1,discount_pct:100-i/10,savings_amount:i*2,...(i===501?{group_count:4}:{})
 }));
 const snapshotCalls=[];
 let snapshotSupported=true;
 globalThis.fetch=async(_url,opts)=>{
  const q=JSON.parse(opts.body);
  if(q.method==='version')return new Response(JSON.stringify({generation:a,batch:a.slice(0,14),data:{sha256:a.slice(15).repeat(4),reader_format:'native-indexed-v2',...(snapshotSupported?{discount_snapshot_page_size:500}:{})}}));
  assert.equal(q.method,'searchProductsPage');
  const o=q.args[0];snapshotCalls.push(o);
  assert.ok(o.pageSize<=50||o.discountSnapshot===true);
  const start=(o.page-1)*o.pageSize;
  return new Response(JSON.stringify({generation:a,data:{rows:items.slice(start,start+o.pageSize),total:items.length,hasNext:start+o.pageSize<items.length}}));
 };
 const scope={kind:'discounts',keyword:'test',minDiscount:30,minSavings:0,location:{enabled:true,latitude:25,longitude:121.5,radiusKm:3},page:1,pageSize:50};
 const first=await snapshotClient.searchProductsPage({...scope,sort:'discount_desc'});
 assert.equal(first.total,503);assert.equal(first.rows.length,50);
 assert.deepEqual(snapshotCalls.map(o=>[o.page,o.pageSize,o.sort]),[[1,500,'discount_desc'],[2,500,'discount_desc']]);
 for(const sort of ['price_asc','price_desc','discount_asc','discount_desc','savings_asc','savings_desc','store_name_asc','store_name_desc','product_name_asc','product_name_desc']){
  const result=await snapshotClient.searchProductsPage({...scope,sort});
  assert.equal(result.total,503);assert.equal(result.rows.length,50);
 }
 const high=await snapshotClient.searchProductsPage({...scope,sort:'price_desc'});
 assert.equal(high.rows[0].current_price,503);assert.equal(high.rows[1].group_lookup.page,502);
 assert.equal(high.rows[1].group_lookup.pageSize,1);assert.equal(high.rows[1].group_lookup.sort,'discount_desc');
 assert.equal(high.rows[1].group_lookup.discountSnapshot,false);
 const last=await snapshotClient.searchProductsPage({...scope,sort:'price_asc',page:11});
 assert.equal(last.rows.length,3);assert.equal(last.hasNext,false);
 assert.equal(snapshotCalls.length,2);
 await snapshotClient.searchProductsPage({...scope,keyword:'different',sort:'discount_desc'});
 assert.equal(snapshotCalls.length,4);
 snapshotClient.resetGeneration();
 snapshotSupported=false;
 const legacyStart=snapshotCalls.length;
 await snapshotClient.searchProductsPage({...scope,sort:'discount_desc'});
 assert.equal(snapshotCalls.length-legacyStart,11);
 assert.ok(snapshotCalls.slice(legacyStart).every(o=>o.pageSize===50));
 const before=snapshotCalls.length;
 await snapshotClient.searchProductsPage({...scope,sort:'price_asc',page:2});
 assert.equal(snapshotCalls.length,before);
 // No partial page is published when a later batch fails.
 snapshotClient.resetGeneration();
 snapshotSupported=true;
 const originalFetch=globalThis.fetch;
 let failOnce=true;
 globalThis.fetch=async(url,opts)=>{
  const q=JSON.parse(opts.body);
  if(q.method==='searchProductsPage'&&q.args[0].page===2&&failOnce){failOnce=false;throw Error('synthetic second batch failure');}
  return originalFetch(url,opts);
 };
 await assert.rejects(snapshotClient.searchProductsPage({...scope,sort:'discount_desc'}),/synthetic second batch failure/);
 const retryStart=snapshotCalls.length;
 const recovered=await snapshotClient.searchProductsPage({...scope,sort:'price_desc',page:2});
 assert.equal(recovered.total,503);
 assert.equal(snapshotCalls.length-retryStart,2);
 console.log('FRT complete discount snapshot, local sorting and paging, atomic retry regression PASS');
