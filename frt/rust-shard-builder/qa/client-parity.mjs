// node qa/client-parity.mjs <python-public-root> <rust-public-root> [--allow-sparse-fixture]
// This gate serves files, including their gzip bytes, over loopback. It never fetches live data.
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { readFile, readdir, realpath } from "node:fs/promises";
import { join } from "node:path";
import { gunzipSync } from "node:zlib";
const [left, right, opt, ...rest] = process.argv.slice(2);
if (!left || !right || rest.length || (opt && opt !== "--allow-sparse-fixture")) {
  throw Error("usage: node qa/client-parity.mjs PYTHON_PUBLIC_DIR RUST_PUBLIC_DIR [--allow-sparse-fixture]");
}
const roots = await Promise.all([left, right].map(x => realpath(x)));
const same = roots[0] === roots[1];
const names = ["python", "candidate"];
const fetched = [new Set(), new Set()], badRequests = [];
const server = createServer(async (req, res) => {
  const route = new URL(req.url, "http://127.0.0.1").pathname;
  const match = /^\/(python|candidate)\/(data\/[a-zA-Z0-9_.\/-]+)$/.exec(route);
  if (!match || match[2].split("/").some(p => p === "." || p === "..")) {
    badRequests.push(route); res.writeHead(400).end(); return;
  }
  const side = names.indexOf(match[1]);
  try {
    const buffer = await readFile(join(roots[side],match[2]));
    fetched[side].add(match[2]); res.writeHead(200).end(buffer);
  } catch {
    badRequests.push(route); res.writeHead(404).end();
  }
});
await new Promise((resolve,reject) => { server.once("error",reject); server.listen(0,"127.0.0.1",resolve); });
const allowed = "http://127.0.0.1:"+server.address().port;
const nativeFetch = globalThis.fetch;
globalThis.fetch = (input, init) => {
  const url = new URL(typeof input === "string" || input instanceof URL ? input : input.url);
  if (url.origin !== allowed) throw Error("non-loopback fetch rejected: "+url.origin);
  return nativeFetch(input,init);
};
const code = await readFile(new URL("../../../web/frt-static-client.js",import.meta.url),"utf8");
// Public journeys below use original function bodies. The test-only exports additionally expose
// preparsed manifest & block decoding, since public card construction swallows block errors.
// Labelled imports create independent per-catalog module/LRU instances; no source file is patched.
const modules = await Promise.all(names.map(n => import("data:text/javascript;base64,"+
  Buffer.from(code+"\nexport {getManifest,fetchGzBytes,decodeLinkBlock,lookupBlockLink,findContainingTriangle};\n//# sourceURL=frt-client-"+n+".mjs").toString("base64"))));
const origin = i => allowed+"/"+names[i]+"/";
const use = async (i, fn) => { globalThis.window={FRT_DATA_BASE:origin(i)}; return await fn(modules[i]); };
const both = async (fn,msg) => {
  const a=await use(0,fn), b=await use(1,fn); assert.deepStrictEqual(b,a,msg); return a;
};
const stats = {mode:same?"golden-self-test":"two-catalog-comparison",cells_read_for_plan:0,
  links:0,link_blocks:0,triangle_centroids:0,scope_probes:0,remote_stores_observed:0,
  search_response_pages:0,search_product_ids:0,store_details:0,product_details:0,quick_view_cards:0,
  nonempty_history_products:0,history_events:0,history_buckets:0};
const groups = new Set(), allResults = new Set(), rowsBySid = new Map();
const loc = (a,b,r=0.2) => ({enabled:true,latitude:a,longitude:b,radiusKm:r});
const pointKey = p => [p.latitude,p.longitude,p.radiusKm].join(":");
try {
  const manifest = [await use(0,m => m.getManifest()), await use(1,m => m.getManifest())];
  const [g,c] = manifest;
  const where = new Map(), add = p => where.set(pointKey(p),p);
  // Golden establishes the query inventory; not a second implementation of the client decoder.
  for (const name of (await readdir(join(roots[0],"data",g.generation,"cells"))).sort()) {
    assert.ok(name.endsWith(".json.gz"),name);
    const v=JSON.parse(gunzipSync(await readFile(join(roots[0],"data",g.generation,"cells",name))));
    stats.cells_read_for_plan++;
    for (const s of v.stores) {
      const sid=s[0];
      if (!rowsBySid.has(sid)) rowsBySid.set(sid,{uuid:s[1], ords:new Set()});
      assert.equal(rowsBySid.get(sid).uuid,s[1]);
      add(loc(s[5],s[6]));
    }
    for (const [sid,items] of Object.entries(v.items)) for (const product of items) {
      const ords=rowsBySid.get(+sid).ords; assert.ok(!ords.has(product[0]),"duplicate golden ordinal"); ords.add(product[0]);
    }
  }
  const tm=g.delivery_triangles??[], pm=g.delivery_points??{};
  assert.deepStrictEqual(c.delivery_triangles,tm,"triangle order, geometry and membership IDs");
  assert.deepStrictEqual(c.delivery_points,pm,"point geometry and store memberships");
  let chosen=0;
  for (const t of tm) {
    const [i,j,k,a,b,d,e,h,l]=t, center=loc((a+d+h)/3,(b+e+l)/3,0.1);
    const ga=modules[0].findContainingTriangle(g,center.latitude,center.longitude);
    assert.ok(ga,"golden triangle centroid outside triangulation");
    assert.deepStrictEqual(modules[1].findContainingTriangle(c,center.latitude,center.longitude),ga,"triangle centroid");
    stats.triangle_centroids++;
    const hasStore=(pm[i]?.[2]||[]).some(x=>g.store_cell[x] && pm[j]?.[2]?.includes(x) && pm[k]?.[2]?.includes(x));
    if (stats.triangle_centroids===1 || (hasStore && chosen<4)) {
      add(center); add(loc(a,b,0.1)); add(loc((a+d)/2,(b+e)/2,0.1)); if(hasStore) chosen++;
    }
  }
  add(loc(0,0,0.1)); // both outside the triangulation and outside the catalog
  async function comparePages(api,options,collect=false) {
    let seen=0,total;
    for (let page=1;;page++) {
      const res=await both(m=>m[api]({...options,page,pageSize:50}),api+" page "+page+" "+pointKey(options.location));
      assert.ok(res.rows.length<=50);
      if(page===1) total=res.total; assert.equal(total,res.total);
      seen+=res.rows.length; stats.search_response_pages++;
      for(const row of res.rows) {
        if(collect) allResults.add(row.product_uuid);
        if(row.group_lookup && !groups.has(row.group_lookup.groupKey)) {
          groups.add(row.group_lookup.groupKey);
          await both(m=>m.expandDiscountGroup(row.group_lookup),"expanded discount group");
        }
      }
      if(!res.hasNext) break;
      assert.ok(res.rows.length>0 && seen<total,"stalled client pagination");
    }
    assert.equal(seen,total);
  }
  for(const p of where.values()) {
    const summary=await both(m=>m.scopedOverview(p),"scope "+pointKey(p));
    stats.scope_probes++; stats.remote_stores_observed+=summary.meta.remote_observed_stores;
    await comparePages("searchStoresPage",{location:p,sort:"store_name_asc",newOnly:false});
    await comparePages("searchProductsPage",{location:p,kind:"global",sorts:["product_name_asc","price_asc"]},true);
    for(const kind of ["discounts","promos","newProducts"])
      await comparePages("searchProductsPage",{location:p,kind,minDiscount:0});
  }
  stats.search_product_ids=allResults.size;
  for(const [sid,{uuid,ords}] of rowsBySid) {
    stats.store_details++;
    for(const ord of ords) {
      const id=sid+":"+ord, details=await both(m=>m.packedCurrentProduct(uuid,id),"details "+id);
      assert.ok(details,"missing exact lookup "+id); assert.equal(details.store_uuid,uuid);
      assert.equal(details.product_uuid,id);
      if (details.order_action_url && new URL(details.order_action_url).searchParams.get("mod")==="quickView") {
        const ctx=JSON.parse(new URL(details.order_action_url).searchParams.get("modctx"));
        assert.equal(ctx.storeUuid,uuid); assert.ok(ctx.itemUuid && ctx.sectionUuid && ctx.subsectionUuid);
        stats.quick_view_cards++;
      }
      const events=await both(m=>m.packedHistory(uuid,id),"history "+id);
      stats.history_events+=events.length; if(events.length) stats.nonempty_history_products++;
      assert.ok(allResults.has(id),"global search omitted "+id);
      stats.product_details++;
    }
  }
  assert.equal(allResults.size,stats.product_details,"unexpected search results");
  assert.equal(c.hist_buckets,g.hist_buckets);
  const lastSid = [...rowsBySid.keys()].reduce((a,b)=>Math.max(a,b),0);
  for (let b=0;b<g.hist_buckets;b++) {
    // Even an entirely empty bucket must exist and load through real frontend gzip/JSON logic.
    const fake=(b+(lastSid+1)*g.hist_buckets)+":0";
    assert.deepStrictEqual(await both(m=>m.packedHistory("",fake),"hist bucket "+b),[]);
    stats.history_buckets++;
  }
  assert.equal(c.link_blocks,g.link_blocks);
  for (let bi=0;bi<g.link_blocks;bi++) {
    const decode=async i => use(i,async m => {
      const file="data/"+manifest[i].generation+"/links/"+String(bi).padStart(3,"0")+".bin.gz";
      const block=m.decodeLinkBlock(await m.fetchGzBytes(origin(i)+file)), tuples=[];
      for(const [s,entries] of block.stores) for(const ord of entries.keys()) {
        const link=m.lookupBlockLink(block,s,ord); assert.ok(link,"invalid link triplet"); tuples.push([s,ord,link]);
      }
      return tuples;
    });
    const x=await decode(0); assert.deepStrictEqual(await decode(1),x,"FRTL "+bi); stats.links+=x.length; stats.link_blocks++;
  }
  for(let i=0;i<2;i++) {
    const current=manifest[i];
    for(const kind of ["cells","links","hist"]) {
      const prefix="data/"+current.generation+"/"+kind+"/";
      for(const file of await readdir(join(roots[i],prefix)))
        assert.ok(fetched[i].has(prefix+file),"frontend never fetched "+names[i]+"/"+prefix+file);
    }
    assert.equal(await use(i,m=>m.checkLatestGeneration()),false);
  }
  assert.deepEqual(badRequests,[]);
  assert.ok(stats.product_details>0 && stats.history_events>0 && stats.links>0 && stats.triangle_centroids>0,
    "empty fixture does not certify the decoder");
  const missingRichEvidence=["quick_view_cards","remote_stores_observed"].filter(k=>!stats[k]);
  stats.missing_rich_evidence=missingRichEvidence;
  stats.identity_matches=(g.generation===c.generation && g.sha256===c.sha256);
  stats.manifest_full_equality="covered separately by raw parity gate, not claimed here";
  console.log(JSON.stringify(stats));
  if(!opt) assert.deepEqual(missingRichEvidence,[],"fixture needs real quickView links + remote triangle-intersection stores");
  assert.ok(stats.identity_matches,"frontend-decoded results agree, but manifest identity differs");
} finally {
  globalThis.fetch=nativeFetch;
  server.closeAllConnections(); await new Promise(resolve=>server.close(resolve));
}
