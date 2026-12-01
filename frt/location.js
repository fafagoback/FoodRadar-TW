/* FRT-only coordinate control; all rendering and querying remains FR core. */
function frtHasLocation(){
  const f=APP_STATE.locationFilter;
  return Boolean(f?.enabled && [f.latitude,f.longitude,f.radiusKm].every(Number.isFinite)
    && Math.abs(f.latitude)<=90 && Math.abs(f.longitude)<=180 && f.radiusKm>=0.1 && f.radiusKm<=100);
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
function initFRTLocation(){
  const form=document.getElementById('frt-location-form');
  const lat=document.getElementById('frt-lat'),lon=document.getElementById('frt-lon'),radius=document.getElementById('frt-radius');
  const status=document.getElementById('frt-location-status');
  const locate=document.getElementById('frt-geolocate');
  const key='frt-location-v1';
  const valid=(a,b,r)=>[a,b,r].every(Number.isFinite)&&Math.abs(a)<=90&&Math.abs(b)<=180&&r>=0.1&&r<=100;
  function sync(){
    const f=APP_STATE.locationFilter;
    lat.value=f.enabled?f.latitude:'';
    lon.value=f.enabled?f.longitude:'';
    radius.value=f.radiusKm||5;
    document.documentElement.classList.toggle('frt-location-ready',frtHasLocation()&&!window.FRT_DATA_PENDING);
    status.textContent='';
  }
  try{
    const f=JSON.parse(localStorage.getItem(key)||'null');
    if(f?.enabled&&valid(f.latitude,f.longitude,f.radiusKm))APP_STATE.locationFilter=f;
  }catch{}
  sync();
  if(window.FRT_DATA_PENDING)frtShowDataNotice('pending');
  document.getElementById('frt-data-retry')?.addEventListener('click',()=>window.location.reload());
  function feedback(message){
    status.textContent=message;
    const header=document.getElementById('inline-feedback');
    if(header)header.textContent=message;
  }
  let changing=false;
  async function apply(next){
    if(changing||!next.enabled||!valid(next.latitude,next.longitude,next.radiusKm))return;
    // Applying the same valid location must not clear working views or query again.
    const current=APP_STATE.locationFilter;
    if(current?.enabled&&current.latitude===next.latitude&&current.longitude===next.longitude&&
      current.radiusKm===next.radiusKm&&APP_STATE.loadedTabs.has('tab-discounts')&&
      !window.__FR_LAST_LOAD_ERROR__&&!window.FRT_DATA_PENDING){
      feedback('經緯度已記住，沿用目前資料。');
      return;
    }
    changing=true;
    feedback('');
    for(const el of form.elements)el.disabled=true;
    APP_STATE.locationFilter=next;
    try{localStorage.setItem(key,JSON.stringify(next));}catch{}
    sync();
    if(window.FRT_DATA_PENDING){
      feedback('正式資料尚未發布，經緯度已記住。');
      changing=false;for(const el of form.elements)el.disabled=false;
      return;
    }
    // Invalidate outstanding responses from other tabs and their lazy caches.
    ++discountsSearchSequence;++storeSearchSequence;++newProductsSearchSequence;
    ++promotionsRequestSequence;++globalSearchSequence;
    APP_STATE.loadedTabs.clear();
    try{
      const ok=await loadDashboardData();
      const active=APP_STATE.currentTab;
      const loader={'tab-stores':fetchNewStores,'tab-products':fetchNewProducts,'tab-promos':fetchPromotions,'tab-global-search':fetchGlobalProducts}[active];
      if(ok!==false&&loader&&(await loader(1))!==false)APP_STATE.loadedTabs.add(active);
      if(ok===false){feedback('資料暫時無法取得');if(document.getElementById('frt-data-notice')?.classList.contains('hidden'))frtShowDataNotice('error');}else if(!window.__FR_LAST_LOAD_ERROR__)frtShowDataNotice(null);
    }finally{
      changing=false;for(const el of form.elements)el.disabled=false;
    }
  }
  form.addEventListener('submit',e=>{
    e.preventDefault();
    const a=lat.valueAsNumber,b=lon.valueAsNumber,r=radius.valueAsNumber;
    if(!valid(a,b,r)){feedback('請輸入有效經緯度及 0.1–100 公里範圍。');return;}
    apply({latitude:a,longitude:b,radiusKm:r,enabled:true});
  });
  locate.addEventListener('click',()=>{
    if(changing)return;
    if(!navigator.geolocation){feedback('此瀏覽器不支援定位，請手動輸入經緯度。');return;}
    locate.disabled=true;
    feedback('正在取得目前位置…');
    navigator.geolocation.getCurrentPosition(position=>{
      locate.disabled=false;
      const a=Number(position.coords.latitude.toFixed(6));
      const b=Number(position.coords.longitude.toFixed(6));
      const r=radius.valueAsNumber;
      if(changing)return;
      if(!valid(a,b,r)){feedback('請輸入有效的搜尋半徑（0.1–100 公里）。');return;}
      lat.value=a;lon.value=b;
      apply({latitude:a,longitude:b,radiusKm:r,enabled:true});
    },error=>{
      locate.disabled=false;
      if(changing)return;
      feedback(error.code===1?'未取得定位權限，請允許瀏覽器存取位置或手動輸入。':'無法取得目前位置，請重試或手動輸入。');
    },{enableHighAccuracy:false,timeout:15000,maximumAge:0});
  });
}
