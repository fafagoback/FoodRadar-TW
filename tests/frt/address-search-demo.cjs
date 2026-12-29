const {webkit,devices}=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
(async()=>{
 const browser=await webkit.launch();
 const context=await browser.newContext({...devices['iPhone 13'],locale:'zh-TW',geolocation:{latitude:25.033,longitude:121.5654},permissions:['geolocation']});
 const page=await context.newPage();
 const report={checks:[],errors:[],network:[]};const check=(name,details={})=>{report.checks.push({name,...details});console.log('PASS',name,JSON.stringify(details))};
 page.on('pageerror',e=>report.errors.push(e.message));
 page.on('response',r=>{if(r.url().includes('discount.monsterport.com/address-data/'))report.network.push({url:r.url(),status:r.status()})});
 await fs.mkdir('address-demo-results',{recursive:true});
 try{
 await page.goto('http://127.0.0.1:8765/tests/frt/address-search-demo.html');
 await page.locator('#gps').click();
 await page.waitForFunction(()=>window.__frtAddressDemoResult?.latitude===25.033);
 assert.equal(await page.evaluate(()=>window.__frtAddressDemoResult.radiusKm),3);
 assert.equal(report.network.length,0);check('GPS uses no address data');
 await page.locator('#address').fill('台北市信義區市府');
 await page.waitForFunction(()=>Array.from(document.querySelectorAll('#suggestions button')).some(b=>b.textContent.includes('市府路')),null,{timeout:120000});
 await page.screenshot({path:'address-demo-results/road-suggestions.png'});
 check('Real public road index autocomplete',{suggestions:await page.locator('#suggestions button').allTextContents()});
 await page.locator('#address').fill('臺北市信義區市府路1號');
 await page.locator('#search').click();
 await page.waitForFunction(()=>window.__frtAddressDemoResult?.address?.includes('市府路1號'),null,{timeout:120000});
 const result=await page.evaluate(()=>window.__frtAddressDemoResult);
 assert.ok(result.latitude>25&&result.latitude<25.1&&result.longitude>121.5&&result.longitude<121.6);
 check('Real public doorplate lookup',{result,metrics:await page.locator('#metrics').textContent()});
 await page.screenshot({path:'address-demo-results/doorplate.png'});
 await page.locator('#address').fill('臺北市信義區市府路999999號');
 await page.locator('#search').click();
 await page.waitForFunction(()=>document.getElementById('status').textContent.includes('查無'),null,{timeout:120000});
 assert.equal(await page.evaluate(()=>window.__frtAddressDemoResult),undefined);
 check('Unknown doorplate does not invent coordinates');
 assert.ok(report.network.some(r=>r.url.includes('.json.gz')&&r.status===200));
 assert.equal(report.errors.length,0);
 }catch(e){report.failure=String(e);await page.screenshot({path:'address-demo-results/failure.png'}).catch(()=>{});throw e}
 finally{await fs.writeFile('address-demo-results/report.json',JSON.stringify(report,null,2));console.log('ADDRESS_DEMO_REPORT='+JSON.stringify(report));await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
