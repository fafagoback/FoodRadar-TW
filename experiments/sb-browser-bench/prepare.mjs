import fs from 'node:fs';
import path from 'node:path';
const [core,out]=process.argv.slice(2);
const web=path.join(core,'web');
const pointer=JSON.parse(fs.readFileSync(path.join(out,'pointer.json')));
const storage=path.join(web,'sqlite-storage.js');
let s=fs.readFileSync(storage,'utf8').replace('https://huggingface.co/datasets/hub-google/FoodRadar/resolve/main/','https://huggingface.co/datasets/hub-google/Foodradar-TW/resolve/main/');
const old='const meta=await res.json();';
if(!s.includes(old))throw Error('storage anchor');
s=s.replace(old,`const live=await res.json();
    const fixed=window.__FRT_BENCH_POINTER__;
    const meta=live.sha256===fixed.sha256?live:fixed;
    window.__FRT_BENCH_HF_MATCH__=live.sha256===fixed.sha256;`);
s=s.replace('const url=BASE+meta.path;','const url=window.__FRT_BENCH_LOCAL__?new URL("/source.db",location.href).href:BASE+meta.path;');
s=s.replace('const res=await fetchTimed(BASE+pointer,','const res=await fetchTimed(window.__FRT_BENCH_LOCAL__?"/pointer.json":BASE+pointer,');
fs.writeFileSync(storage,s);
// Add an optional server-scope adapter and page hydration entrypoint only to test copy.
const f=path.join(web,'catalog-v10-engine.js');
s=fs.readFileSync(f,'utf8');
const a='const initial=resolveScope(geos,delivery.points,new Map(),location);';
if(!s.includes(a))throw Error('scope anchor');
s=s.replace(a,`if(db.scope){
        const result=await db.scope(location);
        const nearby=new Set(result.nearby),observed=new Set(result.observed);
        return {nearby,observed,ids:new Set([...nearby,...observed]),wanted:[]};
      }
      const initial=resolveScope(geos,delivery.points,new Map(),location);`);
const anchor='  async function searchStoresPage(opts={}){';
if(!s.includes(anchor))throw Error('hydration anchor');
s=s.replace(anchor,`  // The SQL path receives only the ordered IDs from SQL and loads exact V10 cards
  // for those stores on the server. This is not an approximation of page fields.
  async function hydrateSelected(opts,selection){
    await open();
    const wanted=new Set(selection.selected.map(x=>x[0]));
    const observed=new Set(selection.selected.filter(x=>x[2]).map(x=>x[0]));
    const pairs=await pairsFor(wanted,opts);
    const byKey=new Map(pairs.map(p=>[p[0][0]+':'+p[1][0],p]));
    const selected=selection.selected.map(([id,ord])=>{
      const p=byKey.get(id+':'+ord);
      if(!p||!(p[1][4]&1))throw Error('SQL selected missing V10 product '+id+':'+ord);
      return p;
    });
    await names(selected);
    await storeDetails([...wanted]);
    await fullShops([...wanted]);
    const rows=await Promise.all(selected.map(async ([s,p])=>{
      const shop=await d.cache.get(s[0]),item=shop?.products[p[0]];
      if(!item)throw Error('Missing SQL hydration detail');
      return evidence(P.productCard(s,p,item,shop.store,d,opts.location),s,{observed},opts.location);
    }));
    return {rows,total:selection.total,hasNext:selection.total>rows.length};
  }
  async function searchStoresPage(opts={}){`);
s=s.replace('return {open,overview,metadata:', 'return {open,overview,hydrateSelected,metadata:');
fs.writeFileSync(f,s);
