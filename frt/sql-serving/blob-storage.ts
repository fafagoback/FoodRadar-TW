// Private SB object storage for immutable compressed serving blocks.
// SQL retains the typed searchable arrays, indexes, and exact block references.
// No browser credentials/URLs and no external storage provider.
const bucket="frt-catalog-blobs";
const magic="FRTB1|";
const validTable=/^FRT_(dictionary|relational_frontend_index|uuid_chunks|shop_chunks|history_chunks)$/;
const validGen=/^\d{14}_[a-f0-9]{16}$/;
const hex=(b:Uint8Array)=>Array.from(b,x=>x.toString(16).padStart(2,"0")).join("");
const sha=async(b:Uint8Array)=>hex(new Uint8Array(await crypto.subtle.digest("SHA-256",b)));
function credentials(){
 const url=Deno.env.get("SUPABASE_URL");
 const legacy=Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
 const modern=JSON.parse(Deno.env.get("SUPABASE_SECRET_KEYS")||"{}").default;
 const key=modern||legacy;if(!url||!key)throw Error("FRT Storage credentials unavailable");
 return {base:url.replace(/\/$/,"")+"/storage/v1",headers:{"apikey":key,...(modern?{}:{"Authorization":"Bearer "+key})}};
}
async function storage(path:string,method="GET",body?:BodyInit,type?:string){
 const c=credentials();
 return fetch(c.base+path,{method,body,headers:{...c.headers,...(type?{"Content-Type":type}:{}),...(method==="POST"&&type==="application/octet-stream"?{"x-upsert":"true"}:{})},signal:AbortSignal.timeout(20000)});
}
async function check(r:Response,label:string){if(!r.ok)throw Error("FRT Storage "+label+" HTTP "+r.status);return r;}
export async function ensureBucket(){
 const path="/bucket/"+bucket;
 let r=await storage(path);
 if(r.status===404||r.status===400){
  await check(await storage("/bucket","POST",JSON.stringify({id:bucket,name:bucket,public:false,file_size_limit:2500000,allowed_mime_types:["application/octet-stream"]}),"application/json"),"create bucket");
  r=await storage(path);
 }
 const b=await (await check(r,"read bucket")).json();
 if(b.public!==false)throw Error("FRT bucket must remain private");
}
function objectPath(g:string,t:string,h:string){
 if(!validGen.test(g)||!validTable.test(t)||!/^[a-f0-9]{64}$/.test(h))throw Error("Invalid internal blob identity");
 return g+"/"+t+"/"+h+".bin";
}
function bytesFromHex(s:string){
 if(!/^\\x(?:[a-f0-9]{2})+$/i.test(s))throw Error("Invalid packed bytea");
 const b=new Uint8Array((s.length-2)/2);
 for(let i=0;i<b.length;i++)b[i]=parseInt(s.slice(2+i*2,4+i*2),16);
 return b;
}
export async function externalizeRows(g:string,p:any,budget:(path:string,n:number)=>Promise<void>){
 if(!validTable.test(p.table))return;
 const items:{row:any,bytes:Uint8Array,offset:number}[]=[];
 let total=0;
 for(const row of p.rows){
  if(typeof row.payload!=="string"||row.payload.length<16386)continue;
  const bytes=bytesFromHex(row.payload);items.push({row,bytes,offset:total});total+=bytes.length;
 }
 if(!items.length)return;
 if(total>2500000)throw Error("Packed object exceeds bounded chunk size");
 const data=new Uint8Array(total);
 for(const x of items)data.set(x.bytes,x.offset);
 const hash=await sha(data),path=objectPath(g,p.table,hash);
 await budget(path,total);
 await check(await storage("/object/"+bucket+"/"+path,"POST",data,"application/octet-stream"),"upload");
 // A chunk is acknowledged only when the actual object can be read back and hashed.
 const received=new Uint8Array(await (await check(await storage("/object/authenticated/"+bucket+"/"+path),"verify upload")).arrayBuffer());
 if(received.length!==total||await sha(received)!==hash)throw Error("FRT blob write verification mismatch");
 for(const x of items){
  const marker=magic+path+"|"+x.offset+"|"+x.bytes.length;
  x.row.payload="\\x"+hex(new TextEncoder().encode(marker));
 }
}
export async function restorePayload(bytes:Uint8Array,g:string,cache:Map<string,Promise<Uint8Array>>){
 if(bytes.length<6||bytes[0]!==70||bytes[1]!==82||bytes[2]!==84||bytes[3]!==66||bytes[4]!==49||bytes[5]!==124)return bytes;
 const parts=new TextDecoder().decode(bytes).split("|");
 if(parts.length!==4||parts[0]!=="FRTB1")throw Error("Invalid blob reference");
 const [gen,table,file]=parts[1].split("/");
 const hash=file?.slice(0,-4),path=objectPath(gen,table,hash);
 if(gen!==g||path!==parts[1])throw Error("Cross-generation blob reference");
 const offset=Number(parts[2]),size=Number(parts[3]);
 if(!Number.isSafeInteger(offset)||!Number.isSafeInteger(size)||offset<0||size<8192||offset+size>2500000)throw Error("Invalid blob slice");
 if(!cache.has(path))cache.set(path,(async()=>{
  const r=await check(await storage("/object/authenticated/"+bucket+"/"+path),"download");
  const b=new Uint8Array(await r.arrayBuffer());
  if(b.length>2500000||await sha(b)!==hash)throw Error("FRT blob content mismatch");
  return b;
 })());
 const b=await cache.get(path)!;
 if(offset+size>b.length)throw Error("FRT blob slice out of bounds");
 return b.subarray(offset,offset+size);
}
export async function deleteBlobs(paths:string[]){
 if(!paths.length)return;
 for(const path of paths){const [g,t,f]=path.split("/");if(path!==objectPath(g,t,f?.slice(0,-4)))throw Error("Unsafe object deletion");}
 await check(await storage("/object/"+bucket,"DELETE",JSON.stringify({prefixes:paths}),"application/json"),"remove retired objects");
}
export async function verifyStorage(){
 await ensureBucket();
 const gen="20990101000000_0000000000000000";
 const data=new Uint8Array(16384);for(let i=0;i<data.length;i++)data[i]=(i*31+(i>>8))%256;
 const hash=await sha(data),path=objectPath(gen,"FRT_shop_chunks",hash);
 const payload={table:"FRT_shop_chunks",rows:[{payload:"\\x"+hex(data)}]};
 try{
  await externalizeRows(gen,payload,async()=>{});
  const actual=await restorePayload(bytesFromHex(payload.rows[0].payload),gen,new Map());
  if(actual.length!==data.length||await sha(actual)!==hash)throw Error("Storage probe parity mismatch");
  return {status:"verified",bytes:actual.length,sha256:hash};
 }finally{await deleteBlobs([path]);}
}
