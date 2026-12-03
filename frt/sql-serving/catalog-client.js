/** FRT SQL client. One immutable generation per browser document.
 * HF remains an explicitly verified migration fallback, not a mixed data path.
 */
let selected;
const cfg=()=>window.UBER_RADAR_CONFIG||{};
const request=async(endpoint,method,args,generation=null)=>{
 const res=await fetch(endpoint,{method:"POST",headers:{"Content-Type":"application/json"},
   body:JSON.stringify({method,args,generation}),cache:"no-store",signal:AbortSignal.timeout(method==="version"?7000:45000)});
 const value=await res.json();
 if(res.status===409&&value.error==="catalog_version_changed"){
   throw Error("資料版本已更新，請重新整理網站");
 }
 if(!res.ok||!value||!("data" in value))throw Error("SQL 資料讀取失敗："+String(value?.error||res.status));
 return value;
};
async function get(){
 if(!selected)selected=(async()=>{
   const endpoint=cfg().FRT_SQL_ENDPOINT;
   if(cfg().FRT_SQL_ENABLED===true&&/^https:\/\/[a-z0-9]+\.supabase\.co\/functions\/v1\/frt-catalog$/.test(endpoint||"")){
     try{
       const version=await request(endpoint,"version",[]);
       const generation=version.generation;
       if(!/^\d{14}_[a-f0-9]{16}$/.test(generation||""))throw Error("SQL generation unavailable");
       // During migration, do not serve a stale SQL batch if HF has newer verified data.
       const hf=await fetch("https://huggingface.co/datasets/hub-google/Foodradar-TW/resolve/main/DB/current.json",
        {cache:"no-store",signal:AbortSignal.timeout(7000)}).then(r=>{if(!r.ok)throw Error("HF pointer unavailable");return r.json();}).catch(()=>null);
       if(hf&&(hf.batch!==version.batch||hf.sha256!==version.data.sha256))throw Error("SQL version not yet current");
       window.__FRT_SQL_RELEASE__={generation,batch:version.batch,sha256:version.data.sha256};
       if(hf){window.__FR_SQLITE_POINTER_META__=hf;window.__FR_SQLITE_RELEASE__={batch:hf.batch,bytes:hf.size,products:hf.counts?.links,stores:hf.counts?.stores};}
       return {kind:"sql",call:async(method,...args)=>{
         const value=await request(endpoint,method,args,generation);
         if(value.generation!==generation)throw Error("SQL version mismatch");
         return value.data;
       }};
     }catch(error){console.warn("FRT SQL migration fallback",String(error?.message||error));}
   }
   const hf=await import("./catalog-v10-client.js");
   return {kind:"hf",call:(method,...args)=>hf[method==="overview"?"scopedOverview":method](...args)};
 })().catch(e=>{selected=null;throw e;});
 return selected;
}
const call=async(method,...args)=>(await get()).call(method,...args);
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
 const value=await call("searchProductsPage",safe);
 if(typeof onCount==="function"&&(!shouldCount||shouldCount()))onCount(value.total);
 return value;
}
