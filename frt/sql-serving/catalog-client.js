/** FRT SQL client. One immutable generation per browser document.
 * No HF reads; a document is pinned to the selected SQL generation.
 */
let selected;
const cfg=()=>window.UBER_RADAR_CONFIG||{};
const request=async(endpoint,method,args,generation=null)=>{
 const url=new URL(endpoint);url.searchParams.set("forceFunctionRegion","ap-southeast-2");
 const res=await fetch(url,{method:"POST",headers:{"Content-Type":"application/json"},
   body:JSON.stringify({method,args,generation}),cache:"no-store",signal:AbortSignal.timeout(method==="version"?7000:45000)});
 const value=await res.json();
 if(res.status===409&&value.error==="catalog_version_changed"){
   throw Error("資料版本已更新，請重新整理網站");
 }
 if(!res.ok||!value||!("data" in value)){const error=Error("SQL 資料讀取失敗："+String(value?.error||res.status));error.status=res.status;throw error;}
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
       window.__FRT_SQL_RELEASE__={generation,batch:version.batch,sha256:version.data.sha256};
       window.__FR_SQLITE_RELEASE__={batch:version.batch};
       window.__FR_SQLITE_POINTER_META__={batch:version.batch,sha256:version.data.sha256,generation,backend:"supabase"};
       return {kind:"sql",call:async(method,...args)=>{
         const value=await request(endpoint,method,args,generation);
         if(value.generation!==generation)throw Error("SQL version mismatch");
         return value.data;
       }};
     }catch(error){throw error;}
   }
   throw Error("FRT SQL endpoint is not configured");
 })().catch(e=>{selected=null;throw e;});
 return selected;
}
const call=async(method,...args)=>(await get()).call(method,...args);
// Shared by the production browser and the acceptance tests. SQL selects the
// complete ordered page once; small detail groups avoid Edge CPU/RAM limits.
// Failed groups split only on transient resource errors. Never render partial pages.
export async function loadSQLProductPage(invoke,opts={}){
 const selection=await invoke("selectProductsPage",opts);
 const rows=selection.selected,total=selection.total;
 const size=Math.min(50,Math.max(1,Math.floor(Number(opts.pageSize)||50)));
 const page=Math.max(1,Math.floor(Number(opts.page)||1));
 if(!Array.isArray(rows)||!Number.isSafeInteger(total)||total<0||rows.length!==Math.min(size,Math.max(0,total-(page-1)*size)))throw Error("SQL page selection mismatch");
 const groups=[];for(let i=0;i<rows.length;i+=8)groups.push(rows.slice(i,i+8));
 async function hydrate(group){
  try{
   const result=await invoke("hydrateProductRows",opts,group);
   if(!Array.isArray(result)||result.length!==group.length)throw Error("SQL detail count mismatch");
   return result;
  }catch(e){
   if(group.length===1||![408,429,502,503,504,546].includes(e.status))throw e;
   const mid=Math.ceil(group.length/2);
   const left=await hydrate(group.slice(0,mid)),right=await hydrate(group.slice(mid));
   return left.concat(right);
  }
 }
 const output=new Array(groups.length);
 let cursor=0;
 // Cap concurrent requests to avoid saturating shared free-tier database.
 await Promise.all(Array.from({length:Math.min(3,groups.length)},async()=>{for(;;){const i=cursor++;if(i>=groups.length)return;output[i]=await hydrate(groups[i]);}}));
 return {rows:output.flat(),total,hasNext:page*size<total};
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
