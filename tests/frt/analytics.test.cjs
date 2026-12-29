const {test}=require('node:test'), assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto').webcrypto;
function runtime(config={},host='localhost',existing=new Map(),options={}){
 const emitted=[],scheduled=[];
 const ctx={console:{debug:(_,x)=>emitted.push(x)},crypto,performance,Date,URL,location:{hostname:host,protocol:'https:',pathname:'/',search:'',hash:'',origin:'https://'+host,reload(){}},navigator:{userAgent:'Chrome'},document:{referrer:'https://google.com/search?q=private',hidden:false,hasFocus:()=>true,createElement:()=>({}),head:{append(e){e.onload?.()}}},localStorage:{getItem:k=>existing.get(k)||null,setItem:(k,v)=>existing.set(k,v),removeItem:k=>existing.delete(k)},setTimeout:f=>scheduled.push(f)};
 ctx.window=ctx;Object.assign(ctx,options.globals||{});Object.assign(ctx.location,options.location||{});
 ctx.FRT_ANALYTICS_CONFIG={enabled:true,debug:true,hosts:['discount.monsterport.com'],...config};
 vm.createContext(ctx);
 ['analytics-schema.js','analytics.js'].forEach(name=>{let source=fs.readFileSync(path.join(__dirname,'..','..','web','frt-'+name),'utf8');if(options.fakeVendor&&name==='analytics.js')source=source.replace("import('./frt-posthog-vendor.js')","Promise.resolve({default:__fakePh})").replace("import('./frt-vitals-vendor.js')","Promise.resolve({onCLS(){},onLCP(){},onINP(){}})");vm.runInContext(source,ctx)});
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
 const store=new Map();const a=runtime({debug:false,ga4_id:'G-TEST123'},'discount.monsterport.com',store);
 const b=runtime({debug:false,ga4_id:'G-TEST123'},'discount.monsterport.com',store);
 assert.equal(a.existing.get('frt.analytics.visitor'),b.existing.get('frt.analytics.visitor'));
 assert.equal(JSON.parse(store.get('frt.analytics.session')).visitor,JSON.parse(store.get('frt.analytics.visitor')));
 b.api.optOut(true);assert.equal(b.api.isActive(),false);assert.equal(store.has('frt.analytics.visitor'),false);
});
test('production without any configured provider remains disabled',()=>{
 const r=runtime({debug:false},'discount.monsterport.com');
 assert.equal(r.api.isActive(),false);
 assert.equal(r.existing.size,0);
});
test('schema types, enum, and integer ranges are strictly projected',()=>{
 const {api,emitted}=runtime();
 api.track('location_searched',{request_id:'q1',method:'secret',success:'true',radius_km:6,location_region:'25.12345'});
 const p=emitted.at(-1).properties;
 for(const name of ['method','success','radius_km','location_region'])assert.equal(p[name],undefined);
 api.track('search_completed',{query_id:'q1',status:'success',result_count:1.2,result_count_status:'known',duration_ms:4});
 assert.equal(emitted.at(-1).properties.result_count,undefined);
 assert.equal(emitted.at(-1).properties.status,'success');
});
test('dedupe errors without suppressing distinct requests',()=>{
 const {api,emitted}=runtime();
 for(const request_id of ['r1','r1','r2'])api.track('app_error_occurred',{request_id,error_source:'api',error_reason:'data_load_failed'});
 assert.equal(emitted.filter(e=>e.event_name==='app_error_occurred').length,2);
});
test('stable sampling core eligibility includes impression population',()=>{
 const {api,emitted}=runtime({event_sample_rate:0,impression_sample_rate:1});
 assert.equal(api.sampleImpressions(),false);
 assert.equal(emitted[0].core_sample_rate,0);
});
test('debug experiment assignment and visible exposure are stable, no persistence',()=>{
 const {api,emitted,existing}=runtime({experiments_enabled:true});
 const exp={enabled:true,id:'test',version:'v1',variants:['a','b'],start:'2000-01-01',end:'2099-01-01'};
 const p=api.assign(exp);assert.ok(p);assert.equal(api.assign(exp).variant,p.variant);
 api.expose({...p,variant:p.variant==='a'?'b':'a'});api.expose(p);api.expose(p);
 assert.equal(emitted.filter(e=>e.event_name==='experiment_assigned').length,1);
 assert.equal(emitted.filter(e=>e.event_name==='experiment_exposed').length,1);
 assert.equal(existing.size,0);
});
test('optional vendor transport is not loaded before consent and does not activate on URL parameters',()=>{
 const r=runtime({debug:false,ga4_id:'G-TEST123'},'discount.monsterport.com',new Map([['frt.analytics.optout','true']]));
 assert.equal(r.api.isActive(),false);assert.equal(r.scheduled.length,0);
});
test('unknown URL parameter prevents any collection on production',()=>{
 const r=runtime({debug:false,ga4_id:'G-TEST123'},'discount.monsterport.com',new Map(),{location:{search:'?address=secret'}});
 assert.equal(r.api.isActive(),false);assert.equal(r.scheduled.length,0);
});
test('actual GA adapter projects only low-cardinality fields',async()=>{
 const r=runtime({debug:false,ga4_id:'G-TEST123'},'discount.monsterport.com');
 r.scheduled.forEach(fn=>fn());await new Promise(resolve=>setImmediate(resolve));
 r.api.track('deal_clicked',{public_store_id:'private_id',public_item_id:'private_id',query_id:'private_query',action_name:'outbound_order',discount_band:'50_plus'});
 const commands=r.ctx.dataLayer;
 const globalPageViewSetting=commands.findIndex(x=>x[0]==='set'&&x[1].send_page_view===false);
 assert.ok(globalPageViewSetting>=0 && globalPageViewSetting<commands.findIndex(x=>x[0]==='js'));
 const call=r.ctx.dataLayer.find(x=>x[0]==='event'&&x[1]==='deal_clicked');
 assert.ok(call);assert.equal(Object.prototype.toString.call(call),'[object Arguments]');assert.equal(call[2].action_name,'outbound_order');assert.equal(call[2].public_store_id,undefined);
 assert.ok(!JSON.stringify(r.ctx.dataLayer).includes('private'));
 r.api.optOut(true);
 const n=r.ctx.dataLayer.length;r.api.track('deal_clicked',{action_name:'item_link'});
 assert.equal(r.ctx.dataLayer.length,n);
});
test('PostHog transport before_send blocks unregistered and auto-collected payload properties',async()=>{
 let config;const out=[];
 const fake={init(_,c){config=c},capture(event,properties){const e=config.before_send({event,properties:{...properties,$current_url:'https://example.com/?secret=1',$referrer:'private',latitude:25,body:'private'}});if(e)out.push(e)},opt_out_capturing(){}};
 const r=runtime({debug:false,posthog_key:'phc_TEST123',posthog_host:'https://us.i.posthog.com'},'discount.monsterport.com',new Map(),{fakeVendor:true,globals:{__fakePh:fake}});
 r.scheduled.forEach(fn=>fn());await new Promise(resolve=>setImmediate(resolve));
 assert.ok(config);assert.equal(config.autocapture,false);assert.equal(config.disable_session_recording,true);
 assert.equal(config.before_send({event:'$autocapture',properties:{}}),null);
 r.api.track('deal_clicked',{public_store_id:'test_id',public_item_id:'test_product',action_name:'item_link',latitude:25});
 const e=out.find(x=>x.event==='deal_clicked');assert.ok(e);assert.equal(e.properties.public_store_id,'test_id');assert.equal(e.properties.latitude,undefined);assert.equal(e.properties.body,undefined);assert.equal(e.properties.$referrer,undefined);assert.equal(e.properties.$current_url,'https://discount.monsterport.com/');assert.equal(e.properties.$geoip_disable,true);
});
test('one focused tab owns engagement lease, release transfers ownership',()=>{
 const s=new Map();const c={debug:false,ga4_id:'G-TEST123'};
 const a=runtime(c,'discount.monsterport.com',s),b=runtime(c,'discount.monsterport.com',s);
 assert.equal(a.api.ownsEngagement(),true);assert.equal(b.api.ownsEngagement(),false);
 a.api.releaseEngagement();assert.equal(b.api.ownsEngagement(),true);
});
test('food-like free text with a personal name is redacted, new recognizable food combinations survive',()=>{
 const {api}=runtime();
 assert.equal(api.cleanKeyword('王小明雞肉飯').is_redacted,true);
 assert.equal(api.cleanKeyword('黑松露雞肉飯').keyword,'黑松露雞肉飯');
 assert.equal(api.cleanKeyword('椒麻雞肉飯').is_redacted,false);
});
test('free-form error and cancellation fields cannot transmit user text',()=>{
 const {api,emitted}=runtime();
 api.track('location_searched',{request_id:'fixture_id',method:'geolocation',success:false,duration_ms:20,error_reason:'private_name'});
 assert.equal(emitted.at(-1).properties.error_reason,undefined);
 api.track('location_cancelled',{request_id:'fixture_id',method:'geolocation',duration_ms:20,reason:'user_cancelled'});
 assert.equal(emitted.at(-1).properties.reason,'user_cancelled');
});
test('long food-like input is redacted before vocabulary matching',()=>{
 const {api}=runtime();
 const keyword='\u96de\u8089'.repeat(100)+'!';
 const cleaned=api.cleanKeyword(keyword);
 assert.equal(cleaned.keyword,'[redacted_pii]');
 assert.equal(cleaned.keyword_length,keyword.length);
 assert.equal(cleaned.is_redacted,true);
});
