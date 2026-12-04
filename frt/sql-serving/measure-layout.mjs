// Materialize the actual byte-identical SQL rows and private Storage objects locally.
import fs from "node:fs";
import path from "node:path";
import {planBlobRows,sha} from "./blob-layout.mjs";
const [spool,out,g]=process.argv.slice(2);
if(!spool||!out||!/^\d{14}_[a-f0-9]{16}$/.test(g))throw Error("invalid measurement input");
fs.mkdirSync(out,{recursive:true});
const objects=new Map(),perTable={};
for(const table of fs.readdirSync(spool).sort()){
 if(!/^FRT_[a-z_]+$/.test(table))throw Error("invalid table folder");
 const dest=path.join(out,"rows",table);fs.mkdirSync(dest,{recursive:true});
 let n=0;
 for(const file of fs.readdirSync(path.join(spool,table)).sort()){
  if(!/^\d+\.json$/.test(file))throw Error("invalid chunk file");
  const rows=JSON.parse(fs.readFileSync(path.join(spool,table,file),"utf8"));
  const obj=await planBlobRows(g,table,rows);
  if(obj){
   const target=path.join(out,"objects",obj.path);
   fs.mkdirSync(path.dirname(target),{recursive:true});
   if(!objects.has(obj.path)){fs.writeFileSync(target,obj.data);objects.set(obj.path,fs.statSync(target).size);n+=fs.statSync(target).size;}
   const actual=fs.readFileSync(target);
   if(actual.length!==obj.data.length||await sha(actual)!==obj.hash)throw Error("local object byte verification failed");
  }
  fs.writeFileSync(path.join(dest,file),JSON.stringify(rows));
 }
 perTable[table]=n;
}
fs.writeFileSync(path.join(out,"storage.json"),JSON.stringify({bytes:[...objects.values()].reduce((a,b)=>a+b,0),objects:objects.size,per_table:perTable}));
