/* FRT canonical analytics API. No dependency on product data or application startup. */
(() => {
  'use strict';
  const c=window.FRT_ANALYTICS_CONFIG||{}, schema=window.FRT_ANALYTICS_SCHEMA||{};
  const start=()=>performance.now(), now=()=>Date.now();
  const uuid=()=>crypto.randomUUID?.()||Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('');
  const panels=new Set(['location','discounts','stores','products','promos','global_search','about']);
  const codes=/^[a-z0-9_][a-z0-9_.:-]{0,99}$/i;
  const flagFields=new Set(['success','remember_location','is_redacted','is_zero_result','expanded','exposure_eligible']);
  const numericFields=new Set(['duration_ms','time_to_value_ms','visible_duration_ms','active_duration_ms','scroll_depth','radius_km','search_radius_km','store_count','result_count','keyword_length','discount_rate','savings_amount','position_index','row_count','group_count','from_page','to_page','metric_value','click_count']);
  const textFields=new Set(['store_name','item_name']);
  const cleanKeyword=raw=>{
    const normalized=String(raw||'').normalize('NFKC').trim();
    const unsafe=normalized.length>24||/[0-9@:/\\+\n\r]|[縣市區鄉鎮村里路街巷弄號樓]|(?:先生|小姐|聯絡|電話|地址|姓名)/u.test(normalized);
    const food=/(飯|麵|麺|湯|茶|咖啡|奶|餅|蛋|肉|雞|牛|豬|魚|蝦|豆|菜|堡|披薩|火鍋|壽司|便當|果汁|飲料|可樂|麥當勞|肯德基|星巴克|全家|全聯|滷味|水餃|甜點|冰淇淋|pizza|burger|coffee|sushi)/iu.test(normalized);
    return {keyword:!unsafe&&food&&/^[\p{L}\s-]+$/u.test(normalized)?normalized:'[redacted_pii]',keyword_length:normalized.length,is_redacted:unsafe||!food||!/^[\p{L}\s-]+$/u.test(normalized)};
  };
  const bucket=(s)=>{let h=2166136261;for(const x of String(s)){h=Math.imul(h^x.charCodeAt(0),16777619);}return (h>>>0)/4294967296;};
  const rate=(key,fallback)=>Number.isFinite(c[key])?Math.max(0,Math.min(1,c[key])):fallback;
  const read=k=>{try{return JSON.parse(localStorage.getItem('frt.analytics.'+k)||'null')}catch{return null}};
  let storageOK=true;
  const write=(k,v)=>{try{localStorage.setItem('frt.analytics.'+k,JSON.stringify(v));return true}catch{storageOK=false;return false}};
  const remove=k=>{try{localStorage.removeItem('frt.analytics.'+k)}catch{}};
  const safePath=()=>location.pathname.includes('about')?'/about':'/';
  const source=()=>{try{const h=new URL(document.referrer).hostname.toLowerCase();return h.includes('google.')?'search':h.endsWith('threads.net')||h.endsWith('threads.com')?'threads':h.endsWith('ptt.cc')?'ptt':h?'referral':'direct'}catch{return 'direct'}};
  const browser=()=>/Line\//i.test(navigator.userAgent)?'line':/FBAN|FBAV|Instagram|;\s*wv\b/i.test(navigator.userAgent)?'in_app':/CriOS|Chrome/i.test(navigator.userAgent)?'chrome':/Safari/i.test(navigator.userAgent)?'safari':'other';
  let initialized=false, active=false, visitor=null, session=null, pageId=null, panel='location', generation, member, provider={}, prospect=[], first=false;
  const seen=new Set();
  const permitted=()=>!!c.enabled&&((c.debug&&['localhost','127.0.0.1','::1'].includes(location.hostname))||(!c.debug&&(c.hosts||[]).includes(location.hostname)&&location.protocol==='https:'&&!location.search&&!location.hash))&&read('optout')!==true&&navigator.globalPrivacyControl!==true;
  const gaFields=new Set(['method','success','duration_ms','error_reason','load_type','status','value_type','time_to_value_ms','action_name','destination_type','discount_band','panel','error_source']);
  function clean(field,v){
    if(v==null)return undefined;
    if(flagFields.has(field))return typeof v==='boolean'?v:undefined;
    if(numericFields.has(field))return typeof v==='number'&&Number.isFinite(v)&&v>=0&&(!field.includes('radius')||v>=0.1&&v<=5)?v:undefined;
    if(field==='keyword')return cleanKeyword(v).keyword;
    if(field==='entry_path')return v==='/about'?v:'/';
    if(field==='outbound_url')return ['https://www.google.com','https://maps.google.com','https://www.ubereats.com'].includes(v)?v:undefined;
    if(field==='active_filters'||field==='sort_rules'){
      if(!v||typeof v!=='object')return undefined;
      return Object.fromEntries(Object.entries(v).filter(([k,x])=>/^(panel|discountMinPct|discountMinSavings|(?:discount|store|product|promo|global)Sort|sort_rules)$/.test(k)&&(typeof x==='number'||typeof x==='string'&&codes.test(x))));
    }
    if(field==='items')return Array.isArray(v)?v.slice(0,20).map(row=>Object.fromEntries(['impression_id','public_store_id','public_item_id','position_index','discount_band'].map(k=>[k,clean(k,row?.[k])]).filter(([,x])=>x!==undefined))):undefined;
    if(textFields.has(field))return undefined; // Public IDs suffice; never forward uncontrolled text.
    return typeof v==='string'&&codes.test(v)?v:undefined;
  }
  function createSession(){
    const prior=c.debug?session:read('session');
    if(prior?.visitor===visitor&&now()-prior.last<((c.session_timeout_min||30)*60000)){session=prior;return false;}
    session={id:uuid(),visitor,last:now(),started:now(),source:source(),value:false};
    if(!c.debug)write('session',session);return true;
  }
  function touch(){
    if(!active)return;
    if(createSession())emit('session_started',{landing_panel:panel,source_category:session.source,entry_path:safePath()});
    session.last=now();if(!c.debug)write('session',session);
  }
  function send(event){
    if(c.debug){console.debug('[FRT analytics]',event);return;}
    const name=event.event_name;
    const postRate=event.sample_rate;
    if(bucket(visitor+':core')<rate('event_sample_rate',1)&&bucket(visitor+':'+event.sample_stream)<postRate){
      if(provider.posthog)provider.posthog(event);
      else if(c.posthog_key&&prospect.length<100)prospect.push({event,expires:now()+30000});
    }
    if(schema[name].ga4&&provider.ga4)provider.ga4(event);
    else if(schema[name].ga4&&c.ga4_id&&prospect.length<100)prospect.push({event,ga:true,expires:now()+30000});
  }
  function emit(name,props={}){
    if(!active||!permitted()||!schema[name])return;
    const def=schema[name], properties={};
    for(const key of [...def.fields,'panel','data_generation']){
      const value=clean(key,key==='panel'?props.panel||panel:key==='data_generation'?props[key]||generation:props[key]);
      if(value!==undefined)properties[key]=value;
    }
    const stream=name==='deal_impression'?'impression':/^(web_vital_measured|rage_click_detected|heatmap_interaction)$/.test(name)?'diagnostic':'core';
    const event={event_name:name,event_id:uuid(),event_schema_version:def.version,envelope_version:1,occurred_at:new Date().toISOString(),analytics_visitor_id:visitor,analytics_session_id:session.id,page_view_id:pageId,app_version:c.app_version||'local',environment:c.debug?'debug':'production',site_variant:'frt',product:'frt',sample_version:c.sample_version||'v1',sample_stream:stream,sample_rate:stream==='core'?1:rate(stream+'_sample_rate',1),properties:{...properties,page_path:safePath(),source_category:session.source,browser_context:browser(),device_category:/Mobile|Android|iPhone/i.test(navigator.userAgent)?'mobile':'desktop',identity_status:c.debug?'debug':storageOK?'persistent':'ephemeral'}};
    send(event);return event;
  }
  function track(name,props){try{if(!active||!schema[name]||!permitted())return;touch();return emit(name,props)}catch{}}
  function page(next){try{if(!active||!panels.has(next)||pageId&&next===panel)return;const prior=panel;panel=next;pageId=uuid();track('section_viewed',{panel:next,from_panel:prior});provider.page?.(next)}catch{}}
  function loadScript(src){return new Promise((res,rej)=>{const e=document.createElement('script');e.async=true;e.src=src;e.onload=res;e.onerror=rej;document.head.append(e)})}
  function drain(ga){const p=prospect;prospect=[];for(const q of p){if(q.expires<=now())continue;if(!!q.ga===ga){try{(ga?provider.ga4:provider.posthog)(q.event)}catch{}}else prospect.push(q)}}
  async function adapters(){
    if(/^G-[A-Z0-9]+$/.test(c.ga4_id||'')){
      window.dataLayer=window.dataLayer||[];const gtag=(...a)=>window.dataLayer.push(a);
      gtag('consent','default',{ad_storage:'denied',ad_user_data:'denied',ad_personalization:'denied',analytics_storage:'granted'});
      gtag('js',new Date());gtag('config',c.ga4_id,{send_page_view:false,allow_google_signals:false,allow_ad_personalization_signals:false,page_location:location.origin+safePath(),page_referrer:''});
      provider.ga4=e=>{const p=Object.fromEntries(Object.entries(e.properties).filter(([k])=>gaFields.has(k)));gtag('event',e.event_name,{...p,product:'frt',send_to:c.ga4_id,page_location:location.origin+safePath(),page_referrer:''})};
      provider.page=panel=>gtag('event','page_view',{page_location:location.origin+safePath(),page_referrer:'',page_title:'FRT '+panel,send_to:c.ga4_id,product:'frt'});
      provider.identify=id=>gtag('config',c.ga4_id,{user_id:id,send_page_view:false});
      provider.page(panel);drain(true);
      loadScript('https://www.googletagmanager.com/gtag/js?id='+c.ga4_id).catch(()=>{});
    }
    if(/^phc_[a-zA-Z0-9]+$/.test(c.posthog_key||'')&&['https://us.i.posthog.com','https://eu.i.posthog.com'].includes(c.posthog_host)){
      try{
        const {default:ph}=await import('./frt-posthog-vendor.js');
        if(!permitted())return;
        ph.init(c.posthog_key,{api_host:c.posthog_host,autocapture:false,capture_pageview:false,capture_pageleave:false,disable_session_recording:true,disable_surveys:true,disable_external_dependency_loading:true,advanced_disable_feature_flags:true,disable_capture_url_hashes:true,person_profiles:'identified_only',ip:false,loaded:instance=>{instance.register({product:'frt'});if(member)instance.identify(member)}});
        provider.posthog=e=>{if(permitted()){const {properties,...metadata}=e;ph.capture(e.event_name,{...metadata,...properties,$current_url:location.origin+safePath(),$pathname:safePath(),$referrer:'', $referring_domain:'', $set:{}, $set_once:{}})}};
        provider.ph=ph;drain(false);
      }catch{}
    }
  }
  function init(){
    try{if(initialized)return active;initialized=true;if(!permitted())return false;
      active=true;visitor=c.debug?null:read('visitor');first=!visitor;if(!visitor){visitor=uuid();if(!c.debug)write('visitor',visitor)}
      if(safePath()==='/about')panel='about';
      pageId=uuid();const fresh=createSession();
      if(first)emit('visitor_first_observed',{entry_panel:panel,source_category:session.source,identity_status:storageOK?'persistent':'ephemeral'});
      if(fresh)emit('session_started',{landing_panel:panel,source_category:session.source,entry_path:safePath()});
      emit('section_viewed',{panel});
      if(!c.debug)setTimeout(()=>adapters().catch(()=>{}),0);
      return true;
    }catch{active=false;return false}
  }
  function identify(id){try{if(active&&typeof id==='string'&&/^[a-zA-Z0-9_-]{16,80}$/.test(id)){member=id;provider.ph?.identify(id);provider.identify?.(id)}}catch{}}
  function reset(){try{provider.ph?.reset();provider.identify?.(null);member=null;prospect=[];remove('visitor');remove('session');active=false;initialized=false;init()}catch{}}
  function optOut(value){write('optout',!!value);if(value){active=false;prospect=[];provider.ph?.opt_out_capturing();remove('visitor');remove('session');if(c.ga4_id)window['ga-disable-'+c.ga4_id]=true;}else location.reload()}
  function valueReached(query_id){try{if(!active||document.hidden)return;touch();if(session.value)return;session.value=true;if(!c.debug)write('session',session);emit('value_reached',{value_type:'visible_deals',query_id,time_to_value_ms:now()-session.started})}catch{}}
  function assign(experiment){if(!active||!c.experiments_enabled||!experiment?.enabled||!codes.test(experiment.id)||!codes.test(experiment.version)||!Array.isArray(experiment.variants)||experiment.variants.length<2||experiment.variants.some(v=>!codes.test(v)))return null;if(now()<Date.parse(experiment.start)||now()>=Date.parse(experiment.end))return null;const v=experiment.variants[Math.floor(bucket(visitor+experiment.id+experiment.version)*experiment.variants.length)];const p={experiment_id:experiment.id,experiment_version:experiment.version,variant:v,assignment_unit:'visitor'};const k='exp.'+experiment.id+'.'+experiment.version;if(!read(k)){write(k,v);track('experiment_assigned',p)}return p;}
  function expose(p){if(!p)return;const k='exposure.'+p.experiment_id+'.'+p.experiment_version;if(!read(k)){write(k,true);track('experiment_exposed',p)}}
  window.analytics=Object.freeze({init,track,page,identify,reset,optOut,cleanKeyword,uuid,assign,expose,valueReached,touch,setGeneration:v=>{generation=clean('data_generation',v)},isActive:()=>active,config:c,sampleImpressions:()=>!!visitor&&bucket(visitor+':impression')<rate('impression_sample_rate',1)});
  init();
})();
