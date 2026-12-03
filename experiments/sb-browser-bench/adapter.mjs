import {createV10Catalog} from './catalog-v10-engine.js';
const base='http://127.0.0.1:3000/rpc/';
export async function rpc(name,args,stats){
  const t=performance.now();
  const res=await fetch(base+name,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(args),signal:AbortSignal.timeout(90000)});
  const txt=await res.text();
  if(stats){stats.calls++;stats.bytes+=new TextEncoder().encode(txt).length;stats.http_ms+=performance.now()-t;}
  if(!res.ok)throw Error(name+' '+res.status+': '+txt.slice(0,500));
  return JSON.parse(txt);
}
export function packedAdapter(meta,stats){
  return {meta,scope:loc=>rpc('scope',{a:Number(loc.latitude),b:Number(loc.longitude),r:Number(loc.radiusKm)},stats),query:async q=>{
    const rows=await rpc('read_catalog',{q},stats);
    for(const row of rows)for(const k of ['payload','uuid']){
      const v=row[k];
      if(typeof v==='string'&&v.startsWith('\\x')){
        const bytes=new Uint8Array((v.length-2)/2);
        for(let i=0;i<bytes.length;i++)bytes[i]=parseInt(v.slice(2+i*2,4+i*2),16);
        row[k]=bytes;
      }
    }
    return rows;
  }};
}
export const packedCatalog=(meta,stats)=>createV10Catalog(packedAdapter(meta,stats));
