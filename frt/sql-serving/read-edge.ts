import {restorePayload} from "./blob-storage.ts";
import postgres from "npm:postgres@3.4.7";
import {createV10Catalog} from "./catalog-v10-engine.js";
import {v10Primitives as P} from "./sqlite-catalog.js";
const db=postgres(Deno.env.get("SUPABASE_DB_URL")!,{prepare:false,max:1,idle_timeout:5,connect_timeout:10});
const tableNames=["relational_meta","relational_stores","relational_prices","dictionary","relational_frontend_index","uuid_chunks","shop_chunks","history_chunks"];
const cors={"Access-Control-Allow-Origin":"*","Access-Control-Allow-Methods":"POST,OPTIONS","Access-Control-Allow-Headers":"content-type,apikey,authorization,x-client-info","Access-Control-Max-Age":"600"};
const reply=(x:unknown,status=200)=>new Response(JSON.stringify(x),{status,headers:{...cors,"Content-Type":"application/json","Cache-Control":"no-store"}});
const safeLocation=(v:any)=>{
 const latitude=Number(v?.latitude),longitude=Number(v?.longitude),radiusKm=Number(v?.radiusKm);
 if(v?.enabled!==true||!Number.isFinite(latitude)||!Number.isFinite(longitude)||!Number.isFinite(radiusKm)||Math.abs(latitude)>90||Math.abs(longitude)>180||radiusKm<0.1||radiusKm>5)throw Error("invalid_location");
 return {enabled:true,latitude,longitude,radiusKm};
};
const sorts=new Set(["price_asc","price_desc","discount_asc","discount_desc","savings_asc","savings_desc","rating_asc","rating_desc","new_asc","new_desc","promo_first","promo_only","name_asc","store_name_asc","store_name_desc","product_name_asc","product_name_desc"]);
const normOpts=(v:any,kindOverride?:string)=>{
 const location=safeLocation(v?.location);
 const kind=kindOverride??String(v?.kind||"global");
 if(!["global","discounts","promos","newProducts"].includes(kind))throw Error("invalid_kind");
 const sort=String(v?.sort||(kind==="discounts"?"discount_desc":kind==="newProducts"?"new_desc":"price_asc"));
 if(!sorts.has(sort))throw Error("invalid_sort");
 const page=Number(v?.page??1),pageSize=Number(v?.pageSize??50);
 if(!Number.isSafeInteger(page)||page<1||page>120000||!Number.isSafeInteger(pageSize)||pageSize<1||pageSize>50)throw Error("invalid_page");
 const keyword=String(v?.keyword??""),category=String(v?.category??""),city=String(v?.city??""),promoType=String(v?.promoType??""),priceRange=String(v?.priceRange??"");
 if(keyword.length>150||category.length>80||city.length>80||promoType.length>30||priceRange.length>20)throw Error("invalid_filter");
 const minDiscount=Number(v?.minDiscount||30),minSavings=Number(v?.minSavings||0);
 if(!Number.isFinite(minDiscount)||!Number.isFinite(minSavings)||minDiscount<0||minDiscount>100||minSavings<0||minSavings>100000000)throw Error("invalid_filter");
 const opts={kind,sort,page,pageSize,location,keyword,category,city,promoType,priceRange,minDiscount,minSavings};
 let priceLo=null,priceHi=null;
 if(["global","newProducts"].includes(kind)&&/^(0-100|100-200|200-500|500-)$/.test(priceRange)){
  const [lo,hi]=priceRange.split("-");priceLo=Number(lo)*100;priceHi=hi?Number(hi)*100:null;
 }
 const sqlOpts={...opts,a:location.latitude,b:location.longitude,r:location.radiusKm,
   words:keyword.trim().split(/\s+/).filter(Boolean).map(P.norm),priceLo,priceHi};
 return {opts,sqlOpts};
};
function internalQuery(tx:any,g:string,q:string,cache:Map<string,Promise<Uint8Array>>){
 // Only SQL built internally by the pinned V10 reader; never any caller SQL.
 if(q.length>50000||!/^SELECT /.test(q)||/[;\x00]/.test(q))throw Error("reader_sql_rejected");
 let changed=false;
 const query=q.replace(/^SELECT (key|id),payload FROM /,"SELECT $1,encode(payload,'base64') AS payload FROM ").replace(/^SELECT payload FROM /,"SELECT encode(payload,'base64') AS payload FROM ").replace(/\bFROM (relational_meta|relational_stores|relational_prices|dictionary|relational_frontend_index|uuid_chunks|shop_chunks|history_chunks)\b/g,(_,t)=>{
  if(!tableNames.includes(t))throw Error("reader_table_rejected");
  changed=true;
  return 'FROM (SELECT * FROM frt_catalog."FRT_'+t+'" WHERE generation=$1) AS '+t;
 }).replace(/X'([a-f0-9]{32})'/gi,"decode('$1','hex')");
 if(!changed)throw Error("reader_query_rejected");
 return tx.unsafe(query,[g]).then((rows:any[])=>Promise.all(rows.map(async row=>{
  if(typeof row.payload==="string"){const bin=atob(row.payload);const bytes=new Uint8Array(bin.length);for(let i=0;i<bin.length;i++)bytes[i]=bin.charCodeAt(i);row.payload=bytes;}
  if(row.payload instanceof Uint8Array)row.payload=await restorePayload(row.payload,g,cache);
  for(const key of ["original_cents","effective_cents"])if(typeof row[key]==="string")row[key]=Number(row[key]);
  return row;
 })));
}
async function loadOverview(tx:any,g:string,meta:any,location:any,cache:Map<string,Promise<Uint8Array>>){
 const rows=await tx.unsafe("SELECT count(*)::integer stores,coalesce(sum(s.products),0)::integer products,coalesce(sum(s.current_count),0)::integer current,coalesce(sum(s.ref_count),0)::integer ref,coalesce(sum(s.promos),0)::integer promos,coalesce(sum(s.new_stores),0)::integer new_stores,coalesce(sum(s.new_products),0)::integer new_products,coalesce(sum(s.deals),0)::integer deals,coalesce(max(s.max_savings),0) max_savings,count(*) FILTER(WHERE sc.outside_radius)::integer remote FROM frt_catalog.search_scope($1,$2,$3,$4) sc JOIN frt_catalog.\"FRT_geo_scope\" s ON s.generation=$1 AND s.id=sc.store_id",[g,location.latitude,location.longitude,location.radiusKm]);
 const d=Object.fromEntries(await Promise.all((await tx.unsafe("SELECT key,payload FROM frt_catalog.\"FRT_dictionary\" WHERE generation=$1 AND key IN ('__metadata','__crawl_batches')",[g])).map(async(r:any)=>[r.key,P.unpack(await restorePayload(r.payload,g,cache))])));
 const times=d.__crawl_batches.map((r:any)=>String(r[1]||"")).filter(Boolean);
 if(!times.length)throw Error("missing_batch_times");
 const latest=times.reduce((a:string,b:string)=>a>b?a:b),baseline=times.reduce((a:string,b:string)=>a<b?a:b);
 const c=rows[0];
 return {meta:{...Object.fromEntries(d.__metadata),application:"FoodRadar",latest_batch:meta.batch,latest_processed_at:latest,baseline_processed_at:baseline,seven_day_verified_dates:[...new Set(times.map((t:string)=>t.slice(0,10)))].sort(),seven_day_history_incomplete:false,
 source_counts:{stores:c.stores,products:c.products},published_searchable_products:c.products,published_searchable_stores:c.stores,active_products:c.products,current_verified_products:c.current,active_comparable_products:c.ref,seven_day_reference_products:c.ref,active_platform_promotions:c.promos,remote_observed_stores:c.remote,delivery_observation_batch:meta.batch},
 summary:{stores:c.new_stores,newProducts:c.new_products,promotions:c.promos,maxSavings:c.max_savings,deals:c.deals}};
}
Deno.serve(async req=>{
 if(req.method==="OPTIONS")return new Response(null,{status:204,headers:cors});
 if(req.method!=="POST")return reply({error:"method_not_allowed"},405);
 try{
  const raw=await req.text();if(raw.length>10000)return reply({error:"request_too_large"},413);
  const body=JSON.parse(raw);const method=String(body.method),args=body.args;
  if(!Array.isArray(args)||args.length>2||!["version","overview","metadata","fastSummary","selectProductsPage","hydrateProductRows","searchProductsPage","searchStoresPage","discountCount","packedCurrentProduct","packedHistory"].includes(method))return reply({error:"invalid_method"},400);
  const result=await db.begin("isolation level repeatable read read only",async tx=>{
   await tx.unsafe("SET LOCAL ROLE frt_catalog_reader; SET LOCAL statement_timeout='25s'; SET LOCAL extra_float_digits=3");
   const pointer=(await tx.unsafe('SELECT generation,batch,sha256 FROM frt_catalog."FRT_release" WHERE singleton'))[0];
   if(!pointer?.generation)return {unavailable:true};
   const g=pointer.generation,blobCache=new Map<string,Promise<Uint8Array>>();
   if(body.generation&&body.generation!==g)return {stale:true,generation:g,batch:pointer.batch};
   if(method==="version")return {data:pointer,generation:g,batch:pointer.batch};
   const metaRows=await tx.unsafe('SELECT key,value FROM frt_catalog."FRT_relational_meta" WHERE generation=$1',[g]);
   const meta=Object.fromEntries(metaRows.map((r:any)=>[r.key,JSON.parse(r.value)]));
   if(meta.batch!==pointer.batch||meta.format!=="foodradar-relational-overlay-v10")throw Error("source_batch_mismatch");
   if(["overview","metadata","fastSummary"].includes(method)){
    const loc=safeLocation(args[0]),data=await loadOverview(tx,g,meta,loc,blobCache);
    return {generation:g,batch:pointer.batch,data:method==="metadata"?data.meta:method==="fastSummary"?data.summary:data};
   }
   const catalog=createV10Catalog({meta,sparse:method!=="searchStoresPage",projectedPairs:async(ids:number[])=>ids.length?await tx.unsafe('SELECT store_id,name_ids,category_ids,price_ids,flags,discount_pct,savings,verified_pct,seen_ids,first_ids FROM frt_catalog."FRT_search_store" WHERE generation=$1 AND store_id=ANY($2::integer[])',[g,ids]):[],query:(q:string)=>internalQuery(tx,g,q,blobCache),scope:async(loc:any)=>{
    const rows=await tx.unsafe("SELECT store_id,outside_radius FROM frt_catalog.search_scope($1,$2,$3,$4) ORDER BY store_id",[g,loc.latitude,loc.longitude,loc.radiusKm]);
    return {nearby:rows.filter((r:any)=>!r.outside_radius).map((r:any)=>r.store_id),observed:rows.filter((r:any)=>r.outside_radius).map((r:any)=>r.store_id)};
   }});
   let data;
   if(method==="hydrateProductRows"){
    const {opts}=normOpts(args[0]);
    const entries=args[1];
    if(!Array.isArray(entries)||entries.length<1||entries.length>8||entries.some(v=>!Array.isArray(v)||v.length!==3||!Number.isSafeInteger(v[0])||v[0]<1||!Number.isSafeInteger(v[1])||v[1]<0||typeof v[2]!=="boolean"))throw Error("invalid_selection");
    const scopeRows=await tx.unsafe("SELECT store_id,outside_radius FROM frt_catalog.search_scope($1,$2,$3,$4) WHERE store_id=ANY($5::integer[])",[g,opts.location.latitude,opts.location.longitude,opts.location.radiusKm,[...new Set(entries.map(v=>v[0]))]]);
    const allowed=new Map(scopeRows.map((v:any)=>[v.store_id,v.outside_radius]));
    if(entries.some(v=>!allowed.has(v[0])||allowed.get(v[0])!==v[2]))throw Error("invalid_selection_scope");
    const selected=await catalog.hydrateSelected(opts,{total:entries.length,selected:entries});
    data=selected.rows;
   }else if(method==="selectProductsPage"||method==="searchProductsPage"||method==="discountCount"){
    const {opts,sqlOpts}=normOpts(args[0],method==="discountCount"?"discounts":undefined);
    const sel=(await tx`SELECT frt_catalog.search_products(${g},${tx.json(sqlOpts)}::jsonb) result`)[0].result;
    data=method==="discountCount"?sel.total:method==="selectProductsPage"?sel:await catalog.hydrateSelected(opts,sel);
   }else if(method==="searchStoresPage"){
    const v=args[0]??{},location=safeLocation(v.location),page=Number(v.page??1),pageSize=Number(v.pageSize??50),keyword=String(v.keyword??""),city=String(v.city??""),sort=String(v.sort??"rating_desc");
    if(!Number.isSafeInteger(page)||page<1||page>120000||!Number.isSafeInteger(pageSize)||pageSize<1||pageSize>50||keyword.length>150||city.length>80||!sorts.has(sort))throw Error("invalid_filter");
    data=await catalog.searchStoresPage({location,page,pageSize,keyword,city,sort,newOnly:v.newOnly!==false});
   }else{
    if(args.length!==2||args.some(v=>typeof v!=="string"||!/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(v)))throw Error("invalid_uuid");
    data=await catalog[method](...args);
   }
   return {generation:g,batch:pointer.batch,data};
  });
  if(result.unavailable)return reply({error:"catalog_not_ready"},503);
  if(result.stale)return reply({error:"catalog_version_changed",generation:result.generation,batch:result.batch},409);
  return reply(result);
 }catch(e){
  const err=e as {code?:string,message?:string};
  if(String(err.message).startsWith("invalid_"))return reply({error:err.message},400);
  console.error("FRT_CATALOG_READ",err.code??"internal",String(err.message??"").slice(0,200));
  return reply({error:"catalog_unavailable"},503);
 }
});
