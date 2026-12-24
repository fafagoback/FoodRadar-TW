// Isolated metadata-only adapter. No product rows cross this process boundary.
// Run project.mjs unchanged on the Python side and compare every result on the Rust side.
import fs from "node:fs";
import {createHash} from "node:crypto";
import path from "node:path";
import {fileURLToPath, pathToFileURL} from "node:url";
const repo = fileURLToPath(new URL("../../", import.meta.url));
const serving = path.join(repo, "frt/sql-serving");
const pinned = fs.readFileSync(path.join(serving,"project.mjs"),"utf8");
// Fail closed if the production projection changes; updating this is a reviewed port.
if (createHash("sha256").update(pinned).digest("hex") !== "7926f287918df5e6feb2ffc3547a3c6c18a009a2bde45587929841bd0cd4c78d") throw Error("project.mjs changed; re-audit isolated bridge");
const {v10Primitives:P} = await import(pathToFileURL(path.join(serving,"reader-core/web/sqlite-catalog.js")));
const {loadFRTSeed,deliveryProjection} = await import(pathToFileURL(path.join(serving,"seed_mesh.mjs")));
const {regions} = loadFRTSeed();
const {meta, times, points:raw} = JSON.parse(fs.readFileSync(process.argv[2],"utf8"));
const collator=new Intl.Collator("zh-TW-u-co-stroke",{numeric:true,sensitivity:"base"});
function ranks(values){
  const sorted=[...new Set(["",...values.map(v=>String(v??""))])].sort(collator.compare);
  const map=new Map();let rank=0,prev=null;
  for(const v of sorted){if(prev!==null&&collator.compare(prev,v)!==0)rank++;map.set(v,rank);prev=v;}
  if(map.get("")!==0)throw Error("Missing text rank contract");
  return map;
}
if (!pinned.includes(ranks.toString()) || !pinned.includes('search_norm:P.norm([m.name,m.locality,h[4]].join(" "))')) throw Error("rank/norm contract changed");
const storeRanks=ranks(meta.map(x=>x[0]));
const stores=meta.map(([name,locality,address])=>[storeRanks.get(String(name??"")),P.norm([name,locality,address].join(" "))]);
const geos=new Map(meta.map((x,i)=>[i+1,[i+1,x[3],x[4]]]));
function leb(deltas){const out=[];for(let i of deltas){while(i>=128){out.push((i%128)|128);i=Math.floor(i/128);}out.push(i);}return Uint8Array.from(out);}
const blocks=new Map(), directory=[];
for(let i=0;i<raw.length;i++){const [pid,lat,lon,ids]=raw[i],k='delivery:'+String(Math.floor(i/16)).padStart(6,'0');if(!blocks.has(k))blocks.set(k,[]);blocks.get(k).push([pid,ids.length,leb(ids.map((v,k)=>v-(k?ids[k-1]:0)))]);directory.push([pid,lat,lon,k]);}
const {points,memberships,triangles} = deliveryProjection(directory,regions,k=>blocks.get(k),P.leb128Decode,geos,P.distance);
const projected={stores,times:times.map(t=>{const v=P.observedTime(t);return Number.isFinite(v)?v:null;}),points:points.map(([id,lat,lon])=>[id,lat,lon,memberships.get(id)]),triangles};
fs.writeFileSync(process.argv[3],JSON.stringify(projected));
