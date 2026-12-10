/** FRT SQL client. One immutable generation per browser document.
 * No HF reads; a document is pinned to the selected SQL generation.
 */
let selected;
let lastVerifiedRoute;
let epoch=0;
let routeProbe=null,announcedGeneration=null;
function sharedRouteProbe(){
 if(!routeProbe){const probe=resolveRoute();routeProbe=probe;probe.finally(()=>{if(routeProbe===probe)routeProbe=null;}).catch(()=>{});}
 return routeProbe;
}
export function resetGeneration(){
 epoch++;
 selected=null;
 routeProbe=null;announcedGeneration=null;
 discardQueuedProduct();
 discountCache=null;
}
const cfg=()=>window.UBER_RADAR_CONFIG||{};
const routeConfig=()=>cfg().FRT_SQL_ROTATION;
const routeEnabled=()=>routeConfig()?.enabled===true;
const validReadEndpoint=(endpoint,ref)=>endpoint==="https://"+ref+".supabase.co/rest/v1/rpc/frt_catalog_read_rpc";
async function resolveRoute(){
 const rc=routeConfig(),url=rc?.route_endpoint;
 if(!rc||!/^https:\/\/[a-z0-9]+\.supabase\.co\/rest\/v1\/rpc\/frt_catalog_route_rpc$/.test(url||""))throw Error("FRT SQL route not configured");
 const host=new URL(url).hostname.split(".")[0],key=rc.projects?.[host]?.publishable_key;
 if(!key)throw Error("FRT SQL route key unavailable");
 let res;
 try{res=await fetch(url,{method:"POST",headers:{"Content-Type":"application/json","apikey":key},body:"{}",cache:"no-store",signal:AbortSignal.timeout(7000)});}
 catch(error){return resolvePublishedRoute(rc,error);}
 if(res.status===429||res.status>=500)return resolvePublishedRoute(rc,Error("Route service unavailable: "+res.status));
 const route=await res.json();
 const target=rc.projects?.[route?.project_ref];
 if(!res.ok||!target||!validReadEndpoint(target.read_endpoint,route.project_ref)||!target.publishable_key||
    !["legacy","dual-v1"].includes(route.mode)||!/^\d{14}$/.test(route.batch||"")||
    !/^[a-f0-9]{64}$/.test(route.sha256||"")||
    route.generation!==route.batch+"_"+route.sha256.slice(0,16)||route.reader_format!=="native-indexed-v2")
   throw Error("Invalid FRT SQL route");
 return {...route,endpoint:target.read_endpoint,key:target.publishable_key};
}
// Availability fallback: require an exact deployed receipt or last verified
// route. Never guess the newest replica or expose staged data.
async function verifiedReceiptRoute(rc,receipt){
 if(!receipt||!/^\d{14}$/.test(receipt.batch||"")||!(/^[a-f0-9]{64}$/).test(receipt.sha256||"")||
    receipt.generation!==receipt.batch+"_"+receipt.sha256.slice(0,16))return null;
 const refs=receipt.project_ref?[receipt.project_ref]:Object.keys(rc.projects||{});
 const checked=await Promise.all(refs.map(async ref=>{
   const p=rc.projects?.[ref];
   if(!p||!validReadEndpoint(p.read_endpoint,ref)||!p.publishable_key)return null;
   try{
     const v=await request(p.read_endpoint,"version",[],null,p.publishable_key);
     if(v.generation!==receipt.generation||v.batch!==receipt.batch||v.data?.sha256!==receipt.sha256||
        v.data?.reader_format!=="native-indexed-v2")return null;
     return {mode:"dual-v1",generation:receipt.generation,batch:receipt.batch,sha256:receipt.sha256,
       reader_format:"native-indexed-v2",project_ref:ref,endpoint:p.read_endpoint,key:p.publishable_key,backup:true};
   }catch(_){return null;}
 }));
 const valid=checked.filter(Boolean);
 return valid.length===1?valid[0]:null;
}
async function resolvePublishedRoute(rc,cause){
 const urls=new Set(["https://fafagoback.github.io/FoodRadar-TW/version.json"]);
 try{urls.add(String(new URL("version.json",window.location.href)));}catch(_){}
 const published=await Promise.all([...urls].map(async url=>{
   try{
     const response=await fetch(url,{cache:"no-store",signal:AbortSignal.timeout(7000)});
     if(!response.ok)return null;
     const v=await response.json();
     if(v.storage==="supabase-sql"&&v.rotation_reader==="dual-v1")
       return {batch:v.batch,generation:v.generation,sha256:v.db_sha256,project_ref:v.project_ref};
   }catch(_){}
   return null;
 }));
 const receipts=[lastVerifiedRoute,...published].filter(Boolean).sort((a,b)=>String(b.batch).localeCompare(String(a.batch)));
 // Conflicting receipts for one batch are not a safe routing authority.
 for(const receipt of receipts){
   if(receipts.some(other=>other.batch===receipt.batch&&other.sha256!==receipt.sha256))throw cause;
 }
 for(const receipt of receipts){
   const route=await verifiedReceiptRoute(rc,receipt);
   if(route)return route;
 }
 throw cause;
}
const request=async(endpoint,method,args,generation=null,key=null)=>{
 const url=new URL(endpoint);
 const res=await fetch(url,{method:"POST",headers:{"Content-Type":"application/json","apikey":key||"sb_publishable_fsrieSLUXlq-_WDpPY9K_w_eO-dN_jT"},
   body:JSON.stringify({method,args,generation}),cache:"no-store",signal:AbortSignal.timeout(method==="version"?7000:45000)});
 const value=await res.json();
 if(value.error==="catalog_version_changed"){
   const error=Error("資料版本已更新，正在重新取得資料");
   error.generation=value.generation;throw error;
 }
 if(!res.ok||!value||!("data" in value)){const error=Error("SQL 資料讀取失敗："+String(value?.error||res.status));error.status=res.status;throw error;}
 return value;
};
async function get(){
 if(!selected){const current=epoch;selected=(async()=>{
   // A route can change between resolving its address and reading the version.
   // Re-resolve on a failed initialization, with a strict retry bound.
   for(let attempt=0;attempt<3;attempt++){
   const route=routeEnabled()?await sharedRouteProbe():null;
   const endpoint=route?.endpoint||cfg().FRT_SQL_ENDPOINT;
   if(cfg().FRT_SQL_ENABLED===true&&/^https:\/\/[a-z0-9]+\.supabase\.co\/rest\/v1\/rpc\/frt_catalog_read_rpc$/.test(endpoint||"")){
     try{
       const version=await request(endpoint,"version",[],null,route?.key);
       if(route&&(version.generation!==route.generation||version.batch!==route.batch||version.data?.sha256!==route.sha256))throw Error("FRT SQL route generation mismatch");
       const generation=version.generation;
       if(!/^\d{14}_[a-f0-9]{16}$/.test(generation||""))throw Error("SQL generation unavailable");
       if(version.data.reader_format!=="native-indexed-v2")throw Error("Unexpected SQL reader format");
       if(current!==epoch)throw Error("Obsolete SQL request");
       if(route)lastVerifiedRoute={generation,batch:version.batch,sha256:version.data.sha256,project_ref:route.project_ref};
       window.__FRT_SQL_RELEASE__={generation,batch:version.batch,sha256:version.data.sha256,reader_format:version.data.reader_format,...(route?{project_ref:route.project_ref,route_recovery:route.backup===true}:{})};
       window.__FR_SQLITE_RELEASE__={batch:version.batch};
       window.__FR_SQLITE_POINTER_META__={batch:version.batch,sha256:version.data.sha256,generation,backend:"supabase"};
       return {kind:"sql",discountSnapshotPageSize:version.data.discount_snapshot_page_size===500?500:0,call:async(method,...args)=>{
         try{
           const value=await request(endpoint,method,args,generation,route?.key);
           if(current!==epoch||value.generation!==generation)throw Error("Obsolete SQL request");
           return value.data;
         }catch(error){
           // An old database may be retired between requests. Read only the
           // authoritative route on failure; never select a staging database.
           if(current===epoch&&routeEnabled()){
             try{
               const latest=await sharedRouteProbe();
               if(latest.generation!==generation)error.generation=latest.generation;
             }catch(_routeError){}
           }
           if(current===epoch&&error.generation&&announcedGeneration!==error.generation){
             announcedGeneration=error.generation;
             window.dispatchEvent(new CustomEvent('frt-catalog-generation-changed',{detail:error.generation}));
           }
           throw error;
         }
       }};
     }catch(error){if(!route||current!==epoch||attempt===2)throw error;continue;}
   }
   throw Error("FRT SQL endpoint is not configured");
   }
   throw Error("SQL version unavailable");
 })().catch(e=>{if(current===epoch)selected=null;throw e;});}
 return selected;
}
const call=async(method,...args)=>(await get()).call(method,...args);
// The native SQL reader returns one complete ordered page, including details.
export async function loadSQLProductPage(invoke,opts={}){
 const requestOpts=opts.kind==="discounts"?{...opts,groupDeals:true}:opts;
 const result=await invoke("searchProductsPage",requestOpts);
 const size=Math.min(opts.discountSnapshot===true?500:50,Math.max(1,Math.floor(Number(opts.pageSize)||50)));
 const page=Math.max(1,Math.floor(Number(opts.page)||1));
 if(!Array.isArray(result?.rows)||!Number.isSafeInteger(result.total)||result.total<0||result.rows.length!==Math.min(size,Math.max(0,result.total-(page-1)*size)))throw Error("SQL page mismatch");
 if(requestOpts.kind==="discounts"&&!requestOpts.expandGroup){
   result.rows.forEach((row,i)=>{
     if(Number(row.group_count)>3) row.group_lookup={...requestOpts,page:(page-1)*size+i+1,pageSize:1,discountSnapshot:false,expandGroup:true};
   });
 }
 return result;
}
export async function expandDiscountGroup(lookup){
 const result=await loadSQLProductPage(call,lookup);
 return result.rows[0]||null;
}
export const scopedOverview=location=>call("overview",location);
export const frScopedOverview=scopedOverview;
export const metadata=location=>call("metadata",location);
export const fastSummary=location=>call("fastSummary",location);
export const searchStoresPage=opts=>call("searchStoresPage",opts);
export const discountCount=opts=>call("discountCount",opts);
export const packedCurrentProduct=(a,b)=>call("packedCurrentProduct",a,b);
export const packedHistory=(a,b)=>call("packedHistory",a,b);
// One complete, generation-scoped discount result in browser memory.
let discountCache=null;
const discountCollator=new Intl.Collator('zh-Hant-TW',{numeric:true,sensitivity:'base'});
function cacheForDiscounts(opts){
 const {page,pageSize,sort,discountSnapshot,expandGroup,...filters}=opts;
 const key=JSON.stringify(Object.keys(filters).sort().map(k=>[k,filters[k]]));
 if(discountCache?.key!==key)discountCache={key,rows:null,ordered:new Map(),pages:new Map(),bulkFailed:false};
 return discountCache;
}
const discountPageKey=opts=>JSON.stringify([opts.sort||'discount_desc',opts.page||1,opts.pageSize||50]);
function sortedDiscountPage(cache,opts){
 const sort=opts.sort||'discount_desc';
 if(!cache.rows)return cache.pages.get(discountPageKey(opts));
 let rows=cache.ordered.get(sort);
 if(!rows){
  const asc=sort.endsWith('_asc'),field=sort.replace(/_(asc|desc)$/,'');
  const name=field==='store_name'||field==='product_name'||field==='name';
  const column={store_name:'store_name',product_name:'product_name',name:'product_name',price:'current_price',discount:'discount_pct',savings:'savings_amount'}[field];
  if(!column)return undefined;
  rows=cache.rows.slice().sort((a,b)=>{
   const x=a[column],y=b[column];
   const missing=v=>v==null||v===''||(!name&&!Number.isFinite(Number(v)));
   if(missing(x)||missing(y))return Number(missing(x))-Number(missing(y));
   const comparison=name?discountCollator.compare(String(x),String(y)):Number(x)-Number(y);
   return asc?comparison:-comparison;
  });
  cache.ordered.set(sort,rows);
 }
 const size=Math.min(50,Math.max(1,Math.floor(Number(opts.pageSize)||50)));
 const page=Math.max(1,Math.floor(Number(opts.page)||1)),start=(page-1)*size;
 return {rows:rows.slice(start,start+size),total:rows.length,hasNext:start+size<rows.length};
}
async function loadDiscountSnapshot(client,opts,cache,current){
 const size=client.discountSnapshotPageSize;
 if(size&&!cache.bulkFailed){
  try{
   const rows=[];
   let total=null;
   for(let page=1;;page++){
    if(!current())throw cancelledProduct();
    const result=await loadSQLProductPage(client.call,{...opts,sort:'discount_desc',page,pageSize:size,discountSnapshot:true});
    if(!current())throw cancelledProduct();
    if(total===null)total=result.total;
    if(total!==result.total)throw Error('Discount snapshot total changed');
    rows.push(...result.rows);
    if(rows.length===total)break;
    if(!result.rows.length||rows.length>total)throw Error('Incomplete discount snapshot');
   }
   if(cache!==discountCache||!current())throw cancelledProduct();
   cache.rows=rows;
   cache.ordered.set('discount_desc',rows);
   const result=sortedDiscountPage(cache,opts);
   if(result)return result;
  }catch(error){
   if(!current()||cache!==discountCache||error.generation||error.name==='FRTStaleProductRequest')throw error;
   // A failed bulk read must not make ordinary browsing unavailable.
   cache.bulkFailed=true;
  }
 }
 const result=await loadSQLProductPage(client.call,opts);
 if(current()&&cache===discountCache){
  if(cache.pages.size>=20)cache.pages.delete(cache.pages.keys().next().value);
  cache.pages.set(discountPageKey(opts),result);
  if((opts.page||1)===1&&result.rows.length===result.total&&(opts.sort||'discount_desc')==='discount_desc'){
   cache.rows=result.rows;
   cache.ordered.set('discount_desc',result.rows);
  }
 }
 return result;
}
// Keep only the latest pending intent and at most two on-wire product RPCs per document.
// We don't assume aborting a browser fetch cancels work in PostgreSQL.
let queuedProduct,productTimer,productRunning=0;
const MAX_PRODUCT_INFLIGHT=2;
const cancelledProduct=()=>Object.assign(Error("Obsolete FRT product request"),{name:"FRTStaleProductRequest"});
function discardQueuedProduct(){
 clearTimeout(productTimer);
 if(queuedProduct){queuedProduct.reject(cancelledProduct());queuedProduct=null;}
}
function drainProducts(){
 clearTimeout(productTimer);
 if(productRunning>=MAX_PRODUCT_INFLIGHT||!queuedProduct)return;
 const job=queuedProduct;
 if(!job.current()){discardQueuedProduct();return;}
 const delay=job.readyAt-performance.now();
 if(delay>0){productTimer=setTimeout(drainProducts,delay);return;}
 queuedProduct=null;
 productRunning++;
 (async()=>{
  const client=await get();
  if(!job.current())throw cancelledProduct();
  return job.cache?loadDiscountSnapshot(client,job.opts,job.cache,job.current):loadSQLProductPage(client.call,job.opts);
 })().then(
  result=>job.current()?job.resolve(result):job.reject(cancelledProduct()),
  error=>job.reject(job.current()?error:cancelledProduct())
 ).finally(()=>{productRunning--;drainProducts();});
}
export async function searchProductsPage(opts={}){
 const {onCount,shouldCount,isCurrent,...safe}=opts;
 const generationEpoch=epoch;
 const current=()=>epoch===generationEpoch&&(!isCurrent||isCurrent());
 if(!current())throw cancelledProduct();
 const cache=safe.kind==='discounts'&&!safe.expandGroup?cacheForDiscounts(safe):null;
 const cached=cache?sortedDiscountPage(cache,safe):undefined;
 if(cached){
  discardQueuedProduct();
  if(typeof onCount==="function"&&(!shouldCount||shouldCount()))onCount(cached.total);
  return cached;
 }
// The FRT keyword handler debounces typing by 300 ms. Leave a short
// window for it to supersede an initial blank browse without losing blank browsing.
 const coalesce=(safe.page??1)===1&&!String(safe.keyword??"").trim()?400:0;
 const value=await new Promise((resolve,reject)=>{
  discardQueuedProduct();
  queuedProduct={opts:safe,cache,resolve,reject,current,readyAt:performance.now()+coalesce};
  drainProducts();
 });
 if(!current())throw cancelledProduct();
 if(typeof onCount==="function"&&(!shouldCount||shouldCount()))onCount(value.total);
 return value;
}
