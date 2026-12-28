/* CI integration: official PostHog SDK in a DOM emulator; all HTTP blocked. No browser, no real analytics events. */
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {JSDOM,VirtualConsole}=require('jsdom'),esbuild=require('esbuild');
const ROOT=path.join(__dirname,'..','..','web');
(async()=>{
 const dom=new JSDOM('<!doctype html><html><head></head><body></body></html>',{url:'https://discount.monsterport.com/',referrer:'https://example.com/?private=do_not_send',runScripts:'outside-only',virtualConsole:new VirtualConsole()});
 const w=dom.window,requests=[];
 // Reject all network paths: this is an isolated SDK transport shape test.
 w.fetch=async (url,opts)=>{requests.push({url:String(url),method:opts?.method||'GET'});return {ok:true,status:200,text:async()=>'{}',json:async()=>({})}};
 class MockXHR{
  open(method,url){this.method=method;this.url=url;}
  setRequestHeader(){}
  getAllResponseHeaders(){return 'content-type: application/json';}
  getResponseHeader(){return 'application/json';}
  abort(){}
  send(body){requests.push({url:String(this.url),method:this.method,body});this.readyState=4;this.status=200;this.responseText='{}';this.response='{}';this.onreadystatechange?.();this.onload?.();}
 }
 w.XMLHttpRequest=MockXHR;
 Object.defineProperty(w.navigator,'sendBeacon',{value:(url,body)=>{requests.push({url:String(url),method:'BEACON',body});return true;}});
 w.FRT_ANALYTICS_CONFIG={enabled:true,debug:false,hosts:['discount.monsterport.com'],posthog_key:'phc_TEST123',posthog_host:'https://us.i.posthog.com',event_sample_rate:1,impression_sample_rate:1};
 const entry=await esbuild.build({stdin:{contents:"import posthog from 'posthog-js'; window.__actualPostHog=posthog;",resolveDir:process.cwd()},bundle:true,format:'iife',write:false,platform:'browser'});
 w.eval(entry.outputFiles[0].text);
 const ph=w.__actualPostHog;assert.ok(ph&&typeof ph.capture==='function');
 const original=ph.capture.bind(ph),events=[];
 ph.capture=(...args)=>{const result=original(...args);events.push({name:args[0],result});return result;};
 w.eval(fs.readFileSync(path.join(ROOT,'frt-analytics-schema.js'),'utf8'));
 let source=fs.readFileSync(path.join(ROOT,'frt-analytics.js'),'utf8');
 source=source.replace("import('./frt-posthog-vendor.js')","Promise.resolve({default:window.__actualPostHog})").replace("import('./frt-vitals-vendor.js')","Promise.resolve({onCLS(){},onLCP(){},onINP(){}})");
 w.eval(source);
 await new Promise(r=>setTimeout(r,150));
 w.analytics.track('deal_clicked',{public_store_id:'fixture_store',public_item_id:'fixture_item',action_name:'item_link',latitude:25.125,email:'private@example.com',keyword:'hidden'});
 const x=events.find(e=>e.name==='deal_clicked');
 assert.ok(x?.result,'real SDK must return captured event');
 assert.equal(x.result.properties.public_store_id,'fixture_store');
 assert.equal(x.result.properties.product,'frt');
 assert.equal(x.result.properties.$geoip_disable,true);
 assert.equal(x.result.properties.$current_url,'https://discount.monsterport.com/');
 for(const name of ['latitude','email','keyword','$referrer','$initial_referrer','$set','$set_once','$ip'])assert.equal(x.result.properties[name],undefined,'Unexpected SDK payload property: '+name);
 assert.equal(ph.capture('$autocapture',{$current_url:'https://example.com/private'}),undefined);
 w.analytics.optOut(true);
 assert.ok(!w.analytics.isActive());
 console.log('Official PostHog SDK integration passed; no live HTTP requests.');
 dom.window.close();
})().catch(e=>{console.error(e);process.exit(1)});
