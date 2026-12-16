import fs from 'node:fs';
import path from 'node:path';
const [core,target]=process.argv.slice(2);
fs.mkdirSync(path.join(target,'vendor'),{recursive:true});
let s=fs.readFileSync(path.join(core,'web/catalog-v10-engine.js'),'utf8');
const scopeStart=s.indexOf('export function resolveScope('),scopeEnd=s.indexOf('export function decodeV10Block(',scopeStart);
if(scopeStart<0||scopeEnd<0)throw Error('V10 scope contract changed');
const scopeHelper=fs.readFileSync(new URL('./scope.mjs',import.meta.url),'utf8').replace(/^export /gm,'');
const root=path.resolve(path.dirname(new URL(import.meta.url).pathname),'../..');
const seed=fs.readFileSync(path.join(root,JSON.parse(fs.readFileSync(path.join(root,'config.json'),'utf8')).scan_points_csv),'utf8');
s=s.slice(0,scopeStart)+scopeHelper+'\nconst frtRegions=parseFRTRegions('+JSON.stringify(seed)+');const frtMeshCache=new WeakMap();\nexport function resolveScope(geos,points,observedByPoint,location){let mesh=frtMeshCache.get(points);if(!mesh){mesh=buildFRTTriangles(points,frtRegions,P.distance);frtMeshCache.set(points,mesh);}return resolveFRTScope(geos,points,observedByPoint,location,P.distance,mesh);}\n\n'+s.slice(scopeEnd);
const scope='const initial=resolveScope(geos,delivery.points,new Map(),location);';
if(!s.includes(scope))throw Error('V10 scope contract changed');
s=s.replace(scope,"if(db.scope){const x=await db.scope(location);const nearby=new Set(x.nearby),observed=new Set(x.observed);return {nearby,observed,ids:new Set([...nearby,...observed]),wanted:[]};}\n      "+scope);
// Sparse page hydration does not need the entire nationwide geo directory.
const replace=(a,b)=>{if(s.split(a).length!==2)throw Error("V10 sparse contract changed: "+a.slice(0,70));s=s.replace(a,()=>b);};
replace('const [geo,mf,dp]=await readIndex(["geo_stores","geo_manifest","delivery_points"]);','const [geo,mf,dp]=db.sparse?[[],...await readIndex(["geo_manifest","delivery_points"])]:await readIndex(["geo_stores","geo_manifest","delivery_points"]);');
replace('if(geos.size!==db.meta.counts.stores)','if(!db.sparse&&geos.size!==db.meta.counts.stores)');
replace('const st=storeRows.get(id),h=storeHeaders.get(id),s=stores.get(id);','const st=storeRows.get(id),h=storeHeaders.get(id);if(db.sparse&&st&&!stores.has(id))stores.set(id,[id,null,null,null,st.lat,st.lon,st.rating,null,st.active,null,null,[],null,null,0,0,0,0,0]);const s=stores.get(id);');
replace('    const out=[];\n    // Fetch bounded batches','    const out=[];\n    if(db.projectedPairs&&!isDrop(opts)){\n      for(const row of await db.projectedPairs([...wanted])){\n        const id=Number(row.store_id),st=stores.get(id);\n        if(!st)throw Error("Missing sparse store");\n        for(let i=0;i<row.name_ids.length;i++){\n          const f=row.flags[i],pid=row.price_ids[i],pr=d.prices.get(pid);\n          if(!pr)throw Error("Missing projected price");\n          if(opts.kind==="newProducts"&&!(f&16))continue;\n          if((opts.kind==="promos"||(opts.kind==="global"&&opts.sort==="promo_only"))&&!(f&64))continue;\n          const p=[i,row.name_ids[i],row.category_ids[i],pid,f&15,row.discount_pct[i],row.savings[i],token(d.compactMeta.ts,row.seen_ids[i])||"", (f>>4)&1,(f>>5)&1,(f>>6)&1,pr.promotion||"",(f&128)&&pr.effective_cents>0?Number(pr.effective_cents):null,row.verified_pct[i]];\n          out.push([st,p,null,null,token(d.compactMeta.ts,row.first_ids[i])]);\n        }\n      }\n      return out;\n    }\n    // Fetch bounded batches');

const anchor='  async function searchStoresPage(opts={}){';
if(!s.includes(anchor))throw Error('V10 hydration contract changed');
s=s.replace(anchor,`  async function hydrateSelected(opts,selection){
    if(!selection.selected.length)return {rows:[],total:selection.total,hasNext:false};
    await open();
    const wanted=new Set(selection.selected.map(x=>x[0]));
    const observed=new Set(selection.selected.filter(x=>x[2]).map(x=>x[0]));
    await storeDetails([...wanted]);
    const pairs=await pairsFor(wanted,opts);
    const byKey=new Map(pairs.map(p=>[p[0][0]+':'+p[1][0],p]));
    const selected=selection.selected.map(([id,ord])=>{
      const p=byKey.get(id+':'+ord);
      if(!p||!(p[1][4]&1))throw Error('SQL selected missing V10 product');
      return p;
    });
    await names(selected);
    await storeDetails([...wanted]);
    let rows;
    if(opts.kind==="discounts")rows=selected.map(p=>dealCard(p,{observed},opts.location));
    else{
      await fullShops([...wanted]);
      rows=await Promise.all(selected.map(async ([s,p,date])=>{
        const shop=await d.cache.get(s[0]),item=shop?.products[p[0]];
        if(!item)throw Error('Missing SQL hydration detail');
        const card=P.productCard(s,p,item,shop.store,d,opts.location);
        if(opts.kind==="newProducts")card.listing_started_at=card.first_seen;
        if(isDrop(opts))card.discount_started_at=date;
        return evidence(card,s,{observed},opts.location);
      }));
    }
    return {rows,total:selection.total,hasNext:roundPage(opts.page)*pageSize(opts.pageSize)<selection.total};
  }
  async function searchStoresPage(opts={}){`);
if(!s.includes('return {open,overview,metadata:'))throw Error('V10 return contract changed');
s=s.replace('return {open,overview,metadata:', 'return {open,overview,hydrateSelected,metadata:');
// Exact sparse detail decoder; keep the upstream reader unchanged outside the SQL service.
for(const [a,b] of [["    await fullShops([...wanted]);","    d.selectedOrdinals=new Map();\n      for(const [st,p] of selected){if(!d.selectedOrdinals.has(st[0]))d.selectedOrdinals.set(st[0],new Set());d.selectedOrdinals.get(st[0]).add(p[0]);}\n      await fullShops([...wanted]);"],["    await names(rows);\n    for(const [s,p] of rows)","    await names(d.selectedOrdinals?rows.filter(([s,p])=>d.selectedOrdinals.get(s[0])?.has(p[0])):rows);\n    for(const [s,p] of rows)"],["    if(db.projectedPairs&&!isDrop(opts)){","    if(db.projectedPairs&&!isDrop(opts)){"],["    await fullShops([id]);","    await storeDetails([id]);\n    await fullShops([id]);"],["    const selected=selection.selected.map(([id,ord])=>{","    const selected=selection.selected.map(([id,ord])=>{"]]){if(s.split(a).length!==2)throw Error("Sparse engine contract changed");s=s.replace(a,()=>b);}
let p=fs.readFileSync(path.join(core,'web/sqlite-catalog.js'),'utf8');
for(const [a,b] of [["function unpackUuids122(pack){\n  const [n,tagsRaw,pbitsRaw,ex]=pack;\n  const tags=new Uint8Array(tagsRaw),pbits=new Uint8Array(pbitsRaw),out=new Array(n);\n  let bitbuf=0n,bitlen=0,bi=0,exi=0;\n  const M122=(1n<<122n)-1n,M62=(1n<<62n)-1n;\n  for(let i=0;i<n;i++){\n    const t=tags[i];\n    if(t===2){out[i]=uuid(ex[exi++]);}\n    else{\n      while(bitlen<122){bitbuf=(bitbuf<<8n)|BigInt(pbits[bi++]);bitlen+=8;}\n      const shift=BigInt(bitlen-122);\n      const val122=(bitbuf>>shift)&M122;\n      bitlen-=122;\n      bitbuf&=(1n<<shift)-1n;\n      const v128=((val122>>74n)<<80n)|(BigInt(4+t)<<76n)|(((val122>>62n)&0xFFFn)<<64n)|(2n<<62n)|(val122&M62);\n      const h=v128.toString(16).padStart(32,\"0\");\n      out[i]=`${h.slice(0,8)}-${h.slice(8,12)}-${h.slice(12,16)}-${h.slice(16,20)}-${h.slice(20)}`;\n    }\n  }\n  return out;\n}\n","// Decode only requested UUIDs. No BigInt allocation per UUID in a 96-store chunk.\nfunction unpackUuids122(pack){\n  const [n,tagsRaw,pbitsRaw,ex]=pack;\n  const tags=new Uint8Array(tagsRaw),bits=new Uint8Array(pbitsRaw),exceptions=new Uint32Array(n);\n  let skipped=0;\n  for(let i=0;i<n;i++){exceptions[i]=skipped;if(tags[i]===2)skipped++;}\n  const cache=new Map(),hex=Array.from({length:256},(_,i)=>i.toString(16).padStart(2,\"0\"));\n  const byte=(offset,count)=>(((bits[offset>>3]||0)<<8)|(bits[(offset>>3)+1]||0))>>(16-(offset&7)-count)&((1<<count)-1);\n  const get=i=>{\n    if(!Number.isInteger(i)||i<0||i>=n)return undefined;\n    if(cache.has(i))return cache.get(i);\n    let h;\n    if(tags[i]===2)h=uuid(ex[exceptions[i]]);\n    else{\n      const base=(i-exceptions[i])*122;let raw=\"\";\n      for(let j=0;j<6;j++)raw+=hex[byte(base+j*8,8)];\n      raw+=hex[((4+tags[i])<<4)|byte(base+48,4)]+hex[byte(base+52,8)]+hex[128|byte(base+60,6)];\n      for(let j=0;j<7;j++)raw+=hex[byte(base+66+j*8,8)];\n      h=raw.slice(0,8)+\"-\"+raw.slice(8,12)+\"-\"+raw.slice(12,16)+\"-\"+raw.slice(16,20)+\"-\"+raw.slice(20);\n    }\n    cache.set(i,h);return h;\n  };\n  return new Proxy({length:n},{get:(target,k)=>k===\"length\"?n:typeof k===\"string\"&&/^\\d+$/.test(k)?get(Number(k)):Reflect.get(target,k)});\n}\n// Decode front-coded bytes once but defer expensive CJK expansion until requested.\nfunction lazyStringDict(raw,cjk){\n  if(!cjk)return unpackStringDict(raw,cjk);\n  const bytes=frontDecodeBytes(raw),cache=new Map();\n  return new Proxy({length:bytes.length},{get:(target,k)=>{\n    if(k===\"length\")return bytes.length;\n    if(typeof k!==\"string\"||!/^\\d+$/.test(k))return Reflect.get(target,k);\n    const i=Number(k);if(i>=bytes.length)return undefined;\n    if(!cache.has(i))cache.set(i,adaptiveCjkDecode(bytes[i],cjk[0],cjk[1]));\n    return cache.get(i);\n  }});\n}\n"],["d.sharedDescs=rows.length?unpackStringDict(unpack(rows[0].payload),d.cjkPair):[];","d.sharedDescs=rows.length?lazyStringDict(unpack(rows[0].payload),d.cjkPair):[];"],["const chunkDescs=unpackStringDict(descPack,cjkPair);","const chunkDescs=lazyStringDict(descPack,cjkPair);"],["  const n=s[11].length,nRep=chunk.repUuids.length;","  const n=s[11].length,nRep=chunk.repUuids.length,selected=d.selectedOrdinals?.get(Number(s[0]));"],["    if((isSeq[i>>3]>>(i&7))&1)puuids[i]=chunk.seqUuids[seqCursor++];\n    else{\n      const r=nonSeqRefs[nonSeqCursor++];\n      puuids[i]=r<nRep?chunk.repUuids[r]:resolveSharedUuid(d,r-nRep);\n    }","    if((isSeq[i>>3]>>(i&7))&1){const pos=seqCursor++;if(!selected||selected.has(i))puuids[i]=chunk.seqUuids[pos];}\n    else{\n      const r=nonSeqRefs[nonSeqCursor++];\n      if(!selected||selected.has(i))puuids[i]=r<nRep?chunk.repUuids[r]:resolveSharedUuid(d,r-nRep);\n    }"],["  for(let i=0;i<n;i++){\n    const pIdxRow=s[11][i],bf=cols.bflags[i],pr=d.prices.get(Number(pIdxRow[3]));","  for(let i=0;i<n;i++){\n    if(selected&&!selected.has(i))continue;\n    const pIdxRow=s[11][i],bf=cols.bflags[i],pr=d.prices.get(Number(pIdxRow[3]));"]]){if(p.split(a).length!==2)throw Error("Sparse codec contract changed");p=p.replace(a,()=>b);}
fs.writeFileSync(path.join(target,'catalog-v10-engine.js'),s);
fs.writeFileSync(path.join(target,'sqlite-catalog.js'),p);
fs.writeFileSync(path.join(target,'sqlite-storage.js'),'export async function sqlite(){throw Error("Legacy SQLite not permitted in SQL Edge reader");}\n');
fs.writeFileSync(path.join(target,'vendor/catalog-codecs.mjs'),'export {decompress} from "npm:fzstd@0.1.1"; export {decode} from "npm:@msgpack/msgpack@3.1.3";\n');

for(const file of ["blob-storage.ts","blob-layout.mjs"])fs.copyFileSync(path.join(path.dirname(new URL(import.meta.url).pathname),file),path.join(target,file));
