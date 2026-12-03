import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import crypto from 'node:crypto';
import {chromium} from 'playwright';
import {packedCatalog,rpc} from './web/bench-adapter.mjs';
const out=path.resolve(process.argv[2]),web=path.resolve('web');
const meta=JSON.parse(fs.readFileSync(path.join(out,'pointer.json')));
const src=path.join(out,'source.db');
const fd=fs.openSync(src,'r'),header=Buffer.alloc(100);fs.readSync(fd,header,0,100,0);fs.closeSync(fd);
meta.page_size=header.readUInt16BE(16);if(meta.page_size===1)meta.page_size=65536;
meta.path='DB/previews/'+meta.batch+'/'+meta.sha256.slice(0,16)+'/catalog.db';
const sessions=new Map();
const types={'.html':'text/html','.js':'text/javascript','.mjs':'text/javascript','.json':'application/json','.wasm':'application/wasm','.db':'application/octet-stream'};
function json(res,status,value){const b=Buffer.from(JSON.stringify(value));res.writeHead(status,{'Content-Type':'application/json','Content-Length':b.length,'Cache-Control':'no-store'});res.end(b);}
const server=http.createServer(async(req,res)=>{
  try{
    const p=new URL(req.url,'http://127.0.0.1').pathname;
    if(p==='/pointer.json')return json(res,200,meta);
    if(p==='/api/sql'&&req.method==='POST'){
      let b='';for await(const x of req){b+=x;if(b.length>10000)throw Error('Request too long');}
      const {session,opts}=JSON.parse(b);if(!/^[a-z0-9-]+$/.test(session)||!['price_asc','price_desc'].includes(opts.sort))throw Error('Invalid test');
      if(!sessions.has(session))sessions.set(session,packedCatalog(meta));
      const catalog=sessions.get(session);
      const t=performance.now(),l=opts.location;
      const selection=await rpc('top_page',{a:l.latitude,b:l.longitude,r:l.radiusKm,descending:opts.sort==='price_desc'});
      const select_ms=performance.now()-t;
      const data=await catalog.hydrateSelected(opts,selection);
      return json(res,200,{data,select_ms,server_ms:performance.now()-t});
    }
    let file=p==='/source.db'?src:path.resolve(web,'.'+decodeURIComponent(p==='/'?'/bench.html':p));
    if(file!==src&&!file.startsWith(web+path.sep))return json(res,403,{error:'forbidden'});
    if(!fs.existsSync(file)||!fs.statSync(file).isFile())return json(res,404,{error:'not found'});
    const size=fs.statSync(file).size,range=req.headers.range;
    const hdr={'Content-Type':types[path.extname(file)]||'application/octet-stream','Accept-Ranges':'bytes','Cache-Control':'no-store','Access-Control-Allow-Origin':'*','Access-Control-Expose-Headers':'Content-Range,Content-Length,Accept-Ranges'};
    if(range){
      const m=/^bytes=(\d+)-(\d*)$/.exec(range);if(!m)return res.writeHead(416).end();
      const start=Number(m[1]),end=Math.min(size-1,m[2]?Number(m[2]):size-1);
      if(start>end)return res.writeHead(416).end();
      res.writeHead(206,{...hdr,'Content-Range':'bytes '+start+'-'+end+'/'+size,'Content-Length':end-start+1});
      fs.createReadStream(file,{start,end}).pipe(res);
    }else{res.writeHead(200,{...hdr,'Content-Length':size});fs.createReadStream(file).pipe(res);}
  }catch(e){if(!res.headersSent)json(res,500,{error:String(e.message||e)});else res.destroy();}
});
await new Promise(r=>server.listen(8765,'127.0.0.1',r));
const html='<!doctype html><meta charset="utf-8"><title>FRT isolated benchmark</title><main id="result"></main><script type="module" src="/bench-client.mjs"></script>';
fs.writeFileSync(path.join(web,'bench.html'),html);
const report={batch:meta.batch,source_bytes:meta.size,source_sha256:meta.sha256,environment:'GitHub runner Chromium; HF remote read-only; local PostgREST/PostgreSQL, not hosted Supabase',samples:[],parity:[],status:'running'};
function save(){fs.writeFileSync(path.join(out,'browser-bench.json'),JSON.stringify(report,null,2));}
function canonical(v){if(Array.isArray(v))return v.map(canonical);if(v&&typeof v==='object')return Object.fromEntries(Object.keys(v).sort().filter(k=>v[k]!==undefined).map(k=>[k,canonical(v[k])]));return v;}
function hash(v){return crypto.createHash('sha256').update(JSON.stringify(canonical(v))).digest('hex');}
const browser=await chromium.launch({headless:true,args:['--no-sandbox']});
const locations=[['Taipei-Xinyi',25.033,121.5654,5],['Taichung',24.1477,120.6736,5],['Hualien',23.991,121.611,5]];
try{
  for(let i=0;i<locations.length;i++){
    const [name,latitude,longitude,radiusKm]=locations[i],location={enabled:true,latitude,longitude,radiusKm};
    // Actual remote HF, local byte-range control, local PostgREST packed, local SQL page.
    for(const source of ['hf_remote','hf_local','sb_packed','sb_sql']){
      const context=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
      const page=await context.newPage();page.setDefaultTimeout(180000);
      let network=[];const pending=[];
      page.on('requestfinished',req=>{const epoch=network;pending.push(req.sizes().then(s=>epoch.push({url:req.url(),bytes:s.responseBodySize})).catch(()=>{}));});
      page.on('pageerror',e=>console.log('BROWSER_ERROR',source,String(e)));
      try{
        await page.goto('http://127.0.0.1:8765/',{waitUntil:'load'});
        await page.waitForFunction(()=>typeof window.benchRun==='function');
        for(const phase of ['cold','warm','sort_desc']){
          network=[];const start=performance.now();
          try{
            const result=await page.evaluate(async x=>window.benchRun(x),{source,session:name.toLowerCase()+'-'+i,meta,location,sort:phase==='sort_desc'?'price_desc':'price_asc'});
            await Promise.allSettled(pending.splice(0));
            const data=result.data;
            if(!Array.isArray(data.rows)||data.rows.length!==Math.min(data.total,50))throw Error('Unexpected page shape');
            const bytes=network.reduce((n,r)=>n+r.bytes,0);
            const hf=network.filter(r=>r.url.includes('huggingface.co')||r.url.includes('hf.co')||r.url.includes('xethub')||r.url.includes('amazonaws.com')||r.url.includes('/source.db'));
            const row={source,location:name,phase,total:data.total,rows:data.rows.length,hash:hash(data),ids_hash:hash(data.rows.map(r=>[r.store_uuid||r.store_id,r.product_uuid||r.product_id])),page_ms:result.page_ms,render_ms:result.render_ms,api_ms:result.api_ms,server_ms:result.server_ms,sql_ms:result.sql_ms,api_bytes:result.api_bytes,network_bytes:bytes,range_bytes:hf.reduce((n,r)=>n+r.bytes,0),requests:network.length,hf_current_match:result.hf_current_match};
            report.samples.push(row);console.log('BENCH_SAMPLE='+JSON.stringify(row));save();
          }catch(e){const row={source,location:name,phase,error:String(e.message||e),elapsed_ms:Math.round(performance.now()-start)};report.samples.push(row);console.log('BENCH_ERROR='+JSON.stringify(row));save();break;}
        }
      }finally{await context.close();}
    }
  }
  for(const [name] of locations)for(const phase of ['cold','warm','sort_desc']){
    const rows=report.samples.filter(r=>r.location===name&&r.phase===phase&&!r.error);
    const control=rows.find(r=>r.source==='hf_local')||rows.find(r=>r.source==='hf_remote');
    if(!control){report.parity.push({location:name,phase,passed:false,error:'no HF control'});continue;}
    for(const r of rows)if(r!==control)report.parity.push({location:name,phase,source:r.source,passed:r.hash===control.hash,ids_equal:r.ids_hash===control.ids_hash,total_equal:r.total===control.total});
  }
  report.status=report.samples.some(r=>r.error)||report.parity.some(r=>!r.passed)?'partial_or_mismatch':'success';save();
  const lines=['# FRT browser data-source benchmark','',report.environment,'','| Source | Location | Phase | Page ms | Bytes | SQL ms | Status |','|---|---|---|---:|---:|---:|---|'];
  for(const r of report.samples)lines.push('| '+[r.source,r.location,r.phase,r.page_ms?.toFixed(1)??'—',r.network_bytes??'—',r.sql_ms?.toFixed(1)??'—',r.error?'error':'ok'].join(' | ')+' |');
  lines.push('','Full card parity: '+report.parity.filter(r=>r.passed).length+'/'+report.parity.length,'','HF remote snapshot may have been retired; hf_local is a separate HTTP Range control, not a replacement for remote measurements.');
  const md=lines.join('\n')+'\n';fs.writeFileSync(path.join(out,'browser-bench.md'),md);console.log(md);
  if(process.env.GITHUB_STEP_SUMMARY)fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY,md);
  if(report.status!=='success')process.exitCode=1;
}finally{await browser.close();server.close();}
