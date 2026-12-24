// Public Address static index; lazy load, no paid API or SB.
let dataPromise;
const cache=new Map();
const norm=s=>String(s).normalize('NFKC').replace(/\s+/gu,'').replaceAll('台','臺');
function makeSignal(signal,ms=15000){const t=AbortSignal.timeout(ms);if(!signal)return t;return typeof AbortSignal.any==='function'?AbortSignal.any([signal,t]):signal}
async function bytes(url,signal){const r=await fetch(url,{cache:'default',signal:makeSignal(signal)});if(!r.ok)throw Error('HTTP '+r.status);return r.arrayBuffer()}
async function json(url,signal){return JSON.parse(new TextDecoder().decode(await bytes(url,signal)))}
async function load(signal){if(!dataPromise)dataPromise=(async()=>{
 let last;for(const base of ['https://discount.monsterport.com/address-data/']){
 try{
 const meta=await json(base+'data/manifest.json',signal);
 const v='?v='+encodeURIComponent(meta.revision);
 const [engine,admin]=await Promise.all([import(base+'engine.mjs'+v),json(base+'data/admin.json'+v,signal)]);
 if(!meta.total||!meta.revision||!Array.isArray(meta.buckets)||!admin.roads)throw Error('地址索引不完整');
 meta.admin=admin;
 if(meta.quality_flags_sha256){const q=await json(base+'data/quality-review.json?v='+encodeURIComponent(meta.quality_flags_sha256),signal);if(q.generated_at!==meta.generated_at||q.points?.length!==meta.coordinate_review_count)throw Error('品質旗標不一致');meta.reviewPoints=new Set(q.points.map(([lat,lon])=>engine.coordinateKey(lat,lon)))}
 const roads=new Set();for(const index of [admin.roads,admin.doorplate_roads||{}])for(const [road,prefixes] of Object.entries(index))for(const prefix of prefixes)roads.add(prefix+(admin.road_spellings?.[road]?.[prefix]||road));
 const roadList=[...roads].map(address=>({address,key:norm(address)}));
 return {base,engine,meta,roadList};
 }catch(e){if(e?.name==='AbortError')throw e;last=e}
 }throw last||Error('地址資料不可用');
 })().catch(e=>{dataPromise=null;throw e});return dataPromise}
async function shard(d,key,signal){if(!d.meta.buckets.includes(key))return [];const id=d.base+d.meta.revision+'/'+key;if(!cache.has(id)){const p=(async()=>{const b=await bytes(d.base+'data/'+d.meta.revision+'/'+key+'.json.gz',signal);const h=new Uint8Array(b);if(h[0]===31&&h[1]===139)return new Response(new Blob([b]).stream().pipeThrough(new DecompressionStream('gzip'))).json();return JSON.parse(new TextDecoder().decode(b))})();cache.set(id,p);if(cache.size>20)cache.delete(cache.keys().next().value)}try{return await cache.get(id)}catch(e){cache.delete(id);throw e}}

export function valid(p){return Number.isFinite(p?.latitude)&&Number.isFinite(p?.longitude)&&p.latitude>=20&&p.latitude<=27&&p.longitude>=117&&p.longitude<=123}
export async function suggest(raw){const q=norm(raw);if(q.length<2||/\d+號(?:之\d+)?(?:\d+樓)?$/.test(q))return [];const d=await load(),t=q.replace(/\d+(?:之\d+)?$/,'');if(t.length<2)return [];return d.roadList.filter(r=>r.key.includes(t)).sort((a,b)=>Number(b.key.startsWith(t))-Number(a.key.startsWith(t))||a.key.length-b.key.length||a.address.localeCompare(b.address,'zh-TW')).slice(0,8)}
export async function lookup(raw,opts={}){
 const d=await load(opts.signal),p=d.engine.prepare(raw,d.meta),keys=d.engine.queryBuckets(p,d.meta);
 const rows=new Map(await Promise.all(keys.map(async k=>[k,await shard(d,k,opts.signal)])));
 const result=d.engine.reviewCoordinate(d.engine.matchWithAliases(p,k=>rows.get(k)||[],d.meta),d.meta.reviewPoints);
 const mapped={...result,candidates:(result.candidates||[]).map(c=>d.engine.reviewCoordinate(c,d.meta.reviewPoints)).filter(c=>c.status!=='coordinate_review'&&valid(c))};
 if((['matched','inferred'].includes(mapped.status)&&valid(mapped))||mapped.candidates.length||p.adminConflict)return mapped;
 const canFallback=['not_found','normalized_only','data_unavailable'].includes(mapped.status)||(mapped.status==='invalid'&&p.textStructure?.kind==='missing_door');
 if(!canFallback)return mapped;
 try{
  const {convertByAction}=await import(d.base+'fallback-batch.mjs?v='+encodeURIComponent(d.meta.revision));
  const fb=await convertByAction(raw,{baseUrl:d.base,onStatus:opts.onFallback,signal:opts.signal});
  if(fb.status==='matched'&&valid(fb))return fb;
  return {...mapped,warning:fb.warning||mapped.warning};
 }catch(e){
  if(e.name==='AbortError')throw e;
  return {...mapped,fallbackError:e.message||'雲端轉換暫時無法使用'};
 }
}
