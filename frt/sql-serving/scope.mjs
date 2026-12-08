// FRT: geographic distance OR evidence from three distinct nearby exploration points.
export function resolveFRTScope(geos,points,observedByPoint,location,distance){
  const a=Number(location?.latitude),b=Number(location?.longitude),r=Number(location?.radiusKm);
  const valid=v=>v!=null&&v!==''&&Number.isFinite(Number(v));
  if(!location?.enabled||!valid(location.latitude)||!valid(location.longitude)||!Number.isFinite(r)||r<0.1||r>5||Math.abs(a)>90||Math.abs(b)>180)throw Error('Valid existing 0.1–5 km search radius is required');
  const nearby=new Set(),observed=new Set(),wanted=[],votes=new Map(),seen=new Set();
  for(const g of geos.values())if(g[3]&&valid(g[1])&&valid(g[2])&&distance(a,b,Number(g[1]),Number(g[2]))<=r)nearby.add(g[0]);
  for(const point of points){
    if(seen.has(point[0])||distance(a,b,point[1],point[2])>r)continue;
    seen.add(point[0]);wanted.push(point);
    for(const id of new Set(observedByPoint.get(point[0])||[])){
      if(geos.get(id)?.[3]&&!nearby.has(id))votes.set(id,(votes.get(id)||0)+1);
    }
  }
  for(const [id,n] of votes)if(n>=3)observed.add(id);
  return {nearby,observed,ids:new Set([...nearby,...observed]),wanted};
}
