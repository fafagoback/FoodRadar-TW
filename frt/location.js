/* FRT-only coordinate control; all rendering and querying remains FR core. */
function frtHasLocation(){
  const f=APP_STATE.locationFilter;
  return Boolean(f?.enabled && [f.latitude,f.longitude,f.radiusKm].every(Number.isFinite)
    && Math.abs(f.latitude)<=90 && Math.abs(f.longitude)<=180 && f.radiusKm>=0.1 && f.radiusKm<=5);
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
  const valid=(a,b,r)=>[a,b,r].every(Number.isFinite)&&Math.abs(a)<=90&&Math.abs(b)<=180&&r>=0.1&&r<=5;
  function sync(){
    const f=APP_STATE.locationFilter;
    lat.value=f.enabled?f.latitude:'';
    lon.value=f.enabled?f.longitude:'';
    radius.value=f.radiusKm||5;
    document.documentElement.classList.toggle('frt-location-ready',frtHasLocation()&&!window.FRT_DATA_PENDING);
    status.textContent='';
    setManual(false);
  }
  try{
    const capSaved=f=>f&&Number.isFinite(f.radiusKm)&&f.radiusKm>5?{...f,radiusKm:5}:f;
    const saved=capSaved(JSON.parse(localStorage.getItem(key)||'null'));
    const tab=capSaved(JSON.parse(sessionStorage.getItem(tabKey)||'null'));
    remember.checked=Boolean(saved?.enabled&&valid(saved.latitude,saved.longitude,saved.radiusKm));
    const f=tab?.enabled&&valid(tab.latitude,tab.longitude,tab.radiusKm)?tab:saved;
    if(f?.enabled&&valid(f.latitude,f.longitude,f.radiusKm))APP_STATE.locationFilter=f;
  }catch{}
  function saveLocation(f){
    try{sessionStorage.setItem(tabKey,JSON.stringify(f));}catch{}
    try{
      if(remember.checked)localStorage.setItem(key,JSON.stringify(f));
      else localStorage.removeItem(key);
    }catch{}
  }
  remember.addEventListener('change',()=>{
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
  function apply(next){
    if(changing||frtLoading||!next.enabled||!valid(next.latitude,next.longitude,next.radiusKm))return;
    // A deliberate search always starts a new document/SQLite worker and
    // fetches the latest HF pointer, even for the exact same coordinates.
    changing=true;
    feedback('');
    APP_STATE.locationFilter=next;
    saveLocation(next);
    sync();
    try{
      const stored=JSON.parse(sessionStorage.getItem(tabKey)||'null');
      if(!stored||stored.latitude!==next.latitude||stored.longitude!==next.longitude||stored.radiusKm!==next.radiusKm)
        throw Error('Location session unavailable');
    }catch(error){
      changing=false;
      feedback('瀏覽器無法儲存本次搜尋位置，請允許網站儲存後再試。');
      const visible=document.getElementById('frt-load-status');
      if(visible)visible.textContent='無法開始搜尋：請允許瀏覽器網站儲存。';
      return;
    }
    markDashboardLoading();
    frtBeginLoading();
    window.location.reload();
  }
  form.addEventListener('submit',e=>{
    e.preventDefault();
    const a=lat.valueAsNumber,b=lon.valueAsNumber,r=radius.valueAsNumber;
    if(!valid(a,b,r)){feedback('請輸入有效經緯度及 0.1–5 公里範圍。');setManual(true);return;}
    apply({latitude:a,longitude:b,radiusKm:r,enabled:true});
  });
  locate.addEventListener('click',()=>{
    if(changing||frtLoading)return;
    if(!navigator.geolocation){feedback('此瀏覽器不支援定位，請手動輸入經緯度。');setManual(true);return;}
    locate.disabled=true;
    feedback('正在取得目前位置…');
    navigator.geolocation.getCurrentPosition(position=>{
      locate.disabled=false;
      const a=Number(position.coords.latitude.toFixed(6));
      const b=Number(position.coords.longitude.toFixed(6));
      const r=radius.valueAsNumber;
      if(changing||frtLoading)return;
      if(!valid(a,b,r)){feedback('請輸入有效的搜尋半徑（0.1–5 公里）。');return;}
      lat.value=a;lon.value=b;
      apply({latitude:a,longitude:b,radiusKm:r,enabled:true});
    },error=>{
      locate.disabled=false;
      if(changing)return;
      feedback(error.code===1?'未取得定位權限，請允許瀏覽器存取位置或手動輸入。':'無法取得目前位置，請重試或手動輸入。');
      setManual(true);
    },{enableHighAccuracy:false,timeout:15000,maximumAge:0});
  });
}
