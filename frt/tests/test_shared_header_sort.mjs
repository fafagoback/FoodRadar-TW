import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const html=fs.readFileSync(new URL('../../web/index.html',import.meta.url),'utf8');
const app=fs.readFileSync(new URL('../../web/app.js',import.meta.url),'utf8');
const start=app.indexOf('function bindTableHeaderSort(');
const end=app.indexOf('function syncGlobalHeaderSort(',start);
const storage=new Map();
const context=vm.createContext({window:{localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)}}});
vm.runInContext(app.slice(start,end),context);
function element(dataset={}) {
  const attrs={},handlers={},text={textContent:''},heading={setAttribute:(k,v)=>{attrs[k]=v},removeAttribute:k=>{delete attrs[k]}};
  return {dataset,attrs,text,heading,classList:{add(){},remove(){}},setAttribute:(k,v)=>{attrs[k]=v},removeAttribute:k=>{delete attrs[k]},querySelector:()=>text,closest:()=>heading,addEventListener:(k,fn)=>{handlers[k]=fn;},click:()=>handlers.click?.()};
}
const state={};
const cases=[['discounts','discountSort','discount_desc','frt','discount'],['stores','storeSort','new_desc','frt-store','store'],['products','productSort','new_desc','frt-product','product'],['promos','promoSort','price_asc','frt-promo','promo']];
for(const [tab,filter,defaultSort,prefix,storagePrefix] of cases){
  const section=html.match(new RegExp('<section id="tab-'+tab+'"[\\s\\S]*?</section>'))[0];
  assert.ok(section.includes('id="'+prefix+'-compact-sort"'));
  assert.ok(!section.includes('data-sort-control='));
  const buttons=[...section.matchAll(/data-frt-(discount|table)-sort="([^"]+)"/g)].map(([,kind,key])=>element(kind==='table'?{frtTableSort:key}:{frtDiscountSort:key}));
  const keyOf=b=>b.dataset.frtTableSort||b.dataset.frtDiscountSort;
  assert.ok(buttons.length>=5);
  const ids=Object.fromEntries(['multi-toggle','multi-clear','multi-readout'].map(k=>[prefix+'-'+k,element()]));
  const root={querySelectorAll:()=>buttons,getElementById:k=>ids[k]};
  let pages=[];
  const config={tabId:'tab-'+tab,filter,defaultSort,prefix,storageKey:'frt_'+storagePrefix+'_sort_v1'};
  const bind=()=>context.bindTableHeaderSort(p=>pages.push(p),config,state,root);
  const ctrl=bind();
  assert.equal(state[filter],defaultSort);
  const other=buttons.find(b=>!defaultSort.startsWith(keyOf(b)+'_'));
  other.click();assert.equal(state[filter],keyOf(other)+'_desc');
  other.click();assert.equal(state[filter],keyOf(other)+'_asc');
  ids[prefix+'-multi-toggle'].click();
  const second=buttons.find(b=>b!==other);second.click();
  assert.equal(state[filter],keyOf(other)+'_asc,'+keyOf(second)+'_desc');
  assert.equal(second.dataset.rank,'2');
  assert.equal(bind().getSnapshot().rules.length,2);
  ids[prefix+'-multi-clear'].click();
  assert.equal(state[filter],defaultSort);
  assert.ok(pages.every(p=>p===1));
}
const ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(x=>x[1]);assert.equal(new Set(ids).size,ids.length);
console.log('Shared four-tab header sorting, independent storage, clear and pagination reset PASS');
