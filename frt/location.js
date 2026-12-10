/* FRT-only coordinate control; all rendering and querying remains FR core. */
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
  for(const [el,disabled] of controls)el.disabled=disabled;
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
  radius.addEventListener('input',()=>{if(radius.valueAsNumber>5)radius.value='5';});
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
    if(open)lat.focus();
  }
  toggle.addEventListener('click',()=>setManual(manual.hidden));
  initDashboardLoading();
  function sync(){
    const f=APP_STATE.locationFilter;
    lat.value=f.enabled?f.latitude:'';
    lon.value=f.enabled?f.longitude:'';
    radius.value=f.enabled?f.radiusKm:3;
    document.documentElement.classList.toggle('frt-location-ready',frtHasLocation()&&!window.FRT_DATA_PENDING);
    status.textContent='';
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
    locate.disabled=false;
    return true;
  }
  async function apply(next){
    if(changing||frtLoading||frtScopeRefresh||!next.enabled||!frtValidLocation(next.latitude,next.longitude,next.radiusKm))return;
    changing=true;
    // A valid manual search takes priority over a still-pending browser location.
    if(pendingGeolocate)finishGeolocate(pendingGeolocate);
    feedback('');
    APP_STATE.locationFilter=next;
    saveLocation(next);
    sync();
    try{await frtRefreshDashboardScope();}
    catch(error){showDatabaseUnavailable(error);}
    finally{changing=false;}
  }
  form.addEventListener('submit',e=>{
    e.preventDefault();
    const a=lat.valueAsNumber,b=lon.valueAsNumber,r=radius.valueAsNumber;
    if(!frtValidLocation(a,b,r)){feedback('請輸入有效經緯度及 0.1–5 公里範圍。');setManual(true);return;}
    apply({latitude:a,longitude:b,radiusKm:r,enabled:true});
  });
  function canLocateWithRadius(){
    if(frtValidRadius(radius.valueAsNumber))return true;
    feedback('請輸入有效的搜尋半徑（0.1–5 公里）。');
    radius.focus();
    return false;
  }
  locate.addEventListener('click',()=>{
    if(changing||frtLoading||!canLocateWithRadius())return;
    if(!navigator.geolocation){feedback('此瀏覽器不支援定位，請手動輸入經緯度。');setManual(true);return;}
    const request=Symbol();
    pendingGeolocate=request;
    locate.disabled=true;
    feedback('正在取得目前位置…');
    navigator.geolocation.getCurrentPosition(position=>{
      if(!finishGeolocate(request))return;
      const a=Number(position.coords.latitude.toFixed(6));
      const b=Number(position.coords.longitude.toFixed(6));
      const r=radius.valueAsNumber;
      if(changing||frtLoading)return;
      if(!canLocateWithRadius())return;
      if(!frtValidLocation(a,b,r)){feedback('無法取得有效位置，請重試或手動輸入。');setManual(true);return;}
      lat.value=a;lon.value=b;
      apply({latitude:a,longitude:b,radiusKm:r,enabled:true});
    },error=>{
      if(!finishGeolocate(request)||changing)return;
      feedback(error.code===1?'未取得定位權限，請允許瀏覽器存取位置或手動輸入。':'無法取得目前位置，請重試或手動輸入。');
      setManual(true);
    },{enableHighAccuracy:false,timeout:15000,maximumAge:0});
  });
}
