// Manual QA only: npm install --no-save playwright && npx playwright install
// node frt/tests/responsive.cjs [URL] ; STEP=1 scans every integer CSS width.
// No workflow, no crawler, no database writes. Dashboard fixture is layout-only.
const {chromium,firefox,webkit}=require('playwright');
const fs=require('node:fs/promises');
const base=process.argv[2]||'https://fafagoback.github.io/FoodRadar-TW/';
const step=Number(process.env.STEP||8);
if(!Number.isInteger(step)||step<1)throw Error('STEP must be positive');
const samples=[320,360,375,390,414,430,600,650,767,768,769,900,901,1024,1090,1091,1150,1280,1366,1920,2560,3840];
const widths=[...new Set([...samples,...Array.from({length:Math.floor((1920-320)/step)+1},(_,i)=>320+i*step)])].sort((a,b)=>a-b);
const dir='screenshots/responsive';
async function check(page,tag,phase){
 const result=await page.evaluate(()=>{
   const visible=e=>e&&e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden';
   const rect=e=>e.getBoundingClientRect();
   const root=document.documentElement;
   const errors=[];
   if(root.scrollWidth>root.clientWidth+1)errors.push('page overflow '+root.scrollWidth+'/'+root.clientWidth);
   for(const e of document.querySelectorAll('#frt-location-panel input,#frt-location-panel button,header button,.tab-content input,.tab-content select,.tab-content .deal-actions a,.tab-content .deal-actions button')){
     if(!visible(e))continue;const r=rect(e);
     if(r.left< -1||r.right>root.clientWidth+1)errors.push('outside viewport: '+(e.id||e.textContent));
   }
   const rgb=s=>s.match(/[\d.]+/g)?.slice(0,3).map(Number);
   const lum=c=>c.map(x=>{x/=255;return x<=.04045?x/12.92:((x+.055)/1.055)**2.4}).reduce((v,x,i)=>v+x*[.2126,.7152,.0722][i],0);
   const contrast=(x,y)=>(Math.max(x,y)+.05)/(Math.min(x,y)+.05);
   const bg=lum(rgb(getComputedStyle(document.body).backgroundColor));
   for(const e of document.querySelectorAll('#frt-location-panel h2,#frt-location-panel .location-intro p,#frt-location-panel .location-hint,#frt-location-panel .location-settings label,#frt-location-status')){
     if(visible(e)&&e.textContent.trim()&&contrast(bg,lum(rgb(getComputedStyle(e).color)))<4.5)errors.push('low contrast '+e.textContent);
   }
   return errors;
 });
 if(result.length)throw Error(tag+' '+phase+': '+result.join('; '));
}
async function main(){
 await fs.mkdir(dir,{recursive:true});
 for(const [name,engine] of Object.entries({chromium,firefox,webkit})){
  const browser=await engine.launch({headless:true});
  try{
   for(const colorScheme of ['light','dark']){
    const context=await browser.newContext({colorScheme,locale:'zh-TW',viewport:{width:390,height:844}});
    const page=await context.newPage();
    try{
     await page.goto(base,{waitUntil:'domcontentloaded',timeout:60000});
     await page.waitForFunction(theme=>document.documentElement.classList.contains('dark')===(theme==='dark'),colorScheme);
     await page.locator('#frt-manual-toggle').click();
     await page.locator('#frt-lat').fill('25.0330');
     await page.locator('#frt-lon').fill('121.5654');
     for(const width of widths){
      await page.setViewportSize({width,height:width<600?844:900});
      await check(page,name+'/'+colorScheme+'/'+width,'manual');
      if(samples.includes(width)&&[320,390,768,1920,3840].includes(width))await page.screenshot({path:dir+'/'+name+'-'+colorScheme+'-'+width+'-location.png',fullPage:true});
     }
     // The dashboard layout is tested without fetching the nationwide DB.
     await page.evaluate(()=>{
      document.documentElement.classList.add('frt-location-ready');
      document.querySelectorAll('.tab-content').forEach(section=>{
       const table=section.querySelector('table');if(!table)return;
       const row=table.tBodies[0].insertRow();row.className=table.classList.contains('swiss-list-table')?'':'swiss-deal-row';
       const headers=Array.from(table.querySelectorAll('thead th'));
       headers.forEach((th,i)=>{const td=row.insertCell();td.textContent=i<2?'超長測試店名與商品名稱'.repeat(8):'1234567890123456';
        if(i===headers.length-1){td.className='deal-actions';td.innerHTML='<a href="#">前往點餐</a><button type="button">走勢</button>';}
        else if(!table.classList.contains('swiss-list-table'))td.className=['deal-store','deal-product','deal-prices','deal-discount','deal-saving'][i]||'';
       });
      });
     });
     for(const section of ['tab-discounts','tab-stores','tab-products','tab-promos','tab-global-search']){
      await page.evaluate(id=>document.querySelectorAll('.tab-content').forEach(e=>e.classList.toggle('hidden',e.id!==id)),section);
      for(const width of widths){
       await page.setViewportSize({width,height:width<600?844:900});
       await check(page,name+'/'+colorScheme+'/'+width,section);
       if(width===390||width===1920)await page.screenshot({path:dir+'/'+name+'-'+colorScheme+'-'+width+'-'+section+'.png',fullPage:true});
      }
     }
     // Landscape and theme switching in the same document.
     await page.setViewportSize({width:844,height:390});
     await page.locator('#theme-toggle').click();
     await check(page,name+'/'+colorScheme,'landscape switched');
     console.log('PASS',name,colorScheme,widths.length,'widths; entry + five tabs');
    }catch(error){await page.screenshot({path:dir+'/'+name+'-'+colorScheme+'-failure.png',fullPage:true}).catch(()=>{});throw error}
    finally{await context.close()}
   }
  }finally{await browser.close()}
 }
}
main().catch(e=>{console.error(e);process.exitCode=1});
