// One deterministic layout for the runner's actual measurement and the SB publisher.
export const blobTables=/^FRT_(dictionary|relational_frontend_index|uuid_chunks|shop_chunks|history_chunks)$/;
export const hex=b=>Array.from(b,x=>x.toString(16).padStart(2,"0")).join("");
export const sha=async b=>hex(new Uint8Array(await crypto.subtle.digest("SHA-256",b)));
export function objectPath(g,t,h){
 if(!/^\d{14}_[a-f0-9]{16}$/.test(g)||!blobTables.test(t)||!/^[a-f0-9]{64}$/.test(h))throw Error("Invalid internal blob identity");
 return g+"/"+t+"/"+h+".bin";
}
export function bytesFromHex(s){
 if(!/^\\x(?:[a-f0-9]{2})+$/i.test(s))throw Error("Invalid packed bytea");
 const b=new Uint8Array((s.length-2)/2);
 for(let i=0;i<b.length;i++)b[i]=parseInt(s.slice(2+i*2,4+i*2),16);
 return b;
}
export async function planBlobRows(g,table,rows){
 if(!blobTables.test(table))return null;
 const items=[];let total=0;
 for(const row of rows){
  if(typeof row.payload!=="string"||row.payload.length<16386)continue;
  const bytes=bytesFromHex(row.payload);items.push({row,bytes,offset:total});total+=bytes.length;
 }
 if(!items.length)return null;
 if(total>2500000)throw Error("Packed object exceeds bounded chunk size");
 const data=new Uint8Array(total);
 for(const x of items)data.set(x.bytes,x.offset);
 const hash=await sha(data),path=objectPath(g,table,hash);
 for(const x of items)x.row.payload="\\x"+hex(new TextEncoder().encode("FRTB1|"+path+"|"+x.offset+"|"+x.bytes.length));
 return {path,data,hash};
}
