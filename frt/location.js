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
    ?'商品資料尚未就緒，請稍後再試。您仍可設定並記住經緯度。'
    :'目前無法讀取商品資料，請稍後再試或點選重新檢查資料。';
  box.classList.remove('hidden');
}
// FRT adds location controls and elapsed time to the shared loading lifecycle.
let frtLoading=null;
function frtBeginLoading(){
  const button=document.getElementById('btn-refresh');
  const status=document.getElementById('frt-load-status');
  const seconds=document.getElementById('frt-load-seconds');
  const label=button?.querySelector('span');
  const form=document.getElementById('frt-location-form');
  const controls=Array.from(form?.elements||[]).map(el=>[el,el.disabled]);
  const started=performance.now();
  const state={controls,button,label,status,seconds,timer:null};
  frtLoading=state;
  if(button){button.disabled=true;button.classList.add('frt-refresh-running');button.setAttribute('aria-busy','true');}
  for(const [el] of controls)el.disabled=true;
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
  for(const [el,disabled] of controls)el.disabled=el.id==='frt-geolocate'?el.getAttribute('aria-busy')==='true':disabled;
  if(label)label.textContent='更新資料';
  if(status){
    status.classList.remove('frt-loading-text');
    const noStores=success&&Number(APP_STATE.stats?.total_monitored_stores)===0;
    status.textContent=success?(noStores?'搜尋完成：此範圍內沒有收錄店家，請確認經緯度或調整搜尋半徑（最多 5 公里）。':'讀取完成'):'讀取失敗，請重試';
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
  const lat=document.getElementById('frt-lat'),lon=document.getElementById('frt-lon'),radius=document.getElementById('frt-radius');
  radius.addEventListener('input',()=>{if(frtParseDecimal(radius.value)>5)radius.value='5';});
  const status=document.getElementById('frt-location-status');
  const locate=document.getElementById('frt-geolocate');
  const prefix=window.UBER_RADAR_CONFIG?.SINGLE_POINT?'fr':'frt';
  const key=prefix+'-location-v1';
  const tabKey=prefix+'-location-tab-v1';
  const remember=document.getElementById('frt-remember-location');
  const manual=document.getElementById('frt-manual');
  const toggle=document.getElementById('frt-manual-toggle');
  function setManual(open){
    manual.hidden=!open;toggle.setAttribute('aria-expanded',String(open));
    if(!open&&manual.contains(document.activeElement))document.activeElement.blur();
  }
  toggle.addEventListener('click',()=>setManual(manual.hidden));
  for(const field of [lat,lon,radius]){
    field.addEventListener('input',()=>{
      field.removeAttribute('aria-invalid');
      if(![lat,lon,radius].some(el=>el.getAttribute('aria-invalid')==='true'))status.textContent='';
    });
  }
  initDashboardLoading();
  function sync(){
    const f=APP_STATE.locationFilter;
    lat.value=f.enabled?f.latitude:'';
    lon.value=f.enabled?f.longitude:'';
    radius.value=f.enabled?f.radiusKm:3;
    document.documentElement.classList.toggle('frt-location-ready',frtHasLocation()&&!window.FRT_DATA_PENDING);
    status.textContent='';
    for(const field of [lat,lon,radius])field.removeAttribute('aria-invalid');
    setManual(false);
  }
  const {saved,location}=prefix==='frt'?frtStartupLocation:frtReadStoredLocation(prefix);
  // Default to remembering location; respect any explicit opt-out on future visits.
  const rememberKey=prefix+'-remember-location-v1';
  let preference=null;
  try{preference=localStorage.getItem(rememberKey);}catch{}
  remember.checked=preference==='false'?false:true;
  if(location)APP_STATE.locationFilter=location;
  function saveLocation(f){
    try{sessionStorage.setItem(tabKey,JSON.stringify(f));}catch{}
    try{
      if(remember.checked)localStorage.setItem(key,JSON.stringify(f));
      else localStorage.removeItem(key);
    }catch{}
  }
  remember.addEventListener('change',()=>{
    try{localStorage.setItem(rememberKey,String(remember.checked));}catch{}
    if(frtHasLocation())saveLocation(APP_STATE.locationFilter);
    else if(!remember.checked){try{localStorage.removeItem(key);}catch{}}
  });
  if(frtHasLocation())saveLocation(APP_STATE.locationFilter);
  sync();
  if(window.FRT_DATA_PENDING)frtShowDataNotice('pending');
  document.getElementById('frt-data-retry')?.addEventListener('click',()=>window.location.reload());
  function feedback(message){
    status.textContent=message;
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
    locate.disabled=Boolean(frtLoading);
    return true;
  }
  async function apply(next){
    if(!next.enabled||!frtValidLocation(next.latitude,next.longitude,next.radiusKm))return;
    if(changing||frtLoading||frtScopeRefresh){feedback('資料正在讀取，請於讀取完成後再搜尋。');return;}
    changing=true;
    // A valid manual search takes priority over a still-pending browser location.
    if(pendingGeolocate)finishGeolocate(pendingGeolocate);
    feedback('');
    if(form.contains(document.activeElement))document.activeElement.blur();
    APP_STATE.locationFilter=next;
    saveLocation(next);
    sync();
    try{await frtRefreshDashboardScope();}
    catch(error){showDatabaseUnavailable(error);}
    finally{changing=false;}
  }
  form.addEventListener('submit',e=>{
    e.preventDefault();
    const a=frtParseDecimal(lat.value),b=frtParseDecimal(lon.value),r=frtParseDecimal(radius.value);
    if(!Number.isFinite(a)||Math.abs(a)>90){invalidField(lat,'請輸入有效緯度（-90 至 90）。');return;}
    if(!Number.isFinite(b)||Math.abs(b)>180){invalidField(lon,'請輸入有效經度（-180 至 180）。');return;}
    if(!canLocateWithRadius())return;
    apply({latitude:a,longitude:b,radiusKm:r,enabled:true});
  });
  function invalidField(field,message){
    for(const el of [lat,lon,radius])el.removeAttribute('aria-invalid');
    field.setAttribute('aria-invalid','true');
    if(field!==radius)setManual(true);
    feedback(message);
  }
  function canLocateWithRadius(){
    if(frtValidRadius(frtParseDecimal(radius.value)))return true;
    invalidField(radius,'請輸入有效的搜尋半徑（0.1–5 公里）。');
    return false;
  }
  locate.addEventListener('click',()=>{
    if(pendingGeolocate||changing||frtLoading){feedback('資料正在讀取或定位中，請稍候。');return;}
    if(!canLocateWithRadius())return;
    if(window.isSecureContext===false||!navigator.geolocation){
      feedback('此頁面無法使用定位，請以 HTTPS 網址在 Safari 或 Chrome 開啟，或手動輸入。');
      setManual(true);return;
    }
    const request={timer:null,waitTimer:null,attempt:0};
    const maxAttempts=3;
    pendingGeolocate=request;
    locate.disabled=true;
    locate.setAttribute('aria-busy','true');
    feedback('正在取得目前位置，如出現定位權限視窗請選擇允許。');
    function fail(message){
      if(!finishGeolocate(request))return;
      setManual(true);
      feedback(message);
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
        finishGeolocate(request);setManual(true);canLocateWithRadius();return;
      }
      if(!finishGeolocate(request))return;
      apply({latitude:a,longitude:b,radiusKm:r,enabled:true});
    }
    function acquire(){
      const attempt=++request.attempt;
      const current=()=>pendingGeolocate===request&&request.attempt===attempt;
      const highAccuracy=attempt===2;
      function retry(code){
        if(!current())return;
        clearTimeout(request.timer);
        if(code===1){
          fail('定位權限未開啟或已遭拒絕。請在 Safari 網頁設定將位置改為「允許」或「詢問」，並確認 iPhone 設定 → 隱私權與安全性 → 定位服務已開啟；再按「取得目前位置」重新申請。');
          return;
        }
        const reason=code===3?'定位逾時':code===2?'手機暫時無法取得位置':code===4?'手機未回傳定位結果':code===5?'手機回傳無效經緯度':'瀏覽器無法啟動定位';
        if(attempt<maxAttempts){
          feedback(reason+'，正在自動重新定位（第 '+(attempt+1)+'/'+maxAttempts+' 次）…');
          acquire();
        }else{
          fail(reason+'（已嘗試 '+maxAttempts+' 次）。請確認定位服務已開啟、移至訊號較佳處，或改用 Safari 開啟後重試。');
        }
      }
      // The native permission prompt must be initiated synchronously from the
      // original click, not after a Permissions API query or a timeout.
      // A watchdog handles WebViews which never deliver a callback. On a
      // pending native prompt, give the user time to respond.
      request.timer=setTimeout(()=>retry(4),attempt===1?90000:45000);
      try{
        navigator.geolocation.getCurrentPosition(position=>{
          if(!current())return;
          const coords=position?.coords;
          const a=Number.isFinite(coords?.latitude)?Number(coords.latitude.toFixed(6)):NaN;
          const b=Number.isFinite(coords?.longitude)?Number(coords.longitude.toFixed(6)):NaN;
          if(!Number.isFinite(a)||Math.abs(a)>90||!Number.isFinite(b)||Math.abs(b)>180){
            retry(5);return;
          }
          lat.value=String(a);lon.value=String(b);
          lat.removeAttribute('aria-invalid');lon.removeAttribute('aria-invalid');
          clearTimeout(request.timer);
          request.timer=setTimeout(()=>fail('已取得經緯度，但資料仍在讀取。請稍後按搜尋。'),45000);
          searchWhenReady(a,b);
        },error=>retry(error.code),{
          enableHighAccuracy:highAccuracy,
          timeout:attempt===1?12000:20000,
          maximumAge:0
        });
      }catch(error){
        retry(6);
      }
    }
    acquire();
  });
}
