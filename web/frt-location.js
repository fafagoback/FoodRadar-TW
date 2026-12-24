/* FRT-only coordinate control; all rendering and querying remains FR core. */
// Parse typed/pasted decimal coordinates consistently, including iOS locale keyboards.
function frtParseDecimal(value){
  const normalized=String(value??'').trim().normalize('NFKC').replace(/\u2212/g,'-').replace(/,/g,'.');
  if(!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(normalized))return NaN;
  return Number(normalized);
}
function frtValidRadius(r){return Number.isFinite(r)&&r>=0.1&&r<=5;}
function frtValidLocation(a,b,r){
  return [a,b].every(Number.isFinite)&&Math.abs(a)<=90&&Math.abs(b)<=180&&frtValidRadius(r);
}
function frtHasLocation(){
  const f=APP_STATE.locationFilter;
  return Boolean(f?.enabled&&frtValidLocation(f.latitude,f.longitude,f.radiusKm));
}
// Read before first paint; bootstrap uses this same snapshot, never old results.
function frtReadStoredLocation(prefix){
  function read(storage,key){
    try{
      const f=JSON.parse(window[storage].getItem(key)||'null');
      if(f&&Number.isFinite(f.radiusKm)&&f.radiusKm>5)f.radiusKm=5;
      return f?.enabled&&frtValidLocation(f.latitude,f.longitude,f.radiusKm)?f:null;
    }catch{return null;}
  }
  const saved=read('localStorage',prefix+'-location-v1');
  const tab=read('sessionStorage',prefix+'-location-tab-v1');
  return {saved,location:tab||saved};
}
const frtStartupLocation=frtReadStoredLocation('frt');
if(frtStartupLocation.location)document.documentElement.classList.add('frt-location-restoring');
function frtFinishLocationStartup(){
  document.documentElement.classList.remove('frt-location-restoring');
}
function frtShowDataNotice(kind,error){
  const box=document.getElementById('frt-data-notice');
  const title=document.getElementById('frt-data-title');
  const detail=document.getElementById('frt-data-detail');
  if(!box||!title||!detail)return;
  if(!kind){box.classList.add('hidden');return;}
  const missing=/HTTP\s+404|metadata HTTP 404/i.test(String(error?.message||error||''));
  title.textContent=kind==='pending'||missing?'資料庫準備中，暫時無法查詢':'資料庫異常，暫時無法查詢';
  detail.textContent=kind==='pending'||missing
    ?'商品資料尚未就緒，請稍後再試。您仍可設定並記住搜尋位置。'
    :'目前無法讀取商品資料，請稍後再試或點選重新檢查資料。';
  box.classList.remove('hidden');
}
// FRT adds location controls and elapsed time to the shared loading lifecycle.
let frtLoading=null;
let frtRefreshSuccessTimer;
function frtClearRefreshSuccess(button){
  clearTimeout(frtRefreshSuccessTimer);
  button?.classList.remove('frt-refresh-success');
  const announcement=document.getElementById('frt-refresh-announcement');
  if(announcement)announcement.textContent='';
}

function frtBeginLoading(){
  const button=document.getElementById('btn-refresh');
  frtClearRefreshSuccess(button);
  const status=document.getElementById('frt-load-status');
  const seconds=document.getElementById('frt-load-seconds');
  const label=button?.querySelector('span');
  const form=document.getElementById('frt-location-form');
  const controls=Array.from(form?.elements||[]).map(el=>[el,el.disabled]);
  const started=performance.now();
  const state={controls,button,label,status,seconds,timer:null};
  frtLoading=state;
  if(button){button.disabled=true;button.classList.add('frt-refresh-running');button.setAttribute('aria-busy','true');}
  for(const [el] of controls)if(el.id!=='frt-geolocate')el.disabled=true;
  if(status){status.textContent='讀取中';status.classList.add('frt-loading-text');}
  const tick=()=>{
    const elapsed=Math.floor((performance.now()-started)/1000);
    if(seconds)seconds.textContent='（'+elapsed+' 秒）';
    if(label)label.textContent='讀取中（'+elapsed+' 秒）';
  };
  tick();state.timer=setInterval(tick,1000);
  return state;
}
function frtEndLoading(state,ok){
  clearInterval(state.timer);
  if(frtLoading!==state)return;
  frtLoading=null;
  const {button,label,status,seconds,controls}=state;
  const success=ok===true&&!window.__FR_LAST_LOAD_ERROR__;
  if(button){button.disabled=false;button.classList.remove('frt-refresh-running');button.removeAttribute('aria-busy');}
  for(const [el,disabled] of controls)el.disabled=['frt-geolocate','frt-search-location'].includes(el.id)?el.getAttribute('aria-busy')==='true':disabled;
  if(label)label.textContent='更新資料';
  if(button&&success){
    button.classList.add('frt-refresh-success');
    const announcement=document.getElementById('frt-refresh-announcement');
    if(announcement)announcement.textContent='讀取完成';
    frtRefreshSuccessTimer=setTimeout(()=>frtClearRefreshSuccess(button),5000);
  }
  if(status){
    status.classList.remove('frt-loading-text');
    const noStores=success&&Number(APP_STATE.stats?.total_monitored_stores)===0;
    status.textContent=success?(noStores?'搜尋完成：此範圍內沒有收錄店家，請確認搜尋位置或調整搜尋半徑（最多 5 公里）。':''):'讀取失敗，請重試';
  }
  if(seconds)seconds.textContent='';
}
async function frtRunDashboard(task){
  const state=frtBeginLoading();
  let ok=false;
  try{ok=await task();return ok;}
  finally{frtEndLoading(state,ok);}
}
function initFRTLocation(){
  const form=document.getElementById('frt-location-form');
  let analyticsLocation=null;
  function analyticsEnd(success,error_reason,reason){
    const q=analyticsLocation;analyticsLocation=null;if(!q)return;
    const duration_ms=Math.max(0,Math.round(performance.now()-q.started));
    const {request_id,method,radius_km,remember_location}=q;
    window.analytics?.track(reason?'location_cancelled':'location_searched', {request_id,method,radius_km,remember_location,duration_ms,success,error_reason,reason});
  }
  function analyticsBegin(method){
    if(!window.analytics?.isActive())return;
    analyticsEnd(false,undefined,'superseded');
    analyticsLocation={request_id:window.analytics.uuid(),method,radius_km:frtParseDecimal(radius.value),remember_location:remember.checked,started:performance.now()};
    window.analytics.track('location_started',analyticsLocation);
  }
  const lat=document.getElementById('frt-lat'),lon=document.getElementById('frt-lon'),radius=document.getElementById('frt-radius');
  radius.addEventListener('input',()=>{if(frtParseDecimal(radius.value)>5)radius.value='5';});
  radius.addEventListener('change',()=>{
    if(changing||frtLoading||frtScopeRefresh||!frtHasLocation())return;
    const r=frtParseDecimal(radius.value);
    if(!frtValidRadius(r)||r===APP_STATE.locationFilter.radiusKm)return;
    const f=APP_STATE.locationFilter;
    analyticsBegin('radius_change');
    apply({latitude:f.latitude,longitude:f.longitude,radiusKm:r,enabled:true},activeAddress);
  });
  const status=document.getElementById('frt-location-status');
  const locate=document.getElementById('frt-geolocate');
  const locateDefaultMarkup=locate.innerHTML;
  const externalMessage='此介面無法取得定位，請使用外部瀏覽器';
  let externalBrowserRequired=false;
  const ua=navigator.userAgent||'';
  const inApp=/\bLine\/|FBAN|FBAV|FB_IAB|FB4A|Messenger|Instagram|;\s*wv\b/i.test(ua);
  const appleMobile=/iPhone|iPad|iPod/i.test(ua)||(/Macintosh/i.test(ua)&&navigator.maxTouchPoints>1);
  const prefix=window.UBER_RADAR_CONFIG?.SINGLE_POINT?'fr':'frt';
  const key=prefix+'-location-v1';
  const tabKey=prefix+'-location-tab-v1';
  const remember=document.getElementById('frt-remember-location');
  const manual=document.getElementById('frt-manual');
  const address=document.getElementById('frt-address');
  const candidates=document.getElementById('frt-address-candidates');
  const search=document.getElementById('frt-search-location');
  const locationLabel=document.getElementById('frt-location-label');
  let activeAddress='',addressSeq=0,addressTimer=null,addressModule=null,addressAbort=null;
  const getAddressModule=()=>addressModule||(addressModule=import('./frt-address-search-v1.mjs').catch(e=>{addressModule=null;throw e;}));
  const manualToggle=document.getElementById('frt-manual-toggle');
  function setManual(open){
    manual.hidden=!open;
    manualToggle.setAttribute('aria-expanded',String(open));
  }
  manualToggle.addEventListener('click',()=>{
    setManual(manual.hidden);
    if(!manual.hidden)address.focus();
  });
  function cancelAddress(){addressSeq++;clearTimeout(addressTimer);if(addressAbort){addressAbort.abort();addressAbort=null;}candidates.replaceChildren();search.removeAttribute('aria-busy');search.disabled=Boolean(frtLoading);}
  function showCandidates(items,choose){candidates.replaceChildren();for(const item of items){const b=document.createElement('button');b.type='button';b.textContent=item.address;b.addEventListener('click',()=>choose(item));candidates.append(b);}}
  address.addEventListener('input',()=>{
    analyticsEnd(false,undefined,'superseded');
    cancelAddress();
    if(pendingGeolocate)finishGeolocate(pendingGeolocate);
    address.removeAttribute('aria-invalid');feedback('');
    const seq=addressSeq,raw=address.value.trim();
    if(raw.length<2||/\d+號(?:之\d+)?(?:\d+樓)?$/.test(raw))return;
    addressTimer=setTimeout(async()=>{try{
      const api=await getAddressModule(),items=await api.suggest(raw);
      if(seq!==addressSeq)return;
      showCandidates(items,item=>{cancelAddress();address.value=item.address;address.focus();feedback('請補上門牌號碼，再按搜尋。');});
    }catch{if(seq===addressSeq)feedback('地址索引暫時無法讀取，可使用目前位置。');}},250);
  });
  for(const field of [lat,lon,radius]){
    field.addEventListener('input',()=>{
      field.removeAttribute('aria-invalid');
      if(![lat,lon,radius].some(el=>el.getAttribute('aria-invalid')==='true'))feedback(externalBrowserRequired?externalMessage:'');
    });
  }
  initDashboardLoading();
  function sync(){
    const f=APP_STATE.locationFilter;
    lat.value=f.enabled?f.latitude:'';
    lon.value=f.enabled?f.longitude:'';
    radius.value=f.enabled?f.radiusKm:3;
    address.value=activeAddress;
    locationLabel.textContent=f.enabled?'目前搜尋位置：緯度 '+f.latitude.toFixed(6)+'，經度 '+f.longitude.toFixed(6):'';
    locationLabel.hidden=!f.enabled;
    candidates.replaceChildren();
    document.documentElement.classList.toggle('frt-location-ready',frtHasLocation()&&!window.FRT_DATA_PENDING);
    externalBrowserRequired=false;
    locate.innerHTML=locateDefaultMarkup;
    locate.removeAttribute('data-external-browser');
    feedback('');
    for(const field of [lat,lon,radius,address])field.removeAttribute('aria-invalid');
    setManual(false);
  }
  const {saved,location}=prefix==='frt'?frtStartupLocation:frtReadStoredLocation(prefix);
  // Default to remembering location; respect any explicit opt-out on future visits.
  const rememberKey=prefix+'-remember-location-v1';
  let preference=null;
  try{preference=localStorage.getItem(rememberKey);}catch{}
  remember.checked=preference==='false'?false:true;
  if(location){const {address:storedAddress,...point}=location;activeAddress=typeof storedAddress==='string'?storedAddress:'';APP_STATE.locationFilter=point;}
  function saveLocation(f){
    const stored={...f,address:activeAddress};
    try{sessionStorage.setItem(tabKey,JSON.stringify(stored));}catch{}
    try{
      if(remember.checked)localStorage.setItem(key,JSON.stringify(stored));
      else localStorage.removeItem(key);
    }catch{}
  }
  remember.addEventListener('change',()=>{
    try{localStorage.setItem(rememberKey,String(remember.checked));}catch{}
    if(frtHasLocation())saveLocation(APP_STATE.locationFilter);
    else if(!remember.checked){try{localStorage.removeItem(key);}catch{}}
  });
  if(frtHasLocation()){saveLocation(APP_STATE.locationFilter);analyticsBegin('auto_saved');analyticsEnd(true);}
  sync();
  if(window.FRT_DATA_PENDING)frtShowDataNotice('pending');
  document.getElementById('frt-data-retry')?.addEventListener('click',()=>window.location.reload());
  function feedback(message){
    status.textContent=message;
    const externalWarning=message===externalMessage;
    if(externalWarning){
      status.style.setProperty('color','#ff0000','important');
      status.style.setProperty('font-size','20px','important');
      status.style.setProperty('font-weight','700');
    }else{
      status.style.removeProperty('color');
      status.style.removeProperty('font-size');
      status.style.removeProperty('font-weight');
    }
    const header=document.getElementById('inline-feedback');
    if(header)header.textContent=message;
  }
  let changing=false;
  let pendingGeolocate=null;
  function finishGeolocate(request){
    if(pendingGeolocate!==request)return false;
    pendingGeolocate=null;
    clearTimeout(request.timer);
    clearTimeout(request.waitTimer);
    locate.removeAttribute('aria-busy');
    locate.disabled=false;
    if(!externalBrowserRequired)locate.innerHTML=locateDefaultMarkup;
    return true;
  }
  async function apply(next,label=''){
    if(!next.enabled||!frtValidLocation(next.latitude,next.longitude,next.radiusKm))return;
    if(changing||frtLoading||frtScopeRefresh){feedback('資料正在讀取，請於讀取完成後再搜尋。');return;}
    changing=true;
    // A valid manual search takes priority over a still-pending browser location.
    if(pendingGeolocate)finishGeolocate(pendingGeolocate);
    feedback('');
    if(form.contains(document.activeElement))document.activeElement.blur();
    activeAddress=label;
    analyticsEnd(true);
    APP_STATE.locationFilter=next;
    saveLocation(next);
    sync();
    try{await frtRefreshDashboardScope();}
    catch(error){showDatabaseUnavailable(error);}
    finally{changing=false;}
  }
  form.addEventListener('submit',async e=>{
    e.preventDefault();
    if(!canLocateWithRadius())return;
    if(changing||frtLoading||frtScopeRefresh){feedback('資料正在讀取，請於讀取完成後再搜尋。');return;}
    const raw=address.value.trim(),r=frtParseDecimal(radius.value);
    analyticsBegin('manual_address');
    cancelAddress();
    if(pendingGeolocate)finishGeolocate(pendingGeolocate);
    if(!raw||raw===activeAddress){
      if(frtHasLocation()){const f=APP_STATE.locationFilter;await apply({latitude:f.latitude,longitude:f.longitude,radiusKm:r,enabled:true},raw?activeAddress:'');return;}
      analyticsEnd(false,'address_not_found');invalidField(address,'請輸入完整地址，或取得目前位置。');return;
    }
    const seq=addressSeq;
    const ctrl=new AbortController();addressAbort=ctrl;
    search.disabled=true;search.setAttribute('aria-busy','true');feedback('正在查詢地址…');
    function select(point){
      if(seq!==addressSeq)return;
      const radiusKm=frtParseDecimal(radius.value);
      if(!frtValidRadius(radiusKm)){canLocateWithRadius();return;}
      cancelAddress();
      apply({latitude:point.latitude,longitude:point.longitude,radiusKm,enabled:true},point.address);
    }
    try{
      const api=await getAddressModule(),result=await api.lookup(raw,{
        signal:ctrl.signal,
        onFallback:msg=>{if(seq===addressSeq)feedback(msg);}
      });
      if(seq!==addressSeq)return;
      if(['matched','inferred'].includes(result.status)&&api.valid(result)){select(result);return;}
      if(result.candidates.length){feedback('找到多個地址，請選擇正確門牌。');showCandidates(result.candidates,select);return;}
      if(result.fallbackError){analyticsEnd(false,'address_lookup_failed');feedback(result.fallbackError);return;}
      analyticsEnd(false,'address_not_found');
      feedback(result.status==='coordinate_review'?'此門牌座標待複核，請改用目前位置或其他地址。':'查無可確認的門牌，請輸入完整地址或取得目前位置。');
    }catch(e){if(e?.name!=='AbortError'&&seq===addressSeq){analyticsEnd(false,'address_lookup_failed');feedback('地址資料暫時無法讀取，請再試一次或取得目前位置。');}}
    finally{if(seq===addressSeq){if(addressAbort===ctrl)addressAbort=null;search.removeAttribute('aria-busy');search.disabled=Boolean(frtLoading);}}
  });
  function invalidField(field,message){
    for(const el of [lat,lon,radius,address])el.removeAttribute('aria-invalid');
    field.setAttribute('aria-invalid','true');
    if(field!==radius)setManual(true);
    feedback(message);
  }
  function canLocateWithRadius(){
    if(frtValidRadius(frtParseDecimal(radius.value)))return true;
    invalidField(radius,'請輸入有效的搜尋半徑（0.1–5 公里）。');
    return false;
  }
  function showExternalBrowser(){
    externalBrowserRequired=true;
    locate.setAttribute('data-external-browser','true');
    const icon=locate.querySelector('svg,i')?.cloneNode(true);
    locate.textContent='使用外部瀏覽器開啟，取得目前位置';
    if(icon)locate.prepend(icon);
    feedback(externalMessage);
  }
  function openExternalBrowser(){
    feedback(externalMessage);
    const hint=document.createElement('p');
    hint.style.cssText='margin:8px auto 0;max-width:340px;font-size:14px;line-height:1.5;color:#505b60;font-weight:400';
    const ua=navigator.userAgent||'';
    const line=/\bLine\//i.test(ua);
    const android=/Android/i.test(ua);
    const inApp=line||/FBAN|FBAV|FB_IAB|FB4A|Messenger|Instagram|;\s*wv\b/i.test(ua);
    // A webpage cannot force the host app to hand off navigation.
    hint.textContent=inApp
      ?'若未跳轉，請點右上角「⋯」，選擇「使用瀏覽器開啟」；或複製網址至 Chrome／Safari。'
      :'請使用 Chrome／Safari 開啟本頁，並確認瀏覽器及手機的定位權限已開啟。';
    status.append(hint);
    const url=new URL(window.location.href);
    url.searchParams.delete('openExternalBrowser');
    if(line){
      url.searchParams.set('openExternalBrowser','1');
      window.location.assign(url.href);
    }else if(android&&inApp&&url.protocol==='https:'){
      const target='intent://'+url.host+url.pathname+url.search+'#Intent;scheme=https;action=android.intent.action.VIEW;category=android.intent.category.BROWSABLE;package=com.android.chrome;end';
      try{window.location.assign(target);}catch{}
    }
  }
  locate.addEventListener('click',()=>{
    if(externalBrowserRequired){openExternalBrowser();return;}
    if(pendingGeolocate){finishGeolocate(pendingGeolocate);analyticsEnd(false,undefined,'user_cancelled');feedback('已取消定位。');return;}
    if(!canLocateWithRadius())return;
    cancelAddress();
    analyticsBegin('geolocation');
    function showFailure(code){
      analyticsEnd(false,({1:'permission_denied',2:'position_unavailable',3:'timeout',4:'timeout',5:'invalid_position',6:'position_unavailable'})[code]||'position_unavailable');
      setManual(true);
      if(inApp){showExternalBrowser();return;}
      const permissionHint=appleMobile
        ?'請確認 iPhone 設定 → 隱私權與安全性 → 定位服務已開啟，Safari 網站允許定位，並於 Safari 網頁設定將位置設為「詢問」或「允許」。'
        :'請在瀏覽器網站設定允許位置存取，並確認裝置定位服務已開啟。';
      const messages={
        1:'定位權限未開啟或遭拒絕（1）。'+permissionHint+' 再按「取得目前位置」，或直接輸入地址。',
        2:'手機暫時無法取得位置（2）。請確認定位服務已開啟、移至訊號較佳處後再試，或直接輸入地址。',
        3:'定位逾時（3）。請再按「取得目前位置」，或直接輸入地址。',
        4:'瀏覽器尚未回傳定位結果（4）。'+permissionHint+' 請再試一次。',
        5:'瀏覽器回傳無效經緯度（5）。請重新定位或直接輸入地址。',
        6:'此頁面無法啟動定位（6）。請確認網站使用 HTTPS、瀏覽器支援定位及網站權限設定。'
      };
      feedback(messages[code]||messages[6]);
    }
    if(window.isSecureContext===false||!navigator.geolocation){
      showFailure(6);return;
    }
    const request={timer:null,waitTimer:null,located:false};
    pendingGeolocate=request;
    locate.setAttribute('aria-busy','true');
    locate.textContent='定位中…（點此取消）';
    feedback('正在取得目前位置，如出現定位權限視窗請選擇允許。');
    function fail(code){
      if(request.located||!finishGeolocate(request))return;
      showFailure(code);
    }
    function searchWhenReady(a,b){
      if(pendingGeolocate!==request)return;
      if(changing||frtLoading||frtScopeRefresh){
        feedback('已取得位置，等待目前資料讀取完成後自動搜尋。');
        request.waitTimer=setTimeout(()=>searchWhenReady(a,b),150);
        return;
      }
      const r=frtParseDecimal(radius.value);
      if(!frtValidRadius(r)){
        finishGeolocate(request);canLocateWithRadius();return;
      }
      if(!finishGeolocate(request))return;
      apply({latitude:a,longitude:b,radiusKm:r,enabled:true});
    }
    // One request per click; a watchdog covers WebViews that never call back.
    request.timer=setTimeout(()=>fail(4),20000);
    try{
      navigator.geolocation.getCurrentPosition(position=>{
        if(pendingGeolocate!==request||request.located)return;
        const coords=position?.coords;
        const a=Number.isFinite(coords?.latitude)?Number(coords.latitude.toFixed(6)):NaN;
        const b=Number.isFinite(coords?.longitude)?Number(coords.longitude.toFixed(6)):NaN;
        if(!Number.isFinite(a)||Math.abs(a)>90||!Number.isFinite(b)||Math.abs(b)>180){fail(5);return;}
        request.located=true;
        lat.value=String(a);lon.value=String(b);
        lat.removeAttribute('aria-invalid');lon.removeAttribute('aria-invalid');
        clearTimeout(request.timer);
        request.timer=setTimeout(()=>{
          if(!finishGeolocate(request))return;
          analyticsEnd(false,undefined,'data_busy');
          feedback('已取得位置，但資料仍在讀取。請稍後重新定位。');
        },30000);
        searchWhenReady(a,b);
      },error=>fail(error?.code),{enableHighAccuracy:false,timeout:15000,maximumAge:30000});
    }catch{fail(6);}
  });
}

