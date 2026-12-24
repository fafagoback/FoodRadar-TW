// Shared seed validation for crawl preflight and SQL projection.
import fs from 'node:fs';
import {createHash} from 'node:crypto';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {parseFRTRegions,buildFRTTriangles} from './scope.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
export function loadFRTSeed(rootDir=root){
  const config=JSON.parse(fs.readFileSync(path.join(rootDir,'config.json'),'utf8'));
  const seed=config.scan_points_csv;
  if(typeof seed!=='string'||!seed.trim()||path.isAbsolute(seed))throw Error('Missing or invalid FRT scan_points_csv in runtime config');
  const file=path.resolve(rootDir,seed);
  if(!file.startsWith(path.resolve(rootDir,'data/seeds')+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile())throw Error('Missing FRT scan point CSV: '+seed);
  const regions=parseFRTRegions(fs.readFileSync(file,'utf8'));
  if(!regions.size)throw Error('Empty FRT scan point CSV');
  if(config.discovery_expected_points!==undefined&&regions.size!==config.discovery_expected_points)throw Error('FRT scan point count mismatch: '+regions.size+' vs '+config.discovery_expected_points);
  return {config,regions};
}
export function normalizeFRTPointId(value){
  const n=typeof value==='string'&&/^[1-9][0-9]*$/.test(value)?Number(value):value;
  if(!Number.isSafeInteger(n)||n<=0||n>2147483647)throw Error('Invalid FRT delivery point ID: '+JSON.stringify(value)+' ('+typeof value+')');
  return n;
}
export function normalizeFRTPoints(points,regions){
  if(!Array.isArray(points)||points.length!==regions.size)throw Error('Incomplete discovery point directory');
  const seen=new Set();
  return points.map(p=>{
    if(!Array.isArray(p)||p.length<3)throw Error('Invalid FRT delivery point row');
    const id=normalizeFRTPointId(p[0]),lat=p[1],lon=p[2],seed=regions.get(id);
    if(!Number.isFinite(lat)||!Number.isFinite(lon)||Math.abs(lat)>90||Math.abs(lon)>180)throw Error('Invalid FRT delivery point coordinates: '+JSON.stringify(p.slice(0,3)));
    if(seen.has(id)||!seed||Math.abs(seed.lat-lat)>1e-6||Math.abs(seed.lon-lon)>1e-6)throw Error('Unknown/duplicate/mismatched FRT delivery point: '+JSON.stringify(p.slice(0,3)));
    seen.add(id);return [id,lat,lon,...p.slice(3)];
  });
}
export function validatedFRTTriangles(points,regions,distance){
  const triangles=buildFRTTriangles(normalizeFRTPoints(points,regions),regions,distance);
  if(!triangles.length)throw Error('FRT triangle mesh is empty');
  return triangles;
}
export function deliveryProjection(points,regions,readBlock,decodeDeltas,geos,distance){
  const normalized=normalizeFRTPoints(points,regions),expected=new Map(),memberships=new Map();
  for(const [id,,,key] of normalized){
    if(typeof key!=='string'||!key)throw Error('Missing delivery membership block for point '+id);
    if(!expected.has(key))expected.set(key,new Set());expected.get(key).add(id);
  }
  for(const [key,wanted] of expected){
    const rows=readBlock(key);if(!Array.isArray(rows))throw Error('Invalid delivery membership block '+key);
    for(const row of rows){
      if(!Array.isArray(row)||row.length!==3)throw Error('Invalid delivery membership row '+key);
      const [raw,n,bytes]=row,id=normalizeFRTPointId(raw);
      if(!wanted.delete(id)||memberships.has(id)||!Number.isSafeInteger(n)||n<0||!ArrayBuffer.isView(bytes))throw Error('Invalid/duplicate delivery membership '+key+' point '+id);
      const deltas=decodeDeltas(new Uint8Array(bytes.buffer,bytes.byteOffset,bytes.byteLength),n);
      if(deltas.length!==n)throw Error('Delivery membership count mismatch '+id);
      let prev=0;const ids=Array.from(deltas,v=>{if(!Number.isSafeInteger(v)||v<=0)throw Error('Invalid store delta at point '+id);prev+=v;if(!geos.has(prev))throw Error('Unknown delivery store '+prev+' at point '+id);return prev;});
      memberships.set(id,ids);
    }
    if(wanted.size)throw Error('Missing delivery memberships in '+key+': '+[...wanted].slice(0,5));
  }
  return {points:normalized,memberships,triangles:validatedFRTTriangles(normalized,regions,distance)};
}
export function preflightFRTSeed(rootDir=root,actualPoints=null){
  const {config,regions}=loadFRTSeed(rootDir);
  if(config.discovery_expected_points!==regions.size||regions.size!==1694)throw Error('FRT seed point count mismatch');
  const canonical=[...regions].map(([id,p])=>[id,p.lat,p.lon]);
  if(canonical.some(([id],i)=>id!==100001+i))throw Error('FRT seed ID mismatch');
  const digest=createHash('sha256').update(canonical.map(([,lat,lon])=>lat.toFixed(8)+','+lon.toFixed(8)+'\n').join(''),'ascii').digest('hex');
  if(digest!=='b2f6fadb420dc25982b8c95b2ce4d6cd43c4028173719b5797bbf728c588158c')throw Error('FRT seed coordinate digest mismatch');
  const points=actualPoints??canonical;
  // Same great-circle formula as the pinned FR reader.
  const distance=(a,b,c,d)=>{
    if(![a,b,c,d].every(Number.isFinite))return Infinity;
    const r=Math.PI/180,lat=(c-a)*r,lon=(d-b)*r;
    return 12742*Math.asin(Math.min(1,Math.sqrt(Math.sin(lat/2)**2+Math.cos(a*r)*Math.cos(c*r)*Math.sin(lon/2)**2)));
  };
  const triangles=validatedFRTTriangles(points,regions,distance);
  console.log('FRT_SEED_PREFLIGHT_OK',JSON.stringify({points:regions.size,triangles:triangles.length}));
  return triangles;
}
if(process.argv[1]&&path.resolve(process.argv[1])===fileURLToPath(import.meta.url)){
  if(process.argv[2]==='--roster-stdin')preflightFRTSeed(root,JSON.parse(fs.readFileSync(0,'utf8')));
  else preflightFRTSeed();
}
