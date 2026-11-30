/* FRT-only coordinate control; all rendering and querying remains FR core. */
function initFRTLocation(){
  const form=document.getElementById('frt-location-form');
  const lat=document.getElementById('frt-lat'),lon=document.getElementById('frt-lon'),radius=document.getElementById('frt-radius');
  const status=document.getElementById('frt-location-status'),clear=document.getElementById('frt-clear');
  const key='frt-location-v1';
  const valid=(a,b,r)=>[a,b,r].every(Number.isFinite)&&Math.abs(a)<=90&&Math.abs(b)<=180&&r>=0.1&&r<=100;
  function sync(){
    const f=APP_STATE.locationFilter;
    lat.value=f.enabled?f.latitude:'';
    lon.value=f.enabled?f.longitude:'';
    radius.value=f.radiusKm||5;
    status.textContent=f.enabled?`顯示 ${f.latitude.toFixed(5)}, ${f.longitude.toFixed(5)} 周圍 ${f.radiusKm} 公里內資料`:'目前顯示全台資料';
  }
  try{
    const f=JSON.parse(localStorage.getItem(key)||'null');
    if(f?.enabled&&valid(f.latitude,f.longitude,f.radiusKm))APP_STATE.locationFilter=f;
  }catch{}
  sync();
  let changing=false;
  async function apply(next){
    if(changing)return;
    changing=true;
    for(const el of form.elements)el.disabled=true;
    APP_STATE.locationFilter=next;
    try{localStorage.setItem(key,JSON.stringify(next));}catch{}
    sync();
    // Invalidate outstanding responses from other tabs and their lazy caches.
    ++discountsSearchSequence;++storeSearchSequence;++newProductsSearchSequence;
    ++promotionsRequestSequence;++globalSearchSequence;
    APP_STATE.loadedTabs.clear();
    try{
      const ok=await loadDashboardData();
      const active=APP_STATE.currentTab;
      const loader={'tab-stores':fetchNewStores,'tab-products':fetchNewProducts,'tab-promos':fetchPromotions,'tab-global-search':fetchGlobalProducts}[active];
      if(ok!==false&&loader&&(await loader(1))!==false)APP_STATE.loadedTabs.add(active);
      if(ok===false)status.textContent+='；資料暫時無法取得';
    }finally{
      changing=false;for(const el of form.elements)el.disabled=false;
    }
  }
  form.addEventListener('submit',e=>{
    e.preventDefault();
    const a=lat.valueAsNumber,b=lon.valueAsNumber,r=radius.valueAsNumber;
    if(!valid(a,b,r)){status.textContent='請輸入有效經緯度及 0.1–100 公里範圍。';return;}
    apply({latitude:a,longitude:b,radiusKm:r,enabled:true});
  });
  clear.addEventListener('click',()=>apply({latitude:null,longitude:null,radiusKm:5,enabled:false}));
}
