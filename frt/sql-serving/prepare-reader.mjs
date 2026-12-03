import fs from 'node:fs';
import path from 'node:path';
const [core,target]=process.argv.slice(2);
fs.mkdirSync(path.join(target,'vendor'),{recursive:true});
let s=fs.readFileSync(path.join(core,'web/catalog-v10-engine.js'),'utf8');
const scope='const initial=resolveScope(geos,delivery.points,new Map(),location);';
if(!s.includes(scope))throw Error('V10 scope contract changed');
s=s.replace(scope,"if(db.scope){const x=await db.scope(location);const nearby=new Set(x.nearby),observed=new Set(x.observed);return {nearby,observed,ids:new Set([...nearby,...observed]),wanted:[]};}\n      "+scope);
const anchor='  async function searchStoresPage(opts={}){';
if(!s.includes(anchor))throw Error('V10 hydration contract changed');
s=s.replace(anchor,`  async function hydrateSelected(opts,selection){
    if(!selection.selected.length)return {rows:[],total:selection.total,hasNext:false};
    await open();
    const wanted=new Set(selection.selected.map(x=>x[0]));
    const observed=new Set(selection.selected.filter(x=>x[2]).map(x=>x[0]));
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
