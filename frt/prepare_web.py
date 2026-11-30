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
    control='''<section aria-label="地理篩選" class="radar-card bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4">
      <form id="frt-location-form" class="flex flex-wrap items-end gap-3">
        <div class="self-center flex items-center gap-2 text-sm font-semibold"><i data-lucide="map-pin" class="w-4 h-4 text-emerald-600"></i>位置篩選</div>
        <label class="flex-1 min-w-32 text-xs font-semibold">緯度<input id="frt-lat" type="number" step="any" min="-90" max="90" placeholder="25.0330" class="mt-1 w-full px-3 py-2 text-sm rounded-xl bg-slate-50 dark:bg-slate-800 border border-slate-200 dark:border-slate-700"></label>
        <label class="flex-1 min-w-32 text-xs font-semibold">經度<input id="frt-lon" type="number" step="any" min="-180" max="180" placeholder="121.5654" class="mt-1 w-full px-3 py-2 text-sm rounded-xl bg-slate-50 dark:bg-slate-800 border border-slate-200 dark:border-slate-700"></label>
        <label class="w-28 text-xs font-semibold">半徑（公里）<input id="frt-radius" type="number" min="0.1" max="100" step="any" value="5" class="mt-1 w-full px-3 py-2 text-sm rounded-xl bg-slate-50 dark:bg-slate-800 border border-slate-200 dark:border-slate-700"></label>
        <button type="button" id="frt-geolocate" class="inline-flex items-center gap-1 px-4 py-2 text-sm font-semibold rounded-xl border border-slate-200 dark:border-slate-700"><i data-lucide="locate-fixed" class="w-4 h-4"></i>自動取得經緯度</button>
        <button type="submit" class="px-4 py-2 text-sm font-semibold rounded-xl bg-emerald-600 text-white">套用篩選</button>
        <button type="button" id="frt-clear" class="px-4 py-2 text-sm font-semibold rounded-xl border border-slate-200 dark:border-slate-700">顯示全台</button>
      </form>
      <p id="frt-location-status" class="mt-2 text-xs text-slate-500 dark:text-slate-400" role="status" aria-live="polite">目前顯示全台資料</p>
    </section>
    '''
    edit(html, marker, control+marker)
    # The common FR app already passes locationFilter to all five catalog queries.
    edit(web/"app.js", "  initEventListeners();\n  startVersionWatcher();", "  initEventListeners();\n  initFRTLocation();\n  startVersionWatcher();")
    edit(web/"app.js", "client.metadata(), client.fastSummary()", "client.metadata(APP_STATE.locationFilter), client.fastSummary(APP_STATE.locationFilter)")
    edit(html, '<script src="app.js"></script>', '<script src="app.js"></script>\n  <script src="frt-location.js"></script>')
    # app.js may bootstrap synchronously only after DOMContentLoaded; load
    # the extension before app.js so the initialization is always defined.
    edit(html, '<script src="app.js"></script>\n  <script src="frt-location.js"></script>', '<script src="frt-location.js"></script>\n  <script src="app.js"></script>')
    shutil.copy2(ROOT/"frt"/"location.js", web/"frt-location.js")
    catalog=web/"sqlite-catalog.js"
    edit(catalog, "  if(!location?.enabled)return true;\n  return distance", "  if(!location?.enabled)return true;\n  if(s[4]==null||s[5]==null||s[4]===\"\"||s[5]===\"\")return false;\n  return distance")
    edit(catalog, "export async function metadata(){return (await load()).meta;}\nexport async function fastSummary(){return (await load()).summary;}", '''async function scopedOverview(location){
  const d=await load();
  if(!location?.enabled)return {meta:d.meta,summary:d.summary};
  const c={stores:0,products:0,current:0,ref:0,promos:0,newStores:0,newProducts:0,deals:0,maxSavings:0};
  for(const s of d.shops){
    if(!s[8]||!nearby(s,location))continue;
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
}
export async function metadata(location){return (await scopedOverview(location)).meta;}
export async function fastSummary(location){return (await scopedOverview(location)).summary;}''')
    print("FRT shared FR web revision:",SHA)

if __name__ == "__main__":
    main()
