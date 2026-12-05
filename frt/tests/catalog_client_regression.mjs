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
