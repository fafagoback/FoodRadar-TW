import fs from 'node:fs';
import path from 'node:path';
const [core,target]=process.argv.slice(2);
fs.mkdirSync(path.join(target,'vendor'),{recursive:true});
let s=fs.readFileSync(path.join(core,'web/catalog-v10-engine.js'),'utf8');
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
fs.writeFileSync(path.join(target,'catalog-v10-engine.js'),s);
fs.copyFileSync(path.join(core,'web/sqlite-catalog.js'),path.join(target,'sqlite-catalog.js'));
fs.writeFileSync(path.join(target,'sqlite-storage.js'),'export async function sqlite(){throw Error("Legacy SQLite not permitted in SQL Edge reader");}\n');
fs.writeFileSync(path.join(target,'vendor/catalog-codecs.mjs'),'export {decompress} from "npm:fzstd@0.1.1"; export {decode} from "npm:@msgpack/msgpack@3.1.3";\n');
