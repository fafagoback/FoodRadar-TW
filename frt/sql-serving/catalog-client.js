/** FRT SQL client. One immutable generation per browser document.
 * No HF reads; a document is pinned to the selected SQL generation.
 */
let selected;
let epoch=0;
export function resetGeneration(){
 epoch++;
 selected=null;
 discardQueuedProduct();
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
 const res=await fetch(url,{method:"POST",headers:{"Content-Type":"application/json","apikey":key},body:"{}",cache:"no-store",signal:AbortSignal.timeout(7000)});
 const route=await res.json();
 const target=rc.projects?.[route?.project_ref];
 if(!res.ok||!target||!validReadEndpoint(target.read_endpoint,route.project_ref)||!target.publishable_key||
    !["legacy","dual-v1"].includes(route.mode)||!/^\d{14}$/.test(route.batch||"")||
    !/^[a-f0-9]{64}$/.test(route.sha256||"")||
    route.generation!==route.batch+"_"+route.sha256.slice(0,16)||route.reader_format!=="native-indexed-v2")
   throw Error("Invalid FRT SQL route");
 return {...route,endpoint:target.read_endpoint,key:target.publishable_key};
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
   const route=routeEnabled()?await resolveRoute():null;
   const endpoint=route?.endpoint||cfg().FRT_SQL_ENDPOINT;
   if(cfg().FRT_SQL_ENABLED===true&&/^https:\/\/[a-z0-9]+\.supabase\.co\/rest\/v1\/rpc\/frt_catalog_read_rpc$/.test(endpoint||"")){
     try{
       const version=await request(endpoint,"version",[],null,route?.key);
       if(route&&(version.generation!==route.generation||version.batch!==route.batch||version.data?.sha256!==route.sha256))throw Error("FRT SQL route generation mismatch");
       const generation=version.generation;
       if(!/^\d{14}_[a-f0-9]{16}$/.test(generation||""))throw Error("SQL generation unavailable");
       if(version.data.reader_format!=="native-indexed-v2")throw Error("Unexpected SQL reader format");
       if(current!==epoch)throw Error("Obsolete SQL request");
       window.__FRT_SQL_RELEASE__={generation,batch:version.batch,sha256:version.data.sha256,reader_format:version.data.reader_format,...(route?{project_ref:route.project_ref}:{})};
       window.__FR_SQLITE_RELEASE__={batch:version.batch};
       window.__FR_SQLITE_POINTER_META__={batch:version.batch,sha256:version.data.sha256,generation,backend:"supabase"};
       return {kind:"sql",call:async(method,...args)=>{
         try{
           const value=await request(endpoint,method,args,generation,route?.key);
           if(current!==epoch||value.generation!==generation)throw Error("Obsolete SQL request");
           return value.data;
         }catch(error){
           // An old database may be retired between requests. Read only the
           // authoritative route on failure; never select a staging database.
           if(current===epoch&&routeEnabled()){
             try{
               const latest=await resolveRoute();
               if(latest.generation!==generation)error.generation=latest.generation;
             }catch(_routeError){}
           }
           if(current===epoch&&error.generation)window.dispatchEvent(new CustomEvent('frt-catalog-generation-changed',{detail:error.generation}));
           throw error;
         }
       }};
     }catch(error){throw error;}
   }
   throw Error("FRT SQL endpoint is not configured");
 })().catch(e=>{if(current===epoch)selected=null;throw e;});}
 return selected;
}
const call=async(method,...args)=>(await get()).call(method,...args);
// The native SQL reader returns one complete ordered page, including details.
export async function loadSQLProductPage(invoke,opts={}){
 const result=await invoke("searchProductsPage",opts);
 const size=Math.min(50,Math.max(1,Math.floor(Number(opts.pageSize)||50)));
 const page=Math.max(1,Math.floor(Number(opts.page)||1));
 if(!Array.isArray(result?.rows)||!Number.isSafeInteger(result.total)||result.total<0||result.rows.length!==Math.min(size,Math.max(0,result.total-(page-1)*size)))throw Error("SQL page mismatch");
 return result;
}
export const scopedOverview=location=>call("overview",location);
export const frScopedOverview=scopedOverview;
export const metadata=location=>call("metadata",location);
export const fastSummary=location=>call("fastSummary",location);
export const searchStoresPage=opts=>call("searchStoresPage",opts);
export const discountCount=opts=>call("discountCount",opts);
export const packedCurrentProduct=(a,b)=>call("packedCurrentProduct",a,b);
export const packedHistory=(a,b)=>call("packedHistory",a,b);
// Keep at most the latest pending intent and one on-wire product RPC per document.
// We don't assume aborting a browser fetch cancels work in PostgreSQL.
let queuedProduct,productTimer,productRunning=false;
const cancelledProduct=()=>Object.assign(Error("Obsolete FRT product request"),{name:"FRTStaleProductRequest"});
function discardQueuedProduct(){
 clearTimeout(productTimer);
 if(queuedProduct){queuedProduct.reject(cancelledProduct());queuedProduct=null;}
}
function drainProducts(){
 clearTimeout(productTimer);
 if(productRunning||!queuedProduct)return;
 const job=queuedProduct;
 if(!job.current()){discardQueuedProduct();return;}
 const delay=job.readyAt-performance.now();
 if(delay>0){productTimer=setTimeout(drainProducts,delay);return;}
 queuedProduct=null;
 productRunning=true;
 (async()=>{
  const client=await get();
  if(!job.current())throw cancelledProduct();
  return loadSQLProductPage(client.call,job.opts);
 })().then(
  result=>job.current()?job.resolve(result):job.reject(cancelledProduct()),
  error=>job.reject(job.current()?error:cancelledProduct())
 ).finally(()=>{productRunning=false;drainProducts();});
}
export async function searchProductsPage(opts={}){
 const {onCount,shouldCount,isCurrent,...safe}=opts;
 const generationEpoch=epoch;
 const current=()=>epoch===generationEpoch&&(!isCurrent||isCurrent());
 if(!current())throw cancelledProduct();
// The inherited keyword handler debounces typing by 150 ms. Leave a short
// window for it to supersede an initial blank browse without losing blank browsing.
 const coalesce=(safe.page??1)===1&&!String(safe.keyword??"").trim()?250:0;
 const value=await new Promise((resolve,reject)=>{
  discardQueuedProduct();
  queuedProduct={opts:safe,resolve,reject,current,readyAt:performance.now()+coalesce};
  drainProducts();
 });
 if(!current())throw cancelledProduct();
 if(typeof onCount==="function"&&(!shouldCount||shouldCount()))onCount(value.total);
 return value;
}
