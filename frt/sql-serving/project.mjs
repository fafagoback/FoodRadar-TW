#!/usr/bin/env node
// Build only compact SQL search projections. Original payloads are preserved untouched.
import fs from 'node:fs';
import path from 'node:path';
import readline from 'node:readline';
import {createHash} from 'node:crypto';
import {DatabaseSync} from 'node:sqlite';
import {pathToFileURL} from 'node:url';
const [src,core,out]=process.argv.slice(2);
// SQLite is supported only as a historical benchmark fixture. Production
// receives direct native table rows from the DB16 encoder.
const direct=fs.statSync(src).isDirectory();
const sourceManifest=direct?JSON.parse(fs.readFileSync(path.join(src,'manifest.json'),'utf8')):null;
const raw=sourceManifest?.format==='frt-native-transient-msgpack-v1';
if(direct&&!raw&&sourceManifest.format!=='frt-native-rows-v1')throw Error('Unknown source row format');
const sql=direct?null:new DatabaseSync(src,{readOnly:true});
const lines=table=>fs.readFileSync(path.join(src,table+'.jsonl'),'utf8').split('\n').filter(Boolean).map(JSON.parse);
const table=direct?Object.fromEntries(['relational_meta','relational_prices','relational_stores','dictionary','relational_frontend_index'].map(t=>[t,lines(t)])):null;
const indexed=direct?Object.fromEntries(['dictionary','relational_frontend_index'].map(t=>[t,new Map(table[t].map(r=>[r.key,raw?r.payload:Buffer.from(r.payload.slice(2),'hex')]))])):null;
const meta=Object.fromEntries((direct?table.relational_meta:sql.prepare('SELECT key,value FROM relational_meta').all()).map(x=>[x.key,JSON.parse(x.value)]));
const {v10Primitives:P}=await import(pathToFileURL(path.join(core,'web','sqlite-catalog.js')));
const {decodeV10Block}=await import(pathToFileURL(path.join(core,'web','catalog-v10-engine.js')));
const {resolveFRTScope,parseFRTRegions,buildFRTTriangles}=await import('./scope.mjs');
const {decode:decodeMessagePack}=await import(pathToFileURL(path.join(core,'web','vendor','catalog-codecs.mjs')));
const binaryFiles=raw?Object.fromEntries(['dictionary','relational_frontend_index'].map(t=>{
  const file=path.join(src,t+'.bin'),size=fs.statSync(file).size;
  if(size!==sourceManifest.tables[t].payload_bytes)throw Error('Binary payload length mismatch '+t);
  return [t,{fd:fs.openSync(file,'r'),size}];
})):null;
const readPayload=(t,value)=>{
  if(!raw)return P.unpack(value);
  if(!Array.isArray(value)||value.length!==2)throw Error('Missing binary payload pointer '+t);
  const [offset,size]=value,{fd,size:total}=binaryFiles[t];
  if(!Number.isSafeInteger(offset)||!Number.isSafeInteger(size)||offset<0||size<=0||offset+size>total)throw Error('Invalid binary payload range '+t);
  const b=Buffer.allocUnsafe(size);
  let done=0;
  while(done<size){const n=fs.readSync(fd,b,done,size-done,offset+done);if(!n)throw Error('Truncated binary payload '+t);done+=n;}
  return decodeMessagePack(b);
};
const payload=(table,key)=>{const row=direct?{payload:indexed[table].get(key)}:sql.prepare('SELECT payload FROM '+table+' WHERE key=?').get(key);if(!row?.payload)throw Error('Missing '+key);return readPayload(table,row.payload);};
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
const root=path.resolve(path.dirname(new URL(import.meta.url).pathname),'../..');
const scanConfig=JSON.parse(fs.readFileSync(path.join(root,'config.json'),'utf8'));
const seedRegions=parseFRTRegions(fs.readFileSync(path.join(root,scanConfig.scan_points_csv),'utf8'));
if(delivery.points.length!==seedRegions.size)throw Error('Incomplete discovery point directory for current seed');
const triangles=buildFRTTriangles(delivery.points,seedRegions,P.distance);
console.log('FRT_DELIVERY_TRIANGLES',triangles.length);
const routes=[];
for(const [kind,items] of [['header',manifest.headers],['product',manifest.products]])for(const [key,ids,flags] of items)routes.push([key,kind,ids,flags??0]);
const samples=[[25.033,121.5654,5],[25.0478,121.517,1],[24.1477,120.6736,5],[22.6273,120.3014,5],[23.991,121.611,5],[23.002,120.227,3]];
const cases=samples.map(([latitude,longitude,radiusKm])=>{
  const scope=resolveFRTScope(geos,delivery.points,memberships,{enabled:true,latitude,longitude,radiusKm},P.distance,triangles);
  return {latitude,longitude,radiusKm,nearby:[...scope.nearby].sort((a,b)=>a-b),observed:[...scope.observed].sort((a,b)=>a-b),ids:scope.ids,products:0,promos:0,deals:0,newProducts:0,priceTop:[]};
});
fs.writeFileSync(path.join(out,'geo.json'),JSON.stringify({geo:geo.map(g=>g.slice(0,13)),points:delivery.points.map(([id,lat,lon])=>[id,lat,lon,memberships.get(id)]),triangles,routes,source:delivery.source}));
const prices=new Map((direct?table.relational_prices:sql.prepare('SELECT id,effective_cents FROM relational_prices').all()).map(p=>[Number(p.id),Number(p.effective_cents)]));
const plainDictionary=raw&&sourceManifest.dictionary_codec==='plain-text-msgpack-v1';
const cjk=plainDictionary?null:payload('dictionary','__cjk');
const tokens=payload('dictionary','__tokens');
const collator=new Intl.Collator("zh-TW-u-co-stroke",{numeric:true,sensitivity:"base"});
function ranks(values){
  const sorted=[...new Set(["",...values.map(v=>String(v??""))])].sort(collator.compare);
  const map=new Map();let rank=0,prev=null;
  for(const v of sorted){if(prev!==null&&collator.compare(prev,v)!==0)rank++;map.set(v,rank);prev=v;}
  if(map.get("")!==0)throw Error("Missing text rank contract");
  return map;
}
const segments=[];
for(const {key,payload:bytes} of (direct?table.dictionary.filter(r=>/^(product_name|category):/.test(r.key)).map(r=>({...r,payload:indexed.dictionary.get(r.key)})):sql.prepare("SELECT key,payload FROM dictionary WHERE key LIKE 'product_name:%' OR key LIKE 'category:%' ORDER BY key").iterate())){
  const [kind,seg]=key.split(':');const decoded=readPayload('dictionary',bytes);
  const vals=(plainDictionary?decoded:P.unpackStringDict(decoded,cjk)).map(v=>String(v??""));
  segments.push([kind==="product_name"?0:1,Number(seg),vals]);
}
const nameRanks=ranks(segments.filter(x=>x[0]===0).flatMap(x=>x[2]));
const df=fs.openSync(path.join(out,'search-text.jsonl'),'w');
for(const [kind,seg,values] of segments){
  const row={kind,segment:seg,vals:kind===1?values:[],norms:values.map(P.norm),
    ranks:kind===0?values.map(v=>nameRanks.get(v)):[]};
  fs.writeSync(df,JSON.stringify(row)+'\n');
}
fs.closeSync(df);
const master=direct?table.relational_stores:sql.prepare('SELECT id,name,locality FROM relational_stores ORDER BY id').all();
const masterById=new Map(master.map(s=>[s.id,s]));
const storeRanks=ranks(master.map(s=>s.name));
const sf=fs.openSync(path.join(out,'store-search.jsonl'),'w');
fs.writeFileSync(path.join(out,'timestamps.json'),JSON.stringify(tokens.ts.map(t=>{const v=P.observedTime(t);return Number.isFinite(v)?v:null;})));
const directSearch=raw&&sourceManifest.search_codec==='sql-store-columns-v1';
const byKey=new Map();
for(const [key,ids] of manifest.products)for(const id of ids){if(!byKey.has(id))byKey.set(id,[]);byKey.get(id).push(key);}
const fd=directSearch?null:fs.openSync(path.join(out,'search.jsonl'),'w');
const searchFile=path.join(src,'search.jsonl');
const inputHash=directSearch?createHash('sha256'):null;
const input=directSearch?readline.createInterface({input:fs.createReadStream(searchFile),crlfDelay:Infinity})[Symbol.asyncIterator]():null;
let nextSearch=directSearch?await input.next():null;
let parsedSearch=directSearch&&!nextSearch.done?JSON.parse(nextSearch.value):null;
let searchBytes=0;
let stores=0,products=0;const seen=new Set();
for(const [headerKey,members] of manifest.headers){
  const headers=idx(headerKey),wanted=new Set(members),byId=new Map(members.map(id=>[id,[]]));
  const keys=new Set(members.flatMap(id=>byKey.get(id)||[]));
  for(const key of keys){
    const {n,cols:c}=decodeV10Block(idx(key));
    for(let i=0;i<n;i++){
      const id=c[0][i];if(!wanted.has(id))continue;
      // Exact production V10 projection: ordinal, name, category, price,
      // bit flags, discount, savings, verified discount, seen/first token.
      byId.get(id).push([c[1][i],c[2][i],c[3][i],c[4][i],c[5][i],c[6][i],c[7][i],c[10][i],c[8][i],c[9][i]]);
    }
  }
  for(const h of headers){
    const id=h[0];if(seen.has(id)||!wanted.has(id))throw Error('Duplicate/unknown store header');seen.add(id);
    const m=masterById.get(id);if(!m)throw Error("Missing store master "+id);
    fs.writeSync(sf,JSON.stringify({id,name_rank:storeRanks.get(String(m.name??"")),search_norm:P.norm([m.name,m.locality,h[4]].join(" "))})+'\n');
    let rows;
    if(directSearch){
      rows=[];
      if(!nextSearch.done){
        const value=parsedSearch;
        if(value[0]===id){
          const [_,...cols]=value;
          if(cols.length!==9||cols.some(c=>!Array.isArray(c)||c.length!==h[10])||!h[10])throw Error('Invalid direct search row '+id);
          rows=Array.from({length:h[10]},(_,i)=>[i,...cols.map(c=>c[i])]);
          const rawLine=nextSearch.value+'\n';inputHash.update(rawLine,'utf8');searchBytes+=Buffer.byteLength(rawLine);
          nextSearch=await input.next();parsedSearch=nextSearch.done?null:JSON.parse(nextSearch.value);
        }
      }
    }else rows=byId.get(id).sort((a,b)=>a[0]-b[0]);
    if(rows.length!==h[10]||rows.some((r,i)=>r[0]!==i))throw Error('Product ordinal mismatch '+id);
    const cols=directSearch?null:Array.from({length:9},(_,i)=>rows.map(r=>r[i+1]));
    if(rows.some(r=>!prices.has(r[3])))throw Error('Unknown price ID');
    if(rows.some(r=>!Number.isSafeInteger(r[3])||r[3]<0||r[3]>2147483647||r[4]<0||r[4]>255))throw Error('Invalid SQL projection integer');
    if(!directSearch&&rows.length)fs.writeSync(fd,JSON.stringify([id,...cols])+'\n');
    stores++;products+=rows.length;
    for(const test of cases){
      if(!test.ids.has(id))continue;
      const g=geos.get(id);
      for(const [ord,name,category,price,flags,discount,savings,verified,last,first] of rows){
        if(!(flags&1))continue;
        test.products++;
        if(flags&64)test.promos++;
        if((flags&2)&&discount>=30)test.deals++;
        if(flags&16)test.newProducts++;
        const v=(flags&128)&&prices.get(price)>0?prices.get(price):null;
        test.priceTop.push([id,ord,v,Number(g[12])||0]);
      }
    }
  }
  if(stores%1000<headers.length)console.log('Projected',stores,'stores',products,'products');
}
if(directSearch){
  const spec=sourceManifest.search_rows;
  if(!nextSearch.done||searchBytes!==spec.bytes||inputHash.digest('hex')!==spec.sha256||products!==spec.products)throw Error('Direct search identity mismatch');
  try{fs.linkSync(searchFile,path.join(out,'search.jsonl'));}catch(e){if(e.code!=='EXDEV')throw e;fs.copyFileSync(searchFile,path.join(out,'search.jsonl'));}
}else fs.closeSync(fd);
fs.closeSync(sf);
if(stores!==meta.counts.stores||products!==meta.counts.searchable_links)throw Error('V10 inventory mismatch: '+JSON.stringify({stores,products,source:meta.counts}));
for(const test of cases){
  test.priceTop.sort((a,b)=>(a[2]===null)-(b[2]===null)||(a[2]??0)-(b[2]??0)||b[3]-a[3]||a[0]-b[0]||a[1]-b[1]);
  test.priceTop=test.priceTop.slice(0,50).map(x=>x.slice(0,3));delete test.ids;
}
fs.writeFileSync(path.join(out,'expected.json'),JSON.stringify({stores,products,cases}));
if(binaryFiles)for(const {fd} of Object.values(binaryFiles))fs.closeSync(fd);
console.log('Projection verified',stores,products);
