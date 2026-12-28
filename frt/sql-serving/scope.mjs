// FRT triangle mesh: actual point lists, no inferred delivery radius.
export function parseFRTRegions(csv){
  const rows=csv.trim().split(/\r?\n/);if(rows.shift()!=='id,latitude,longitude,radius_km,is_on_land,county,region,twd97_x,twd97_y')throw Error('Unexpected FRT seed columns');
  const regions=new Map();
  for(const row of rows){const [id,lat,lon,,,county,region]=row.split(',');const k=Number(id);if(!Number.isSafeInteger(k)||!region||regions.has(k)||!Number.isFinite(Number(lat))||!Number.isFinite(Number(lon)))throw Error('Invalid FRT seed point');regions.set(k,{region:region==='其他近岸島嶼'?region+':'+county:region,lat:Number(lat),lon:Number(lon)});}
  return regions;
}

export function buildFRTTriangles(points,regions,distance){
  // Region-local Delaunay mesh. 3.5 km is an edge-quality limit, not a delivery radius.
  const groups=new Map(),seen=new Set(),triangles=[],scale=Math.cos(23.5*Math.PI/180);
  for(const p of points){const [id,lat,lon]=p,seed=regions.get(id);
    if(seen.has(id)||!seed||Math.abs(seed.lat-lat)>1e-6||Math.abs(seed.lon-lon)>1e-6)throw Error('Unknown/duplicate FRT delivery point '+id);
    seen.add(id);if(!groups.has(seed.region))groups.set(seed.region,[]);groups.get(seed.region).push({id,lat,lon,x:lon*scale,y:lat});}
  for(const group of groups.values()){
    const ps=group.sort((a,b)=>a.id-b.id),n=ps.length;if(n<3)continue;
    if(new Set(ps.map(p=>p.x+','+p.y)).size!==n)throw Error('Duplicate FRT delivery coordinates');
    const minx=Math.min(...ps.map(p=>p.x)),maxx=Math.max(...ps.map(p=>p.x)),miny=Math.min(...ps.map(p=>p.y)),maxy=Math.max(...ps.map(p=>p.y));
    const d=Math.max(maxx-minx,maxy-miny),cx=(minx+maxx)/2,cy=(miny+maxy)/2;if(!d)continue;
    ps.push({x:cx-30*d,y:cy-20*d},{x:cx+30*d,y:cy-20*d},{x:cx,y:cy+30*d});
    function tri(a,b,c){const A=ps[a],B=ps[b],C=ps[c],bx=B.x-A.x,by=B.y-A.y,dx=C.x-A.x,dy=C.y-A.y,det=2*(bx*dy-by*dx);if(Math.abs(det)<1e-14)return null;const b2=bx*bx+by*by,d2=dx*dx+dy*dy,ux=(dy*b2-by*d2)/det,uy=(bx*d2-dx*b2)/det;return {a,b,c,x:A.x+ux,y:A.y+uy,r2:ux*ux+uy*uy};}
    let ts=[tri(n,n+1,n+2)];
    for(let i=0;i<n;i++){const q=ps[i],edges=new Map(),keep=[];for(const t of ts){
      if((q.x-t.x)**2+(q.y-t.y)**2<=t.r2+1e-12){for(const [a,b] of [[t.a,t.b],[t.b,t.c],[t.c,t.a]]){const k=Math.min(a,b)+':'+Math.max(a,b);if(edges.has(k))edges.delete(k);else edges.set(k,[a,b]);}}
      else keep.push(t);
    }for(const [a,b] of edges.values()){const t=tri(a,b,i);if(t)keep.push(t);}ts=keep;}
    for(const t of ts){if(t.a>=n||t.b>=n||t.c>=n)continue;const a=[ps[t.a],ps[t.b],ps[t.c]].sort((x,y)=>x.id-y.id);
      if([[0,1],[1,2],[2,0]].some(([i,j])=>distance(a[i].lat,a[i].lon,a[j].lat,a[j].lon)>3.5))continue;
      const z=(a[1].lon-a[0].lon)*(a[2].lat-a[0].lat)-(a[1].lat-a[0].lat)*(a[2].lon-a[0].lon);if(Math.abs(z)<1e-10)continue;
      triangles.push([...a.map(p=>p.id),...a.flatMap(p=>[p.lat,p.lon])]);}
  }
  return triangles.sort((a,b)=>a[0]-b[0]||a[1]-b[1]||a[2]-b[2]);
}

export function findFRTTriangle(triangles,a,b){
  // Same signed-area test and boundary tolerance as search_scope(). Sorted IDs break ties.
  const cross=(x,y,u,v)=>(v-y)*(a-x)-(u-x)*(b-y),eps=1e-10;
  for(const t of triangles){const [,,,x,y,u,v,w,z]=t;if(a<Math.min(x,u,w)-eps||a>Math.max(x,u,w)+eps||b<Math.min(y,v,z)-eps||b>Math.max(y,v,z)+eps)continue;
    const c=[cross(x,y,u,v),cross(u,v,w,z),cross(w,z,x,y)];
    if(c.every(v=>v>=-eps)||c.every(v=>v<=eps))return t;
  }return null;
}

export function resolveFRTScope(geos,points,observedByPoint,location,distance,triangles){
  const a=Number(location?.latitude),b=Number(location?.longitude),r=Number(location?.radiusKm);
  const valid=v=>v!=null&&v!==''&&Number.isFinite(Number(v));
  if(!location?.enabled||!valid(location.latitude)||!valid(location.longitude)||!Number.isFinite(r)||r<0.1||r>5||Math.abs(a)>90||Math.abs(b)>180)throw Error('Valid existing 0.1–5 km search radius is required');
  const nearby=new Set(),observed=new Set(),wanted=[];
  for(const g of geos.values())if(g[3]&&valid(g[1])&&valid(g[2])&&distance(a,b,Number(g[1]),Number(g[2]))<=r)nearby.add(g[0]);
  const t=findFRTTriangle(triangles,a,b);
  if(t){const ids=t.slice(0,3),byId=new Map(points.map(p=>[p[0],p]));for(const id of ids){const p=byId.get(id);if(!p)throw Error('Triangle vertex missing');wanted.push(p);}
    const lists=ids.map(id=>new Set(observedByPoint.get(id)||[]));
    for(const id of lists[0])if(lists[1].has(id)&&lists[2].has(id)&&geos.get(id)?.[3]&&!nearby.has(id))observed.add(id);
  }
  return {nearby,observed,ids:new Set([...nearby,...observed]),wanted};
}
