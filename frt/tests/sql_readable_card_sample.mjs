// Exact V10 reader on the verified historical fixture. No data leaves this runner.
import fs from 'node:fs';
import path from 'node:path';
import {DatabaseSync} from 'node:sqlite';
import {pathToFileURL} from 'node:url';
const core=path.resolve('sizing-core'),db=new DatabaseSync('sizing-input/catalog.db',{readOnly:true});
const meta=Object.fromEntries(db.prepare('SELECT key,value FROM relational_meta').all().map(r=>[r.key,JSON.parse(r.value)]));
const {v10Primitives:P}=await import(pathToFileURL(path.join(core,'web/sqlite-catalog.js')));
let engine=fs.readFileSync(path.join(core,'web/catalog-v10-engine.js'),'utf8');
const anchor='  return {open,overview,metadata:';
if(engine.split(anchor).length!==2)throw Error('Pinned reader contract changed');
engine=engine.replace(anchor,`  async function exportShops(wanted){
    await open();
    // Isolate each experimental batch from the pinned reader's bounded chunk cache.
    d.chunkCache.clear();d.cache.clear();d.uuidChunkCache.clear();d.histChunkCache.clear();blockCache.clear();
    await fullShops(wanted);
    const hist=await P.pageHistoryGroups(d,wanted.map(id=>stores.get(id)));
    const pairs=await pairsFor(new Set(wanted),{kind:"discounts"});
    await names(pairs);
    const deals=new Map(pairs.map(p=>[p[0][0]+":"+p[1][0],p]));
    const output=[];
    for(const id of wanted){
      const s=stores.get(id),shop=await d.cache.get(id);
      const cards=[],discounts=[],history=[],events=[];
      for(let ord=0;ord<shop.products.length;ord++){
        const item=shop.products[ord],card=P.productCard(s,s[11][ord],item,shop.store,d,null);
        cards.push(card);
        const p=deals.get(id+":"+ord);
        discounts.push(p?dealCard(p,null,null):null);
        const variants=P.historyVariants(d,hist.get(id)||[],ord,Math.round(Number(item.price||0)*100));
        history.push(variants.map(([f,m])=>[f,Buffer.from(m).toString("hex")]));
        events.push(P.historyEvents(d,variants));
      }
      output.push({id,store:P.storeView(d,s,null),cards,discounts,history,events});
    }
    return output;
  }
  return {exportShops,open,overview,metadata:`);
fs.writeFileSync(path.join(core,'web/catalog-v10-experiment.js'),engine);
const {createV10Catalog}=await import(pathToFileURL(path.join(core,'web/catalog-v10-experiment.js')));
const catalog=createV10Catalog({meta,query:async q=>db.prepare(q).all()});
const geos=P.unpack(db.prepare("SELECT payload FROM relational_frontend_index WHERE key='geo_stores'").get().payload);
const bounds=[0,1,10,30,60,120,250,1000,1e9];
const selected=[];
function hash(i){let x=Math.imul(i^0x9e3779b9,0x85ebca6b);x^=x>>>13;return x>>>0}
for(let i=0;i<bounds.length-1;i++){
  const group=geos.filter(g=>g[4]>=bounds[i]&&g[4]<bounds[i+1]).sort((a,b)=>hash(a[0])-hash(b[0]));
  selected.push(...group.slice(0,30).map(g=>g[0]));
}
const out=fs.openSync('sizing-output/exact-shop-sample.jsonl','w');
let n=0,hist=0,deals=0;
for(let i=0;i<selected.length;i+=8){
  const shops=await catalog.exportShops(selected.slice(i,i+8));
  for(const s of shops){
    fs.writeSync(out,JSON.stringify(s)+'\n');
    n+=s.cards.length;hist+=s.history.reduce((a,b)=>a+b.length,0);deals+=s.discounts.filter(Boolean).length;
  }
}
fs.closeSync(out);
console.log('FRT_EXACT_CARD_SAMPLE='+JSON.stringify({stores:selected.length,products:n,history_variants:hist,discount_cards:deals}));

const cases=[];
const locs=[[25.033,121.5654,5],[24.1477,120.6736,5],[23.991,121.611,5]].map(([latitude,longitude,radiusKm])=>({enabled:true,latitude,longitude,radiusKm}));
for(const loc of locs){
 for(const [kind,sort,extra] of [['global','price_asc',{}],['discounts','discount_desc',{}],['global','price_desc',{keyword:'咖啡'}]]){
   const opts={kind,sort,location:loc,page:1,pageSize:50,...extra};
   const fresh=createV10Catalog({meta,query:async q=>db.prepare(q).all()});
   const expected=await fresh.searchProductsPage(opts);
   cases.push({opts,expected});
 }
}
fs.writeFileSync('sizing-output/expected-native-pages.json',JSON.stringify(cases));
console.log('FRT_PAGE_BASELINE_CASES='+cases.length);
