#!/usr/bin/env node
// Build only compact SQL search projections. Original payloads are preserved untouched.
import fs from 'node:fs';
import path from 'node:path';
import {DatabaseSync} from 'node:sqlite';
import {pathToFileURL} from 'node:url';
const [src,core,out]=process.argv.slice(2);
const sql=new DatabaseSync(src,{readOnly:true});
const meta=Object.fromEntries(sql.prepare('SELECT key,value FROM relational_meta').all().map(x=>[x.key,JSON.parse(x.value)]));
const {v10Primitives:P}=await import(pathToFileURL(path.join(core,'web','sqlite-catalog.js')));
const {decodeV10Block,resolveScope}=await import(pathToFileURL(path.join(core,'web','catalog-v10-engine.js')));
const payload=(table,key)=>{const row=sql.prepare('SELECT payload FROM '+table+' WHERE key=?').get(key);if(!row)throw Error('Missing '+key);return P.unpack(row.payload);};
const idx=k=>payload('relational_frontend_index',k);
const geo=idx('geo_stores'),manifest=idx('geo_manifest'),delivery=idx('delivery_points');
const geos=new Map(geo.map(g=>[g[0],g]));
if(geos.size!==meta.counts.stores||delivery.source.batch_id!==meta.batch)throw Error('Scope inventory mismatch');
const memberships=new Map();
for(const key of new Set(delivery.points.map(p=>p[3])))for(const [id,n,b] of idx(key)){
  let prev=0;const ids=P.leb128Decode(new Uint8Array(b),n).map(v=>prev+=v);
  if(memberships.has(id)||ids.some(x=>!geos.has(x)))throw Error('Invalid delivery membership');
  memberships.set(id,ids);
}
if(memberships.size!==delivery.points.length)throw Error('Delivery coverage mismatch');
const routes=[];
for(const [kind,items] of [['header',manifest.headers],['product',manifest.products]])for(const [key,ids,flags] of items)routes.push([key,kind,ids,flags??0]);
const samples=[[25.033,121.5654,5],[25.0478,121.517,1],[24.1477,120.6736,5],[22.6273,120.3014,5],[23.991,121.611,5],[23.002,120.227,3]];
const cases=samples.map(([latitude,longitude,radiusKm])=>{
  const scope=resolveScope(geos,delivery.points,memberships,{enabled:true,latitude,longitude,radiusKm});
  return {latitude,longitude,radiusKm,nearby:[...scope.nearby].sort((a,b)=>a-b),observed:[...scope.observed].sort((a,b)=>a-b),ids:scope.ids,products:0,promos:0,deals:0,newProducts:0,priceTop:[]};
});
fs.writeFileSync(path.join(out,'geo.json'),JSON.stringify({geo:geo.map(g=>g.slice(0,13)),points:delivery.points.map(([id,lat,lon])=>[id,lat,lon,memberships.get(id)]),routes,source:delivery.source}));
for(const test of cases)delete test.ids;
fs.writeFileSync(path.join(out,'expected.json'),JSON.stringify({cases}));
console.log('Verified source scope',geos.size,delivery.points.length);
