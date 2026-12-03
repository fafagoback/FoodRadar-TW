let reader,stats;
window.benchRun=async ({source,session,meta,location,sort})=>{
  const start=performance.now();
  const opts={location,kind:'global',sort,page:1,pageSize:50};
  let data,api_ms,server_ms,sql_ms,api_bytes;
  if(source==='sb_sql'){
    const t=performance.now();
    const res=await fetch('/api/sql',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({session,opts}),signal:AbortSignal.timeout(180000)});
    const txt=await res.text();api_ms=performance.now()-t;api_bytes=new TextEncoder().encode(txt).length;
    if(!res.ok)throw Error(txt.slice(0,500));
    const j=JSON.parse(txt);data=j.data;server_ms=j.server_ms;sql_ms=j.select_ms;
  }else if(source==='sb_packed'){
    if(!reader){
      stats={calls:0,bytes:0,http_ms:0};
      const {packedCatalog}=await import('./bench-adapter.mjs');
      reader=packedCatalog(meta,stats);
    }
    const before={...stats};
    data=await reader.searchProductsPage(opts);
    api_ms=stats.http_ms-before.http_ms;api_bytes=stats.bytes-before.bytes;
  }else{
    if(!reader){
      window.UBER_RADAR_CONFIG={SINGLE_POINT:false,HF_SQLITE_POINTER:'DB/current.json'};
      window.__FRT_BENCH_POINTER__=meta;window.__FRT_BENCH_LOCAL__=source==='hf_local';
      reader=await import('./catalog-v10-client.js');
    }
    data=await reader.searchProductsPage(opts);
  }
  const ready=performance.now();
  const root=document.querySelector('#result');
  const frag=document.createDocumentFragment();
  const h=document.createElement('h1');h.textContent='Found '+data.total;frag.append(h);
  for(const r of data.rows){
    const div=document.createElement('article');
    div.textContent=[r.store_name,r.product_name,r.price,r.original_price].join(' · ');
    frag.append(div);
  }
  root.replaceChildren(frag);
  await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
  const done=performance.now();
  return {data,page_ms:done-start,render_ms:done-ready,api_ms,server_ms,sql_ms,api_bytes,hf_current_match:window.__FRT_BENCH_HF_MATCH__};
};
