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
        # Publication receipt helper follows the pinned pipeline core, not the web layout revision.
        core=CFG["fr_core_sha"]
        if not re.fullmatch(r"[a-f0-9]{40}",core):
            raise ValueError("Invalid pinned FR core")
        subprocess.run(["git","-C",str(checkout),"fetch","-q","--depth=1","https://github.com/fafagoback/FoodRadar.git",core],check=True)
        (ROOT/"scripts"/"pages_release.py").write_bytes(subprocess.check_output(["git","-C",str(checkout),"show",core+":scripts/pages_release.py"]))
    web=ROOT/"web"
    edit(web/"config.js", "SINGLE_POINT: true", "SINGLE_POINT: false")
    edit(web/"sqlite-storage.js", "hub-google/FoodRadar/resolve/main/", DATASET+"/resolve/main/")
    edit(ROOT/"scripts/build_sqlite_site_version.py", "fafagoback.github.io/FoodRadar/version.json", "fafagoback.github.io/FoodRadar-TW/version.json")
    html=web/"index.html"
    # FRT-only responsive layer: keep upstream FR and data pipeline untouched.
    edit(html, 'width=device-width, initial-scale=1.0', 'width=device-width, initial-scale=1.0, viewport-fit=cover')
    edit(html, '  <title>省錢怪獸</title>', '  <title>省錢怪獸</title>'+"\n  <meta name=\"color-scheme\" content=\"light dark\">\n  <script>\n    // Establish the theme before loading styles; restricted in-app storage is optional.\n    (function(){let saved;try{saved=localStorage.getItem('uber_radar_theme')}catch(e){}\n      document.documentElement.classList.toggle('dark',saved==='dark'||(!saved&&matchMedia('(prefers-color-scheme: dark)').matches));\n    })();\n  </script>")
    edit(html, '</body>', "\n<script>\n(function(){\n  // Read the real column headings, so mobile cards never lose their field labels.\n  document.querySelectorAll('.swiss-list-table').forEach(table=>{\n    const headings=Array.from(table.querySelectorAll('thead th'),th=>th.textContent.trim());\n    const body=table.tBodies[0];if(!body)return;\n    function labelRows(){for(const row of body.rows){if(row.cells.length!==headings.length)continue;\n      Array.from(row.cells).forEach((cell,i)=>cell.setAttribute('data-frt-label',headings[i]));\n    }}\n    labelRows();new MutationObserver(labelRows).observe(body,{childList:true,subtree:true});\n  });\n})();\n</script>"+'</body>')
    edit(web/"app-ui.js", "  const isDark = localStorage.getItem('uber_radar_theme') === 'dark' ||\n    (!localStorage.getItem('uber_radar_theme') && window.matchMedia('(prefers-color-scheme: dark)').matches);", "  let savedTheme;\n  try { savedTheme=localStorage.getItem('uber_radar_theme'); } catch (_) {}\n  const isDark = savedTheme === 'dark' || (!savedTheme && window.matchMedia('(prefers-color-scheme: dark)').matches);")
    edit(web/"app-ui.js", "    localStorage.setItem('uber_radar_theme', dark ? 'dark' : 'light');", "    try { localStorage.setItem('uber_radar_theme', dark ? 'dark' : 'light'); } catch (_) {}")
    with (web/"style.css").open("a",encoding="utf-8") as style:
        style.write("\n/* FRT fluid layout: one theme root and no device-specific fixed page widths. */\nhtml {color-scheme:light;--swiss-bg:#fafaf7;--swiss-ink:#181818;--swiss-muted:#505b60;--swiss-line:#c6c8c1;--frt-surface:#fff;--frt-accent:#047857}\nhtml.dark {color-scheme:dark;--swiss-bg:#171919;--swiss-ink:#f2f2ed;--swiss-muted:#bfc3c3;--swiss-line:#555b5b;--swiss-red:#ff796b;--frt-surface:#272a2b;--frt-accent:#6ee7b7}\nhtml body {background:var(--swiss-bg)!important;color:var(--swiss-ink)!important;min-height:100vh;min-height:100dvh}\nhtml body>header,html body>footer {background:var(--swiss-bg)!important;color:var(--swiss-ink)!important;border-color:var(--swiss-line)!important}\nhtml body>header {border-top:5px solid var(--swiss-red)!important}\nhtml body>header h1 {color:var(--swiss-ink);white-space:nowrap;line-height:1.2;font-size:clamp(18px,2.1vw,28px)}\nhtml body>footer {color:var(--swiss-muted)!important;padding-bottom:max(1rem,env(safe-area-inset-bottom))}\nhtml body>header>div {height:auto!important;min-height:64px;gap:8px;flex-wrap:wrap;padding-block:8px;padding-left:max(14px,env(safe-area-inset-left))!important;padding-right:max(14px,env(safe-area-inset-right))!important}\nbody>header>div>div {min-width:0}\nbody>header>div>div:last-child {flex:1 1 auto;justify-content:flex-end;flex-wrap:wrap;gap:6px}\nbody>header>div>div:last-child>* {margin:0!important}\n#theme-toggle,#btn-refresh,#btn-global-search {min-height:44px;flex-shrink:0}\n#theme-toggle {min-width:44px}\n.header-feedback {color:var(--frt-accent);max-width:clamp(60px,15vw,180px)}\nmain {min-width:0;width:100%;padding-left:max(clamp(12px,2vw,24px),env(safe-area-inset-left))!important;padding-right:max(clamp(12px,2vw,24px),env(safe-area-inset-right))!important}\nmain>* {min-width:0;max-width:100%}\nmain>.grid {grid-template-columns:repeat(auto-fit,minmax(min(100%,140px),1fr))!important;gap:1px!important;background:var(--swiss-line);border:1px solid var(--swiss-line)}\nhtml main>.grid :is(#stat-card-discount,#stat-card-stores,#stat-card-products,#stat-card-promos) {min-width:0;min-height:80px;background:var(--swiss-bg)!important;border:0!important;padding:clamp(8px,1.4vw,18px)!important;overflow-wrap:anywhere}\nmain>.grid :is(#stat-card-discount,#stat-card-stores,#stat-card-products,#stat-card-promos) .flex {flex-wrap:wrap;gap:4px;min-width:0}\n#frt-location-panel {color:var(--swiss-ink);container-type:inline-size;min-width:0}\n#frt-location-panel :is(.location-intro p,.location-hint,.location-features) {color:var(--swiss-muted)}\n#frt-location-panel .location-intro h2 {font-size:clamp(23px,4vw,36px);overflow-wrap:anywhere}\n#frt-location-form,#frt-manual,#frt-location-panel .location-settings {max-width:100%;min-width:0}\n#frt-geolocate {background:#047857;min-width:0;width:min(100%,340px);font-size:clamp(16px,4vw,20px);padding-inline:12px}\nhtml.frt-location-ready #frt-geolocate {width:auto;min-height:44px}\n#frt-location-panel label {max-width:100%;min-width:0}\n#frt-radius,#frt-manual input {background:var(--frt-surface);color:var(--swiss-ink);border-color:var(--swiss-line);min-height:44px;font-size:16px}\n#frt-radius {width:65px}\n#frt-manual input {width:clamp(96px,27vw,145px);max-width:100%;min-width:0}\n#frt-manual input::placeholder {color:var(--swiss-muted);opacity:1}\n#frt-manual-toggle,#frt-search-location {min-height:44px;height:auto;max-width:100%;padding:8px 12px}\n#frt-manual-toggle {color:var(--swiss-ink)}\n#frt-search-location {background:#047857}\n#frt-location-status,.frt-load-feedback {color:var(--swiss-ink);max-width:100%;overflow-wrap:anywhere}\n#frt-location-panel .location-features span {white-space:normal}\n#frt-data-notice {width:100%;overflow-wrap:anywhere}\n@container (max-width:460px) {\n #frt-location-panel .location-settings {width:100%;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}\n #frt-location-panel .location-settings>label {justify-content:center;white-space:normal}\n #frt-manual-toggle {grid-column:1/-1;justify-content:center}\n #frt-manual:not([hidden]) {display:grid;width:100%;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}\n #frt-manual label {display:flex;flex-direction:column;align-items:stretch;text-align:left}\n #frt-manual input {width:100%}\n #frt-search-location {grid-column:1/-1}\n}\n.tab-content {container-type:inline-size;min-width:0}\nhtml #tab-discounts .discount-filter-row,html #tab-stores .swiss-list-filters,html #tab-products .swiss-list-filters,html #tab-promos .swiss-list-filters,html #tab-global-search .swiss-list-filters {grid-template-columns:repeat(auto-fit,minmax(min(100%,180px),1fr))!important;overflow:visible;gap:8px}\nhtml .tab-content :is(.discount-filter-row,.swiss-list-filters)>* {grid-column:auto!important;min-width:0;max-width:100%}\nhtml .tab-content [data-sort-control] {flex-wrap:wrap!important;white-space:normal!important}\nhtml .tab-content [data-sort-control] select {flex:1 1 100px;min-width:0;max-width:100%}\nhtml .tab-content [data-sort-control] button {min-height:44px}\nhtml .tab-content :is(input,select) {min-width:0;max-width:100%;min-height:44px;color:var(--swiss-ink);background:var(--frt-surface)!important}\nhtml .tab-content :is(input,select)::placeholder {color:var(--swiss-muted);opacity:1}\nhtml .tab-content .discount-copy-button {min-height:44px;max-width:100%}\n@container (max-width:540px) {\n html .tab-content :is(.discount-filter-row,.swiss-list-filters)>div:first-child,html .tab-content :is(.discount-filter-row,.swiss-list-filters)>[data-sort-control] {grid-column:1/-1!important}\n html .tab-content :is(input,select) {font-size:16px!important}\n}\n.swiss-table-wrap {max-width:100%;min-width:0}\n.swiss-deals-table :is(td,th) {overflow-wrap:anywhere}\n.swiss-deals-table td a {overflow-wrap:anywhere}\n.swiss-deals-table .deal-actions :is(a,button) {min-height:44px}\n@media(max-width:900px) {\n html .swiss-list-wrap {overflow:visible!important}\n html .swiss-list-table {display:block!important;min-width:0!important;width:100%}\n html .swiss-list-table :is(colgroup,thead) {display:none!important}\n html .swiss-list-table tbody {display:block!important;width:100%}\n html .swiss-list-table tr {display:grid!important;grid-template-columns:repeat(auto-fit,minmax(min(100%,140px),1fr));gap:8px 12px;padding:14px 0;border-bottom:1px solid var(--swiss-line)}\n html .swiss-list-table td {display:block!important;min-width:0;max-width:100%;padding:0!important;border:0;overflow-wrap:anywhere;white-space:normal;text-align:left}\n html .swiss-list-table td:nth-child(1),html .swiss-list-table td:nth-child(2),html .swiss-list-table td[colspan],html .swiss-list-table td.deal-actions {grid-column:1/-1}\n html .swiss-list-table td[data-frt-label]::before {content:attr(data-frt-label);display:block;color:var(--swiss-muted);font-size:12px;line-height:1.4;margin-bottom:2px;font-weight:500}\n html .swiss-list-table td.deal-actions {display:flex!important;justify-content:flex-end;flex-wrap:wrap;gap:12px}\n html .swiss-list-table td.deal-actions::before {display:none}\n html .swiss-list-table .deal-actions :is(a,button) {width:auto;white-space:normal;min-height:44px;padding:10px 0!important}\n html .swiss-deals-table .deal-actions {flex-wrap:wrap;min-width:0}\n}\n@media(max-width:600px) {\n html.frt-location-ready body>header>div>div:last-child {flex-basis:100%;justify-content:flex-end}\n html:not(.frt-location-ready) .header-feedback {display:none}\n html .tab-content :is(input,select) {font-size:16px!important}\n #price-history-modal .modal-content {padding:12px;max-height:calc(100dvh - 24px)}\n}\n@media (prefers-reduced-motion:reduce) {*,*::before,*::after {scroll-behavior:auto!important}}\n")
    edit(html, 'id="frt-radius" aria-label="搜尋半徑（公里）" type="number" min="0.1" max="100"', 'id="frt-radius" aria-label="搜尋半徑（公里）" type="number" min="0.1" max="5"')
    # Insert immediately after main, before the first FR dashboard card.
    marker='<!-- 1. 頂部四大關鍵數據卡片 (Quick Metrics) -->'
    # The shared FR HTML now contains the complete location panel.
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
    edit(html, marker, notice+marker)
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
    edit(web/"app.js", "  initEventListeners();\n  if (frtHasLocation()", "  initEventListeners();\n  initFRTLocation();\n  if (frtHasLocation()")
    edit(web/"app.js", "client.metadata(), client.fastSummary()", "client.metadata(APP_STATE.locationFilter), client.fastSummary(APP_STATE.locationFilter)")
    # The shared HTML already loads frt-location.js before app.js.
    shutil.copy2(ROOT/"frt"/"location.js", web/"frt-location.js")
    catalog=web/"sqlite-catalog.js"
    edit(catalog, "function nearby(s,location){", "function searchRadiusKm(value){\n  const radius=Number(value);\n  return Number.isFinite(radius)&&radius>=0.1?Math.min(radius,5):NaN;\n}\nfunction nearby(s,location){")
    edit(catalog, "<=Number(location.radiusKm);", "<=searchRadiusKm(location.radiusKm);")
    edit(catalog, "radius=Number(location.radiusKm);", "radius=searchRadiusKm(location.radiusKm);")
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
    html.write_text(html.read_text(encoding="utf-8").replace("載入中...","讀取中..."),encoding="utf-8")
    print("FRT shared FR web revision:",SHA)

if __name__ == "__main__":
    main()
