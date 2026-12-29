const {webkit,devices}=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const mode=process.argv[2],base=process.argv[3];
const dir='iphone-results';
const coords={latitude:25.033,longitude:121.5654,accuracy:15};
const report={mode,base,engine:'WebKit',device:'iPhone 13',coordinates:coords,checks:[],errors:[]};
const check=(name,details={})=>{report.checks.push({name,status:'PASS',...details});console.log('PASS',name,JSON.stringify(details));};
const status=p=>p.locator('#frt-location-status').textContent();
async function ready(p){
  await p.goto(base+'?iphone-test='+Date.now(),{waitUntil:'domcontentloaded',timeout:90000});
  await p.waitForFunction(()=>typeof frtHasLocation==='function'&&typeof APP_STATE!=='undefined'&&typeof frtRefreshDashboardScope==='function'&&document.getElementById('frt-geolocate')?.getBoundingClientRect().height>0,{},{timeout:90000});
  await p.locator('#frt-geolocate').waitFor({state:'visible'});
}
async function tap(p,selector){
  // Linux WebKit may expose a mobile viewport without hardware touch points.
  // Record the actual input method; never represent a mouse click as a touch test.
  const touch=await p.evaluate(()=>navigator.maxTouchPoints>0);
  if(touch){await p.locator(selector).tap({timeout:60000});}
  else{await p.locator(selector).click({timeout:60000});}
}
async function screenshot(p,name){await p.screenshot({path:dir+'/'+name+'.png',timeout:30000});}
async function coordinates(p){
  assert.equal(await p.locator('#frt-lat').inputValue(),String(coords.latitude));
  assert.equal(await p.locator('#frt-lon').inputValue(),String(coords.longitude));
}
async function installMockSearch(p){
  // Only for isolated callback cases on the freshly compiled website.
  // Live mode never replaces the dashboard search or any SQL response.
  await p.evaluate(()=>{
    window.__gpsSearches=[];
    frtRefreshDashboardScope=async()=>{window.__gpsSearches.push({...APP_STATE.locationFilter});return true;};
  });
}
async function main(){
 await fs.mkdir(dir,{recursive:true});
 const browser=await webkit.launch();
 let context,page;
 async function open(native,inApp=false){
   if(context)await context.close();
   context=await browser.newContext({...devices['iPhone 13'],locale:'zh-TW',timezoneId:'Asia/Taipei',...(native?{geolocation:coords,permissions:['geolocation']}:{ }),...(inApp?{userAgent:devices['iPhone 13'].userAgent+' Line/15.0.0'}:{})});
   page=await context.newPage();
   page.on('pageerror',e=>report.errors.push(e.message));
   page.setDefaultTimeout(30000);
   await ready(page);
   return page;
 }
 try{
  await open(true);
  report.ua=await page.evaluate(()=>navigator.userAgent);
  assert.match(report.ua,/iPhone/);
  report.input=await page.evaluate(()=>({maxTouchPoints:navigator.maxTouchPoints,width:innerWidth,screenWidth:screen.width,devicePixelRatio}));
  assert.equal(report.input.screenWidth,devices['iPhone 13'].screen.width);
  check('iPhone Safari user agent and mobile screen',{ua:report.ua,...report.input});
  if(!report.input.maxTouchPoints)console.warn('LIMITATION: Linux WebKit reports no hardware touch points; using browser click for functional testing. Native touch is not verified.');
  await screenshot(page,'01-initial');
  if(mode==='built'){
   await installMockSearch(page);
   assert.equal(await page.locator('#frt-address').isVisible(),true);
   for(const f of ['#frt-lat','#frt-lon']){
    assert.equal(await page.locator(f).getAttribute('type'),'hidden');
    assert.equal(await page.locator(f).inputValue(),'');
   }
   assert.equal(await page.locator('#frt-radius').inputValue(),'3');
   await screenshot(page,'02-address-entry');
   await tap(page,'#frt-search-location');
   assert.match(await status(page),/請輸入完整地址/);
   check('Address input visible, coordinates hidden, empty address validation');
   await tap(page,'#frt-geolocate');
   await page.waitForFunction(()=>window.__gpsSearches.length===1);
   await coordinates(page);
   assert.equal(await page.locator('#frt-geolocate').isDisabled(),false);
   assert.equal(await page.evaluate(()=>window.__gpsSearches[0].radiusKm),3);
   await screenshot(page,'03-native-webkit-location');
   check('Actual WebKit geolocation API with emulated coordinates and granted permission');
   await open(false);
   await installMockSearch(page);
   const addressRequests=[];
   page.on('response',r=>{if(r.url().includes('github.io/Address/'))addressRequests.push(r.url());});
   await page.locator('#frt-address').fill('台北市信義區市府');
   await page.waitForFunction(()=>[...document.querySelectorAll('#frt-address-candidates button')].some(b=>b.textContent.includes('市府路')),null,{timeout:120000});
   await screenshot(page,'03a-address-suggestions');
   await page.locator('#frt-address-candidates button').first().click();
   await page.locator('#frt-address').fill('臺北市信義區市府路1號');
   await tap(page,'#frt-search-location');
   await page.waitForFunction(()=>window.__gpsSearches.length===1,null,{timeout:120000});
   const addressPoint=await page.evaluate(()=>window.__gpsSearches[0]);
   assert.ok(addressPoint.latitude>25&&addressPoint.latitude<25.1&&addressPoint.longitude>121.5&&addressPoint.longitude<121.6);
   assert.equal(addressPoint.radiusKm,3);
   assert.equal('address' in addressPoint,false);
   assert.ok(addressRequests.some(u=>u.endsWith('.json.gz')));
   await screenshot(page,'03b-address-selected');
   await page.locator('#frt-address').fill('臺北市信義區市府路999999號');
   await tap(page,'#frt-search-location');
   await page.waitForFunction(()=>document.getElementById('frt-location-status').textContent.includes('查無'),null,{timeout:120000});
   assert.equal(await page.evaluate(()=>window.__gpsSearches.length),1);
   check('Real road suggestions and doorplate coordinates invoke the same search; unknown address does not search');
   async function mockLocationPage(inApp=false){
    await open(false,inApp);
    await installMockSearch(page);
    await page.evaluate(()=>{
     window.__gpsCalls=[];
     Object.defineProperty(navigator,'geolocation',{configurable:true,value:{getCurrentPosition(success,error,options){window.__gpsCalls.push({success,error,options});}}});
    });
   }
   const fallback='#frt-geolocate[data-external-browser="true"]';
   async function assertFallback(){
    assert.match(await status(page),/此介面無法取得定位，請使用外部瀏覽器/);
    assert.equal(await page.locator(fallback).isVisible(),true);
    assert.match(await page.locator(fallback).textContent(),/使用外部瀏覽器開啟，取得目前位置/);
    assert.equal(await page.locator('#frt-location-status').evaluate(e=>getComputedStyle(e).color),'rgb(255, 0, 0)');
    assert.equal(await page.locator('#frt-location-status').evaluate(e=>getComputedStyle(e).fontSize),'20px');
    assert.equal(await page.locator('#frt-geolocate').isDisabled(),false);
    assert.equal(await page.evaluate(()=>window.__gpsCalls.length),1);
    assert.equal(await page.locator('#frt-open-external-browser').count(),0);
   }
   async function assertSafariFailure(reason,calls=1){
    assert.match(await status(page),reason);
    assert.equal(await page.locator(fallback).count(),0);
    assert.equal(await page.locator('#frt-geolocate').isDisabled(),false);
    assert.equal(await page.locator('#frt-address').isVisible(),true);
    assert.equal(await page.evaluate(()=>window.__gpsCalls.length),calls);
    assert.equal(await page.evaluate(()=>window.__gpsSearches.length),0);
   }
   await mockLocationPage();
   await tap(page,'#frt-geolocate');
   await page.evaluate(()=>window.__gpsCalls[0].error({code:1}));
   await assertSafariFailure(/定位權限未開啟或遭拒絕/);
   await screenshot(page,'04-permission-denied');
   await tap(page,'#frt-geolocate');
   assert.equal(await page.evaluate(()=>window.__gpsCalls.length),2);
   await page.evaluate(c=>window.__gpsCalls[1].success({coords:c}),coords);
   await page.waitForFunction(()=>window.__gpsSearches.length===1);
   await coordinates(page);
   check('Safari permission denied reports actual reason; another click can locate and search');
   await mockLocationPage();
   await tap(page,'#frt-geolocate');
   await page.evaluate(()=>window.__gpsCalls[0].error({code:3}));
   await assertSafariFailure(/定位逾時/);
   await screenshot(page,'05-single-timeout');
   await page.evaluate(c=>window.__gpsCalls[0].success({coords:c}),coords);
   assert.equal(await page.evaluate(()=>window.__gpsSearches.length),0);
   check('Safari single timeout reports reason and ignores stale callback');
   await mockLocationPage();
   await tap(page,'#frt-geolocate');
   await page.evaluate(c=>{frtScopeRefresh=Promise.resolve();window.__gpsCalls[0].success({coords:c});},coords);
   await coordinates(page);
   assert.match(await status(page),/已取得位置/);
   assert.equal(await page.evaluate(()=>window.__gpsSearches.length),0);
   await page.evaluate(()=>{frtScopeRefresh=null;});
   await page.waitForFunction(()=>window.__gpsSearches.length===1);
   assert.equal(await page.locator(fallback).count(),0);
   check('Successful location retained during refresh and search starts once');
   await mockLocationPage();
   await tap(page,'#frt-geolocate');
   await page.evaluate(()=>window.__gpsCalls[0].error({code:2}));
   await assertSafariFailure(/手機暫時無法取得位置/);
   await screenshot(page,'06-position-unavailable');
   check('Safari unavailable position reports actual reason and permits manual retry');
   await mockLocationPage();
   await tap(page,'#frt-geolocate');
   await page.evaluate(()=>window.__gpsCalls[0].success({coords:{latitude:NaN,longitude:121.5654}}));
   await assertSafariFailure(/無效經緯度/);
   check('Safari invalid coordinate result is not searched');
   for(const code of [1,2,3]){
    await mockLocationPage(true);
    assert.match(await page.evaluate(()=>navigator.userAgent),/Line\//);
    await tap(page,'#frt-geolocate');
    await page.evaluate(code=>window.__gpsCalls[0].error({code}),code);
    await assertFallback();
    await screenshot(page,'07-line-fallback-'+code);
    check('LINE simulated UA retains red external-browser fallback',{code});
   }
  }else{
   try{const r=await context.request.get(new URL('version.json',base).href+'?t='+Date.now());report.version=r.ok()?await r.json():{http:r.status()};}catch(e){report.versionError=e.message;}
   const responses=[];
   page.on('response',async r=>{
    if(!r.url().includes('/rest/v1/rpc/frt_catalog_read_rpc')||r.request().method()!=='POST')return;
    try{const q=r.request().postDataJSON();responses.push({method:q.method,status:r.status(),args:q.args});}catch{}
   });
   await tap(page,'#frt-geolocate');
   await page.waitForFunction(()=>APP_STATE.locationFilter?.enabled&&APP_STATE.locationFilter.latitude===25.033&&APP_STATE.locationFilter.longitude===121.5654,{},{timeout:90000});
   await coordinates(page);
   check('Live website received coordinates from real WebKit geolocation API');
   await page.waitForFunction(()=>{const s=document.getElementById('frt-load-status')?.textContent||'';return /讀取完成|搜尋完成/.test(s);},{},{timeout:180000});
   await page.waitForFunction(()=>APP_STATE.loadedTabs.has('tab-discounts'),{},{timeout:180000});
   assert.ok(responses.some(r=>r.method==='overview'&&r.status>=200&&r.status<300),'No real successful overview SQL request');
   report.sql=responses;
   check('Live SQL search completed',{stores:await page.locator('#stat-total-stores').textContent(),discountRows:await page.locator('#discounts-grid tr').count()});
   await screenshot(page,'02-live-search-results');
   await coordinates(page);
   await screenshot(page,'03-live-coordinate-fields');
   if(await page.locator('#frt-address').count()){for(const f of ['#frt-lat','#frt-lon'])assert.equal(await page.locator(f).getAttribute('type'),'hidden');check('Live address entry and hidden coordinates');}
  }
 }catch(e){
  report.failure=e.stack||String(e);
  if(page){try{report.uiStatus=await status(page);await screenshot(page,'99-failure');}catch{}}
  throw e;
 }finally{
  await fs.writeFile(dir+'/report.json',JSON.stringify(report,null,2));
  console.log('IPHONE_REPORT='+JSON.stringify(report));
  await browser.close();
 }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
