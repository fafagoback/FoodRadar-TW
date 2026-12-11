const {chromium}=require('playwright');
const fs=require('node:fs/promises');
const BASE=process.env.BASE_URL||'https://fafagoback.github.io/FoodRadar-TW/';
const EXPECTED=String(process.env.EXPECTED_BATCH||'').trim();
const GENERATION=String(process.env.EXPECTED_GENERATION||'').trim();
const DIR=process.env.SCREENSHOT_DIR||'screenshots';
const COMMIT=process.env.EXPECTED_COMMIT||'';
const ROUTED=process.env.EXPECTED_ROUTED==='true';
const PROJECT=process.env.EXPECTED_PROJECT||'';
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function waitForVersion(){
 for(let i=0;i<90;i++){
  try{
   const r=await fetch(BASE+'version.json?live='+Date.now(),{headers:{'Cache-Control':'no-cache'},signal:AbortSignal.timeout(15000)});
   if(r.ok){const v=await r.json();if(v.storage==='supabase-sql'&&v.data_revision==='supabase-sql-v2'&&(ROUTED?v.rotation_reader==='dual-v1':v.generation===GENERATION)&&(!COMMIT||v.commit===COMMIT))return v;
    console.log('FRT_SITE_WAIT',BASE,v.storage,v.batch,EXPECTED);}
  }catch(e){console.log('FRT_SITE_WAIT',BASE,String(e).slice(0,150));}
  await pause(5000);
 }
 throw Error('Site did not expose a compatible SQL deployment: '+BASE);
}
async function main(){
 if(!/^\d{14}$/.test(EXPECTED)||!new RegExp('^'+EXPECTED+'_[a-f0-9]{16}$').test(GENERATION))throw Error('Missing verified SQL generation');
 await fs.mkdir(DIR,{recursive:true});
 const version=await waitForVersion();
 const browser=await chromium.launch({headless:true,args:['--no-sandbox']});
 const page=await browser.newPage({viewport:{width:1440,height:900},deviceScaleFactor:1,locale:'zh-TW'});
 page.setDefaultTimeout(120000);
 const errors=[],hf=[],observed=[],edge=[],sqlRequests=[];
 page.on('request',r=>{
  if(r.url().includes('/functions/v1/'))edge.push(r.url());
  if(r.url().includes('/rest/v1/rpc/frt_catalog_read_rpc')&&r.method()==='POST'){
   try{sqlRequests.push(r.postDataJSON());}catch(_){}
  }
 });
 page.on('pageerror',e=>errors.push(String(e.message).slice(0,300)));
 page.on('request',req=>{if(/huggingface\.co\/.*\/DB\/|hf\.co\/.*\/DB\//.test(req.url()))hf.push(req.url());});
 page.on('response',async r=>{
  if(!r.url().includes('/rest/v1/rpc/frt_catalog_read_rpc')||r.request().method()!=='POST')return;
  try{const req=r.request().postDataJSON(),j=await r.json();observed.push({method:req.method,ok:r.ok(),generation:j.generation,total:j.data?.total,rows:Array.isArray(j.data)?j.data.length:undefined});}catch(e){}
 });
 try{
  await page.goto(BASE+'?smoke='+Date.now(),{waitUntil:'domcontentloaded',timeout:60000});
  await page.evaluate(()=>{window.__frtNavigationSentinel='same-document';});
  await page.locator('#frt-manual-toggle').click();
  if(await page.locator('#frt-lat').evaluate(el=>document.activeElement===el))throw Error('Manual toggle must not force keyboard');
  if(await page.locator('#frt-lat').inputValue()!==''||await page.locator('#frt-lon').inputValue()!=='')throw Error('Empty coordinates must not look prefilled');
  for(const field of ['#frt-lat','#frt-lon']){
    if(await page.locator(field).getAttribute('inputmode')!=='decimal')throw Error('Missing decimal keyboard '+field);
    if(await page.locator(field).getAttribute('placeholder')!==null)throw Error('Coordinate inputs must have no placeholder '+field);
  }
  await page.locator('#frt-search-location').click();
  if(await page.locator('#frt-lat').getAttribute('aria-invalid')!=='true')throw Error('Missing latitude validation');
  await page.locator('#frt-lat').fill('25.033');
  await page.locator('#frt-search-location').click();
  if(await page.locator('#frt-lon').getAttribute('aria-invalid')!=='true')throw Error('Missing longitude validation');
  if(!(await page.evaluate(()=>frtParseDecimal('２５．０３３')===25.033&&frtParseDecimal('121,5654')===121.5654&&Number.isNaN(frtParseDecimal(''))&&Number.isNaN(frtParseDecimal('25.1x')))))throw Error('Coordinate decimal parsing');
  await page.locator('#frt-lon').fill('121.5654');
  const radius=page.locator('#frt-radius');
  if(await radius.getAttribute('max')!=='5')throw Error('Radius contract');
  if(process.env.CHECK_ROUTE_FALLBACK==='true'){
   if(await radius.inputValue()!=='3')throw Error('Radius default must be 3 km');
   await radius.fill('9');
   if(await radius.inputValue()!=='5')throw Error('Radius input must clamp to 5 km');
  }
  await radius.fill('5');
  await page.locator('#frt-search-location').click();
  if(!(await page.locator('#frt-manual').isHidden()))throw Error('Successful manual search must collapse controls');
  await page.waitForFunction(()=>{const e=document.getElementById('stat-total-stores');return e&&/\d/.test(e.textContent)&&window.__FRT_SQL_RELEASE__?.generation;},null,{timeout:180000});
  if(await page.evaluate(()=>window.__frtNavigationSentinel)!=='same-document')throw Error('Coordinate search reloaded the document');
  const actual=await page.evaluate(()=>window.__FRT_SQL_RELEASE__);
  if(actual.generation!==GENERATION||(PROJECT&&actual.project_ref!==PROJECT))throw Error('Browser generation or project mismatch '+JSON.stringify(actual));
  let localDiscounts=null;
  if(process.env.CHECK_ROUTE_FALLBACK==='true'){
   await page.waitForFunction(()=>APP_STATE.loadedTabs.has('tab-discounts')&&document.getElementById('frt-load-status')?.textContent==='讀取完成',null,{timeout:180000});
   const initial=await page.evaluate(()=>({total:APP_STATE.discountsTotal,rows:APP_STATE.discounts.length}));
   if(initial.total<1)throw Error('No real discounts for local sorting test');
   const reads=sqlRequests.length;
   const priceSort=page.locator('[data-frt-discount-sort="price"]');
   await priceSort.click();
   await page.waitForFunction(()=>APP_STATE.loadedTabs.has('tab-discounts')&&APP_STATE.filters.discountSort==='price_desc');
   await priceSort.click();
   await page.waitForFunction(()=>APP_STATE.loadedTabs.has('tab-discounts')&&APP_STATE.filters.discountSort==='price_asc');
   if(initial.total>50){
    await page.evaluate(()=>changeDiscountsPage(2));
    await page.waitForFunction(()=>APP_STATE.loadedTabs.has('tab-discounts')&&APP_STATE.discountsPage===2);
    await page.evaluate(()=>changeDiscountsPage(1));
    await page.waitForFunction(()=>APP_STATE.loadedTabs.has('tab-discounts')&&APP_STATE.discountsPage===1);
   }
   await pause(500);
   if(sqlRequests.length!==reads)throw Error('Local discount sort or pagination issued SQL');
   const final=await page.evaluate(()=>({total:APP_STATE.discountsTotal,prices:APP_STATE.discounts.map(x=>Number(x.current_price))}));
   if(final.total!==initial.total||final.prices.some((x,i)=>i>0&&x<final.prices[i-1]))throw Error('Local discount ordering or total mismatch');
   localDiscounts={status:'PASS',total:initial.total,additionalSQL:sqlRequests.length-reads};
   console.log('FRT_LOCAL_DISCOUNT_ACCEPTANCE='+JSON.stringify(localDiscounts));
  }
  await page.locator('#btn-global-search').click();
  const input=page.locator('#global-search-input');
  await input.fill('雞');
  const row=page.locator('#global-products-grid tr:has(button[data-action="history"])');
  await row.first().waitFor({state:'visible',timeout:180000});
  const products=await row.count();
  await page.screenshot({path:DIR+'/products.png',fullPage:true});
  await row.first().locator('button[data-action="history"]').click();
  await page.waitForFunction(()=>{const modal=document.getElementById('price-history-modal'),body=document.getElementById('modal-history-tbody');return modal&&!modal.classList.contains('hidden')&&body&&body.textContent.trim()&&!/載入|讀取|計算中/.test(body.textContent);},null,{timeout:180000});
  await page.screenshot({path:DIR+'/history.png',fullPage:true});
  await pause(600);
  for(const method of ['version','overview','searchProductsPage','packedCurrentProduct','packedHistory']){
   if(!observed.some(r=>r.method===method&&r.ok&&r.generation===GENERATION))throw Error('Missing successful browser SQL method '+method);
  }
  if(hf.length||edge.length)throw Error('Browser unexpectedly read HF or Edge Function');
  if(!products)throw Error('No visible real products');
  // Block both session reads and writes while keeping the document open.
  await page.evaluate(()=>{
    const originalGet=Storage.prototype.getItem,originalSet=Storage.prototype.setItem;
    Storage.prototype.getItem=function(...args){if(this===window.sessionStorage)throw new Error('session blocked');return originalGet.apply(this,args);};
    Storage.prototype.setItem=function(...args){if(this===window.sessionStorage)throw new Error('session blocked');return originalSet.apply(this,args);};
  });
  await page.locator('#price-history-modal button').first().evaluate(()=>{if(typeof hidePriceHistoryModal==='function')hidePriceHistoryModal();});
  await page.locator('#frt-manual-toggle').click();
  await page.locator('#frt-lat').fill('25.034');
  const newOverview=page.waitForResponse(r=>{
    try{return r.url().includes('/rest/v1/rpc/frt_catalog_read_rpc')&&r.request().postDataJSON()?.method==='overview'&&r.request().postDataJSON()?.args?.[0]?.latitude===25.034&&r.ok();}
    catch{return false;}
  },{timeout:180000});
  await page.locator('#frt-search-location').click();
  await newOverview;
  await page.waitForFunction(()=>document.getElementById('frt-load-status')?.textContent==='讀取完成',null,{timeout:180000});
  if(await page.evaluate(()=>window.__frtNavigationSentinel)!=='same-document')throw Error('Storage-blocked search reloaded document');
  if(await page.evaluate(()=>APP_STATE.locationFilter.latitude)!==25.034)throw Error('Storage-blocked coordinates were not applied');
  // Isolate GPS callback handling from the real SQL acceptance above.
  const gps=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true,locale:'zh-TW',userAgent:'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1'});
  try{
    await gps.goto(BASE+'?gps='+Date.now(),{waitUntil:'domcontentloaded',timeout:60000});
    await gps.evaluate(()=>{
      window.__gpsCalls=[];window.__gpsSearches=[];
      Object.defineProperty(navigator,'geolocation',{configurable:true,value:{getCurrentPosition(success,error,options){window.__gpsCalls.push({success,error,options});}}});
      frtRefreshDashboardScope=async()=>{window.__gpsSearches.push({...APP_STATE.locationFilter});return true;};
    });
    for(const [index,code,reason] of [[0,1,'定位權限未開啟'],[1,2,'手機暫時無法取得位置'],[2,3,'定位逾時']]){
      await gps.locator('#frt-geolocate').click();
      await gps.evaluate(({index,code})=>window.__gpsCalls[index].error({code}),{index,code});
      if(!(await gps.locator('#frt-location-status').textContent()).includes(reason))throw Error('GPS error not visible: '+code);
      if(await gps.locator('#frt-geolocate').getAttribute('data-external-browser'))throw Error('Safari wrongly redirected to external browser');
      if(await gps.locator('#frt-geolocate').isDisabled())throw Error('GPS failed button stuck disabled');
      if(await gps.evaluate(()=>window.__gpsCalls.length)!==index+1)throw Error('GPS unexpectedly retried');
    }
    await gps.locator('#frt-geolocate').click();
    await gps.evaluate(()=>{
      frtScopeRefresh=Promise.resolve();
      window.__gpsCalls[3].success({coords:{latitude:25.033,longitude:121.5654}});
    });
    if(await gps.locator('#frt-lat').inputValue()!=='25.033'||await gps.locator('#frt-lon').inputValue()!=='121.5654')throw Error('GPS callback coordinates discarded during refresh');
    await gps.evaluate(()=>{frtScopeRefresh=null;});
    await gps.waitForFunction(()=>window.__gpsSearches.length===1);
    if(!(await gps.evaluate(()=>window.__gpsSearches[0].latitude===25.033&&window.__gpsSearches[0].longitude===121.5654)))throw Error('GPS did not trigger coordinate search');
    if(await gps.locator('#frt-geolocate').isDisabled())throw Error('GPS button stuck disabled');
    await gps.locator('#frt-geolocate').click();
    await gps.evaluate(()=>window.__gpsCalls[4].success({coords:{latitude:NaN,longitude:121.5654}}));
    if(!(await gps.locator('#frt-location-status').textContent()).includes('無效經緯度'))throw Error('GPS invalid coordinates not reported');
    if(await gps.evaluate(()=>window.__gpsCalls.length)!==5)throw Error('GPS retry limit exceeded');
    console.log('FRT_GPS_CALLBACK_ACCEPTANCE=PASS');
  }finally{await gps.close();}
  let routeFallback=null;
  // Real deployed website and actual SB data, with only the route endpoint
  // blocked in an isolated browser. No mocked SQL responses or database writes.
  if(process.env.CHECK_ROUTE_FALLBACK==='true'&&version.rotation_reader==='dual-v1'){
   const backup=await browser.newPage({viewport:{width:1440,height:900},deviceScaleFactor:1,locale:'zh-TW'});
   let blocked=0;
   const realReads=[];
   try{
    backup.on('response',async r=>{
     if(!r.url().includes('/rest/v1/rpc/frt_catalog_read_rpc')||r.request().method()!=='POST')return;
     try{const q=r.request().postDataJSON(),j=await r.json();realReads.push({method:q.method,ok:r.ok(),generation:j.generation});}catch(_){}
    });
    await backup.route('**/rest/v1/rpc/frt_catalog_route_rpc',route=>{blocked++;return route.abort('failed');});
    await backup.goto(BASE+'?route-fallback='+Date.now(),{waitUntil:'domcontentloaded',timeout:60000});
    await backup.locator('#frt-manual-toggle').click();
    await backup.locator('#frt-lat').fill('25.033');
    await backup.locator('#frt-lon').fill('121.5654');
    await backup.locator('#frt-radius').fill('5');
    await backup.locator('#frt-search-location').click();
    await backup.waitForFunction(()=>window.__FRT_SQL_RELEASE__?.route_recovery===true&&document.getElementById('frt-load-status')?.textContent==='讀取完成',null,{timeout:180000});
    await backup.locator('#btn-global-search').click();
    await backup.locator('#global-search-input').fill('雞');
    const result=backup.locator('#global-products-grid tr:has(button[data-action="history"])');
    await result.first().waitFor({state:'visible',timeout:180000});
    const release=await backup.evaluate(()=>window.__FRT_SQL_RELEASE__);
    if(!blocked||release.generation!==GENERATION||(PROJECT&&release.project_ref!==PROJECT)||release.sha256!==version.db_sha256)throw Error('Invalid backup route receipt');
    if(!realReads.some(r=>r.method==='searchProductsPage'&&r.ok&&r.generation===GENERATION))throw Error('No real backup SQL product response');
    routeFallback={status:'PASS',blocked,release,visible_products:await result.count(),realReads};
    await backup.screenshot({path:DIR+'/route-fallback.png',fullPage:true});
   }catch(error){await backup.screenshot({path:DIR+'/route-fallback-failed.png',fullPage:true}).catch(()=>{});throw error;}
   finally{await backup.close();}
  }
  const report={status:'PASS',url:BASE,batch:EXPECTED,generation:GENERATION,version,visible_products:products,observed,hf,errors,routeFallback,localDiscounts};
  await fs.writeFile(DIR+'/report.json',JSON.stringify(report,null,2));
  console.log('FRT_REAL_PAGES_BROWSER_ACCEPTANCE='+JSON.stringify(report));
 }catch(error){await page.screenshot({path:DIR+'/failed.png',fullPage:true}).catch(()=>{});await fs.writeFile(DIR+'/report.json',JSON.stringify({status:'FAIL',url:BASE,error:String(error),observed,hf,errors},null,2));throw error;}
 finally{await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1});
