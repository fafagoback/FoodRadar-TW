"""Build FRT Pages from the exact FR web revision, with a geographic overlay only."""
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CFG = json.loads((ROOT / "config.json").read_text())
SHA = CFG["fr_web_sha"]
DATASET = CFG["hf_repo_id"]

def edit(path, old, new):
    content = path.read_text(encoding="utf-8")
    if content.count(old) != 1:
        raise RuntimeError(f"FR web contract changed: {path.name}: {old[:80]}")
    path.write_text(content.replace(old, new, 1), encoding="utf-8")

def main():
    if not re.fullmatch(r"[a-f0-9]{40}", SHA):
        raise ValueError("FR web revision must be immutable")
    if DATASET.lower() != "hub-google/foodradar-tw":
        raise ValueError("FRT must use its own HF dataset")
    with tempfile.TemporaryDirectory() as tmp:
        checkout = Path(tmp) / "fr"
        subprocess.run(["git", "init", "-q", str(checkout)], check=True)
        subprocess.run(["git", "-C", str(checkout), "fetch", "-q", "--depth=1", "https://github.com/fafagoback/FoodRadar.git", SHA], check=True)
        subprocess.run(["git", "-C", str(checkout), "checkout", "-q", "--detach", "FETCH_HEAD"], check=True)
        if subprocess.check_output(["git","-C",str(checkout),"rev-parse","HEAD"],text=True).strip() != SHA:
            raise RuntimeError("FR revision mismatch")
        shutil.copytree(checkout/"web", ROOT/"web")
        (ROOT/"tests").mkdir(exist_ok=True)
        shutil.copy2(checkout/"tests"/"web_session_restore.cjs", ROOT/"tests"/"web_session_restore.cjs")
        (ROOT/"scripts").mkdir(exist_ok=True)
        for name in ("configure_sqlite_site.py", "build_sqlite_site_version.py"):
            shutil.copy2(checkout/"scripts"/name, ROOT/"scripts"/name)
    web=ROOT/"web"
    edit(web/"config.js", "SINGLE_POINT: true", "SINGLE_POINT: false")
    edit(web/"sqlite-storage.js", "hub-google/FoodRadar/resolve/main/", DATASET+"/resolve/main/")
    edit(ROOT/"scripts/build_sqlite_site_version.py", "fafagoback.github.io/FoodRadar/version.json", "fafagoback.github.io/FoodRadar-TW/version.json")
    html=web/"index.html"
    # Insert immediately after main, before the first FR dashboard card.
    marker='<!-- 1. 頂部四大關鍵數據卡片 (Quick Metrics) -->'
    control='''<section id="frt-location-panel" aria-label="地理篩選" class="radar-card bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4">
      <form id="frt-location-form" class="flex flex-wrap items-center gap-x-3 gap-y-2">
        <div class="shrink-0 flex items-center gap-2 text-sm font-semibold whitespace-nowrap"><i data-lucide="map-pin" class="w-4 h-4 text-emerald-600"></i>位置篩選</div>
        <label class="flex items-center gap-2 flex-1 min-w-[150px] whitespace-nowrap text-xs font-semibold">緯度<input id="frt-lat" type="number" step="any" min="-90" max="90" placeholder="25.0330" class="min-w-0 w-full px-3 py-2 text-sm rounded-xl bg-slate-50 dark:bg-slate-800 border border-slate-200 dark:border-slate-700"></label>
        <label class="flex items-center gap-2 flex-1 min-w-[150px] whitespace-nowrap text-xs font-semibold">經度<input id="frt-lon" type="number" step="any" min="-180" max="180" placeholder="121.5654" class="min-w-0 w-full px-3 py-2 text-sm rounded-xl bg-slate-50 dark:bg-slate-800 border border-slate-200 dark:border-slate-700"></label>
        <label class="flex items-center gap-2 shrink-0 whitespace-nowrap text-xs font-semibold">半徑（公里）<input id="frt-radius" type="number" min="0.1" max="100" step="any" value="5" class="w-16 px-3 py-2 text-sm rounded-xl bg-slate-50 dark:bg-slate-800 border border-slate-200 dark:border-slate-700"></label>
        <button type="button" id="frt-geolocate" class="inline-flex items-center gap-1 px-4 py-2 text-sm font-semibold rounded-xl border border-slate-200 dark:border-slate-700"><i data-lucide="locate-fixed" class="w-4 h-4"></i>自動取得經緯度</button>
        <label class="inline-flex shrink-0 items-center gap-2 text-sm font-semibold whitespace-nowrap"><input id="frt-remember-location" type="checkbox" class="w-4 h-4 accent-emerald-600">記住經緯度</label>
        <button type="submit" id="frt-search-location" class="px-4 py-2 text-sm font-semibold rounded-xl bg-emerald-600 text-white">搜尋</button>
      </form>
      <span id="frt-location-status" class="sr-only" role="status" aria-live="polite"></span>
      <div class="frt-load-feedback text-xs mt-2" aria-atomic="false"><span id="frt-load-status" role="status" aria-live="polite"></span><span id="frt-load-seconds" aria-hidden="true"></span></div>
    </section>
    '''
    notice='''<section id="frt-data-notice" class="hidden border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 p-5 sm:p-6" role="status" aria-live="polite">
      <div class="flex flex-wrap items-center justify-between gap-4">
        <div class="flex items-start gap-3">
          <i data-lucide="database" class="w-5 h-5 mt-0.5 text-slate-500 shrink-0"></i>
          <div><h2 id="frt-data-title" class="font-bold text-base text-slate-900 dark:text-white"></h2>
          <p id="frt-data-detail" class="mt-1 text-sm text-slate-600 dark:text-slate-400"></p></div>
        </div>
        <button id="frt-data-retry" type="button" class="px-4 py-2 text-sm font-semibold border border-slate-300 dark:border-slate-700">重新檢查資料</button>
      </div>
    </section>
    '''
    edit(html, marker, control+notice+marker)
    edit(html, "</head>", """<style>
      html:not(.frt-location-ready) main > :not(#frt-location-panel):not(#frt-data-notice),
      html:not(.frt-location-ready) #btn-global-search,
      html:not(.frt-location-ready) #btn-refresh,
      html:not(.frt-location-ready) #batch-time-text {display:none!important}
      #frt-data-notice.hidden {display:none!important}
      @keyframes frt-loading-pulse {0%,100% {opacity:1} 50% {opacity:.42}}
      @keyframes frt-refresh-spin {to {transform:rotate(360deg)}}
      .frt-loading-text {animation:frt-loading-pulse 1.5s ease-in-out infinite}
      .frt-refresh-running #refresh-icon {animation:frt-refresh-spin 1s linear infinite;transform-origin:center}
      .frt-refresh-running span {animation:frt-loading-pulse 1.5s ease-in-out infinite}
      .frt-load-feedback:not(:has(#frt-load-status:not(:empty))) {display:none}
      html.frt-location-loading :is(#discounts-grid,#new-stores-grid,#new-products-grid,#promos-grid,#global-products-grid) {visibility:hidden}
      @media(prefers-reduced-motion:reduce) {.frt-loading-text,.frt-refresh-running #refresh-icon,.frt-refresh-running span {animation:none}}
    </style></head>""")
    edit(web/"app.js", "  await startDashboard();\n  if (window.lucide)", "  if (frtHasLocation() && !window.FRT_DATA_PENDING) { const ok=await startDashboard(); if(ok!==false && !window.__FR_LAST_LOAD_ERROR__) frtShowDataNotice(null); }\n  if (window.lucide)")
    edit(web/"app.js", "async function getCatalogClient() {", "async function getCatalogClient() {\n  if (!frtHasLocation() || window.FRT_DATA_PENDING) throw Error('請先輸入有效經緯度並等待正式資料');")
    edit(web/"app.js", "function showDatabaseUnavailable(error, gridId) {", "function showDatabaseUnavailable(error, gridId) {\n  if (!hasDashboardSnapshot()) frtShowDataNotice('error', error);")
    edit(web/"app.js", "async function loadDashboardData() {", "async function loadDashboardData() {\n  if (!frtHasLocation() || window.FRT_DATA_PENDING) return false;")
    # The common FR app already passes locationFilter to all five catalog queries.
    edit(web/"app.js", "  initEventListeners();\n  startVersionWatcher();", "  initEventListeners();\n  initFRTLocation();\n  startVersionWatcher();")
    edit(web/"app.js", "client.metadata(), client.fastSummary()", "client.metadata(APP_STATE.locationFilter), client.fastSummary(APP_STATE.locationFilter)")
    edit(html, '<script src="app.js"></script>', '<script src="app.js"></script>\n  <script src="frt-location.js"></script>')
    # app.js may bootstrap synchronously only after DOMContentLoaded; load
    # the extension before app.js so the initialization is always defined.
    edit(html, '<script src="app.js"></script>\n  <script src="frt-location.js"></script>', '<script src="frt-location.js"></script>\n  <script src="app.js"></script>')
    shutil.copy2(ROOT/"frt"/"location.js", web/"frt-location.js")
    catalog=web/"sqlite-catalog.js"
    edit(catalog, "  if(!location?.enabled)return true;\n  return distance", "  if(!location?.enabled)return false;\n  if(s[4]==null||s[5]==null||s[4]===\"\"||s[5]===\"\")return false;\n  return distance")
    edit(catalog, "export async function metadata(){return (await load()).meta;}\nexport async function fastSummary(){return (await load()).summary;}", '''async function scopedOverview(location){
  const d=await load();
  if(!location?.enabled)throw Error('Location required');
  const scope=scopeFor(d,location);
  if(scope.overview)return scope.overview;
  scope.overview=(async()=>{
  await ensureScopeFirstSeen(d,scope);
  const c={stores:0,products:0,current:0,ref:0,promos:0,newStores:0,newProducts:0,deals:0,maxSavings:0};
  for(const s of scope.shops){
    c.stores++;
    if(newStore(s,d.cutoff,d.latest))c.newStores++;
    for(const p of s[11]){
      if(!(p[4]&1))continue;
      c.products++;
      if(p[4]&8)c.current++;
      if(p[4]&2)c.deals++;
      c.maxSavings=Math.max(c.maxSavings,money(p[6]));
      if(p[10])c.promos++;
      if(oldStoreNewProduct(s,p,d.cutoff,d.latestTime,d.productFirstSeen))c.newProducts++;
      if(p[5]>0)c.ref++;
    }
  }
  return {meta:{...d.meta,source_counts:{stores:c.stores,products:c.products},
    published_searchable_products:c.products,published_searchable_stores:c.stores,
    active_products:c.products,current_verified_products:c.current,active_comparable_products:c.ref,
    seven_day_reference_products:c.ref,active_platform_promotions:c.promos},
    summary:{stores:c.newStores,newProducts:c.newProducts,promotions:c.promos,maxSavings:c.maxSavings,deals:c.deals}};
  })().catch(error=>{scope.overview=null;throw error;});
  return scope.overview;
}
export {scopedOverview};
export async function metadata(location){return (await scopedOverview(location)).meta;}
export async function fastSummary(location){return (await scopedOverview(location)).summary;}''')
    # Phase 1: frontend-only geographic scope, lazy canonical dates, and early counts.
    edit(catalog, "    const firstSeenContext={db,d,shops,ids,compactMeta,compactV3:isV3,cjkPair,\n      firstEqListed:Boolean(isV3&&rawIndex.first_eq_listed),cache:new Map(),detailDictionaries:null};\n    const productFirstSeen=await readProductFirstSeen(firstSeenContext,cutoff);\n    const count={products:0,current:0,ref:0,promos:0,newProducts:0,deals:0,stores:0,maxSavings:0};\n    for(const s of shops){\n      if(!s[8])continue;\n      count.stores++;\n      for(const p of s[11]){\n        if(!(p[4]&1))continue;\n        count.products++;\n        if(p[4]&8)count.current++;\n        if(p[4]&2)count.deals++;\n        if(p[10])count.promos++;\n        if(oldStoreNewProduct(s,p,cutoff,latestTime,productFirstSeen))count.newProducts++;\n        if(p[5]>0)count.ref++;\n        count.maxSavings=Math.max(count.maxSavings,money(p[6]));\n      }\n    }\n", "    // FRT computes counts and canonical first_seen only for the selected scope.\n    const productFirstSeen=new Map();\n    const count={products:0,current:0,ref:0,promos:0,newProducts:0,deals:0,stores:0,maxSavings:0};\n")
    edit(catalog, "      productFirstSeen,sharedDescsPromise:null,sharedDescs:null,uuidChunkCache:new Map(),", "      productFirstSeen,firstEqListed:Boolean(isV3&&rawIndex.first_eq_listed),scopes:new Map(),sharedDescsPromise:null,sharedDescs:null,uuidChunkCache:new Map(),")
    edit(catalog, "        stores:shops.filter(s=>newStore(s,cutoff,latest)).length,", "        stores:0,")
    edit(catalog, "async function readProductFirstSeen(d,cutoff){", "async function readProductFirstSeen(d,cutoff,shops=d.shops){")
    edit(catalog, "  const oldShops=d.shops.filter(s=>s[8]&&s[11].some(p=>p[4]&1));", "  const oldShops=shops.filter(s=>oldStore(s,cutoff)&&s[11].some(p=>p[4]&1));")
    edit(catalog, "function priceOf(d,p){return d.prices.get(Number(p[3]))||null;}", "// Cache geographic membership once per DB instance and exact location.\nfunction scopeFor(d,location){\n  const key=JSON.stringify(location?.enabled?[Number(location.latitude),Number(location.longitude),Number(location.radiusKm)]:null);\n  if(!d.scopes.has(key)){\n    if(d.scopes.size>=4)d.scopes.delete(d.scopes.keys().next().value);\n    d.scopes.set(key,{shops:d.shops.filter(s=>s[8]&&nearby(s,location)),firstSeen:null,overview:null});\n  }\n  return d.scopes.get(key);\n}\nasync function ensureScopeFirstSeen(d,scope){\n  if(!scope.firstSeen){\n    scope.firstSeen=readProductFirstSeen(d,d.cutoff,scope.shops).then(result=>{\n      for(const [p,date] of result)d.productFirstSeen.set(p,date);\n    }).catch(error=>{scope.firstSeen=null;throw error;});\n  }\n  return scope.firstSeen;\n}\nfunction priceOf(d,p){return d.prices.get(Number(p[3]))||null;}")
    edit(catalog, "  if(!s[8]||!(p[4]&1)||!nearby(s,opts.location))return false;", "  if(!s[8]||!(p[4]&1))return false;")
    edit(catalog, "  for(const s of d.shops)for(const p of s[11])\n    if(matchProduct(d,s,p,filter))total++;", "  for(const s of scopeFor(d,opts.location).shops)for(const p of s[11])\n    if(matchProduct(d,s,p,filter))total++;")
    edit(catalog, "  const found=[];\n  for(const s of d.shops)for(const p of s[11])if(matchProduct(d,s,p,opts))found.push([s,p]);", "  const scope=scopeFor(d,opts.location);\n  if(opts.kind===\"newProducts\")await ensureScopeFirstSeen(d,scope);\n  const found=[];\n  for(const s of scope.shops)for(const p of s[11])if(matchProduct(d,s,p,opts))found.push([s,p]);")
    edit(catalog, "  const found=d.shops.filter(s=>s[8]&&s[1]&&nearby(s,location)&&", "  const found=scopeFor(d,location).shops.filter(s=>s[1]&&")
    edit(web/"app.js", "    const [meta, summary] = await Promise.all([client.metadata(APP_STATE.locationFilter), client.fastSummary(APP_STATE.locationFilter)]);\n    const exactDiscountCount = await client.discountCount({\n      keyword: APP_STATE.filters.discountSearch.trim(),\n      minDiscount: APP_STATE.filters.discountMinPct,\n      minSavings: APP_STATE.filters.discountMinSavings,\n      location: APP_STATE.locationFilter\n    });\n    if (await fetchDiscounts(APP_STATE.discountsPage || 1) !== true) return false;\n    APP_STATE.discountsTotal = exactDiscountCount;\n    APP_STATE.loadedTabs = new Set(['tab-discounts']);", "    const scope = dashboardScope();\n    const {meta, summary} = await client.scopedOverview(APP_STATE.locationFilter);\n    if (scope !== dashboardScope()) return false;")
    edit(web/"app.js", "      big_discounts_count: Number(APP_STATE.discountsTotal || 0),", "      big_discounts_count: 0,")
    edit(web/"app.js", "    rememberDashboard();\n    return true;\n  } catch (error) {\n    return showDatabaseUnavailable(error);\n  }", "    // Show independent summary cards before loading visible product details.\n    document.getElementById('stat-big-discounts').textContent = '計算中…';\n    const publishCount = count => {\n      if (scope !== dashboardScope()) return;\n      APP_STATE.stats.big_discounts_count = count;\n      document.getElementById('stat-big-discounts').textContent = count.toLocaleString();\n    };\n    if (await fetchDiscounts(APP_STATE.discountsPage || 1, publishCount) !== true) return false;\n    if (scope !== dashboardScope()) return false;\n    publishCount(APP_STATE.discountsTotal);\n    APP_STATE.loadedTabs.add('tab-discounts');\n    rememberDashboard();\n    return true;\n  } catch (error) {\n    return showDatabaseUnavailable(error);\n  }")
    edit(web/"app.js", "async function fetchDiscounts(page = 1) {", "async function fetchDiscounts(page = 1, onCount = null) {")
    edit(web/"app.js", "      sort: discountSort,\n      location: APP_STATE.locationFilter\n    });", "      sort: discountSort,\n      location: APP_STATE.locationFilter,\n      onCount: typeof onCount === 'function' ? onCount : undefined,\n      shouldCount: () => requestId === discountsSearchSequence\n    });")
    # Explicit reloads requery the latest HF pointer, while browser-discard
    # restoration remains immediate and does not restart a successful query.
    edit(web/"app.js", "  if (restored && automaticPageRestore()) return true;\n  const active=APP_STATE.currentTab;", "  if (restored && automaticPageRestore() && !frtExplicitSearch) return true;\n  delete window.__FR_RESTORE_SQLITE_META__;\n  APP_STATE.loadedTabs.clear();\n  if (frtExplicitSearch) APP_STATE.discountsPage=1;\n  return frtRunDashboard(async()=>{\n  const active=APP_STATE.currentTab;")
    edit(web/"app.js", "    if (await view.load(page||1)!==false) APP_STATE.loadedTabs.add(active);\n  }\n  return ok;\n}", "    if (await view.load(page||1)!==false) APP_STATE.loadedTabs.add(active);\n    else return false;\n  }\n  return ok;\n  },restored?'refresh':'initial');\n}")
    edit(web/"app.js", "  const page=view?APP_STATE[view.page]:1;", "  const page=frtLoading?.mode==='location'?1:(view?APP_STATE[view.page]:1);")
    edit(web/"app.js", "if (label) label.textContent = '有新資料';", "if (label && !frtLoading) label.textContent = '有新資料';")
    html.write_text(html.read_text(encoding="utf-8").replace("載入中...","讀取中..."),encoding="utf-8")
    print("FRT shared FR web revision:",SHA)

if __name__ == "__main__":
    main()
