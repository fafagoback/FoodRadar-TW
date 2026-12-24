const {test}=require('node:test'), assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto').webcrypto;
function runtime(config={},host='localhost',existing=new Map()){
 const emitted=[],scheduled=[];
 const ctx={console:{debug:(_,x)=>emitted.push(x)},crypto,performance,Date,URL,location:{hostname:host,protocol:'https:',pathname:'/',search:'',hash:'',origin:'https://'+host,reload(){}},navigator:{userAgent:'Chrome'},document:{referrer:'https://google.com/search?q=private',hidden:false},localStorage:{getItem:k=>existing.get(k)||null,setItem:(k,v)=>existing.set(k,v),removeItem:k=>existing.delete(k)},setTimeout:f=>scheduled.push(f)};
 ctx.window=ctx;
 ctx.FRT_ANALYTICS_CONFIG={enabled:true,debug:true,hosts:['discount.monsterport.com'],...config};
 vm.createContext(ctx);
 ['analytics-schema.js','analytics.js'].forEach(name=>vm.runInContext(fs.readFileSync(path.join(__dirname,'..',name),'utf8'),ctx));
 return {api:ctx.analytics,emitted,ctx,scheduled,existing};
}
test('32 declared events and debug no vendor or persisted identity',()=>{
 const {api,ctx,emitted,existing,scheduled}=runtime();
 assert.equal(Object.keys(ctx.FRT_ANALYTICS_SCHEMA).length,32);
 assert.ok(api.isActive());assert.equal(emitted.length,3);assert.equal(existing.size,0);assert.equal(scheduled.length,0);
});
test('disabled and non-production hosts fail closed',()=>{
 for(const r of [runtime({enabled:false}),runtime({debug:false},'mirror.github.io')]){assert.equal(r.api.isActive(),false);assert.equal(r.emitted.length,0);assert.equal(r.scheduled.length,0)}
});
test('safe keyword and PII, unknown event and fields rejected',()=>{
 const {api,emitted}=runtime();
 assert.equal(api.cleanKeyword('雞肉飯').keyword,'雞肉飯');assert.equal(api.cleanKeyword('電話0912345678').keyword,'[redacted_pii]');
 assert.equal(api.cleanKeyword('台北市信義路1號').keyword,'[redacted_pii]');
 const n=emitted.length;api.track('arbitrary',{secret:'x'});assert.equal(emitted.length,n);
 api.track('keyword_searched',{keyword:'foo@example.com',address:'secret',latitude:25});
 const e=emitted.at(-1);assert.equal(e.properties.keyword,'[redacted_pii]');assert.equal(e.properties.address,undefined);assert.equal(e.properties.latitude,undefined);
});
test('value once per session, page dedup',()=>{
 const {api,emitted}=runtime();
 api.valueReached('q1');api.valueReached('q2');api.page('discounts');api.page('discounts');
 assert.equal(emitted.filter(e=>e.event_name==='value_reached').length,1);
 assert.equal(emitted.filter(e=>e.event_name==='section_viewed').length,2);
});
test('persistent session reused on refresh and opt out',()=>{
 const store=new Map();const a=runtime({debug:false},'discount.monsterport.com',store);
 const b=runtime({debug:false},'discount.monsterport.com',store);
 assert.equal(a.existing.get('frt.analytics.visitor'),b.existing.get('frt.analytics.visitor'));
 assert.equal(JSON.parse(store.get('frt.analytics.session')).visitor,JSON.parse(store.get('frt.analytics.visitor')));
 b.api.optOut(true);assert.equal(b.api.isActive(),false);assert.equal(store.has('frt.analytics.visitor'),false);
});
