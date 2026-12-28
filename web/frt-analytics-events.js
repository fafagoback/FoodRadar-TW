/* Loaded after the existing application script but before DOMContentLoaded. */
(() => {
 const a=window.analytics;
 if(!a?.isActive())return;
 const t=(n,p)=>a.track(n,p), time=()=>performance.now(), duration=x=>Math.max(0,Math.round(time()-x));
 const info={
  'tab-discounts':['discounts','discountSearch','discountsTotal','discounts','discountsPage','discounts-grid'],
  'tab-stores':['stores','storeSearch','storesTotal','filteredStores','storesPage','new-stores-grid'],
  'tab-products':['products','productSearch','productsTotal','filteredProducts','productsPage','new-products-grid'],
  'tab-promos':['promos','promoSearch','promosTotal','filteredPromotions','promosPage','promos-grid'],
  'tab-global-search':['global_search','globalSearch','globalTotalItems','globalProducts','globalPage','global-products-grid']
 };
 const queries=new Map(), lastKeyword=new Map(), impressions=new Map(), rows=new WeakMap();
 let viewportEpoch=0,lastPanel, sectionStart=time(), lastTick=time(), lastInteraction=time(), depth=0, activeMs=0, visibleMs=0, sectionVisible=0, wasVisible=!document.hidden, wasOwner=false, pending=[], flushTimer;
 const about=location.pathname.includes('about');
 const panel=()=>about?'about':typeof APP_STATE!=='undefined'&&typeof frtHasLocation==='function'&&frtHasLocation()?(info[APP_STATE.currentTab]?.[0]||'location'):'location';
 function filters(){if(typeof APP_STATE==='undefined')return {};const f=APP_STATE.filters||{};return Object.fromEntries(Object.entries(f).filter(([k,v])=>/^(discountMinPct|discountMinSavings|(?:discount|store|product|promo|global)Sort)$/.test(k)&&['number','string'].includes(typeof v)))}
 function flushImpressions(){clearTimeout(flushTimer);flushTimer=null;while(pending.length){const first=pending[0].query_id,items=pending.filter(x=>x.query_id===first).slice(0,20);pending=pending.filter(x=>!items.includes(x));t('deal_impression',{query_id:first,impression_batch_id:a.uuid(),items:items.map(({query_id,...v})=>v),row_count:items.length})}}
 function tick(){const n=time(),delta=Math.max(0,n-lastTick);if(wasVisible&&wasOwner){visibleMs+=delta;sectionVisible+=delta;if(document.hasFocus()&&lastInteraction+(a.config.active_idle_sec||60)*1000>lastTick)activeMs+=Math.min(delta,Math.max(0,lastInteraction+(a.config.active_idle_sec||60)*1000-lastTick));}lastTick=n;wasVisible=!document.hidden;wasOwner=wasVisible&&a.ownsEngagement()}
 function settle(reason){tick();if(visibleMs>0)t('session_engagement_measured',{panel:lastPanel||panel(),visible_duration_ms:Math.round(visibleMs),active_duration_ms:Math.round(activeMs),interval_id:a.uuid(),exit_reason:reason});visibleMs=activeMs=0;flushImpressions()}
 function exit(reason){if(!lastPanel)return;viewportEpoch++;observer?.disconnect();settle(reason);t('section_exited',{panel:lastPanel,duration_ms:Math.round(sectionVisible),scroll_depth:depth,exit_reason:reason});lastPanel=null;sectionVisible=0;a.releaseEngagement()}
 function updatePanel(){if(document.hidden)return;const p=panel();if(lastPanel!==p){exit('section_changed');lastPanel=p;sectionStart=lastTick=time();depth=0;sectionVisible=0;wasVisible=true;wasOwner=a.ownsEngagement();a.page(p);if(typeof APP_STATE!=='undefined'){const tab=APP_STATE.currentTab,q=queries.get(tab);if(q?.completed&&q.success)observeResults(tab,q)}}}
 function interact(e){if(document.hidden||!e.isTrusted)return;tick();lastInteraction=time();a.touch()}
 for(const e of ['pointerdown','keydown','scroll'])window.addEventListener(e,interact,{passive:true});
 window.addEventListener('scroll',()=>{const el=document.scrollingElement;if(!el)return;depth=Math.max(depth,Math.min(100,Math.round(100*(el.scrollTop+el.clientHeight)/Math.max(1,el.scrollHeight))))},{passive:true});
 document.addEventListener('visibilitychange',()=>{if(document.hidden){exit('hidden');observer?.disconnect()}else updatePanel()});
 window.addEventListener('pagehide',()=>exit('pagehide'));window.addEventListener('pageshow',updatePanel);
 setInterval(()=>{if(!document.hidden)settle('interval')},60000);setInterval(tick,1000);
 const observer=typeof IntersectionObserver==='function'?new IntersectionObserver(entries=>{
  for(const e of entries){const row=e.target,m=rows.get(row);if(!m)continue;clearTimeout(m.timer);
   const epoch=viewportEpoch;if(e.intersectionRatio>=.5&&!document.hidden)m.timer=setTimeout(()=>{
    if(epoch!==viewportEpoch||rows.get(row)!==m||!row.isConnected||document.hidden||panel()!==m.panel||m.query_id!==queries.get(m.tab)?.id)return;
    if(m.valueEligible)a.valueReached(m.query_id);if(!a.sampleImpressions()||impressions.has(m.key))return;
    const id=a.uuid();impressions.set(m.key,id);pending.push({query_id:m.query_id,impression_id:id,public_store_id:m.public_store_id,public_item_id:m.public_item_id,position_index:m.position_index,discount_band:m.discount_band});
    if(pending.length>=20)flushImpressions();else if(!flushTimer)flushTimer=setTimeout(flushImpressions,10000)
   },1000);
  }
 },{threshold:[0,.5,1]}):null;
 const discBand=v=>Number.isFinite(v)?v>=50?'50_plus':v>=30?'30_49':v>0?'1_29':'zero':undefined;
 function observeResults(tab,q){
   if(!observer||!q||document.hidden)return;
   const meta=info[tab], data=APP_STATE[meta[3]]||[], grid=document.getElementById(meta[5]);
   if(!grid)return;
   [...grid.querySelectorAll('tr')].filter(row=>row.cells?.length>1).forEach((row,i)=>{
    const item=data[i];if(!item)return;
    const store=String(item.store_uuid||item.store_id||''),product=String(item.product_uuid||item.product_id||'');
    if(!store&&!product)return;const key=q.id+':'+store+':'+product;
    const valueEligible=meta[0]!=='stores'&&item.is_sold_out!==true&&item.is_available!==false&&(meta[0]==='discounts'||meta[0]==='promos'||(typeof isPlatformPromotion==='function'&&isPlatformPromotion(item))||(typeof isVerifiedPriceDeal==='function'&&isVerifiedPriceDeal(item)));
    rows.set(row,{key,tab,valueEligible,panel:meta[0],query_id:q.id,public_store_id:store,public_item_id:product,position_index:(Math.max(1,q.page)-1)*(typeof PAGE_SIZE==='number'?PAGE_SIZE:data.length)+i+1,discount_band:discBand(Number(item.discount_pct)),discount_rate:Number(item.discount_pct),savings_amount:Number(item.savings_amount)});
    observer.observe(row);
   })
 }
 function wrapQuery(tab,original){
   return async function(page=1,...args){
    if(!frtPanelIsCurrent(tab))return original.call(this,page,...args);
    const meta=info[tab],prev=queries.get(tab),keyword=String(APP_STATE.filters[meta[1]]||'').trim(),isCurrent=()=>queries.get(tab)===q;
    const q={id:a.uuid(),start:time(),keyword,page,completed:false};
    if(prev&&!prev.completed){prev.completed=true;t('search_completed',{query_id:prev.id,search_type:meta[0],status:'cancelled',duration_ms:duration(prev.start),result_count_status:'unknown'})}
    queries.set(tab,q);viewportEpoch++;if(prev)for(const k of impressions.keys())if(k.startsWith(prev.id+':'))impressions.delete(k);observer?.disconnect();flushImpressions();
    t('search_started',{query_id:q.id,search_type:meta[0],keyword_length:keyword.length});
    if(page!==APP_STATE[meta[4]])t('pagination_changed',{from_page:APP_STATE[meta[4]],to_page:page,action_name:'page_change'});
    let result;
    try{result=await original.call(this,page,...args);return result}
    finally{if(isCurrent()&&!q.completed){q.completed=true;const total=APP_STATE[meta[2]],count=Number.isInteger(total)&&total>=0?total:undefined,status=result!==true?(result===false?'error':'cancelled'):count===undefined?'unknown':count===0?'empty':'success';
     t('search_completed',{query_id:q.id,search_type:meta[0],status,result_count:result===true?count:undefined,result_count_status:result===true&&count!==undefined?'known':'unknown',duration_ms:duration(q.start)});
     if(result===true){q.success=true;updatePanel();observeResults(tab,q)}
     if(!keyword)lastKeyword.delete(tab);if(keyword&&result===true){setTimeout(()=>{if(!isCurrent()||String(APP_STATE.filters[meta[1]]||'').trim()!==keyword)return;if(lastKeyword.get(tab)===keyword)return;lastKeyword.set(tab,keyword);const n=APP_STATE[meta[2]],known=Number.isInteger(n)&&n>=0,clean=a.cleanKeyword(keyword);t('keyword_searched',{query_id:q.id,...clean,result_count:known?n:undefined,is_zero_result:known?n===0:undefined,result_count_status:known?'known':'unknown',duration_ms:duration(q.start)})},1000)}
    }}
   }
 }
 if(!about&&typeof APP_STATE!=='undefined'){
   fetchDiscounts=wrapQuery('tab-discounts',fetchDiscounts);
   fetchNewStores=wrapQuery('tab-stores',fetchNewStores);
   fetchNewProducts=wrapQuery('tab-products',fetchNewProducts);
   fetchPromotions=wrapQuery('tab-promos',fetchPromotions);
   fetchGlobalProducts=wrapQuery('tab-global-search',fetchGlobalProducts);
   const originalLoad=loadDashboardData;
   loadDashboardData=async function(...args){if(!frtHasLocation()||window.FRT_DATA_PENDING)return originalLoad.apply(this,args);const initialScope=typeof dashboardScope==='function'?dashboardScope():null;const request_id=a.uuid(),started=time();let result;
    t('data_load_started',{request_id,load_type:'dashboard'});
    try{result=await originalLoad.apply(this,args);return result}
    finally{const stale=initialScope!==null&&initialScope!==dashboardScope(),ok=result===true&&!stale,status=stale?'cancelled':ok?'success':'error';t('data_load_completed',{request_id,load_type:'dashboard',duration_ms:duration(started),success:ok,status});if(!ok&&!stale)t('app_error_occurred',{request_id,error_source:'api',error_reason:'data_load_failed',error_message:'data_load_failed'})}
   };
 }
 let rage={};
 const safeControls=new Set(['btn-refresh','btn-global-search','frt-compact-toggle','frt-compact-clear','frt-compact-done','discount-pct-select','discount-savings-select','stat-card-discount','stat-card-stores','stat-card-products','stat-card-promos']);
 function click(e){
  if(!e.isTrusted||e.type==='auxclick'&&e.button!==1)return;
  const target=e.target.closest('button,a,[id^="stat-card-"],.nav-tab');if(!target)return;const card=target.closest('[id^="stat-card-"]'),id=target.id||card?.id;
  if(id==='btn-refresh'||id==='btn-global-search')t('header_action_clicked',{action_name:id==='btn-refresh'?'refresh_data':'all_products_search'});
  if(id==='frt-feedback-fab'||target.closest('.header-feedback'))t('feedback_opened',{entry_point:'header'});
  if(id==='frt-geolocate'&&target.dataset.externalBrowser==='true')t('external_browser_clicked',{browser_context:/Line\//i.test(navigator.userAgent)?'line':'in_app',action_name:'open_external'});
  if(card)setTimeout(()=>{updatePanel();t('filter_applied',{filter_type:'summary_card',filter_value:panel(),active_filters:filters()})},0);
  if(target.matches('.nav-tab'))setTimeout(updatePanel,0);
  if(target.matches('[data-frt-discount-sort],[data-frt-table-sort],[data-frt-global-sort]'))setTimeout(()=>t('filter_applied',{filter_type:'sort_toggle',active_filters:filters()}),0);
  if(target.matches('.frt-compact-clear,.frt-clear-btn'))setTimeout(()=>t('filter_applied',{filter_type:'sort_clear',active_filters:filters()}),0);
  if(id==='frt-compact-toggle'||target.matches('.frt-filter-toggle'))setTimeout(()=>t('filter_panel_toggled',{expanded:target.getAttribute('aria-expanded')==='true'}),0);
  if(target.matches('.frt-group-extra'))setTimeout(()=>t('deal_group_expanded',{expanded:target.getAttribute('aria-expanded')==='true'}),0);
  if(safeControls.has(id)){
   const episode=rage[id]||{start:time(),count:0};if(time()-episode.start>1000){episode.start=time();episode.count=0}episode.count++;rage[id]=episode;
   if(episode.count===3)t('rage_click_detected',{control_id:id,click_count:3,duration_ms:duration(episode.start)});
   if(a.config.heatmap_enabled||a.config.autocapture_enabled)t('heatmap_interaction',{safe_control_id:id,interaction_type:'click'});
  }
  if(target.closest('#frt-location-panel,#frt-feedback-dialog'))return;
  const row=target.closest('tr'),m=rows.get(row);
  const action=target.dataset.action;
  let dest;try{const u=new URL(target.href);if(u.hostname==='www.ubereats.com')dest='outbound_order';else if(['www.google.com','maps.google.com'].includes(u.hostname)&&u.pathname.includes('maps'))dest='outbound_map'}catch{}
  if(!m||!action&&!dest)return;
  const action_id=a.uuid(),impression_id=impressions.get(m.key),p={public_store_id:m.public_store_id,public_item_id:m.public_item_id,position_index:m.position_index,discount_band:m.discount_band,discount_rate:m.discount_rate,savings_amount:m.savings_amount,query_id:m.query_id,impression_id,action_id,exposure_eligible:!!impression_id};
  t('deal_clicked',{...p,action_name:action==='history'?'price_history':dest||(action==='order'?'item_link':'store_link')});
  if(dest)t('outbound_clicked',{...p,destination_type:dest,outbound_url:dest==='outbound_order'?'https://www.ubereats.com':'https://www.google.com'});
  if(action==='history')setTimeout(()=>{const modal=document.getElementById('price-history-modal');if(modal&&!modal.classList.contains('hidden'))t('price_history_viewed',{public_item_id:m.public_item_id,public_store_id:m.public_store_id,success:true,duration_ms:0})},0);
 }
 document.addEventListener('click',click,true);document.addEventListener('auxclick',click,true);
 document.addEventListener('change',e=>{const id=e.target.id;if(!id||!/^((discount|store|product|promo|global)-.*-select)$/.test(id))return;setTimeout(()=>t('filter_applied',{filter_type:id.includes('sort')?'sort_toggle':id.includes('pct')?'discount_range':id.includes('savings')?'savings_range':'filter',active_filters:filters()}),0)});
 window.addEventListener('error',e=>{if(e.error&&(!e.filename||e.filename.startsWith(location.origin)))t('app_error_occurred',{error_source:'runtime',error_message:'runtime_error',error_reason:'runtime_error'})});
 document.addEventListener('DOMContentLoaded',updatePanel,{once:true});
 updatePanel();
})();
