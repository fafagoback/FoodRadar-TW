/** FRT SQL client. One immutable generation per browser document.
 * No HF reads; a document is pinned to the selected SQL generation.
 */
let selected;
let epoch=0;
export function resetGeneration(){epoch++;selected=null;}
const cfg=()=>window.UBER_RADAR_CONFIG||{};
const request=async(endpoint,method,args,generation=null)=>{
 const url=new URL(endpoint);
 const res=await fetch(url,{method:"POST",headers:{"Content-Type":"application/json","apikey":"sb_publishable_fsrieSLUXlq-_WDpPY9K_w_eO-dN_jT"},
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
   const endpoint=cfg().FRT_SQL_ENDPOINT;
   if(cfg().FRT_SQL_ENABLED===true&&/^https:\/\/[a-z0-9]+\.supabase\.co\/rest\/v1\/rpc\/frt_catalog_read_rpc$/.test(endpoint||"")){
     try{
       const version=await request(endpoint,"version",[]);
       const generation=version.generation;
       if(!/^\d{14}_[a-f0-9]{16}$/.test(generation||""))throw Error("SQL generation unavailable");
       if(version.data.reader_format!=="native-indexed-v2")throw Error("Unexpected SQL reader format");
       if(current!==epoch)throw Error("Obsolete SQL request");
       window.__FRT_SQL_RELEASE__={generation,batch:version.batch,sha256:version.data.sha256,reader_format:version.data.reader_format};
       window.__FR_SQLITE_RELEASE__={batch:version.batch};
       window.__FR_SQLITE_POINTER_META__={batch:version.batch,sha256:version.data.sha256,generation,backend:"supabase"};
       return {kind:"sql",call:async(method,...args)=>{
         try{
           const value=await request(endpoint,method,args,generation);
           if(current!==epoch||value.generation!==generation)throw Error("Obsolete SQL request");
           return value.data;
         }catch(error){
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
export async function searchProductsPage(opts={}){
 const {onCount,shouldCount,...safe}=opts;
 const value=await loadSQLProductPage(call,safe);
 if(typeof onCount==="function"&&(!shouldCount||shouldCount()))onCount(value.total);
 return value;
}
