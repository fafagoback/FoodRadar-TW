const fs=require('fs'),path=require('path'),http=require('http');
const {chromium}=require('playwright');
const root=path.resolve('result'),dir=__dirname;
const moduleDir=path.join(dir,'node_modules/sql.js-httpvfs/dist');
let stats={bytes:0,requests:0,full:0,files:new Set()};
const server=http.createServer((req,res)=>{
 const url=new URL(req.url,'http://localhost');let f;
 res.setHeader('Cross-Origin-Opener-Policy','same-origin');res.setHeader('Cross-Origin-Embedder-Policy','require-corp');
 res.setHeader('Cache-Control','no-store');res.setHeader('Accept-Ranges','bytes');
 if(url.pathname==='/'){res.setHeader('Content-Type','text/html');return res.end('<script src="/browser.js"></script>');}
 if(url.pathname==='/browser.js')f=path.join(dir,'browser.js');
 else if(['/sqlite.worker.js','/sql-wasm.wasm'].includes(url.pathname))f=path.join(moduleDir,url.pathname.slice(1));
 else if(/^\/static\/\d+\/db\.\d+$/.test(url.pathname))f=path.join(root,url.pathname.slice(1));
 else{res.statusCode=404;return res.end();}
 if(!fs.existsSync(f)){res.statusCode=404;return res.end();}
 const size=fs.statSync(f).size, range=req.headers.range,m=range&&/^bytes=(\d+)-(\d+)$/.exec(range);
 let start=0,end=size-1;
 if(m){start=+m[1];end=Math.min(+m[2],size-1);if(start>end){res.statusCode=416;return res.end();}res.statusCode=206;res.setHeader('Content-Range','bytes '+start+'-'+end+'/'+size);}
 res.setHeader('Content-Type',f.endsWith('.js')?'application/javascript':f.endsWith('.wasm')?'application/wasm':'application/octet-stream');
 res.setHeader('Content-Length',end-start+1);
 if(req.method==='HEAD')return res.end();
 if(url.pathname.startsWith('/static/')){stats.requests++;stats.bytes+=end-start+1;stats.files.add(url.pathname);if(!m)stats.full++;}
 fs.createReadStream(f,{start,end}).pipe(res);
});
(async()=>{
 await new Promise(r=>server.listen(0,'127.0.0.1',r));const b=await chromium.launch({headless:true});
 let result=[],errors=[];
 try{
 const cases=JSON.parse(fs.readFileSync(path.join(root,'browser-cases.json'),'utf8'));
 for(const c of cases){
 const page=await b.newPage();stats={bytes:0,requests:0,full:0,files:new Set()};
 try {
  await page.goto('http://127.0.0.1:'+server.address().port);
  await page.waitForFunction(()=>typeof window.runCase==='function');
  const r=await page.evaluate(c=>window.runCase(c),c);
  result.push({...r,http_bytes:stats.bytes,http_requests:stats.requests,full_requests:stats.full,physical_files:stats.files.size,native_4k_bytes:c.bytes,native_4k_requests:c.requests,native_64k_bytes:c.block64_bytes,native_64k_requests:c.block64_requests});
  console.log('HTTP_VFS '+JSON.stringify(result.at(-1)));
 }catch(e){
  const error={label:c.label,point:c.point,kind:c.kind,error:String(e),http_bytes:stats.bytes,http_requests:stats.requests};
  errors.push(error);console.error('HTTP_VFS_ERROR '+JSON.stringify(error));
 }finally{await page.close();fs.writeFileSync(path.join(root,'browser-results.json'),JSON.stringify({results:result,errors},null,2));}
 }
 if(errors.length)throw Error(errors.length+' browser cases failed; completed results preserved');
 }finally{await b.close();server.close();}
})().catch(e=>{console.error(e);process.exit(1)});
