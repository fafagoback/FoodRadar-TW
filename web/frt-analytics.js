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
    if(unsafe)return {keyword:'[redacted_pii]',keyword_length:normalized.length,is_redacted:true};
    const food=/(飯|麵|麺|湯|茶|咖啡|奶|餅|蛋|肉|雞|牛|豬|魚|蝦|豆|菜|堡|披薩|火鍋|壽司|便當|果汁|飲料|可樂|麥當勞|肯德基|星巴克|全家|全聯|滷味|水餃|甜點|冰淇淋|pizza|burger|coffee|sushi)/iu.test(normalized);
    // Permit recognizable food/category compositions (including not-yet-listed combinations), not arbitrary names.
    const recognizable=/^(?:(?:雞肉|牛肉|豬肉|魚肉|海鮮|雞腿|豬排|牛排|牛腩|雞排|雞塊|雞翅|鹹酥|炸|烤|炒|煮|蒸|滷|燒|煎|燉|香|辣|麻辣|酸辣|日式|韓式|台式|泰式|義式|美式|中式|黑松露|松露|奶油|起司|芝士|奶酪|番茄|咖哩|咖喱|椒麻|紅燒|清燉|蒜香|奶茶|紅茶|綠茶|烏龍|珍珠|無糖|微糖|全糖|半糖|少冰|去冰|雞|牛|豬|魚|蝦|豆|蔬|菜|蛋|飯|麵|麺|湯|茶|奶|咖啡|拿鐵|餅|肉|堡|披薩|火鍋|壽司|便當|果汁|飲料|可樂|麥當勞|肯德基|星巴克|全家|全聯|滷味|水餃|甜點|冰淇淋|布丁|蛋糕|麵包|吐司|三明治|漢堡|薯條|沙拉|可頌|義大利|拉麵|烏龍麵|米粉|粉絲|粥|餛飩|包子|饅頭|蘿蔔糕|鮮奶|豆漿|肉圓|鹹粥|雞蛋糕|車輪餅|咖啡因|pizza|burger|coffee|sushi|chicken|beef|rice|noodle|tea|milk|sandwich|salad|latte|[\s-]))+$/iu.test(normalized);
    return {keyword:food&&recognizable?normalized:'[redacted_pii]',keyword_length:normalized.length,is_redacted:!food||!recognizable};
  };
  const bucket=(s)=>{let h=2166136261;for(const x of String(s)){h=Math.imul(h^x.charCodeAt(0),16777619);}return (h>>>0)/4294967296;};
  const rate=(key,fallback)=>Number.isFinite(c[key])?Math.max(0,Math.min(1,c[key])):fallback;
  const read=k=>{try{return JSON.parse(localStorage.getItem('frt.analytics.'+k)||'null')}catch{return null}};
  let storageOK=true;
  const write=(k,v)=>{try{localStorage.setItem('frt.analytics.'+k,JSON.stringify(v));return true}catch{storageOK=false;return false}};
  const remove=k=>{try{localStorage.removeItem('frt.analytics.'+k)}catch{}};
  const safePath=()=>location.pathname.includes('about')?'/about':'/';
  const source=()=>{try{const h=new URL(document.referrer).hostname.toLowerCase();return h.includes('google.')?'search':h.endsWith('threads.net')||h.endsWith('threads.com')?'threads':h.endsWith('ptt.cc')?'ptt':h?'referral':'direct'}catch{return 'direct'}};
  const safeReferrer=()=>({search:'https://www.google.com/',threads:'https://www.threads.net/',ptt:'https://www.ptt.cc/'})[source()]||location.origin+'/';
  const browser=()=>/Line\//i.test(navigator.userAgent)?'line':/FBAN|FBAV|Instagram|;\s*wv\b/i.test(navigator.userAgent)?'in_app':/CriOS|Chrome/i.test(navigator.userAgent)?'chrome':/Safari/i.test(navigator.userAgent)?'safari':'other';
  let initialized=false, active=false, visitor=null, session=null, pageId=null, panel='location', generation, member, provider={}, prospect=[], first=false;
  const seen=new Map(),assignments=new Map(),exposures=new Set();
  const coreRate=()=>rate('event_sample_rate',1);
  const idFields=new Set(['request_id','query_id','action_id','impression_id','impression_batch_id','interval_id','metric_id','public_item_id','public_store_id']);
  const enumFields={panel:panels,entry_panel:panels,landing_panel:panels,from_panel:panels,method:new Set(['geolocation','manual_address','auto_saved','radius_change']),status:new Set(['success','empty','error','cancelled','unknown']),result_count_status:new Set(['known','unknown']),metric_name:new Set(['LCP','INP','CLS']),rating:new Set(['good','needs-improvement','poor']),location_region:new Set(['unknown']),discount_band:new Set(['50_plus','30_49','1_29','zero']),source_category:new Set(['search','threads','ptt','referral','direct']),action_name:new Set(['refresh_data','all_products_search','page_change','open_external','price_history','outbound_order','outbound_map','item_link','store_link']),destination_type:new Set(['outbound_order','outbound_map']),error_source:new Set(['api','geolocation','runtime']),error_message:new Set(['data_load_failed','runtime_error']),filter_type:new Set(['summary_card','discount_range','savings_range','sort_toggle','sort_clear','filter']),identity_status:new Set(['persistent','ephemeral','debug']),search_type:panels,filter_value:panels,load_type:new Set(['dashboard']),value_type:new Set(['visible_deals']),entry_point:new Set(['header']),interaction_type:new Set(['click']),assignment_unit:new Set(['visitor']),exit_reason:new Set(['section_changed','hidden','pagehide','interval']),reason:new Set(['superseded','user_cancelled','data_busy']),error_reason:new Set(['permission_denied','position_unavailable','timeout','invalid_radius','invalid_position','address_not_found','address_lookup_failed','data_load_failed','stale_request','runtime_error','loading','empty','clipboard_failed'])};
  const permitted=()=>!!c.enabled&&((c.debug&&['localhost','127.0.0.1','::1'].includes(location.hostname))||(!c.debug&&(c.hosts||[]).includes(location.hostname)&&location.protocol==='https:'&&!location.search&&!location.hash))&&read('optout')!==true&&navigator.globalPrivacyControl!==true;
  const gaFields=new Set(['method','success','duration_ms','error_reason','load_type','status','value_type','time_to_value_ms','action_name','destination_type','discount_band','panel','error_source','source_category']);
  function clean(field,v){
    if(v==null)return undefined;
    if(enumFields[field])return enumFields[field].has(v)?v:undefined;
    if(idFields.has(field))return typeof v==='string'&&codes.test(v)?v:undefined;
    if(flagFields.has(field))return typeof v==='boolean'?v:undefined;
    if(numericFields.has(field))return typeof v==='number'&&Number.isFinite(v)&&v>=0&&(!field.includes('radius')||v>=0.1&&v<=5)&&(!/(?:_count|_length|_index|_page)$/.test(field)||Number.isInteger(v))&&(!['discount_rate','scroll_depth'].includes(field)||v<=100)?v:undefined;
    if(field==='keyword')return cleanKeyword(v).keyword;
    if(field==='entry_path')return v==='/about'?v:'/';
    if(field==='outbound_url')return ['https://www.google.com','https://maps.google.com','https://www.ubereats.com'].includes(v)?v:undefined;
    if(field==='active_filters'||field==='sort_rules'){
      if(!v||typeof v!=='object')return undefined;
      return Object.fromEntries(Object.entries(v).filter(([k,x])=>/^(panel|discountMinPct|discountMinSavings|(?:discount|store|product|promo|global)Sort|sort_rules)$/.test(k)&&(typeof x==='number'&&Number.isFinite(x)||typeof x==='string'&&/^(?:[a-z]+_)*(?:asc|desc|default|none|location|discounts|stores|products|promos|global_search|about)$/.test(x))));
    }
    if(field==='items')return Array.isArray(v)?v.slice(0,20).map(row=>Object.fromEntries(['impression_id','public_store_id','public_item_id','position_index','discount_band'].map(k=>[k,clean(k,row?.[k])]).filter(([,x])=>x!==undefined))):undefined;
    if(textFields.has(field))return undefined; // Public IDs suffice; never forward uncontrolled text.
    return typeof v==='string'&&codes.test(v)?v:undefined;
  }
  function createSession(){
    const prior=c.debug||!storageOK?session:read('session')||session;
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
    if(bucket(visitor+':core')<coreRate()&&(event.sample_stream==='core'||bucket(visitor+':'+event.sample_stream)<postRate)){
      if(provider.posthog)provider.posthog(event);
      else if(c.posthog_key&&prospect.length<100)prospect.push({event,expires:now()+30000});
    }
    if(schema[name].ga4&&provider.ga4)provider.ga4(event);
    else if(schema[name].ga4&&c.ga4_id&&prospect.length<100)prospect.push({event,ga:true,expires:now()+30000});
  }
  function emit(name,props={}){
    if(!active||!permitted()||!schema[name])return;
    const def=schema[name], properties={};
    for(const key of new Set([...def.fields,'panel','data_generation'])){
      const value=clean(key,key==='panel'?props.panel||panel:key==='data_generation'?props[key]||generation:props[key]);
      if(value!==undefined)properties[key]=value;
    }
    const stream=name==='deal_impression'?'impression':/^(web_vital_measured|rage_click_detected|heatmap_interaction)$/.test(name)?'diagnostic':'core';
    const event={event_name:name,event_id:uuid(),event_schema_version:def.version,envelope_version:1,occurred_at:new Date().toISOString(),analytics_visitor_id:visitor,analytics_session_id:session.id,page_view_id:pageId,app_version:c.app_version||'local',environment:c.debug?'debug':'production',site_variant:'frt',product:'frt',sample_version:c.sample_version||'v1',sample_stream:stream,core_sample_rate:coreRate(),sample_rate:stream==='core'?coreRate():rate(stream+'_sample_rate',1),properties:{...properties,page_path:safePath(),source_category:session.source,browser_context:browser(),device_category:/Mobile|Android|iPhone/i.test(navigator.userAgent)?'mobile':'desktop',identity_status:c.debug?'debug':storageOK?'persistent':'ephemeral'}};
    send(event);return event;
  }
  function track(name,props){try{
    if(!active||!schema[name]||!permitted())return;
    if(name==='app_error_occurred'){const key=[props?.error_source,props?.error_reason,props?.request_id].join(':');if(now()-(seen.get(key)||0)<60000)return;seen.set(key,now());if(seen.size>128)seen.delete(seen.keys().next().value);}
    if(!['session_engagement_measured','section_exited','web_vital_measured','deal_impression','heatmap_interaction'].includes(name))touch();
    return emit(name,props);
  }catch{}}
  function page(next){try{if(!active||!panels.has(next)||pageId&&next===panel)return;const prior=panel;panel=next;pageId=uuid();track('section_viewed',{panel:next,from_panel:prior});provider.page?.(next)}catch{}}
  function loadScript(src){return new Promise((res,rej)=>{const e=document.createElement('script');e.async=true;e.src=src;e.onload=res;e.onerror=rej;document.head.append(e)})}
  function drain(ga){const p=prospect;prospect=[];for(const q of p){if(q.expires<=now())continue;if(!!q.ga===ga){try{(ga?provider.ga4:provider.posthog)(q.event)}catch{}}else prospect.push(q)}}
  async function adapters(){
    if(!permitted())return;
    if(/^G-[A-Z0-9]+$/.test(c.ga4_id||'')){
      window.dataLayer=window.dataLayer||[];function gtag(){window.dataLayer.push(arguments)}
      gtag('consent','default',{ad_storage:'denied',ad_user_data:'denied',ad_personalization:'denied',analytics_storage:'granted'});
      gtag('set',{send_page_view:false});
      gtag('js',new Date());gtag('config',c.ga4_id,{send_page_view:false,allow_google_signals:false,allow_ad_personalization_signals:false,page_location:location.origin+safePath(),page_referrer:safeReferrer()});
      provider.ga4=e=>{if(!permitted())return;const p=Object.fromEntries(Object.entries(e.properties).filter(([k])=>gaFields.has(k)));gtag('event',e.event_name,{...p,product:'frt',send_to:c.ga4_id,page_location:location.origin+safePath(),page_referrer:safeReferrer()})};
      provider.page=panel=>permitted()&&gtag('event','page_view',{page_location:location.origin+safePath(),page_referrer:safeReferrer(),page_title:'省錢怪獸 '+panel,send_to:c.ga4_id,product:'frt',panel,source_category:session.source});
      provider.identify=id=>permitted()&&gtag('config',c.ga4_id,{user_id:id,send_page_view:false});
      provider.page(panel);drain(true);
      loadScript('https://www.googletagmanager.com/gtag/js?id='+c.ga4_id).catch(()=>{});
    }
    if(/^phc_[a-zA-Z0-9]+$/.test(c.posthog_key||'')&&['https://us.i.posthog.com','https://eu.i.posthog.com'].includes(c.posthog_host)){
      try{
        const {default:ph}=await import('./frt-posthog-vendor.js');
        if(!permitted())return;
        const transportKeys=new Set(['event_name','event_id','event_schema_version','envelope_version','occurred_at','analytics_visitor_id','analytics_session_id','page_view_id','app_version','environment','site_variant','product','sample_version','sample_stream','sample_rate','core_sample_rate','page_path','source_category','browser_context','device_category','identity_status','data_generation','panel','$current_url','$pathname','$geoip_disable','$lib','$lib_version']);
        ph.init(c.posthog_key,{api_host:c.posthog_host,autocapture:false,capture_pageview:false,capture_pageleave:false,disable_session_recording:true,disable_surveys:true,disable_external_dependency_loading:true,advanced_disable_feature_flags:true,disable_capture_url_hashes:true,person_profiles:'never',ip:false,bootstrap:{distinctID:visitor,isIdentifiedID:false},persistence:'memory',before_send:event=>{
          if(!event||!permitted()||!schema[event.event])return null;
          const p=event.properties||{},allowed=new Set([...transportKeys,...schema[event.event].fields]);
          if(p.product!=='frt'||p.analytics_visitor_id!==visitor||!p.event_id)return null;
          return {...event,properties:{...Object.fromEntries(Object.entries(p).filter(([k])=>allowed.has(k))),distinct_id:visitor,token:c.posthog_key,$geoip_disable:true,$current_url:location.origin+safePath(),$pathname:safePath()}};
        }});
        provider.posthog=e=>{if(permitted()){const {properties,...metadata}=e;ph.capture(e.event_name,{...metadata,...properties,$current_url:location.origin+safePath(),$pathname:safePath(),$geoip_disable:true})}};
        provider.ph=ph;drain(false);
      }catch{}
    }
  }
  function init(){
    try{if(initialized)return active;initialized=true;if(!permitted())return false;
      if(!c.debug&&!c.ga4_id&&!c.posthog_key)return false;
      active=true;visitor=c.debug?null:read('visitor');first=!visitor;if(!visitor){visitor=uuid();if(!c.debug)write('visitor',visitor)}
      if(safePath()==='/about')panel='about';
      pageId=uuid();const fresh=createSession();
      if(first)emit('visitor_first_observed',{entry_panel:panel,source_category:session.source,identity_status:storageOK?'persistent':'ephemeral'});
      if(fresh)emit('session_started',{landing_panel:panel,source_category:session.source,entry_path:safePath()});
      emit('section_viewed',{panel});
      if(!c.debug&&(c.ga4_id||c.posthog_key))setTimeout(()=>{adapters().catch(()=>{});if(c.posthog_key)import('./frt-vitals-vendor.js').then(({onCLS,onINP,onLCP})=>{const sent=new Set(),report=m=>{if(!sent.has(m.id)){sent.add(m.id);track('web_vital_measured',{metric_name:m.name,metric_value:m.value,metric_id:m.id,navigation_type:m.navigationType,rating:m.rating})}};onCLS(report);onINP(report);onLCP(report)}).catch(()=>{})},0);
      return true;
    }catch{active=false;return false}
  }
  function identify(id){try{if(active&&typeof id==='string'&&/^[a-zA-Z0-9_-]{16,80}$/.test(id)){member=id;provider.identify?.(id)}}catch{}}
  function reset(){try{provider.ph?.reset();provider.identify?.(null);member=null;prospect=[];assignments.clear();exposures.clear();remove('visitor');remove('session');active=false;initialized=false;init()}catch{}}
  function optOut(value){write('optout',!!value);if(value){active=false;prospect=[];provider.ph?.opt_out_capturing();remove('visitor');remove('session');if(c.ga4_id)window['ga-disable-'+c.ga4_id]=true;}else location.reload()}
  function valueReached(query_id){try{if(!active||document.hidden)return;touch();if(session.value)return;session.value=true;if(!c.debug)write('session',session);emit('value_reached',{value_type:'visible_deals',query_id,time_to_value_ms:now()-session.started})}catch{}}
  function assign(experiment){if(!active||!c.experiments_enabled||!experiment?.enabled||!codes.test(experiment.id)||!codes.test(experiment.version)||!Array.isArray(experiment.variants)||experiment.variants.length<2||experiment.variants.some(v=>!codes.test(v)))return null;if(now()<Date.parse(experiment.start)||now()>=Date.parse(experiment.end))return null;const v=experiment.variants[Math.floor(bucket(visitor+experiment.id+experiment.version)*experiment.variants.length)];const p={experiment_id:experiment.id,experiment_version:experiment.version,variant:v,assignment_unit:'visitor'};const k='exp.'+experiment.id+'.'+experiment.version;if((c.debug?assignments.get(k):read(k))!==v){assignments.set(k,v);if(!c.debug)write(k,v);track('experiment_assigned',p)}return p;}
  function expose(p){if(!active||!c.experiments_enabled||!p||document.hidden)return;const assigned='exp.'+p.experiment_id+'.'+p.experiment_version;if((c.debug?assignments.get(assigned):read(assigned))!==p.variant)return;const k='exposure.'+p.experiment_id+'.'+p.experiment_version;if(!(c.debug?exposures.has(k):read(k))){exposures.add(k);if(!c.debug)write(k,true);track('experiment_exposed',p)}}
  const tabId=uuid();
  function ownsEngagement(){if(c.debug)return true;if(!storageOK)return false;const t=now(),lease=read('engagement_owner');if(!document.hasFocus?.()&&lease?.tab!==tabId)return false;if(lease?.tab!==tabId&&lease?.until>t)return false;write('engagement_owner',{tab:tabId,until:t+3000});return read('engagement_owner')?.tab===tabId;}
  function releaseEngagement(){if(read('engagement_owner')?.tab===tabId)remove('engagement_owner')}
  window.analytics=Object.freeze({init,track,page,identify,reset,optOut,cleanKeyword,uuid,assign,expose,valueReached,touch,setGeneration:v=>{generation=clean('data_generation',v)},isActive:()=>active,config:c,ownsEngagement,releaseEngagement,sampleImpressions:()=>!!visitor&&bucket(visitor+':core')<coreRate()&&bucket(visitor+':impression')<rate('impression_sample_rate',1)});
  init();
})();
