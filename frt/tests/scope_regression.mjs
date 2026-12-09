import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {loadFRTSeed,validatedFRTTriangles,preflightFRTSeed} from '../sql-serving/seed_mesh.mjs';
import {resolveFRTScope,buildFRTTriangles,parseFRTRegions,findFRTTriangle} from '../sql-serving/scope.mjs';
const distance=(a,b,c,d)=>12742*Math.asin(Math.min(1,Math.sqrt(Math.sin((c-a)*Math.PI/360)**2+Math.cos(a*Math.PI/180)*Math.cos(c*Math.PI/180)*Math.sin((d-b)*Math.PI/360)**2)));
const points=[[10,25.023,121.5554],[11,25.023,121.5754],[12,25.045,121.5654],[13,25.15,121.5654]];
const regions=new Map(points.map(([id,lat,lon])=>[id,{region:id===13?'island':'main',lat,lon}]));
const triangles=buildFRTTriangles(points,regions,distance);
assert.deepEqual(triangles.map(t=>t.slice(0,3)),[[10,11,12]]);
const geos=new Map([[1,[1,25.033,121.5654,true]],[2,[2,25.15,121.5654,true]],[3,[3,25.15,121.5654,true]],[4,[4,25.15,121.5654,true]],[5,[5,25.15,121.5654,false]]]);
const m=new Map([[10,[1,2,2,2,3,4,5]],[11,[1,3,4,5]],[12,[1,4,5]],[13,[2,3,4]]]);
const loc={enabled:true,latitude:25.033,longitude:121.5654,radiusKm:5};
assert.deepEqual([...resolveFRTScope(geos,points,m,loc,distance,triangles).ids],[1,4]);
assert.deepEqual([...resolveFRTScope(geos,points,m,{...loc,radiusKm:.1},distance,triangles).ids],[1,4]);
assert.deepEqual([...resolveFRTScope(geos,points,m,{...loc,latitude:25.055},distance,triangles).ids],[1]);
assert.deepEqual(findFRTTriangle(triangles,25.023,121.5554).slice(0,3),[10,11,12]);
assert.deepEqual([...resolveFRTScope(geos,points,new Map([[10,[4]],[11,[4]],[12,[]]]),loc,distance,triangles).ids],[1]);
assert.throws(()=>resolveFRTScope(geos,points,m,{...loc,radiusKm:6},distance,triangles));
const {config,regions:seeds}=loadFRTSeed();
const actual=[...seeds].map(([id,p])=>[id,p.lat,p.lon]);
const real=validatedFRTTriangles(actual,seeds,distance);
assert.throws(()=>validatedFRTTriangles(actual.slice(1),seeds,distance),/Incomplete/);
assert.throws(()=>validatedFRTTriangles([[actual[0][0],NaN,actual[0][2]],...actual.slice(1)],seeds,distance),/Invalid/);
assert.throws(()=>validatedFRTTriangles([actual[1],...actual.slice(1)],seeds,distance),/duplicate/);
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'frt-seed-'));
try{
  fs.writeFileSync(path.join(tmp,'config.json'),JSON.stringify({}));
  assert.throws(()=>loadFRTSeed(tmp),/scan_points_csv/);
  fs.writeFileSync(path.join(tmp,'config.json'),JSON.stringify({scan_points_csv:'data/seeds/missing.csv'}));
  assert.throws(()=>loadFRTSeed(tmp),/Missing FRT scan point CSV/);
}finally{fs.rmSync(tmp,{recursive:true,force:true});}
if(config.discovery_points)assert.deepEqual(preflightFRTSeed(),real);
assert(real.length>0);
assert.deepEqual(real,buildFRTTriangles([...actual].reverse(),seeds,distance));
assert(real.every(t=>new Set(t.slice(0,3).map(id=>seeds.get(id).region)).size===1));
assert(real.every(t=>[[0,1],[1,2],[2,0]].every(([i,j])=>distance(t[3+2*i],t[4+2*i],t[3+2*j],t[4+2*j])<=6)));
for(const t of real){
  const a=(t[3]+t[5]+t[7])/3,b=(t[4]+t[6]+t[8])/3;
  assert.deepEqual(findFRTTriangle(real,a,b)?.slice(0,3),t.slice(0,3));
}
console.log('FRT triangle scope regression PASS',real.length);
