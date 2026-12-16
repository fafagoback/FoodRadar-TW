import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import {DatabaseSync} from 'node:sqlite';
import {pathToFileURL} from 'node:url';
import {loadSQLProductPage} from './catalog-client.js';
const [source,core,endpoint,out]=process.argv.slice(2);
const sqlite=new DatabaseSync(source,{readOnly:true});
const meta=Object.fromEntries(sqlite.prepare('SELECT key,value FROM relational_meta').all().map(r=>[r.key,JSON.parse(r.value)]));
const {createV10Catalog}=await import(pathToFileURL(path.join(core,'web/catalog-v10-engine.js')));
const makeCatalog=()=>createV10Catalog({meta,query:async q=>sqlite.prepare(q).all()});
const catalog=makeCatalog();
const tidy=x=>Array.isArray(x)?x.map(tidy):x&&typeof x==="object"?Object.fromEntries(Object.keys(x).sort().filter(k=>x[k]!==undefined).map(k=>[k,tidy(x[k])])):x;
const hash=x=>crypto.createHash('sha256').update(JSON.stringify(tidy(x))).digest('hex');
async function api(method,args,generation=null){
 const start=performance.now();
 const url=new URL(endpoint);if(url.hostname.endsWith('.supabase.co'))url.searchParams.set('forceFunctionRegion','ap-southeast-2');
 const res=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({method,args,generation}),signal:AbortSignal.timeout(60000)});
 const raw=await res.text();
 if(!res.ok){const e=Error('HTTP '+res.status+' '+raw.slice(0,200));e.status=res.status;throw e;}
 const j=JSON.parse(raw);
 return {...j,ms:Math.round(performance.now()-start),bytes:Buffer.byteLength(raw),region:res.headers.get('x-sb-edge-region')};
}
const v=await api("version",[]);
if(v.batch!==meta.batch)throw Error('SQL source is not the tested SQLite batch');
const generation=v.generation;
const results=[];
const tests=[];
const locs=[[25.033,121.5654,5],[24.1477,120.6736,5],[23.991,121.611,5]].map(([latitude,longitude,radiusKm])=>({enabled:true,latitude,longitude,radiusKm}));
const base={location:locs[0],kind:"global",sort:"price_asc",page:1,pageSize:50};
for(const location of locs){
 tests.push(['overview',[location]]);
 for(const sort of ["price_asc","price_desc"])tests.push(["searchProductsPage",[{...base,location,sort}]]);
}
for(const extra of [
 {kind:"discounts",sort:"discount_desc",minDiscount:30,minSavings:0},
 {kind:"discounts",sort:"savings_desc",minDiscount:40,minSavings:10},
 {kind:"promos",sort:"price_asc",promoType:"買一送一"},
 {kind:"promos",sort:"discount_desc",promoType:"平台優惠"},
 {kind:"newProducts",sort:"new_desc"},
 {kind:"newProducts",sort:"price_desc",priceRange:"0-100"},
 {sort:"price_desc",page:2},
 {sort:"price_asc",keyword:"雞"},
 {sort:"product_name_asc",keyword:"雞"},
 {sort:"store_name_desc",keyword:"茶"},
 {sort:"price_asc",priceRange:"100-200"},
 {sort:"promo_only"},{sort:"rating_desc"},{sort:"new_asc"},
 {sort:"discount_desc"},{sort:"savings_desc"}
])tests.push(["searchProductsPage",[{...base,...extra}]]);
tests.push(["searchStoresPage",[{location:locs[0],sort:"rating_desc",page:1,pageSize:50,newOnly:true}]]);
tests.push(["discountCount",[{location:locs[0],minDiscount:30,minSavings:0}]]);
const first=await catalog.searchProductsPage(base);
if(first.rows.length){
 const r=first.rows[0];const store=r.store_uuid||r.store_id,product=r.product_uuid||r.product_id;
 if(store&&product)tests.push(["packedCurrentProduct",[store,product]],["packedHistory",[store,product]]);
 if(r.category_name)tests.push(["searchProductsPage",[{...base,category:r.category_name}]]);
}
for(const [method,args] of tests){
 const label=JSON.stringify({method,args});
 try{
   const start=performance.now(),expected=await makeCatalog()[method](...args),source_ms=Math.round(performance.now()-start);
   const apiStart=performance.now();let r;
   if(method==='searchProductsPage'){
     let bytes=0,calls=0;const regions=new Set();const data=await loadSQLProductPage(async(m,...a)=>{const x=await api(m,a,generation);bytes+=x.bytes;calls++;if(x.region)regions.add(x.region);return x.data;},args[0]);
     r={data,ms:Math.round(performance.now()-apiStart),bytes,calls,region:[...regions].join(',')};
   }else r=await api(method,args,generation);
   const actual=r.data;
   const equal=hash(expected)===hash(actual);
   const result={method,args,passed:equal,source_ms,api_ms:r.ms,response_bytes:r.bytes,api_calls:r.calls??1,region:r.region,expected_total:expected?.total,actual_total:actual?.total,expected_hash:hash(expected),actual_hash:hash(actual)};
   if(!equal){const diffs=[];for(let i=0;i<Math.min(expected?.rows?.length||0,actual?.rows?.length||0)&&diffs.length<8;i++){const a=expected.rows[i],b=actual.rows[i];for(const k of new Set([...Object.keys(a),...Object.keys(b)])){if(hash(a[k]??null)!==hash(b[k]??null)){diffs.push({row:i,field:k,expected:a[k],actual:b[k]});if(diffs.length>=8)break;}}}result.differences=diffs;result.expected_ids=expected?.rows?.slice(0,3).map(x=>[x.store_uuid,x.product_uuid]);result.actual_ids=actual?.rows?.slice(0,3).map(x=>[x.store_uuid,x.product_uuid]);}
   results.push(result);console.log("FRT_SQL_PARITY="+JSON.stringify(result));
 }catch(e){results.push({method,args,passed:false,error:String(e.message||e)});console.log("FRT_SQL_PARITY_ERROR",label,String(e.message||e));}
 fs.writeFileSync(path.join(out,"sql-api-parity.json"),JSON.stringify({batch:v.batch,generation,results},null,2));
}
const passed=results.filter(x=>x.passed).length;
console.log("FRT_SQL_PARITY_SUMMARY",passed,results.length);
if(passed!==results.length)process.exitCode=1;
