// Shared seed validation for crawl preflight and SQL projection.
import fs from 'node:fs';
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
export function validatedFRTTriangles(points,regions,distance){
  if(!Array.isArray(points)||points.length!==regions.size)throw Error('Incomplete discovery point directory for current seed');
  for(const p of points){
    if(!Array.isArray(p)||!Number.isSafeInteger(p[0])||!Number.isFinite(p[1])||!Number.isFinite(p[2]))throw Error('Invalid FRT delivery point coordinates');
  }
  const triangles=buildFRTTriangles(points,regions,distance);
  if(!triangles.length)throw Error('FRT triangle mesh is empty');
  return triangles;
}
export function preflightFRTSeed(rootDir=root){
  const {config,regions}=loadFRTSeed(rootDir);
  if(!Array.isArray(config.discovery_points)||config.discovery_expected_points!==regions.size)throw Error('FRT bootstrap did not populate the complete discovery point directory');
  const points=config.discovery_points.map(p=>[Number(p.id),p.latitude,p.longitude]);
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
if(process.argv[1]&&path.resolve(process.argv[1])===fileURLToPath(import.meta.url))preflightFRTSeed();
