import {ensureBucket,externalizeRows,deleteBlobs,verifyStorage} from "./blob-storage.ts";
import postgres from "npm:postgres@3.4.7";
import {createRemoteJWKSet,jwtVerify} from "npm:jose@5.10.0";
const issuer="https://token.actions.githubusercontent.com";
const keys=createRemoteJWKSet(new URL(issuer+"/.well-known/jwks"));
const allowed=new Set([
 "fafagoback/FoodRadar-TW/.github/workflows/crawl.yml@refs/heads/main"
]);
const db=postgres(Deno.env.get("SUPABASE_DB_URL")!,{prepare:false,max:1,idle_timeout:5,connect_timeout:10});
const response=(x:unknown,status=200)=>new Response(JSON.stringify(x),{status,headers:{"Content-Type":"application/json","Cache-Control":"no-store"}});
Deno.serve(async(req)=>{
 if(req.method!=="POST")return response({error:"method_not_allowed"},405);
 let claims;
 try{
  const token=req.headers.get("x-fr-workflow-token");if(!token)throw Error("missing");
  ({payload:claims}=await jwtVerify(token,keys,{issuer,audience:"foodradar-tw:catalog-publish",algorithms:["RS256"],requiredClaims:["exp","iat","sub"]}));
 }catch{return response({error:"invalid_workflow_token"},401);}
 const ref=String(claims.ref),workflow=String(claims.workflow_ref);
 if(String(claims.repository_id)!=="1346405360"||!allowed.has(workflow)||
   !workflow.endsWith("@"+ref)||!["push","schedule","workflow_dispatch"].includes(String(claims.event_name))||
   !/^\d+$/.test(String(claims.run_id))||!Number.isSafeInteger(Number(claims.run_attempt))||Number(claims.run_attempt)<1)
  return response({error:"workflow_not_authorized"},403);
 try{
  if(Number(req.headers.get("content-length")||0)>6_000_000)return response({error:"request_too_large"},413);
  const text=await req.text();if(text.length>6_000_000)return response({error:"request_too_large"},413);
  const {op,generation,payload}=JSON.parse(text);
  if(!["begin","status","chunk","validate","finish","storage_probe","capacity"].includes(op)||!/^\d{14}_[a-f0-9]{16}$/.test(generation)||!payload||typeof payload!=="object")return response({error:"invalid_request"},400);
  if(op==="capacity"){
   if(Object.keys(payload).length)return response({error:"invalid_capacity"},400);
   const rows=await db.unsafe("SELECT\n current_setting('server_version_num') AS version_num,\n current_setting('block_size') AS block_size,\n current_setting('default_toast_compression') AS toast,\n current_setting('server_encoding') AS encoding,\n datlocale AS locale,datlocprovider AS provider,\n pg_database_size(current_database())::text AS project_database_bytes,\n (SELECT generation FROM frt_catalog.\"FRT_release\" WHERE singleton) AS active_generation,\n (SELECT coalesce(sum(pg_total_relation_size(c.oid)),0)::text\n  FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace\n  JOIN pg_inherits i ON i.inhrelid=c.oid\n  JOIN frt_catalog.\"FRT_generation\" g ON right(c.relname,32)='_'||g.generation\n  WHERE n.nspname='frt_catalog' AND c.relkind='r' AND g.status<>'active') AS replaceable_partition_bytes,\n (SELECT coalesce(sum((metadata->>'size')::bigint),0)::text FROM storage.objects) AS project_storage_bytes\n FROM pg_database WHERE datname=current_database()");
   return response(rows[0]);
  }
  if(op==="storage_probe"){
   if(generation!=="20990101000000_0000000000000000"||Object.keys(payload).length)return response({error:"invalid_probe"},400);
   return response(await verifyStorage());
  }
  if(["begin","chunk","validate","finish"].includes(op)&&req.headers.get("x-frt-capacity-measured")!=="v1")
   return response({error:"capacity_measurement_required",detail:"Use current main 01 to resume; previous code cannot publish without local full PostgreSQL measurement"},409);
  if(op==="chunk"){
   if(typeof payload.rows_json!=="string"||payload.rows_json.length>4_000_000||!/^[0-9a-f]{64}$/.test(payload.sha256))return response({error:"invalid_chunk"},400);
   const hash=Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(payload.rows_json))),v=>v.toString(16).padStart(2,"0")).join("");
   if(hash!==payload.sha256)return response({error:"chunk_sha_mismatch"},400);
   payload.rows=JSON.parse(payload.rows_json);delete payload.rows_json;
   if(!Array.isArray(payload.rows)||payload.rows.length<1||payload.rows.length>2000)return response({error:"invalid_chunk"},400);
   // Check the signed manifest and current owner before any Storage side effect.
   const approved=await db`SELECT 1 FROM frt_catalog."FRT_generation" WHERE generation=${generation} AND status='staging' AND run_id=${String(claims.run_id)} AND run_attempt=${Number(claims.run_attempt)} AND manifest->'tables'->${String(payload.table)}->'sha256'->>${Number(payload.chunk)}=${hash}`;
   if(!approved.length)return response({error:"invalid_chunk_owner_or_hash"},409);
   await externalizeRows(generation,payload,async(path,n)=>{
    const usage=(await db`SELECT coalesce(sum((metadata->>'size')::bigint),0)::bigint AS bytes,coalesce(sum((metadata->>'size')::bigint) FILTER(WHERE bucket_id='frt-catalog-blobs' AND name=${path}),0)::bigint AS prior FROM storage.objects`)[0];
    if(Number(usage.bytes)-Number(usage.prior)+n>900000000)throw Error("FRT private storage capacity guard");
   });
  }
  const result=await db.begin(async tx=>{
   await tx.unsafe("SET LOCAL statement_timeout='35s'; SET LOCAL lock_timeout='15s'");
   const rows=await tx`SELECT frt_catalog.ingest(${op},${generation},${String(claims.run_id)},${Number(claims.run_attempt)},${tx.json(payload)}::jsonb) AS result`;
   return rows[0].result;
  });
  if(op==="begin"&&result.status==="staging"){
   await ensureBucket();
   const unused=await db`SELECT name FROM storage.objects WHERE bucket_id='frt-catalog-blobs' AND split_part(name,'/',1) NOT IN(SELECT generation FROM frt_catalog."FRT_generation") ORDER BY name LIMIT 500`;
   await deleteBlobs(unused.map((r:any)=>r.name));
  }
  return response(result);
 }catch(e){
  const err=e as {code?:string,message?:string};
  console.error("FRT_CATALOG_PUBLISH",err.code??"internal",String(err.message??"").slice(0,240));
  if(err.code==="P0001")return response({error:"publication_rejected",detail:String(err.message).slice(0,200)},409);
  return response({error:"publication_unavailable",code:err.code??"internal"},503);
 }
});
