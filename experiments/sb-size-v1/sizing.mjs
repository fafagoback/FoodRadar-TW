#!/usr/bin/env node
// Isolated sizing experiment. Uses the exact production reader; never writes HF/SB.
import fs from 'node:fs';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { pathToFileURL } from 'node:url';
import { spawnSync } from 'node:child_process';
import crypto from 'node:crypto';

const [sqlitePath, pointerPath, core, out] = process.argv.slice(2);
if (!sqlitePath || !pointerPath || !core || !out) throw Error('usage: sizing.mjs DB pointer core out');
fs.mkdirSync(out,{recursive:true});
const pointer=JSON.parse(fs.readFileSync(pointerPath,'utf8'));
if(pointer.format!=='foodradar-relational-overlay-v10') throw Error('Only verified V10 is supported; no silent fallback');
if(fs.statSync(sqlitePath).size!==pointer.size) throw Error('SQLite size mismatch');
if(typeof pointer.sha256==='string' && /^[a-f0-9]{64}$/i.test(pointer.sha256)){
  const digest=crypto.createHash('sha256').update(fs.readFileSync(sqlitePath)).digest('hex');
  if(digest!==pointer.sha256.toLowerCase())throw Error('SQLite SHA256 mismatch');
}
const sql=new DatabaseSync(sqlitePath,{readOnly:true});
const query=async s=>sql.prepare(s).all();
const meta=Object.fromEntries((await query('SELECT key,value FROM relational_meta')).map(r=>[r.key,JSON.parse(r.value)]));
if(meta.batch!==pointer.batch||meta.format!==pointer.format||!Number.isSafeInteger(meta.counts?.searchable_links)||!meta.counts?.stores)throw Error('Batch/format/count contract mismatch');
if(sql.prepare('PRAGMA quick_check').get().quick_check!=='ok')throw Error('SQLite integrity failed');
const enginePath=path.join(core,'web','catalog-v10-engine.js');
const old=fs.readFileSync(enginePath,'utf8');
const anchor='  return {open,overview,metadata:async loc=>(await overview(loc)).meta,';
if(old.split(anchor).length!==2)throw Error('Pinned production reader changed');
const injected=String.raw`
  // Export-only iterator using the actual V10 decoder and detail/history helpers.
  async function* sizingExport(){
    await open(); await prices();
    yield {kind:'meta',sourceMeta,latest,observations:d.observations,prices:[...d.prices.values()]};
    const seen=new Set();
    for(const [key,members] of manifest.headers){
      await storeDetails(members);
      const pairs=await pairsFor(new Set(members));
      await names(pairs);
      const byId=new Map(members.map(id=>[id,[]]));
      for(const pair of pairs){if(!byId.has(pair[0][0]))throw Error('Unexpected product store');byId.get(pair[0][0]).push(pair);}
      for(const batch of chunks(members,12)){
        for(const id of batch){
          if(seen.has(id))throw Error('Duplicate header');seen.add(id);
          const arr=byId.get(id).sort((a,b)=>a[1][0]-b[1][0]);
          if(arr.length!==storeHeaders.get(id)[10]||arr.some((p,i)=>p[1][0]!==i))throw Error('Product ordinal/count mismatch');
          stores.get(id)[11]=arr.map(p=>p[1]);
        }
        await P.warmShops(d,batch.map(id=>[stores.get(id),null]));
        const hist=await P.pageHistoryGroups(d,batch.map(id=>stores.get(id)));
        for(const id of batch){
          const shop=await d.cache.get(id),s=stores.get(id),arr=byId.get(id);
          if(shop.products.length!==arr.length)throw Error('Decoded detail count mismatch');
          yield {kind:'store',id,geo:geos.get(id),header:storeHeaders.get(id),store:shop.store,pairs:arr,products:shop.products,history:hist.get(id)||[]};
          s[11]=[];d.cache.delete(id);
        }
      }
      d.uuidChunkCache.clear();d.chunkCache.clear();d.histChunkCache.clear();
    }
    if(seen.size!==geos.size)throw Error('Store coverage mismatch');
    yield {kind:'points',points:delivery.points,source:delivery.source};
    const pointKeys=[...new Set(delivery.points.map(p=>p[3]))];
    const pointIds=new Set(delivery.points.map(p=>p[0])),found=new Set();
    for(const key of pointKeys)for(const [id,n,raw] of (await readIndex([key]))[0]){
      if(!pointIds.has(id)||found.has(id))throw Error('Invalid delivery membership');
      found.add(id);let prev=0;const ids=P.leb128Decode(new Uint8Array(raw),n).map(v=>prev+=v);
      if(ids.length!==n||ids.some(v=>!geos.has(v)))throw Error('Invalid delivery store');
      yield {kind:'membership',id,ids};
    }
    if(found.size!==pointIds.size)throw Error('Delivery coverage mismatch');
  }
`;
const exportPath=path.join(core,'web','sizing-engine.mjs');
fs.writeFileSync(exportPath,old.replace(anchor,injected+'\n  return {sizingExport,open,overview,metadata:async loc=>(await overview(loc)).meta,'));
const {createV10Catalog}=await import(pathToFileURL(exportPath));
const {v10Primitives:P}=await import(pathToFileURL(path.join(core,'web','sqlite-catalog.js')));
const catalog=createV10Catalog({query,meta:{...pointer,counts:meta.counts}});

// One row per product, shared price/text references, one row per distinct historical
// quote+observation mask (not one row per observation). Optional details are sparse.
const schema=String.raw`
CREATE TABLE frt_meta (key text PRIMARY KEY, value jsonb NOT NULL);
CREATE TABLE frt_text (id integer PRIMARY KEY, value text NOT NULL);
CREATE TABLE frt_price (id integer PRIMARY KEY, original_cents integer, effective_cents integer, quantity integer, promotion text);
CREATE TABLE frt_store (id integer PRIMARY KEY, uuid uuid NOT NULL, name text, city text, locality text, address text, lat double precision, lon double precision, rating double precision, review_count integer, active boolean NOT NULL, first_id integer, last_id integer, url text, open_flag smallint, status text, missing_streak integer, overview double precision[]);
CREATE TABLE frt_product (id integer PRIMARY KEY, store_id integer NOT NULL, uuid uuid NOT NULL, name_id integer, category_id integer, price_id integer NOT NULL, flags smallint NOT NULL, discount_pct double precision, savings double precision, verified_pct double precision, seen_id integer, first_id integer, drop_id integer);
CREATE TABLE frt_delivery_point (id integer PRIMARY KEY, lat double precision NOT NULL, lon double precision NOT NULL);
CREATE TABLE frt_delivery_membership (point_id integer NOT NULL, store_id integer NOT NULL);
CREATE TABLE frt_batch (id integer PRIMARY KEY, batch_key text, observed_at text);
CREATE TABLE frt_quote (id integer PRIMARY KEY, menu_cents integer, kind smallint, buy integer, free integer, received integer, total_cents integer, payable_cents integer);
CREATE TABLE frt_mask (id integer PRIMARY KEY, mask bytea NOT NULL);
CREATE TABLE frt_history (product_id integer NOT NULL, quote_id integer NOT NULL, mask_id integer NOT NULL);
CREATE TABLE frt_detail_text (id integer PRIMARY KEY, value text NOT NULL);
CREATE TABLE frt_product_detail (product_id integer PRIMARY KEY, description_id integer, url_id integer, catalog_id integer, extra jsonb, deal_projection jsonb);
`;
const indexes=String.raw`
CREATE UNIQUE INDEX frt_store_uuid_idx ON frt_store(uuid);
CREATE INDEX frt_store_geo_idx ON frt_store USING gist ((ST_SetSRID(ST_MakePoint(lon,lat),4326)::geography)) WHERE active AND lat IS NOT NULL AND lon IS NOT NULL;
CREATE INDEX frt_product_store_uuid_idx ON frt_product(store_id,uuid);
CREATE UNIQUE INDEX frt_delivery_membership_idx ON frt_delivery_membership(point_id,store_id);
CREATE INDEX frt_delivery_point_geo_idx ON frt_delivery_point USING gist ((ST_SetSRID(ST_MakePoint(lon,lat),4326)::geography));
CREATE INDEX frt_history_product_idx ON frt_history(product_id);
ANALYZE;
`;
const tables=[...schema.matchAll(/CREATE TABLE (frt_\w+)/g)].map(m=>m[1]);
const buffers=new Map(),files=new Map(),counts=Object.fromEntries(tables.map(t=>[t,0]));
const json=x=>JSON.stringify(x,(_k,v)=>ArrayBuffer.isView(v)?Array.from(v):v);
function csv(v){if(v===null||v===undefined)return '\\N';const s=typeof v==='object'?json(v):String(v);return '"'+s.replaceAll('"','""')+'"';}
for(const t of tables){buffers.set(t,[]);files.set(t,fs.openSync(path.join(out,t+'.csv'),'w'));}
function flush(t){const rows=buffers.get(t);if(rows.length){fs.writeSync(files.get(t),rows.join(''));rows.length=0;}}
function row(t,arr){const b=buffers.get(t);b.push(arr.map(csv).join(',')+'\n');counts[t]++;if(b.length>=2048)flush(t);}
function dict(table){const map=new Map();return v=>{if(v==null)return null;if(!map.has(v)){map.set(v,map.size+1);row(table,[map.size,v]);}return map.get(v);};}
const textId=dict('frt_text'),detailId=dict('frt_detail_text');
const quoteIds=new Map(),maskIds=new Map(),priceMap=new Map();
function quoteId(fields){
  const k=json(fields);if(!quoteIds.has(k)){quoteIds.set(k,quoteIds.size+1);row('frt_quote',[quoteIds.size,...fields]);}return quoteIds.get(k);
}
function maskId(mask){
  const k=Buffer.from(mask).toString('hex');if(!maskIds.has(k)){maskIds.set(k,maskIds.size+1);row('frt_mask',[maskIds.size,'\\x'+k]);}return maskIds.get(k);
}
const dc=v=>v==null?null:Array.isArray(v)?Math.round(Number(v[0])*100):v>=0?Number(v)*100:-Number(v);
// Same lossless history variant format as the pinned reader, expanded once per store.
// Check each store's first and last populated ordinal against the canonical decoder.
function allHistory(rec,products){
  if(!rec.length)return [];
  const [masks,ordsCol,nvarsCol,midsCol,menusCol,exMCol,exPCol,exBuyCol,exFreeCol,exRaw]=rec;
  const itemCount=ordsCol[0]===1?1:(ordsCol[0]===5?ordsCol[1].byteLength:ordsCol[1].length);
  const ords=P.colDecode(ordsCol,itemCount),nvars=P.colDecode(nvarsCol,itemCount);
  const total=nvars.reduce((a,b)=>a+b,0),mids=P.colDecode(midsCol,total),menus=P.colDecode(menusCol,total);
  const c1=menus.filter(m=>m===-1).length,c2=menus.filter(m=>m===-2).length;
  const exM=P.colDecode(exMCol,c1+c2),exP=P.colDecode(exPCol,c2),exBuy=P.colDecode(exBuyCol,c1),exFree=P.colDecode(exFreeCol,c1);
  let iM=0,iP=0,iBF=0,iRaw=0,vi=0;const result=[];
  for(let i=0;i<ords.length;i++){
    const ord=ords[i],product=products[ord];if(!product)throw Error('History refers to missing product');
    const cur=Math.round(Number(product.price||0)*100),variants=[];
    for(let j=0;j<nvars[i];j++,vi++){
      const m=menus[vi],mask=masks[mids[vi]];let f;
      if(m===-1){const menu=exM[iM]===null?cur:dc(exM[iM]);iM++;const buy=exBuy[iBF],free=exFree[iBF++];f=[menu,1,buy,free,buy+free,menu*(buy+free),menu*buy];}
      else if(m===-2){const menu=exM[iM]===null?cur:dc(exM[iM]);iM++;f=[menu,2,1,0,1,menu,dc(exP[iP++])];}
      else if(m===-3)f=exRaw[iRaw++];
      else{const menu=m===null?cur:dc(m);f=[menu,0,1,0,1,menu,menu];}
      if(!mask||f.length!==7)throw Error('Invalid history variant');
      variants.push([f,mask]);
    }
    if(i===0||i===ords.length-1){if(json(variants)!==json(P.historyVariants({compactV3:true},rec,ord,cur)))throw Error('History decoder parity failed');}
    result.push([ord,variants]);
  }
  if(vi!==total)throw Error('History variants count mismatch');
  return result;
}
let productId=0,deliverySource,historyObservations=0;
const equal=(a,b)=>Object.is(a,b)||a===b;
function sparseDetail(raw,p,store,pr,card){
  // Fields omitted here are exactly reconstructible from the core row or defaults.
  const defaults={
    price:Number(pr.original_cents)/100,quantity:Number(pr.quantity),promo_type:pr.promotion,
    effective_price:p[12]==null?null:Number(pr.effective_cents)/100,
    first_seen:p[7],last_seen:p[7],listing_started_at:p[7],status:(p[4]&1)?'active':'inactive',
    missing_streak:0,price_novel_vs_previous_3:0,is_open:1,delivery_available:1,
    is_price_drop:0,is_price_deal:0,seven_day_is_price_deal:0,archive_is_price_deal:0,
    price_evidence_status:'VERIFIED_MENU',reference_price:raw.price,
    discount_amount:0,discount_pct:0,price_direction:'unknown',price_change_amount:0,price_change_percent:0,
    seven_day_reference_price:raw.reference_price,seven_day_discount_pct:p[5],seven_day_discount_amount:p[6],
    archive_reference_price:0,archive_discount_pct:0,archive_discount_amount:0,archive_evidence_count:0,
    menu_quote_price:raw.price,menu_quote_effective_price:raw.effective_price,menu_quote_promo_type:raw.promo_type,
    menu_quote_quantity:raw.quantity,verified_discount_pct:p[13],
    recent_prices:raw.price==null?null:'['+(Number.isInteger(raw.price)?raw.price.toFixed(1):raw.price)+']'
  };
  const extra={};
  const reserved=new Set(['product_uuid','product_name','category','description','order_url','catalog_web']);
  for(const [k,v] of Object.entries(raw))if(!reserved.has(k)&&!equal(v,defaults[k]))extra[k]=v;
  let urlId=null;
  if(raw.order_url!==store.order_url){
    if(raw.order_url==null)extra.order_url=raw.order_url;
    else urlId=detailId(raw.order_url);
  }
  const descId=detailId(raw.description),catId=raw.catalog_web==='{}'?null:detailId(raw.catalog_web);
  const deal=card?Array.from(card):null;
  if(deal&&P.uuid(deal[0])===raw.product_uuid)deal[0]=null;
  else if(deal)deal[0]=P.uuid(deal[0]);
  if(descId!=null||urlId!=null||catId!=null||Object.keys(extra).length||deal)
    row('frt_product_detail',[productId,descId,urlId,catId,Object.keys(extra).length?json(extra):null,deal?json(deal):null]);
}
for await(const entry of catalog.sizingExport()){
  if(entry.kind==='meta'){
    row('frt_meta',['pointer',json(pointer)]);row('frt_meta',['source',json(entry.sourceMeta)]);row('frt_meta',['sqlite_meta',json(meta)]);
    entry.observations.forEach((pair,i)=>row('frt_batch',[i,pair[0],pair[1]]));
    for(const p of entry.prices){priceMap.set(Number(p.id),p);row('frt_price',[p.id,p.original_cents,p.effective_cents,p.quantity,p.promotion]);}
  }else if(entry.kind==='store'){
    const {id,geo,store,pairs,products,history}=entry;
    row('frt_store',[id,store.store_uuid,store.name,store.city,store.locality,store.address,store.latitude,store.longitude,store.rating,store.review_count,Boolean(geo[3]),textId(store.first_seen),textId(store.last_seen),store.order_url,store.is_open,store.status,store.missing_streak,'{'+geo.slice(4,12).join(',')+'}']);
    const first=productId+1;
    for(let i=0;i<products.length;i++){
      const raw=products[i], [,p,date,card,firstSeen]=pairs[i],pr=priceMap.get(Number(p[3]));
      if(!pr||!raw.product_uuid)throw Error('Missing price/product UUID');
      productId++;
      const flags=p[4]|(p[8]<<4)|(p[9]<<5)|(p[10]<<6)|(p[12]!=null?128:0);
      row('frt_product',[productId,id,raw.product_uuid,textId(raw.product_name),textId(raw.category),p[3],flags,p[5]||null,p[6]||null,p[13]||null,textId(p[7]),textId(firstSeen),textId(date)]);
      sparseDetail(raw,p,store,pr,card);
    }
    for(const [ord,variants] of allHistory(history,products))for(const [fields,mask] of variants){
      row('frt_history',[first+ord,quoteId(fields),maskId(mask)]);
      for(const b of mask){let x=b;while(x){historyObservations+=x&1;x>>=1;}}
    }
    if(counts.frt_store%1000===0)console.log('Decoded',counts.frt_store,'stores',productId,'products');
  }else if(entry.kind==='points'){
    deliverySource=entry.source;row('frt_meta',['delivery_source',json(deliverySource)]);
    for(const [id,lat,lon] of entry.points)row('frt_delivery_point',[id,lat,lon]);
  }else if(entry.kind==='membership'){
    for(const id of entry.ids)row('frt_delivery_membership',[entry.id,id]);
  }
}
for(const t of tables){flush(t);fs.closeSync(files.get(t));}
fs.writeFileSync(path.join(out,'export-counts.json'),json({counts,historyObservations,source:meta.counts,batch:pointer.batch,sourceBytes:pointer.size}));
// V10 frontend blocks contain searchable_links, not the larger source links inventory.
if(!Number.isSafeInteger(meta.counts.searchable_links)||counts.frt_store!==meta.counts.stores||counts.frt_product!==meta.counts.searchable_links||counts.frt_price!==meta.counts.prices)throw Error('V10 frontend row counts mismatch: '+json({counts,source:meta.counts}));
console.log('V10 frontend counts verified: '+json({stores:counts.frt_store,searchable_links:counts.frt_product,source_links:meta.counts.links,prices:counts.frt_price}));
fs.writeFileSync(path.join(out,'schema.sql'),schema+indexes);
const run=(cmd,args,opts={})=>{
  const res=spawnSync(cmd,args,{encoding:'utf8',maxBuffer:16*1024*1024,...opts});
  if(res.status!==0)throw Error(cmd+' failed: '+res.stderr);
  return res.stdout;
};
const psql=(...args)=>run('psql',['-X','-v','ON_ERROR_STOP=1',...args]);
psql('-c','CREATE EXTENSION IF NOT EXISTS postgis');
const baseline=Number(psql('-At','-c','SELECT pg_database_size(current_database())').trim());
psql('-c',schema);
for(const t of tables){
  const f=path.resolve(out,t+'.csv').replaceAll("'","''");
  console.log('COPY',t,counts[t],fs.statSync(f).size);
  psql('-c',"\\copy "+t+" FROM '"+f+"' WITH (FORMAT csv, NULL '\\N')");
}
psql('-c',indexes);
const measured=JSON.parse(psql('-At','-c',"SELECT json_agg(row_to_json(s) ORDER BY table_name) FROM (SELECT relname AS table_name,pg_table_size(oid) AS data_bytes,pg_indexes_size(oid) AS index_bytes,pg_total_relation_size(oid) AS total_bytes FROM pg_class WHERE relkind='r' AND relnamespace='public'::regnamespace AND relname LIKE 'frt_%') s").trim());
for(const t of tables){const n=Number(psql('-At','-c','SELECT count(*) FROM '+t).trim());if(n!==counts[t])throw Error('PostgreSQL COPY row mismatch '+t);}
const missing=Number(psql('-At','-c','SELECT count(*) FROM frt_product p LEFT JOIN frt_store s ON s.id=p.store_id LEFT JOIN frt_price q ON q.id=p.price_id WHERE s.id IS NULL OR q.id IS NULL').trim());
if(missing)throw Error('Unresolved product foreign keys '+missing);
const sum=rows=>rows.reduce((s,r)=>s+Number(r.total_bytes),0);
const coreTables=new Set(['frt_meta','frt_text','frt_store','frt_price','frt_product','frt_delivery_point','frt_delivery_membership']);
const historyTables=new Set(['frt_batch','frt_quote','frt_mask','frt_history']);
const coreBytes=sum(measured.filter(x=>coreTables.has(x.table_name)));
const historyBytes=sum(measured.filter(x=>historyTables.has(x.table_name)));
const fullBytes=sum(measured),dbBytes=Number(psql('-At','-c','SELECT pg_database_size(current_database())').trim());
const dumpPath=path.join(out,'frt-sb-v1.dump');
run('pg_dump',['--format=custom','--no-owner','--no-acl','--file',dumpPath]);
const dumpBytes=fs.statSync(dumpPath).size;
const report={batch:pointer.batch,sqliteBytes:pointer.size,baselinePostgresBytes:baseline,coreBytes,historyBytes,detailsBytes:fullBytes-coreBytes-historyBytes,fullTableBytes:fullBytes,postgresDatabaseBytes:dbBytes,postgresGrowthBytes:dbBytes-baseline,compressedDumpBytes:dumpBytes,csvBytes:tables.reduce((s,t)=>s+fs.statSync(path.join(out,t+'.csv')).size,0),historyObservations,counts,tables:measured,limits:{supabaseReferenceBytes:500000000,coreWithinReference:coreBytes<500000000,fullWithinReference:dbBytes<500000000},notes:['Core-only excludes price history and optional product details; not a production replacement.','Full includes decoded detail residuals and history variants for the V10 website projection (searchable_links), not all source links; full application parity is not established by sizing.','PostgreSQL local database includes PostGIS; actual Supabase system overhead and additional production indexes may differ.','No data was written to HF or Supabase.']};
fs.writeFileSync(path.join(out,'report.json'),JSON.stringify(report,null,2));
const mb=n=>(n/1e6).toFixed(2)+' MB';
const lines=['# FRT Supabase sizing V1','', 'Batch: '+pointer.batch,'','| Metric | Size |','|---|---:|',...Object.entries({ 'Source SQLite':pointer.size,'Search core including indexes':coreBytes,'History including indexes':historyBytes,'Optional details including indexes':report.detailsBytes,'All FRT tables + indexes':fullBytes,'Whole PostgreSQL database':dbBytes,'Compressed PostgreSQL dump':dumpBytes,'Uncompressed CSV':report.csvBytes}).map(([k,v])=>'| '+k+' | '+mb(v)+' |'),'','| Table | Rows | Data MB | Index MB | Total MB |','|---|---:|---:|---:|---:|',...measured.map(t=>'| '+t.table_name+' | '+counts[t.table_name]+' | '+mb(t.data_bytes)+' | '+mb(t.index_bytes)+' | '+mb(t.total_bytes)+' |'),'','History observations represented: '+historyObservations,'',''+report.notes.join('\n\n')];
fs.writeFileSync(path.join(out,'report.md'),lines.join('\n')+'\n');
console.log(lines.join('\n'));
if(process.env.GITHUB_STEP_SUMMARY)fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY,lines.join('\n')+'\n');
sql.close();
