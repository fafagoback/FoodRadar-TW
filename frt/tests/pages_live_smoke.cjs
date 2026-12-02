const {chromium}=require('playwright');
const fs=require('node:fs/promises');

const BASE=(process.env.BASE_URL||'https://discount.monsterport.com/').replace(/\/?$/,'/');
const EXPECTED=String(process.env.EXPECTED_BATCH||'').trim();
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));

async function waitForDeployedBatch(){
  for(let i=0;i<24;i++){
    try{
      const response=await fetch(BASE+'version.json?live='+Date.now(),
        {headers:{'Cache-Control':'no-cache'}});
      if(response.ok){
        const data=await response.json();
        if(data.batch===EXPECTED)return data;
        console.log('FRT_DEPLOYMENT_NOT_PROPAGATED',JSON.stringify({
          attempt:i+1,observed:data.batch,expected:EXPECTED}));
      }
    }catch(error){console.log('FRT_VERSION_READ_RETRY',String(error).slice(0,120));}
    await pause(5000);
  }
  throw Error('Live Pages never exposed the verified DB batch');
}

async function main(){
  if(!/^\d{14}$/.test(EXPECTED))throw Error('Missing 02 verified batch');
  await fs.mkdir('screenshots',{recursive:true});
  const version=await waitForDeployedBatch();
  const browser=await chromium.launch({headless:true,args:['--no-sandbox']});
  const page=await browser.newPage({viewport:{width:1440,height:900},
    deviceScaleFactor:1,locale:'zh-TW'});
  page.setDefaultTimeout(120000);
  const errors=[];
  page.on('pageerror',e=>errors.push(String(e.message).slice(0,300)));
  try{
    await page.goto(BASE+'?smoke='+Date.now(),{waitUntil:'domcontentloaded',timeout:60000});
    await page.locator('#frt-manual-toggle').click();
    await page.locator('#frt-lat').fill('25.0330');
    await page.locator('#frt-lon').fill('121.5654');
    const radius=page.locator('#frt-radius');
    if(await radius.getAttribute('max')!=='5')throw Error('Search radius max must be 5 km');
    await radius.fill('10');
    if(await radius.evaluate(el=>el.checkValidity()))throw Error('Radius over 5 km must be invalid');
    await radius.fill('5');
    await page.locator('#frt-location-form button[type="submit"]').click();
    await page.waitForFunction(()=>{
      const total=document.getElementById('stat-total-stores');
      return document.documentElement.classList.contains('frt-location-ready')
        && total && /^\s*[\d,]+\s*$/.test(total.textContent);
    },null,{timeout:180000});
    if(await page.evaluate(()=>Boolean(window.FRT_DATA_PENDING)))
      throw Error('Formal SQLite is still pending');
    await page.locator('[data-target="tab-stores"]').click();
    await page.waitForFunction(()=>{
      const tbody=document.querySelector('#new-stores-grid');
      return Boolean(tbody&&Array.from(tbody.querySelectorAll('tr')).some(r=>
        r.textContent?.trim().length>15&&
        !/載入中|資料庫異常|查無相符/.test(r.textContent)));
    },null,{timeout:180000});
    const stores=await page.locator('#new-stores-grid tr').count();
    if(!stores)throw Error('No actual stores found near Taipei');
    await page.screenshot({path:'screenshots/frt-stores.png',fullPage:true});
    await page.locator('#btn-global-search').click();
    const input=page.locator('#global-search-input');
    let products=0,keyword='';
    for(const value of ['雞','咖啡','飯','茶']){
      await input.fill(value);
      try{
        await page.waitForFunction(()=>{
          const tbody=document.querySelector('#global-products-grid');
          const needle=document.querySelector('#global-search-input')?.value;
          return Boolean(needle&&tbody&&Array.from(tbody.querySelectorAll('tr')).some(r=>r.cells.length>=2&&r.cells[1].textContent.includes(needle)));
        },null,{timeout:120000});
        products=await page.locator('#global-products-grid tr').count();
        if(products>0){keyword=value;break;}
      }catch(e){console.log('FRT_PRODUCT_SEARCH_RETRY',value,String(e).slice(0,100));}
    }
    if(!products)throw Error('No actual nearby products after entering location');
    await page.screenshot({path:'screenshots/frt-products.png',fullPage:true});
    if(errors.length)throw Error('Browser errors: '+errors.join('; '));
    const report={status:'PASS',batch:EXPECTED,url:BASE,version,
      latitude:25.033,longitude:121.5654,radiusKm:5,
      visible_stores:stores,visible_products:products,keyword,errors};
    await fs.writeFile('screenshots/report.json',JSON.stringify(report,null,2));
    console.log('FRT_REAL_PAGES_BROWSER_ACCEPTANCE='+JSON.stringify(report));
  }catch(error){
    await page.screenshot({path:'screenshots/frt-failed.png',fullPage:true}).catch(()=>{});
    await fs.writeFile('screenshots/report.json',
      JSON.stringify({status:'FAIL',batch:EXPECTED,error:String(error),errors},null,2));
    throw error;
  }finally{await browser.close();}
}

main().catch(error=>{console.error(error);process.exitCode=1;});
