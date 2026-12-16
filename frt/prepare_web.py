"""Build FRT Pages from the exact FR web revision, with a geographic overlay only."""
import json
import os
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

def build_share_logo(web):
    """Use the actual header logo, not the legacy radar favicon."""
    import base64
    import io
    from PIL import Image

    source = (web / "monster-coin.svg").read_text(encoding="utf-8")
    match = re.search(r'data:image/webp;base64,([A-Za-z0-9+/=]+)', source)
    if not match:
        raise RuntimeError("Expected embedded WebP in the official monster logo")
    with Image.open(io.BytesIO(base64.b64decode(match.group(1), validate=True))) as original:
        logo = original.convert("RGBA")
    logo = logo.resize((480, round(480 * logo.height / logo.width)), Image.Resampling.LANCZOS)
    logo.thumbnail((480, 480), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (512, 512), "white")
    canvas.alpha_composite(logo, ((512 - logo.width) // 2, (512 - logo.height) // 2))
    canvas.convert("RGB").save(web / "monster-share-v1.png", format="PNG", optimize=True)


def apply_seo(web):
    """Site metadata and public help page; only the production site is indexable."""
    production = os.environ.get("CF_PAGES_BRANCH") == "release"
    url = "https://discount.monsterport.com/" if production else "https://fafagoback.github.io/FoodRadar-TW/"
    title = "省錢怪獸｜找出真降價，排除假優惠｜Uber Eats 歷史價格比價"
    description = "拒絕假買一送一！省錢怪獸追蹤全台 Uber Eats 歷史優惠價格，以最後商品價格除以取得數量，換算實質單價，幫您查詢附近買一送一、商品降價及外送優惠。"
    build_share_logo(web)
    image = url + "monster-share-v1.png"
    robots = "index, follow, max-image-preview:large" if production else "noindex, follow"
    tags = [
        f'<meta name="description" content="{description}">',
        f'<meta name="robots" content="{robots}">',
        '<meta property="og:type" content="website">',
        '<meta property="og:locale" content="zh_TW">',
        '<meta property="og:site_name" content="省錢怪獸">',
        f'<meta property="og:title" content="{title}">',
        f'<meta property="og:description" content="{description}">',
        f'<meta property="og:url" content="{url}">',
        f'<meta property="og:image" content="{image}">',
        '<meta property="og:image:type" content="image/png">',
        '<meta property="og:image:width" content="512">',
        '<meta property="og:image:height" content="512">',
        '<meta property="og:image:alt" content="省錢怪獸 LOGO">',
        '<meta name="twitter:card" content="summary">',
        f'<meta name="twitter:title" content="{title}">',
        f'<meta name="twitter:description" content="{description}">',
        f'<meta name="twitter:image" content="{image}">',
    ]
    if production:
        tags.append(f'<link rel="canonical" href="{url}">')
        schema = {"@context": "https://schema.org", "@type": "WebSite",
                  "name": "省錢怪獸", "alternateName": "FoodRadar-TW", "url": url,
                  "description": description, "inLanguage": "zh-TW"}
        tags.append('<script type="application/ld+json">' + json.dumps(schema, ensure_ascii=False) + '</script>')
        (web / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {url}sitemap.xml\n", encoding="utf-8")
        (web / "sitemap.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f'<url><loc>{url}</loc></url><url><loc>{url}about.html</loc></url></urlset>\n', encoding="utf-8")
    else:
        # Do not block crawling: crawlers must read the noindex directive.
        for name in ("sitemap.xml", "robots.txt"):
            (web / name).unlink(missing_ok=True)
    edit(web / "index.html", "  <title>省錢怪獸</title>",
         f"  <title>{title}</title>\n  <!-- FOODRADAR SEO START -->\n  "
         + "\n  ".join(tags) + "\n  <!-- FOODRADAR SEO END -->")
    # The shared location intro is hidden once the user has chosen a location.
    edit(web / "index.html", """        <h2>今天附近有什麼好康？</h2>
        <p>找出附近真正降價的美食，發現新店與新菜。</p>""", """        <h2>找出真降價，排除假優惠</h2>
        <p>比較店家歷史價格，找出附近真正值得買的優惠。</p>
        <div class="frt-fake-deals" role="group" aria-label="假優惠範例">
          <span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m9 9 6 6m0-6-6 6"/></svg>漲價兩倍才買一送一</span>
          <span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m9 9 6 6m0-6-6 6"/></svg>永遠標註五折</span>
        </div>""")
    with (web / "style.css").open("a", encoding="utf-8") as style:
        style.write("""
/* FRT landing: visible examples, no extra heading. */
#frt-location-panel .location-intro .frt-fake-deals{display:flex;flex-wrap:wrap;justify-content:center;gap:8px;margin:14px auto 0}
#frt-location-panel .frt-fake-deals span{display:inline-flex;align-items:center;gap:6px;max-width:100%;padding:6px 11px;border:1px solid #efc9c1;border-radius:6px;background:#fce9e5;color:#a52c20;font-size:14px;font-weight:700;line-height:1.5}
#frt-location-panel .frt-fake-deals svg{width:17px;height:17px;flex:none}
.frt-footer-links{display:flex;justify-content:center;flex-wrap:wrap;gap:8px 16px;margin:0 0 8px}
.frt-footer-links a{color:inherit;text-decoration:underline;text-underline-offset:3px}
@media(max-width:600px){#frt-location-panel .location-intro .frt-fake-deals{gap:6px;margin-top:12px}#frt-location-panel .frt-fake-deals span{padding:5px 8px;font-size:13px}}
""")
    edit(web / "index.html", "    <p>© 2026 省錢怪獸</p>", """  <!-- FOODRADAR SEO INFO START -->
    <nav class="frt-footer-links" aria-label="網站資訊">
      <a href="about.html">關於我們</a>
      <a href="about.html#rules">優惠判定規則</a>
      <a href="about.html#faq">常見問題</a>
    </nav>
  <!-- FOODRADAR SEO INFO END -->
    <p>© 2026 省錢怪獸</p>""")
    canonical = f'<link rel="canonical" href="{url}about.html">' if production else ""
    (web / "about.html").write_text("""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>關於我們與優惠判定規則｜省錢怪獸</title>
<meta name="description" content="了解省錢怪獸如何比較 Uber Eats 歷史價格及實質單價，辨別假買一送一及常見外送優惠。">
<meta name="robots" content="__ROBOTS__">
__CANONICAL__
<style>
:root{color-scheme:only light;--bg:#f8f8f5;--fg:#181818;--muted:#525c60;--line:#d6d6d0;--accent:#047857}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.8 system-ui,sans-serif;border-top:5px solid #ef442d}main{max-width:760px;margin:auto;padding:24px 20px 48px}a{color:var(--accent)}h1{font-size:clamp(26px,5vw,36px);line-height:1.3}h2{font-size:22px;margin:32px 0 8px}h3{font-size:17px;margin-bottom:4px}p{margin:0 0 14px}header,footer{border-bottom:1px solid var(--line);padding:16px 20px}footer{text-align:center;border:0;border-top:1px solid var(--line);font-size:13px;color:var(--muted)}
</style>
</head>
<body>
<header><a href="./">← 返回省錢怪獸</a></header>
<main>
<h1>關於省錢怪獸</h1>
<p>省錢怪獸追蹤全台 Uber Eats 商品歷史價格，協助比較實際優惠，而非只看促銷標籤。</p>
<section id="rules"><h2>優惠判定規則</h2>
<p>以最後商品價格除以取得數量，換算實質單價，再與歷史價格比較。例如漲價兩倍才買一送一，或長期標註五折卻沒有實質降價，都是需要留意的假優惠情境。</p>
<p>例如兩份商品合計 180 元，實質單價為 90 元；再與過去單價比較。運費、服務費及個人優惠以平台結帳為準。</p></section>
<section id="faq"><h2>常見問題</h2>
<h3>如何比較買一送一的實質價格？</h3><p>以實付商品價格除以取得數量，並比較歷史單價。</p>
<h3>如何查詢附近外送優惠？</h3><p>取得目前位置或直接輸入地址後，即可查詢已收錄的附近商品優惠。實際配送範圍以 Uber Eats 為準。</p>
<h3>省錢怪獸與 Uber Eats 有關係嗎？</h3><p>省錢怪獸是獨立價格資訊工具，實際價格、優惠及供應情況以 Uber Eats 顯示為準。</p>
</section>
</main>
<footer>© 2026 省錢怪獸</footer>
</body>
</html>
""".replace("__ROBOTS__", robots).replace("__CANONICAL__", canonical), encoding="utf-8")



def apply_discount_header_sort(web):
    html = web / "index.html"
    source = html.read_text(encoding="utf-8")
    source, count = re.subn(r'(?s)\s*<!-- 排序選單 -->\s*<div[^>]*data-sort-control="discount">.*?</div>', '', source)
    if count != 1:
        raise RuntimeError("Expected exactly one discount toolbar sort control")
    html.write_text(source, encoding="utf-8")
    columns = (("店家", "store_name"), ("商品", "product_name"),
               ("價格變化", "price"), ("降幅", "discount"), ("現省", "savings"))
    old = '<thead><tr>' + ''.join(f'<th scope="col">{label}</th>' for label, _ in columns) + '<th scope="col">操作</th></tr></thead>'
    headings = []
    for label, key in columns:
        active = key == "discount"
        aria_sort = ' aria-sort="descending"' if active else ''
        pressed = 'true' if active else 'false'
        headings.append(
            f'<th scope="col"{aria_sort}><button type="button" class="frt-discount-sort" '
            f'data-frt-discount-sort="{key}" data-direction="desc" aria-pressed="{pressed}">'
            f'<span class="frt-sort-label">{label}</span><span class="frt-sort-icon" aria-hidden="true">'
            '<svg viewBox="0 0 12 12" focusable="false"><path d="M1 3.5h10L6 9z" fill="currentColor"/></svg>'
            '</span></button></th>')
    edit(html, old, '<thead><tr>' + ''.join(headings) + '<th scope="col">操作</th></tr></thead>')
    app = web / "app.js"
    edit(app, "function bindSortControl(prefix, filter, reload) {", r'''function bindDiscountHeaderSort(reload, state=APP_STATE.filters, root=document) {
  const buttons=Array.from(root.querySelectorAll('#tab-discounts [data-frt-discount-sort]'));
  function sync(){
    for(const button of buttons){
      const key=button.dataset.frtDiscountSort;
      const current=state.discountSort;
      const active=current===key+'_asc'||current===key+'_desc';
      const direction=active&&current.endsWith('_asc')?'asc':'desc';
      button.dataset.direction=direction;
      button.setAttribute('aria-pressed',String(active));
      const th=button.closest('th');
      if(active)th.setAttribute('aria-sort',direction==='asc'?'ascending':'descending');
      else th.removeAttribute('aria-sort');
      const label=button.querySelector('.frt-sort-label').textContent;
      button.setAttribute('aria-label',label+'：'+(active?'目前'+(direction==='asc'?'升冪':'降冪')+'，切換為'+(direction==='asc'?'降冪':'升冪'):'降冪排序'));
    }
  }
  for(const button of buttons){
    button.addEventListener('click',()=>{
      const key=button.dataset.frtDiscountSort;
      state.discountSort=key+(state.discountSort===key+'_desc'?'_asc':'_desc');
      sync();
      reload(1);
    });
  }
  sync();
}

function bindSortControl(prefix, filter, reload) {''')
    edit(app, "  bindSortControl('discount', 'discountSort', fetchDiscounts);",
         "  bindDiscountHeaderSort(fetchDiscounts);")



def apply_global_header_sort(web):
    """FRT global search always uses the existing location scope."""
    html = web / "index.html"
    source = html.read_text(encoding="utf-8")
    for pattern in (
        r'(?s)\s*<!-- 縣市選單 -->\s*<div class="relative">\s*<select id="global-city-select".*?</div>',
        r'(?s)\s*<!-- 排序選單 -->\s*<div[^>]*data-sort-control="global">.*?</div>',
    ):
        source, count = re.subn(pattern, '', source)
        if count != 1:
            raise RuntimeError("Expected exactly one global search control")
    html.write_text(source, encoding="utf-8")
    columns = ("店家", "商品", "實質單價", "地區", "商品上架日期", "優惠／說明", "商品狀態", "操作")
    old = '<thead><tr>' + ''.join(f'<th scope="col">{label}</th>' for label in columns) + '</tr></thead>'
    def button(label, key, direction="desc", secondary=False):
        active = key == "price"
        return (
            f'<button type="button" class="frt-global-sort{" frt-global-secondary" if secondary else ""}" '
            f'data-frt-global-sort="{key}" data-direction="{direction}" aria-pressed="{str(active).lower()}">'
            f'<span class="frt-sort-label">{label}</span><span class="frt-sort-icon" aria-hidden="true">'
            '<svg viewBox="0 0 12 12" focusable="false"><path d="M1 3.5h10L6 9z" fill="currentColor"/></svg>'
            '</span></button>')
    headings = (
        '<th scope="col">' + button("店家", "store_name", "asc") + button("評分", "rating", secondary=True) + '</th>',
        '<th scope="col">' + button("商品", "product_name", "asc") + '</th>',
        '<th scope="col" aria-sort="ascending">' + button("實質單價", "price", "asc") + '</th>',
        '<th scope="col">地區</th>',
        '<th scope="col">商品上架日期</th>',
        '<th scope="col">' + button("優惠／說明", "discount") + button("優惠優先", "promo_first", secondary=True) + '</th>',
        '<th scope="col">商品狀態</th>',
        '<th scope="col">操作</th>',
    )
    edit(html, old, '<thead><tr>' + ''.join(headings) + '</tr></thead>')
    app = web / "app.js"
    edit(app, "    globalCity: '全部',\n", "")
    edit(app, "  const cityFilter = APP_STATE.filters.globalCity || '全部';", "  const cityFilter = '全部';")
    edit(app, "  bindSortControl('global', 'globalSort', fetchGlobalProducts);\n  document.getElementById('global-city-select')?.addEventListener('change', e => {\n    APP_STATE.filters.globalCity = e.target.value;\n    fetchGlobalProducts(1);\n  });", "  bindGlobalHeaderSort(fetchGlobalProducts);")
    edit(app, "function renderGlobalProducts() {", "function renderGlobalProducts() {\n  syncGlobalHeaderSort();")
    edit(app, "function bindSortControl(prefix, filter, reload) {", r'''function syncGlobalHeaderSort(state=APP_STATE.filters, root=document) {
  const buttons=Array.from(root.querySelectorAll('#tab-global-search [data-frt-global-sort]'));
  const current=state.globalSort||'price_asc';
  for(const th of new Set(buttons.map(button=>button.closest('th'))))th.removeAttribute('aria-sort');
  for(const button of buttons){
    const key=button.dataset.frtGlobalSort;
    const special=key==='promo_first';
    const active=special?current===key:current===key+'_asc'||current===key+'_desc';
    const direction=active?(current.endsWith('_asc')?'asc':'desc'):(['price','store_name','product_name'].includes(key)?'asc':'desc');
    button.dataset.direction=direction;
    button.setAttribute('aria-pressed',String(active));
    if(active)button.closest('th').setAttribute('aria-sort',special?'other':direction==='asc'?'ascending':'descending');
    const label=button.querySelector('.frt-sort-label').textContent;
    button.setAttribute('aria-label',label+'：'+(special?'優惠優先':active?'目前'+(direction==='asc'?'升冪':'降冪')+'，切換排序方向':(direction==='asc'?'升冪':'降冪')+'排序'));
  }
}
function bindGlobalHeaderSort(reload, state=APP_STATE.filters, root=document) {
  for(const button of root.querySelectorAll('#tab-global-search [data-frt-global-sort]')){
    button.addEventListener('click',()=>{
      const key=button.dataset.frtGlobalSort;
      const current=state.globalSort||'price_asc';
      const initial=['price','store_name','product_name'].includes(key)?'asc':'desc';
      state.globalSort=key==='promo_first'?key: key+'_'+(current===key+'_asc'?'desc':current===key+'_desc'?'asc':initial);
      syncGlobalHeaderSort(state,root);
      reload(1);
    });
  }
  syncGlobalHeaderSort(state,root);
}

function bindSortControl(prefix, filter, reload) {''')
    with (web/"style.css").open("a", encoding="utf-8") as style:
        style.write(r"""
#tab-global-search .frt-global-sort{display:inline-flex;align-items:center;gap:6px;white-space:nowrap;color:inherit;font:inherit;background:transparent;border:0;padding:0;cursor:pointer;max-width:100%}
#tab-global-search .frt-global-secondary{display:flex;font-size:12px;margin-top:4px}
#tab-global-search .frt-sort-icon{display:inline-flex;align-items:center;justify-content:center;width:24px;height:22px;flex:none;border-radius:5px;background:#484848;color:#fff}
#tab-global-search .frt-sort-icon svg{width:12px;height:12px;display:block}
#tab-global-search .frt-global-sort[data-direction="asc"] svg{transform:rotate(180deg)}
#tab-global-search .frt-global-sort[aria-pressed="true"] .frt-sort-icon{background:#2563eb}
#tab-global-search .frt-global-sort:focus-visible{outline:2px solid #93c5fd;outline-offset:3px;border-radius:3px}
@media(min-width:1091px){
 html #tab-global-search .swiss-list-filters.frt-filter-bar{grid-template-columns:minmax(170px,2fr) repeat(3,minmax(115px,1fr)) auto!important;overflow:visible}
}
@media(max-width:900px){
 html #tab-global-search .swiss-list-table thead{display:block!important}
 html #tab-global-search .swiss-list-table thead tr{display:grid!important;grid-template-columns:repeat(auto-fit,minmax(min(100%,115px),1fr));gap:4px;padding:4px 8px}
 html #tab-global-search .swiss-list-table thead th{display:block;padding:0;min-width:0}
 html #tab-global-search .swiss-list-table thead th:not(:has(button)){display:none}
 html #tab-global-search .frt-global-sort{min-height:44px;width:100%;justify-content:center;font-size:13px;gap:5px}
 html #tab-global-search .frt-global-secondary{margin-top:0}
}
""")


def main():
    if not re.fullmatch(r"[a-f0-9]{40}", SHA):
        raise ValueError("FR web revision must be immutable")
    if DATASET.lower() != "hub-google/foodradar-tw":
        raise ValueError("FRT must use its own HF dataset")
    with tempfile.TemporaryDirectory() as tmp:
        checkout = Path(tmp) / "fr"
        subprocess.run(["git", "init", "-q", str(checkout)], check=True)
        # Prevent background maintenance racing with temporary checkout cleanup.
        subprocess.run(["git", "-C", str(checkout), "config", "gc.auto", "0"], check=True)
        subprocess.run(["git", "-C", str(checkout), "config", "maintenance.auto", "false"], check=True)
        subprocess.run(["git", "-C", str(checkout), "fetch", "-q", "--depth=1", "https://github.com/fafagoback/FoodRadar.git", SHA], check=True)
        subprocess.run(["git", "-C", str(checkout), "checkout", "-q", "--detach", "FETCH_HEAD"], check=True)
        if subprocess.check_output(["git","-C",str(checkout),"rev-parse","HEAD"],text=True).strip() != SHA:
            raise RuntimeError("FR revision mismatch")
        shutil.copytree(checkout/"web", ROOT/"web")
        (ROOT/"tests").mkdir(exist_ok=True)
        shutil.copy2(checkout/"tests"/"web_session_restore.cjs", ROOT/"tests"/"web_session_restore.cjs")
        (ROOT/"scripts").mkdir(exist_ok=True)
        shutil.copy2(checkout/"scripts"/"configure_sqlite_site.py", ROOT/"scripts"/"configure_sqlite_site.py")
        # Shared fixed-URL version builder, pinned separately from the FRT layout.
        version_core="b79df3d382dc3dfac0cd9121f58a1b8a97c3ebda"
        subprocess.run(["git","-C",str(checkout),"fetch","-q","--depth=1","https://github.com/fafagoback/FoodRadar.git",version_core],check=True)
        (ROOT/"scripts"/"build_sqlite_site_version.py").write_bytes(subprocess.check_output(["git","-C",str(checkout),"show",version_core+":scripts/build_sqlite_site_version.py"]))
        # Publication receipt helper follows the pinned pipeline core, not the web layout revision.
        core=CFG.get("fr_reader_sha",CFG["fr_core_sha"])
        if not re.fullmatch(r"[a-f0-9]{40}",core):
            raise ValueError("Invalid pinned FR core")
        subprocess.run(["git","-C",str(checkout),"fetch","-q","--depth=1","https://github.com/fafagoback/FoodRadar.git",core],check=True)
        (ROOT/"scripts"/"pages_release.py").write_bytes(subprocess.check_output(["git","-C",str(checkout),"show",core+":scripts/pages_release.py"]))
        # One canonical FR lifecycle; compose it after all geographic/UI overlays.
        canonical_app=subprocess.check_output(["git","-C",str(checkout),"show",core+":web/app.js"],text=True)
        (ROOT/"scripts"/"apply_fresh_dashboard.py").write_bytes(subprocess.check_output(["git","-C",str(checkout),"show",core+":scripts/apply_fresh_dashboard.py"]))
        (ROOT/"tests").mkdir(exist_ok=True)
        (ROOT/"tests"/"web_session_restore.cjs").write_bytes(subprocess.check_output(["git","-C",str(checkout),"show",core+":tests/web_session_restore.cjs"]))
        if CFG.get("v10_reader") is True:
            for name in ("sqlite-storage.js", "sqlite-catalog.js", "catalog-v10-engine.js", "catalog-v10-worker.js", "catalog-v10-client.js"):
                (ROOT/"web"/name).write_bytes(subprocess.check_output(["git","-C",str(checkout),"show",core+":web/"+name]))
    web=ROOT/"web"
    if CFG.get("v10_reader") is True:
        engine=web/"catalog-v10-engine.js"
        source=engine.read_text(encoding="utf-8")
        start=source.index("export function resolveScope(")
        end=source.index("export function decodeV10Block(",start)
        helper=re.sub(r"(?m)^export ", "", (ROOT/"frt/sql-serving/scope.mjs").read_text(encoding="utf-8"))
        seed=(ROOT/CFG["scan_points_csv"]).read_text(encoding="utf-8")
        wrapper="\nconst frtRegions=parseFRTRegions("+json.dumps(seed,ensure_ascii=False)+");const frtMeshCache=new WeakMap();\nexport function resolveScope(geos,points,observedByPoint,location){let mesh=frtMeshCache.get(points);if(!mesh){mesh=buildFRTTriangles(points,frtRegions,P.distance);frtMeshCache.set(points,mesh);}return resolveFRTScope(geos,points,observedByPoint,location,P.distance,mesh);}\n\n"
        engine.write_text(source[:start]+helper+wrapper+source[end:],encoding="utf-8")
    edit(web/"config.js", "SINGLE_POINT: true", "SINGLE_POINT: false")
    edit(web/"sqlite-storage.js", "hub-google/FoodRadar/resolve/main/", DATASET+"/resolve/main/")
    edit(ROOT/"scripts/build_sqlite_site_version.py", "fafagoback.github.io/FoodRadar/version.json", "fafagoback.github.io/FoodRadar-TW/version.json")
    html=web/"index.html"
    edit(html, 'id="frt-remember-location" type="checkbox"', 'id="frt-remember-location" type="checkbox" checked')
    # Explicit decimal keyboards and app-owned validation, without numeric placeholder ambiguity.
    edit(html, '<form id="frt-location-form">', '<form id="frt-location-form" novalidate>')
    edit(html, 'id="frt-lat" type="number" step="any" min="-90" max="90" placeholder="25.0330"', 'id="frt-lat" type="text" inputmode="decimal" autocomplete="off" autocapitalize="off" spellcheck="false" enterkeyhint="next" aria-describedby="frt-location-status"')
    edit(html, 'id="frt-lon" type="number" step="any" min="-180" max="180" placeholder="121.5654"', 'id="frt-lon" type="text" inputmode="decimal" autocomplete="off" autocapitalize="off" spellcheck="false" enterkeyhint="search" aria-describedby="frt-location-status"')
    # The global search header button is sticky; reveal the field even from
    # the bottom of a long result list, without forcing a phone's keyboard.
    edit(html, "  document.getElementById('btn-global-search')?.addEventListener('click',()=>switchTab('tab-global-search'));",
         """  document.getElementById('btn-global-search')?.addEventListener('click',event=>{
    switchTab('tab-global-search');
    const field=document.getElementById('global-search-input');
    if(!field)return;
    if(event.detail===0||matchMedia('(pointer:fine)').matches)field.focus({preventScroll:true});
    field.scrollIntoView({block:'center',behavior:matchMedia('(prefers-reduced-motion:reduce)').matches?'auto':'smooth'});
  });""")
    # A future FR pin may already include its own test-site SEO. Remove only
    # our marked additions before applying FRT's host-specific metadata.
    content = html.read_text(encoding="utf-8")
    content = re.sub(r"(?ms)^  <!-- FOODRADAR SEO START -->.*?^  <!-- FOODRADAR SEO END -->\n", "", content)
    content = re.sub(r"(?ms)^  <!-- FOODRADAR SEO INFO START -->.*?^  <!-- FOODRADAR SEO INFO END -->\n", "", content)
    content, title_count = re.subn(r"<title>[^<]*</title>", "<title>省錢怪獸</title>", content)
    if title_count != 1:
        raise RuntimeError("FR web contract changed: expected one title")
    html.write_text(content, encoding="utf-8")
    # FRT-only responsive layer: keep upstream FR and data pipeline untouched.
    edit(html, 'width=device-width, initial-scale=1.0', 'width=device-width, initial-scale=1.0, viewport-fit=cover')
    edit(html, '  <title>省錢怪獸</title>', '  <title>省錢怪獸</title>\n  <meta name="color-scheme" content="light">')
    # FRT has exactly one theme; remove the whole shared switch, not merely its icon.
    edit(html, "        <!-- 深色 / 淺色模式切換 -->\n        <button id=\"theme-toggle\" class=\"p-2 rounded-lg text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors\" title=\"切換深淺色主題\">\n          <i data-lucide=\"moon\" class=\"w-5 h-5 hidden dark:block\"></i>\n          <i data-lucide=\"sun\" class=\"w-5 h-5 block dark:hidden text-amber-500\"></i>\n        </button>\n", "")
    edit(html, '</body>', "\n<script>\n(function(){\n  // Read the real column headings, so mobile cards never lose their field labels.\n  document.querySelectorAll('.swiss-list-table').forEach(table=>{\n    const headings=Array.from(table.querySelectorAll('thead th'),th=>th.textContent.trim());\n    const body=table.tBodies[0];if(!body)return;\n    function labelRows(){for(const row of body.rows){if(row.cells.length!==headings.length)continue;\n      Array.from(row.cells).forEach((cell,i)=>cell.setAttribute('data-frt-label',headings[i]));\n    }}\n    labelRows();new MutationObserver(labelRows).observe(body,{childList:true,subtree:true});\n  });\n})();\n</script>"+'</body>')
    edit(web/"app-ui.js", "function initTheme() {\n  const isDark = localStorage.getItem('uber_radar_theme') === 'dark' ||\n    (!localStorage.getItem('uber_radar_theme') && window.matchMedia('(prefers-color-scheme: dark)').matches);\n\n  if (isDark) {\n    document.documentElement.classList.add('dark');\n  } else {\n    document.documentElement.classList.remove('dark');\n  }\n\n  document.getElementById('theme-toggle')?.addEventListener('click', () => {\n    const dark = document.documentElement.classList.toggle('dark');\n    localStorage.setItem('uber_radar_theme', dark ? 'dark' : 'light');\n    if (APP_STATE.chartInstance) {\n      const chart = APP_STATE.chartInstance;\n      for (const axis of Object.values(chart.options.scales)) {\n        axis.grid.color = dark ? 'rgba(255, 255, 255, 0.08)' : 'rgba(0, 0, 0, 0.05)';\n        axis.ticks.color = dark ? '#94a3b8' : '#64748b';\n      }\n      chart.update('none');\n    }\n  });\n}", "function initTheme() {\n  // FRT always uses the original light palette regardless of OS or previous settings.\n  document.documentElement.classList.remove('dark');\n  try { localStorage.removeItem('uber_radar_theme'); } catch (_) {}\n}")
    with (web/"style.css").open("a",encoding="utf-8") as style:
        style.write("\n/* FRT fluid layout: one theme root and no device-specific fixed page widths. */\nhtml {color-scheme:only light;--swiss-bg:#fafaf7;--swiss-ink:#181818;--swiss-muted:#505b60;--swiss-line:#c6c8c1;--frt-surface:#fff;--frt-accent:#047857}\nhtml body {background:var(--swiss-bg)!important;color:var(--swiss-ink)!important;min-height:100vh;min-height:100dvh}\nhtml body>header,html body>footer {background:var(--swiss-bg)!important;color:var(--swiss-ink)!important;border-color:var(--swiss-line)!important}\nhtml body>header {border-top:5px solid var(--swiss-red)!important}\nhtml body>header h1 {color:var(--swiss-ink);white-space:nowrap;line-height:1.2;font-size:clamp(18px,2.1vw,28px)}\nhtml body>footer {color:var(--swiss-muted)!important;padding-bottom:max(1rem,env(safe-area-inset-bottom))}\nhtml body>header>div {height:auto!important;min-height:64px;gap:8px;flex-wrap:wrap;padding-block:8px;padding-left:max(14px,env(safe-area-inset-left))!important;padding-right:max(14px,env(safe-area-inset-right))!important}\nbody>header>div>div {min-width:0}\nbody>header>div>div:last-child {flex:1 1 auto;justify-content:flex-end;flex-wrap:wrap;gap:6px}\nbody>header>div>div:last-child>* {margin:0!important}\n#btn-refresh,#btn-global-search {min-height:44px;flex-shrink:0}\n.header-feedback {color:var(--frt-accent);max-width:clamp(60px,15vw,180px)}\nmain {min-width:0;width:100%;padding-left:max(clamp(12px,2vw,24px),env(safe-area-inset-left))!important;padding-right:max(clamp(12px,2vw,24px),env(safe-area-inset-right))!important}\nmain>* {min-width:0;max-width:100%}\nmain>.grid {grid-template-columns:repeat(auto-fit,minmax(min(100%,140px),1fr))!important;gap:1px!important;background:var(--swiss-line);border:1px solid var(--swiss-line)}\nhtml main>.grid :is(#stat-card-discount,#stat-card-stores,#stat-card-products,#stat-card-promos) {min-width:0;min-height:80px;background:var(--swiss-bg)!important;border:0!important;padding:clamp(8px,1.4vw,18px)!important;overflow-wrap:anywhere}\nmain>.grid :is(#stat-card-discount,#stat-card-stores,#stat-card-products,#stat-card-promos) .flex {flex-wrap:wrap;gap:4px;min-width:0}\n#frt-location-panel {color:var(--swiss-ink);container-type:inline-size;min-width:0}\n#frt-location-panel :is(.location-intro p,.location-hint,.location-features) {color:var(--swiss-muted)}\n#frt-location-panel .location-intro h2 {font-size:clamp(23px,4vw,36px);overflow-wrap:anywhere}\n#frt-location-form,#frt-manual,#frt-location-panel .location-settings {max-width:100%;min-width:0}\n#frt-geolocate {background:#047857;min-width:0;width:min(100%,340px);font-size:clamp(16px,4vw,20px);padding-inline:12px}\nhtml.frt-location-ready #frt-geolocate {width:auto;min-height:44px}\n#frt-location-panel label {max-width:100%;min-width:0}\n#frt-radius,#frt-manual input {background:var(--frt-surface);color:var(--swiss-ink);border-color:var(--swiss-line);min-height:44px;font-size:16px}\n#frt-radius {width:65px}\n#frt-manual input {width:clamp(96px,27vw,145px);max-width:100%;min-width:0}\n#frt-manual input::placeholder {color:var(--swiss-muted);opacity:1}\n#frt-manual-toggle,#frt-search-location {min-height:44px;height:auto;max-width:100%;padding:8px 12px}\n#frt-manual-toggle {color:var(--swiss-ink)}\n#frt-search-location {background:#047857}\n#frt-location-status,.frt-load-feedback {color:var(--swiss-ink);max-width:100%;overflow-wrap:anywhere}\n#frt-location-panel .location-features span {white-space:normal}\n#frt-data-notice {width:100%;overflow-wrap:anywhere}\n@container (max-width:460px) {\n #frt-location-panel .location-settings {width:100%;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}\n #frt-location-panel .location-settings>label {justify-content:center;white-space:normal}\n #frt-manual-toggle {grid-column:1/-1;justify-content:center}\n #frt-manual:not([hidden]) {display:grid;width:100%;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}\n #frt-manual label {display:flex;flex-direction:column;align-items:stretch;text-align:left}\n #frt-manual input {width:100%}\n #frt-search-location {grid-column:1/-1}\n}\n.tab-content {container-type:inline-size;min-width:0}\n@media(max-width:900px) {\nhtml #tab-discounts .discount-filter-row,html #tab-stores .swiss-list-filters,html #tab-products .swiss-list-filters,html #tab-promos .swiss-list-filters,html #tab-global-search .swiss-list-filters {grid-template-columns:repeat(auto-fit,minmax(min(100%,180px),1fr))!important;overflow:visible;gap:8px}\nhtml .tab-content :is(.discount-filter-row,.swiss-list-filters)>* {grid-column:auto!important;min-width:0;max-width:100%}\nhtml .tab-content [data-sort-control] {flex-wrap:wrap!important;white-space:normal!important}\nhtml .tab-content [data-sort-control] select {flex:1 1 100px;min-width:0;max-width:100%}\nhtml .tab-content [data-sort-control] button {min-height:44px}\nhtml .tab-content :is(input,select) {min-width:0;max-width:100%;min-height:44px;color:var(--swiss-ink);background:var(--frt-surface)!important}\nhtml .tab-content :is(input,select)::placeholder {color:var(--swiss-muted);opacity:1}\nhtml .tab-content .discount-copy-button {min-height:44px;max-width:100%}\n@container (max-width:540px) {\n html .tab-content :is(.discount-filter-row,.swiss-list-filters)>div:first-child,html .tab-content :is(.discount-filter-row,.swiss-list-filters)>[data-sort-control] {grid-column:1/-1!important}\n html .tab-content :is(input,select) {font-size:16px!important}\n}\n}\n.swiss-table-wrap {max-width:100%;min-width:0}\n.swiss-deals-table :is(td,th) {overflow-wrap:anywhere}\n.swiss-deals-table td a {overflow-wrap:anywhere}\n.swiss-deals-table .deal-actions :is(a,button) {min-height:44px}\n@media(max-width:900px) {\n html .swiss-list-wrap {overflow:visible!important}\n html .swiss-list-table {display:block!important;min-width:0!important;width:100%}\n html .swiss-list-table :is(colgroup,thead) {display:none!important}\n html .swiss-list-table tbody {display:block!important;width:100%}\n html .swiss-list-table tr {display:grid!important;grid-template-columns:repeat(auto-fit,minmax(min(100%,140px),1fr));gap:8px 12px;padding:14px 0;border-bottom:1px solid var(--swiss-line)}\n html .swiss-list-table td {display:block!important;min-width:0;max-width:100%;padding:0!important;border:0;overflow-wrap:anywhere;white-space:normal;text-align:left}\n html .swiss-list-table td:nth-child(1),html .swiss-list-table td:nth-child(2),html .swiss-list-table td[colspan],html .swiss-list-table td.deal-actions {grid-column:1/-1}\n html .swiss-list-table td[data-frt-label]::before {content:attr(data-frt-label);display:block;color:var(--swiss-muted);font-size:12px;line-height:1.4;margin-bottom:2px;font-weight:500}\n html .swiss-list-table td.deal-actions {display:flex!important;justify-content:flex-end;flex-wrap:wrap;gap:12px}\n html .swiss-list-table td.deal-actions::before {display:none}\n html .swiss-list-table .deal-actions :is(a,button) {width:auto;white-space:normal;min-height:44px;padding:10px 0!important}\n html .swiss-deals-table .deal-actions {flex-wrap:wrap;min-width:0}\n}\n@media(max-width:600px) {\n html.frt-location-ready body>header>div>div:last-child {flex-basis:100%;justify-content:flex-end}\n html:not(.frt-location-ready) .header-feedback {display:none}\n html .tab-content :is(input,select) {font-size:16px!important}\n #price-history-modal .modal-content {padding:12px;max-height:calc(100dvh - 24px)}\n}\n@media (prefers-reduced-motion:reduce) {*,*::before,*::after {scroll-behavior:auto!important}}\n")
    # Compact loading controls and self-contained critical icons for FRT only.
    edit(html, "<i data-lucide=\"search\" class=\"w-4 h-4\"></i>", "<svg  class=\"frt-inline-icon\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\"><circle cx=\"11\" cy=\"11\" r=\"7\"/><path d=\"m16 16 4 4\"/></svg>")
    edit(html, "<i data-lucide=\"refresh-cw\" class=\"w-3.5 h-3.5\" id=\"refresh-icon\"></i>", "<svg id=\"refresh-icon\" class=\"frt-inline-icon\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\"><path d=\"M20 7v5h-5M4 17v-5h5M5 9a8 8 0 0 1 13-3l2 3M19 15a8 8 0 0 1-13 3l-2-3\"/></svg>")
    edit(html, "<i data-lucide=\"locate-fixed\"></i>", "<svg  class=\"frt-inline-icon\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\"><circle cx=\"12\" cy=\"12\" r=\"7\"/><circle cx=\"12\" cy=\"12\" r=\"2\"/><path d=\"M12 2v3m0 14v3M2 12h3m14 0h3\"/></svg>")
    edit(html, "<i data-lucide=\"sliders-horizontal\"></i>手動調整 <i data-lucide=\"chevron-down\"></i>", "<svg  class=\"frt-inline-icon\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\"><path d=\"M3 6h18M3 12h18M3 18h18\"/><circle cx=\"8\" cy=\"6\" r=\"2\" fill=\"var(--swiss-bg)\"/><circle cx=\"15\" cy=\"12\" r=\"2\" fill=\"var(--swiss-bg)\"/><circle cx=\"10\" cy=\"18\" r=\"2\" fill=\"var(--swiss-bg)\"/></svg>手動調整 <svg  class=\"frt-inline-icon\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\"><path d=\"m6 9 6 6 6-6\"/></svg>")
    edit(html, "<button id=\"btn-refresh\" class=", "<button id=\"btn-refresh\" type=\"button\" aria-label=\"更新資料\" title=\"更新資料\" class=")
    edit(html, "<label>搜尋範圍 <input id=\"frt-radius\"", "<label><span>範圍</span> <input id=\"frt-radius\"")
    edit(html, "<div class=\"frt-load-feedback\" aria-atomic=\"false\">", "<div class=\"frt-load-feedback\" aria-atomic=\"false\"><span class=\"frt-loading-spinner\" aria-hidden=\"true\"></span>")
    with (web/"style.css").open("a",encoding="utf-8") as style:
        style.write("\n/* FRT compact mobile loading UI: retain text, color and the existing pulse. */\n.frt-inline-icon {display:inline-block;flex:0 0 auto;width:18px;height:18px;vertical-align:middle}\n#btn-global-search,#btn-refresh {align-items:center;justify-content:center}\n#frt-geolocate {display:inline-flex;align-items:center;justify-content:center}\n#frt-manual-toggle {display:inline-flex;align-items:center;justify-content:center}\n#frt-location-form .frt-load-feedback {display:flex;align-items:center;justify-content:center;flex-wrap:wrap;gap:5px;line-height:1.5;font-size:13px;min-width:0}\n#frt-location-form .frt-load-feedback:not(:has(#frt-load-status:not(:empty))) {display:none}\n.frt-loading-spinner {display:none;width:15px;height:15px;border:2px solid var(--swiss-line);border-top-color:var(--frt-accent);border-radius:50%;flex:0 0 auto}\n.frt-load-feedback:has(#frt-load-status.frt-loading-text) .frt-loading-spinner {display:inline-block;animation:frt-refresh-spin .85s linear infinite}\n#frt-load-seconds {font-variant-numeric:tabular-nums}\n@media(max-width:600px) {\nhtml .radar-card :is(#stat-big-discounts,#stat-new-stores,#stat-new-products,#stat-promotions).frt-loading-text {font-size:18px!important;line-height:1.35;white-space:nowrap;letter-spacing:0}\nhtml .radar-card :is(#stat-max-savings,#stat-total-stores).frt-loading-text {font-size:12px}\n}\n@media(max-width:900px) {\nhtml.frt-location-loading .tab-content:not(.hidden) .swiss-table-wrap>table,\nhtml.frt-initial-loading .tab-content:not(.hidden) .swiss-table-wrap>table {display:none!important}\nhtml.frt-location-loading .tab-content:not(.hidden) .swiss-table-wrap::after,\nhtml.frt-initial-loading .tab-content:not(.hidden) .swiss-table-wrap::after {\n content:\"\";display:block;height:228px;margin-top:10px;\n background-image:linear-gradient(var(--swiss-line),var(--swiss-line)),linear-gradient(var(--swiss-line),var(--swiss-line)),linear-gradient(var(--swiss-line),var(--swiss-line)),linear-gradient(var(--swiss-line),var(--swiss-line));\n background-size:35% 8px,73% 13px,48% 9px,100% 1px;\n background-position:0 10px,0 28px,0 50px,0 75px;background-repeat:no-repeat;\n /* The row pattern repeats vertically at 76px without inventing data. */\n background-image:repeating-linear-gradient(to bottom,transparent 0 75px,var(--swiss-line) 75px 76px),repeating-linear-gradient(to bottom,transparent 0 10px,var(--swiss-line) 10px 18px,transparent 18px 76px),repeating-linear-gradient(to bottom,transparent 0 28px,var(--swiss-line) 28px 41px,transparent 41px 76px),repeating-linear-gradient(to bottom,transparent 0 50px,var(--swiss-line) 50px 59px,transparent 59px 76px);\n background-size:100% 100%,35% 100%,73% 100%,48% 100%;background-position:0 0;opacity:.65;animation:frt-loading-pulse 1.5s ease-in-out infinite\n}\n}\n@media(max-width:600px) {\n html body>header>div {display:flex;flex-wrap:nowrap;min-height:58px;gap:6px;padding-block:6px;position:relative}\n html body>header>div>div:first-child {display:flex;align-items:center;flex:1 1 auto;min-width:0;gap:6px}\n html body>header>div>div:first-child>* {margin:0!important}\n html body>header .monster-logo {width:32px;height:32px;flex:none}\n html body>header h1 {font-size:clamp(16px,4.5vw,19px)}\n html body>header>div>div:last-child,html.frt-location-ready body>header>div>div:last-child {display:flex;flex:0 0 auto;flex-wrap:nowrap;gap:4px;align-items:center}\n html body>header>div>div:last-child>div:has(#batch-time-text) {display:none!important}\n html #btn-global-search,html #btn-refresh,html #theme-toggle {display:inline-flex;flex:none;min-height:44px;padding:0 6px!important;font-size:12px}\n html #btn-refresh,html #theme-toggle {width:44px;min-width:44px}\n html #btn-refresh span {display:none!important}\n html #btn-global-search span {white-space:nowrap}\n html #btn-global-search .frt-inline-icon {width:15px;height:15px}\n html #theme-toggle {border:0!important}\n html .header-feedback {position:absolute;top:100%;right:12px;background:var(--frt-surface);padding:4px 8px;max-width:calc(100% - 24px);z-index:1}\n html:has(#frt-location-status:not(:empty)) .header-feedback {display:none}\n html:not(.frt-location-ready) .header-feedback {display:none}\n html.frt-location-ready #frt-location-panel {padding:8px 0 12px;margin:0 auto 12px}\n html.frt-location-ready #frt-location-form {gap:6px 8px;justify-content:center}\n html.frt-location-ready #frt-geolocate {margin:0;min-height:44px;padding:0 12px;font-size:14px}\n html #frt-location-panel .location-settings {display:flex;width:100%;flex-wrap:wrap;gap:4px 10px;justify-content:center;align-items:center;margin:0;font-size:12px}\n html #frt-location-panel .location-settings>label {display:inline-flex;align-items:center;justify-content:center;white-space:nowrap;gap:4px;min-height:44px}\n html #frt-radius {width:44px;min-height:38px;padding:2px;font-size:16px}\n html #frt-manual-toggle {width:auto;grid-column:auto;font-size:12px;padding:5px 7px;min-height:44px;gap:3px;white-space:nowrap}\n html #frt-manual-toggle .frt-inline-icon {width:13px;height:13px}\n html #frt-location-form .frt-load-feedback {flex:0 0 100%;margin-top:3px;font-size:13px;min-height:22px}\n html.frt-location-ready main>.grid {margin:0 0 12px;grid-template-columns:repeat(2,minmax(0,1fr))!important}\n html main>.grid :is(#stat-card-discount,#stat-card-stores,#stat-card-products,#stat-card-promos) {min-height:82px;padding:10px!important}\n html main>.grid .radar-card .mt-3 {margin-top:8px}\n html main>.grid .radar-card>div:first-of-type {min-width:0}\n}\n@media(max-width:350px) {\n html #btn-global-search {width:44px;min-width:44px}\n html #btn-global-search span {position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}\n}\n@media(prefers-reduced-motion:reduce) {\n .frt-load-feedback:has(#frt-load-status.frt-loading-text) .frt-loading-spinner,\n html.frt-location-loading .tab-content:not(.hidden) .swiss-table-wrap::after,\n html.frt-initial-loading .tab-content:not(.hidden) .swiss-table-wrap::after {animation:none}\n}\n")
    # Keep desktop sort controls in one flex row; avoid mobile sizing leaking into tables.
    with (web/"style.css").open("a",encoding="utf-8") as style:
        style.write("\n/* Wide layouts keep the original single-line Swiss toolbar. */\n@media(min-width:901px) {\n html .tab-content :is(.discount-filter-row,.swiss-list-filters) [data-sort-control] {\n   display:flex!important;flex-wrap:nowrap!important;align-items:center;gap:6px;white-space:nowrap!important;min-width:0\n }\n html .tab-content :is(.discount-filter-row,.swiss-list-filters) [data-sort-control] label {flex:0 0 auto;white-space:nowrap}\n html .tab-content :is(.discount-filter-row,.swiss-list-filters) [data-sort-control] select {flex:1 1 0;min-width:0;width:0;max-width:100%}\n html .tab-content :is(.discount-filter-row,.swiss-list-filters) [data-sort-control] button {flex:0 0 auto;white-space:nowrap}\n html .swiss-deals-table .deal-actions :is(a,button) {min-height:30px}\n}\n@media(min-width:1091px) {\n html #tab-discounts .discount-filter-row {grid-template-columns:minmax(170px,2fr) minmax(140px,1fr) minmax(155px,1fr) minmax(242px,1.7fr) auto!important;align-items:center}\n}\n@media(min-width:901px) and (max-width:1090px) {\n html :is(#tab-products,#tab-global-search) .swiss-list-filters {grid-template-columns:repeat(2,minmax(0,1fr))!important;overflow:visible}\n html :is(#tab-products,#tab-global-search) .swiss-list-filters [data-sort-control] {grid-column:1/-1!important}\n}\n")
    edit(html, 'id="frt-radius" aria-label="搜尋半徑（公里）" type="number" min="0.1" max="100" step="any" value="5"', 'id="frt-radius" aria-label="搜尋半徑（公里）" type="number" inputmode="decimal" min="0.1" max="5" step="any" value="3" aria-describedby="frt-location-status"')
    edit(web/"app.js", "radiusKm: 5,", "radiusKm: 3,")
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
    edit(html, '<section id="frt-location-panel" aria-label="位置設定">', """<section id="frt-location-panel" aria-label="位置設定">
      <p id="frt-location-startup" class="frt-loading-text" role="status">讀取中…</p>""")
    edit(html, '  <script src="frt-location.js"></script>\n', "")
    edit(html, '<script src="app.js"></script>', '<script src="app.js" onerror="if(typeof frtFinishLocationStartup===\'function\')frtFinishLocationStartup()"></script>')
    edit(html, "</head>", """<script src="frt-location.js"></script><style>
      html:not(.frt-location-ready) main > :not(#frt-location-panel):not(#frt-data-notice),
      html:not(.frt-location-ready) #btn-global-search,
      html:not(.frt-location-ready) #btn-refresh,
      html:not(.frt-location-ready) #batch-time-text {display:none!important}
      #frt-data-notice.hidden {display:none!important}
      #frt-location-startup {display:none}
      html.frt-location-restoring #frt-location-panel>:not(#frt-location-startup) {display:none!important}
      html.frt-location-restoring #frt-location-startup {display:block}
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
    edit(web/"app.js", "async function getCatalogClient() {", "async function getCatalogClient() {\n  if (!frtHasLocation() || window.FRT_DATA_PENDING) throw Error('請先設定搜尋位置並等待正式資料');")
    edit(web/"app.js", "function showDatabaseUnavailable(error, gridId) {", "function showDatabaseUnavailable(error, gridId) {\n  if (!hasDashboardSnapshot()) frtShowDataNotice('error', error);")
    edit(web/"app.js", "async function loadDashboardData() {", "async function loadDashboardData() {\n  if (!frtHasLocation() || window.FRT_DATA_PENDING) return false;")
    # The common FR app already passes locationFilter to all five catalog queries.
    edit(web/"app.js", "      latest_batch_formatted: meta.latest_processed_at || formatBatchDate(meta.latest_batch),", "      latest_batch_formatted: meta.latest_processed_at || formatBatchDate(meta.latest_batch),\n      discovery_started_at: meta.discovery_started_at || null,")
    edit(web/"app.js", "function updateStatsUI(stats) {", "function formatDiscoveryUpdateTime(value) {\n  if (!value || !/^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(?:\\.\\d+)?(?:Z|[+-]\\d{2}:\\d{2})$/.test(String(value))) return '更新時間尚未記錄';\n  const date = new Date(value);\n  if (Number.isNaN(date.getTime())) return '更新時間尚未記錄';\n  const formatter = new Intl.DateTimeFormat('en-US', {\n    timeZone: 'Asia/Taipei', year: 'numeric', month: '2-digit', day: '2-digit',\n    hour: '2-digit', minute: '2-digit', hourCycle: 'h23'\n  });\n  const parts = Object.fromEntries(formatter.formatToParts(date).map(({type, value}) => [type, value]));\n  return `更新至${parts.year}/${parts.month}/${parts.day} ${parts.hour}:${parts.minute}`;\n}\n\nfunction updateStatsUI(stats) {")
    edit(web/"app.js", "  document.getElementById('batch-time-text').textContent = formatDisplayBatchTime(stats.latest_batch_formatted || stats.latest_batch);", "  document.getElementById('batch-time-text').textContent = stats.intelligence_unavailable ? '資料載入失敗' : formatDiscoveryUpdateTime(stats.discovery_started_at);")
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
    edit(web/"app.js", "    const [meta, summary] = await Promise.all([client.metadata(APP_STATE.locationFilter), client.fastSummary(APP_STATE.locationFilter)]);\n    const exactDiscountCount = await client.discountCount({\n      keyword: APP_STATE.filters.discountSearch.trim(),\n      minDiscount: APP_STATE.filters.discountMinPct,\n      minSavings: APP_STATE.filters.discountMinSavings,\n      location: APP_STATE.locationFilter\n    });\n    if (await fetchDiscounts(APP_STATE.discountsPage || 1) !== true) return false;\n    APP_STATE.discountsTotal = exactDiscountCount;\n    APP_STATE.loadedTabs = new Set(['tab-discounts']);", "    const scope = dashboardScope();\n    const {meta, summary} = await client.scopedOverview(APP_STATE.locationFilter);\n    if (scope !== dashboardScope()) return false;\n    const defaultDiscountFilter = !APP_STATE.filters.discountSearch.trim() && Number(APP_STATE.filters.discountMinPct) === 30 && Number(APP_STATE.filters.discountMinSavings) === 0;\n    if (!defaultDiscountFilter && await fetchDiscounts(APP_STATE.discountsPage || 1) !== true) return false;\n    if (scope !== dashboardScope()) return false;")
    edit(web/"app.js", "      big_discounts_count: Number(APP_STATE.discountsTotal || 0),", "      big_discounts_count: Number(defaultDiscountFilter ? summary.deals : APP_STATE.discountsTotal), ")
    edit(web/"app.js", "    rememberDashboard();\n    return true;\n  } catch (error) {\n    return showDatabaseUnavailable(error);\n  }", "    // All statistics are published together. Default counts are precomputed; only product details remain.\n    if (defaultDiscountFilter && await fetchDiscounts(APP_STATE.discountsPage || 1) !== true) return false;\n    if (scope !== dashboardScope()) return false;\n    APP_STATE.loadedTabs.add('tab-discounts');\n    rememberDashboard();\n    return true;\n  } catch (error) {\n    return showDatabaseUnavailable(error);\n  }")
    edit(web/"app.js", "async function fetchDiscounts(page = 1) {", "async function fetchDiscounts(page = 1, onCount = null) {")
    edit(web/"app.js", "      sort: discountSort,\n      location: APP_STATE.locationFilter\n    });", "      sort: discountSort,\n      location: APP_STATE.locationFilter,\n      onCount: typeof onCount === 'function' ? onCount : undefined,\n      shouldCount: () => requestId === discountsSearchSequence\n    });")
    html.write_text(html.read_text(encoding="utf-8").replace("載入中...","讀取中..."),encoding="utf-8")
    if CFG.get("v10_reader") is True:
        edit(web/"app.js", "'./sqlite-catalog.js'", "'./catalog-v10-client.js'")
        edit(web/"app.js", """+ escapeHtml(name || address) + '</a>';""", """+ escapeHtml(name || address) + '</a>' + (row.delivery_observed_outside_radius ? ' <small title="搜尋半徑內至少三個不同探索點曾共同觀測，實際配送以 Uber Eats 為準">遠距觀測</small>' : '');""")
        # Candidate mode is opt-in and never modifies the production pointer.
        if os.getenv("FRT_V10_CANDIDATE") == "1":
            edit(web/"config.js", 'HF_SQLITE_POINTER: "DB/current.json"', 'HF_SQLITE_POINTER: "DB/v10-candidate.json", V10_CANDIDATE: true')
    apply_seo(web)
    import sys
    sys.path.insert(0,str(ROOT/"scripts"))
    from apply_fresh_dashboard import apply_fresh_dashboard
    apply_fresh_dashboard(web,canonical_app)
    edit(web/"app.js", "  document.getElementById('btn-refresh')?.addEventListener('click', () => {\n    window.location.reload();\n  });", "  // Never leave an old batch timestamp visible during refresh or BFCache restore.\n  const clearUpdateTime = () => {\n    const el = document.getElementById('batch-time-text');\n    if (el) el.textContent = '讀取中…';\n  };\n  document.getElementById('btn-refresh')?.addEventListener('click', () => {\n    clearUpdateTime();\n    window.location.reload();\n  });\n  window.addEventListener('pagehide', clearUpdateTime);\n  window.addEventListener('pageshow', event => {\n    if (!event.persisted) return;\n    clearUpdateTime();\n    window.location.reload();\n  });")
    edit(web/"app.js", "  initFRTLocation();\n", "  try { initFRTLocation(); } finally { if(typeof frtFinishLocationStartup==='function')frtFinishLocationStartup(); }\n")
    # Copy the rendered table, never the prior in-memory discount result.
    app_path=web/"app.js"
    app_source=app_path.read_text(encoding="utf-8")
    start=app_source.index("async function copyDiscountTable(){")
    end=app_source.index("async function copyListTable(", start)
    app_path.write_text(app_source[:start]+app_source[end:], encoding="utf-8")
    edit(html, "()=>copyDiscountTable()", "()=>copyListTable('discounts-grid')")
    edit(app_path, """  const table = body?.closest('table');
  const rows = [...(body?.rows || [])].filter(row=>row.cells.length>1);
  if (!table || !rows.length) {showToast('沒有可複製的資料','請先完成搜尋。','info',2000);return;}""", """  if (body?.getAttribute('aria-busy')==='true') {showToast('資料讀取中','請等目前搜尋完成後再複製。','info',2000);return;}
  const header=body?.closest('table')?.tHead?.rows[0];
  const rows=header&&body.getClientRects().length
    ? Array.from(body.rows).filter(row=>row.cells.length===header.cells.length) : [];
  if (!rows.length) {showToast('沒有可複製的資料','請先完成搜尋。','info',2000);return;}""")
    edit(app_path, "cells(table.tHead.rows[0])", "cells(header)")

    # A visible submit control makes the shared pager usable on touch keyboards.
    ui=web/"app-ui.js"
    edit(ui, """      <div class="flex items-center gap-1 ml-1 text-slate-400">
        <span>跳至</span>
        <input type="number" min="1" max="${totalPages}" class="w-12 px-1 py-0.5 text-center font-mono rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-100 text-xs" onkeydown="if(event.key==='Enter'){const v=parseInt(this.value);if(v>=1&&v<=${totalPages})${onPageChange}(v);}" placeholder="${currentPage}">
        <span>頁</span>
      </div>""", """      <form data-frt-page-jump class="flex items-center gap-1 ml-1 text-slate-500 dark:text-slate-400">
        <label for="${containerId}-jump-page">跳至</label>
        <input id="${containerId}-jump-page" aria-label="前往頁碼" type="number" inputmode="numeric" min="1" max="${totalPages}" step="1" required class="w-20 px-1 py-1 text-center font-mono rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-100 text-xs" placeholder="${currentPage}">
        <button type="submit" class="px-2.5 py-1 rounded-lg border border-emerald-700 text-emerald-800 dark:border-emerald-400 dark:text-emerald-300 font-semibold">跳頁</button>
      </form>""")
    edit(ui, """  html += `</div></div>`;
  container.innerHTML = html;
}""", """  html += `</div></div>`;
  container.innerHTML = html;
  const jump=container.querySelector('[data-frt-page-jump]');
  jump?.addEventListener('submit',event=>{
    event.preventDefault();
    const page=jump.querySelector('input').valueAsNumber;
    if(!Number.isSafeInteger(page)||page<1||page>totalPages||page===currentPage)return;
    window[onPageChange]?.(page);
  });
}""")
    with (web/"style.css").open("a",encoding="utf-8") as style:
        style.write("\n@media(max-width:767px) {[data-frt-page-jump] :is(input,button) {min-height:44px}}\n")

    # Scope dialog interaction to FRT; fetching/parsing the price history is unchanged.
    history=web/"app-history.js"
    edit(history, "let priceHistorySequence = 0;", """let priceHistorySequence = 0;
let frtHistoryInteraction=null;
function frtOpenHistoryInteraction(modal,opener){
  if(!frtHistoryInteraction){
    const background=[...document.querySelectorAll('body > :is(header,main,footer)')].filter(el=>!el.inert);
    opener=opener||document.activeElement;
    frtHistoryInteraction={opener,panel:opener?.closest('.tab-content'),background};
    background.forEach(el=>{el.inert=true;});
    document.documentElement.classList.add('frt-history-open');
  }
  (modal.querySelector('#modal-close-btn')||modal).focus({preventScroll:true});
}
function frtCloseHistoryInteraction(){
  if(!frtHistoryInteraction)return;
  const {opener,panel,background}=frtHistoryInteraction;
  frtHistoryInteraction=null;
  background.forEach(el=>{el.inert=false;});
  document.documentElement.classList.remove('frt-history-open');
  const target=[opener,panel,document.getElementById('btn-global-search'),document.getElementById('frt-address')]
    .find(el=>el?.isConnected&&el.getClientRects().length&&!el.closest('[inert]'));
  if(panel&&target===panel&&!panel.hasAttribute('tabindex'))panel.tabIndex=-1;
  target?.focus({preventScroll:true});
}
function frtTrapHistoryTab(event){
  if(event.key!=='Tab'||!frtHistoryInteraction)return;
  const modal=document.getElementById('price-history-modal');
  const stops=[...modal.querySelectorAll('button:not([disabled]),a[href],[tabindex]')]
    .filter(el=>el.tabIndex>=0&&el.getClientRects().length);
  const current=stops.indexOf(document.activeElement);
  if(current===-1||event.shiftKey&&current===0||!event.shiftKey&&current===stops.length-1){
    event.preventDefault();
    (stops[event.shiftKey?stops.length-1:0]||modal).focus({preventScroll:true});
  }
}""")
    edit(history, "storeName, orderUrl, storeAddress = '') {", "storeName, orderUrl, storeAddress = '', opener = null) {")
    edit(history, "  modal.classList.add('flex');", "  modal.classList.add('flex');\n  frtOpenHistoryInteraction(modal,opener);")
    edit(history, """      modal.classList.add('hidden');
      modal.classList.remove('flex');
      return;""", """      hidePriceHistoryModal();
      return;""")
    edit(history, "  modal.classList.remove('flex');", "  modal.classList.remove('flex');\n  frtCloseHistoryInteraction();")
    edit(html, 'id="price-history-modal" role="dialog"', 'id="price-history-modal" role="dialog" tabindex="-1"')
    edit(web/"app.js", "    if (e.key === 'Escape') hidePriceHistoryModal();",
         "    if (e.key === 'Escape') hidePriceHistoryModal();\n    else frtTrapHistoryTab(e);")
    edit(web/"app.js", "showPriceHistoryModal(...args);", "showPriceHistoryModal(...args,element);")
    with (web/"style.css").open("a",encoding="utf-8") as style:
        style.write("\nhtml.frt-history-open {overflow:hidden}\n#price-history-modal .modal-content {overscroll-behavior:contain}\n")
    # Keep the existing card layout and click handlers; pointer, keyboard, and
    # assistive-technology activation all use the same native button click.
    for key, label, tab, stats in (
        ("discount", "查看 7 天低價", "discounts", "stat-big-discounts stat-max-savings"),
        ("stores", "查看新進駐店家", "stores", "stat-new-stores stat-total-stores"),
        ("products", "查看老店新菜", "products", "stat-new-products"),
        ("promos", "查看折扣活動", "promos", "stat-promotions"),
    ):
        opening = re.search(rf'<div id="stat-card-{key}"[^\n]*>\n', html.read_text(encoding="utf-8"))
        if opening is None:
            raise RuntimeError(f"FR web contract changed: missing overview card {key}")
        edit(html, opening[0], opening[0] +
             f'        <button type="button" class="frt-overview-action" aria-label="{label}" '
             f'aria-controls="tab-{tab}" aria-describedby="{stats}"></button>\n')
    with (web/"style.css").open("a", encoding="utf-8") as style:
        style.write("\n.frt-overview-action{position:absolute;inset:0;z-index:1;width:100%;height:100%;background:transparent;border:0;padding:0;cursor:pointer}\n"
                    ".frt-overview-action:focus-visible{outline:2px solid var(--swiss-ink);outline-offset:-3px}\n")
    # SQL serving is explicitly enabled only after hosted parity and capacity validation.
    sql_serving=CFG.get("sql_serving") or {}
    cf_static=os.environ.get("FRT_DEPLOY_MODE","").strip().lower()=="cf-static"
    if sql_serving.get("enabled") is True:
        client_src=ROOT/"frt/cf-static/static-catalog-client.js" if cf_static else ROOT/"frt/sql-serving/catalog-client.js"
        shutil.copy2(client_src,web/"frt-sql-client.js")
        edit(web/"app.js","'./catalog-v10-client.js'","'./frt-sql-client.js'")
        app_path=web/"app.js"
        # The card describes the geographic overview, not one tab's filter.
        # Its total and maximum must come from the same scoped overview response.
        edit(app_path, """    const defaultDiscountFilter = !APP_STATE.filters.discountSearch.trim() && Number(APP_STATE.filters.discountMinPct) === 30 && Number(APP_STATE.filters.discountMinSavings) === 0;
    if (!defaultDiscountFilter && await fetchDiscounts(APP_STATE.discountsPage || 1) !== true) return false;
    if (scope !== dashboardScope()) return false;
""", "")
        edit(app_path, "Number(defaultDiscountFilter ? summary.deals : APP_STATE.discountsTotal)", "Number(summary.deals || 0)")
        edit(app_path, """  const statMaxSavingsEl = document.getElementById('stat-max-savings');
  if (statMaxSavingsEl && items.length > 0) {
    const maxSavings = Number(APP_STATE.stats?.max_savings_twd || 0);
    statMaxSavingsEl.textContent = maxSavings > 0 ? `現省最高 ${window.UBER_DATA_CONTRACT.unitMoney(maxSavings)}` : '暫無資料';
  }

""", "")
        edit(app_path, "stats.max_savings_twd > 0 ? `現省最高 $${stats.max_savings_twd}`",
             "stats.max_savings_twd > 0 ? `現省最高 ${window.UBER_DATA_CONTRACT.unitMoney(stats.max_savings_twd)}`")
        edit(app_path, """    // All statistics are published together. Default counts are precomputed; only product details remain.
    if (defaultDiscountFilter && await fetchDiscounts(APP_STATE.discountsPage || 1) !== true) return false;
    if (scope !== dashboardScope()) return false;
    APP_STATE.loadedTabs.add('tab-discounts');
    return true;""", """    if(frtReadyScope===null)APP_STATE.loadedTabs.delete('tab-discounts');
    frtReadyScope = scope;
    return (await frtLoadShownPanel()) !== false;""")
        edit(app_path, """      if (!APP_STATE.loadedTabs.has(target)) {
        APP_STATE.loadedTabs.add(target);
        const loader = ({
          'tab-discounts': fetchDiscounts,
          'tab-stores': fetchNewStores,
          'tab-products': fetchNewProducts,
          'tab-promos': fetchPromotions,
          'tab-global-search': fetchGlobalProducts
        })[target];
        if (loader) {
          Promise.resolve(loader(1)).then(result => {
            if (result === false) APP_STATE.loadedTabs.delete(target);
          }).catch(err => {
            APP_STATE.loadedTabs.delete(target);
            console.error(err);
          });
        }
      }""", """      frtLoadShownPanel().catch(err => console.error(err));""")
        for tab,page_field in (("tab-stores","storesPage"),("tab-products","productsPage")):
            edit(app_path, f"    APP_STATE.loadedTabs.delete('{tab}');\n    switchTab('{tab}');",
                 f"    APP_STATE.{page_field}=1;\n    APP_STATE.loadedTabs.delete('{tab}');\n    frtPanelLoads.delete('{tab}');\n    switchTab('{tab}');")
        edit(app_path, """    globalInput.addEventListener('input', debounce(e => {
      APP_STATE.filters.globalSearch = e.target.value;
      fetchGlobalProducts(1);
    }, 150));
    globalInput.addEventListener('keydown', e => {
      if (e.key === 'Enter') {
        APP_STATE.filters.globalSearch = e.target.value;
        fetchGlobalProducts(1);
      }
    });""", """    let keywordTimer,pendingKeyword,pendingSearch;
    const search=()=>{
      clearTimeout(keywordTimer);
      const value=globalInput.value;
      if(pendingSearch && pendingKeyword===value)return;
      pendingKeyword=value;
      APP_STATE.filters.globalSearch=value;
      const task=fetchGlobalProducts(1);
      pendingSearch=task;
      task.finally(()=>{if(pendingSearch===task)pendingSearch=null;});
    };
    const schedule=e=>{
      clearTimeout(keywordTimer);
      if(!e.isComposing)keywordTimer=setTimeout(search,300);
    };
    globalInput.addEventListener('input',schedule);
    globalInput.addEventListener('compositionstart',()=>clearTimeout(keywordTimer));
    globalInput.addEventListener('compositionend',schedule);
    globalInput.addEventListener('keydown',e=>{
      if(e.key==='Enter' && !e.isComposing)search();
    });""")
        product_panels=(
            ("discounts","tab-discounts","requestId === discountsSearchSequence","discounts-grid"),
            ("newProducts","tab-products","requestId === newProductsSearchSequence","new-products-grid"),
            ("promos","tab-promos","requestId === promotionsRequestSequence","promos-grid"),
            ("global","tab-global-search","sequence === globalSearchSequence","global-products-grid"),
        )
        for kind,tab,sequence,grid in product_panels:
            # Compare the input directly during the inherited debounce gap.
            typed=" && document.getElementById('global-search-input')?.value.trim() === rawSearch" if kind=="global" else ""
            edit(app_path, f"      kind: '{kind}',", f"      kind: '{kind}',\n      isCurrent: () => {sequence} && frtPanelIsCurrent('{tab}'){typed},")
            err=f"return showDatabaseUnavailable(err, '{grid}');"
            guard=f"return err?.name === 'FRTStaleProductRequest' || !frtPanelIsCurrent('{tab}') ? undefined : showDatabaseUnavailable(err, '{grid}');"
            edit(app_path, err, guard)
        # An input debounce can finish after the user leaves a loaded panel.
        # Record the new page intent but never render or query a hidden panel.
        for tab,renderer,page_field in (
            ("tab-discounts","renderDiscounts","discountsPage"),("tab-stores","renderNewStores","storesPage"),
            ("tab-products","renderNewProducts","productsPage"),("tab-promos","renderPromotions","promosPage"),
            ("tab-global-search","renderGlobalProducts","globalPage"),
        ):
            edit(app_path, f"  APP_STATE.{page_field} = page;\n", "")
            edit(app_path, f"  setViewLoading('{tab}');",
                 f"  if(!frtStartPanelQuery('{tab}',page))return;\n  setViewLoading('{tab}');")
            edit(app_path, f"    {renderer}();", f"    {renderer}();\n    APP_STATE.loadedTabs.add('{tab}');")
        edit(app_path, "    if (sequence !== storeSearchSequence) return;",
             "    if (sequence !== storeSearchSequence || !frtPanelIsCurrent('tab-stores')) return;")
        edit(app_path, "    if (sequence === storeSearchSequence) return showDatabaseUnavailable(err, 'new-stores-grid');",
             "    if (sequence === storeSearchSequence && frtPanelIsCurrent('tab-stores')) return showDatabaseUnavailable(err, 'new-stores-grid');")
        # Keep the failed panel's page/filter recoverable without a full refresh.
        edit(app_path, "  const message = /查詢範圍過大/.test(String(error?.message || ''))",
             "  const scopeTooWide = /查詢範圍過大/.test(String(error?.message || ''));\n  const message = scopeTooWide")
        edit(app_path, "        row.appendChild(td);el.appendChild(row);",
             "        if(gridId&&tab&&!scopeTooWide)frtAppendQueryRetry(td,tab);\n        row.appendChild(td);el.appendChild(row);")
        edit(app_path, "        hint.textContent=message;el.append(hint);",
             "        hint.textContent=message;\n        if(gridId&&tab&&!scopeTooWide)frtAppendQueryRetry(hint,tab);\n        el.append(hint);")
        with (web/"app.js").open("a",encoding="utf-8") as app:
            app.write(r'''
let frtScopeRefresh=null;
let frtPendingGeneration=null;
let frtRetriedGeneration=null;
let frtReadyScope=null;
const frtPanelLoads=new Map();
const frtPanelPages={'tab-discounts':'discountsPage','tab-stores':'storesPage','tab-products':'productsPage',
  'tab-promos':'promosPage','tab-global-search':'globalPage'};
function frtPanelIsCurrent(tab){
  return APP_STATE.currentTab===tab && frtReadyScope===dashboardScope();
}
function frtStartPanelQuery(tab,page){
  APP_STATE[frtPanelPages[tab]]=page;
  APP_STATE.loadedTabs.delete(tab);
  if(frtPanelIsCurrent(tab))return true;
  frtPanelLoads.delete(tab);
  return false;
}
function frtAppendQueryRetry(container,tab){
  const button=document.createElement('button');
  button.type='button';
  button.className='ml-2 px-3 py-1 min-h-11 rounded border border-emerald-700 dark:border-emerald-400 font-semibold text-emerald-800 dark:text-emerald-300';
  button.textContent='重新查詢';
  button.addEventListener('click',()=>{
    if(frtPanelIsCurrent(tab))frtLoadShownPanel().catch(err=>console.error(err));
  });
  container.append(' ',button);
}
async function frtLoadShownPanel(){
  const tab=APP_STATE.currentTab;
  if(!frtPanelIsCurrent(tab) || APP_STATE.loadedTabs.has(tab))return;
  if(frtPanelLoads.has(tab))return frtPanelLoads.get(tab);
  const loaders={
    'tab-discounts':fetchDiscounts,
    'tab-stores':fetchNewStores,'tab-products':fetchNewProducts,
    'tab-promos':fetchPromotions,'tab-global-search':fetchGlobalProducts
  };
  if(!loaders[tab])return;
  const page=APP_STATE[frtPanelPages[tab]]||1;
  const task=loaders[tab](page);
  frtPanelLoads.set(tab,task);
  try{
    return await task;
  }finally{
    if(frtPanelLoads.get(tab)===task)frtPanelLoads.delete(tab);
  }
}
async function frtRefreshDashboardScope(){
  if(frtScopeRefresh)return frtScopeRefresh;
  frtScopeRefresh=(async()=>{
    frtReadyScope=null;
    frtPanelLoads.clear();
    ++storeSearchSequence;++discountsSearchSequence;++newProductsSearchSequence;
    ++promotionsRequestSequence;++globalSearchSequence;
    if(typeof hidePriceHistoryModal==='function')hidePriceHistoryModal();
    for(const field of Object.values(frtPanelPages))APP_STATE[field]=1;
    for(const field of ['discounts','filteredStores','filteredProducts','filteredPromotions','globalProducts'])APP_STATE[field]=[];
    APP_STATE.loadedTabs.clear();
    markDashboardLoading();
    const client=await getCatalogClient();
    client.resetGeneration();
    return frtRunDashboard(async()=>{
      const ok=await loadDashboardData();
      if(ok!==true)return false;
      frtShowDataNotice(null);
      return true;
    });
  })().finally(()=>{frtScopeRefresh=null;});
  return frtScopeRefresh;
}
window.addEventListener('frt-catalog-generation-changed',event=>{
  const generation=event.detail;
  if(!generation||generation===frtRetriedGeneration||generation===frtPendingGeneration)return;
  frtPendingGeneration=generation;
  let attempts=0;
  const refresh=async()=>{
    if(frtPendingGeneration!==generation)return;
    if(frtLoading||frtScopeRefresh){setTimeout(refresh,100);return;}
    attempts++;
    try{
      const ok=await frtRefreshDashboardScope();
      if(frtPendingGeneration!==generation)return;
      if(ok===true){
        frtRetriedGeneration=window.__FRT_SQL_RELEASE__?.generation||generation;
        frtPendingGeneration=null;
        return;
      }
    }catch(error){
      if(frtPendingGeneration!==generation)return;
      if(attempts>=3)showDatabaseUnavailable(error);
    }
    if(attempts<3){setTimeout(refresh,500*2**(attempts-1));return;}
    frtPendingGeneration=null;
  };
  setTimeout(refresh,0);
});
''')
        with (web/"config.js").open("a",encoding="utf-8") as cfg_file:
            if cf_static:
                cfg_file.write("\nObject.assign(window.UBER_RADAR_CONFIG,"+json.dumps({"FRT_SQL_ENABLED":True,"FRT_STATIC_SHARDS":True})+");\n")
            else:
                cfg_file.write("\nObject.assign(window.UBER_RADAR_CONFIG,"+json.dumps({"FRT_SQL_ENABLED":True,"FRT_SQL_ENDPOINT":sql_serving["endpoint"],"FRT_SQL_ROTATION":{**sql_serving.get("rotation",{}),"enabled":bool(sql_serving.get("rotation",{}).get("enabled") or sql_serving.get("rotation",{}).get("reader_enabled"))}})+");\n")

    # FRT grouped deal rows: keep each store's own map, order and history identity.
    if sql_serving.get("enabled") is True:
        edit(web/"app.js", "function renderDiscountCard(item) {", r'''function frtRenderDealMember(item,m,actions=false) {
  if(!actions){
    const date=swissShortDate(m.discount_started_at);
    return '<div class="frt-group-member"><div class="frt-member-content">'+storeMapLink(m)+(date?' <small>('+escapeHtml(date)+')</small>':'')+'</div></div>';
  }
  const orderUrl=m.order_action_url||'#';
  const historyArgs=escapeHtml(JSON.stringify([m.store_uuid,m.product_uuid,item.product_name,m.store_name,orderUrl,storeMapAddress(m)]));
  const orderArgs=escapeHtml(JSON.stringify([orderUrl,item.product_name,m.store_name]));
  const label=escapeHtml(m.store_name);
  return '<div class="frt-group-member"><div class="frt-member-content frt-member-actions"><button type="button" aria-label="價格歷史：'+label+'" data-action="history" data-args=\''+historyArgs+'\'>價格歷史</button>'+
    '<a aria-label="前往下單：'+label+'" href="'+escapeHtml(safeOrderUrl(orderUrl))+'" target="_blank" rel="noopener noreferrer" data-action="order" data-args=\''+orderArgs+'\'>前往下單</a></div></div>';
}
function renderDiscountCard(item) {
  const members=item.group_members;
  if(!Array.isArray(members)||!members.length)return renderSingleDiscountCard(item);
  const count=Number(item.group_count)||members.length;
  if(count<2)return renderSingleDiscountCard(item);
  const money=window.UBER_DATA_CONTRACT.unitMoney;
  const discount=Number(item.discount_pct).toLocaleString('zh-TW',{maximumFractionDigits:1});
  const groupId=escapeHtml(JSON.stringify([item.store_uuid,item.product_uuid]));
  const names=Array.isArray(item.group_store_names)?item.group_store_names:members.map(m=>m.store_name);
  const list=actions=>members.slice(0,1).map(m=>frtRenderDealMember(item,m,actions)).join('');
  const tail=actions=>'<div class="frt-group-tail" hidden>'+members.slice(1).map(m=>frtRenderDealMember(item,m,actions)).join('')+'</div>';
  const button=count>1?'<button type="button" class="frt-group-extra" aria-expanded="false">另有 '+(count-1)+' 家店 ▾</button><div class="frt-group-status" role="status"></div>':'';
  frtScheduleDealAlignment();
  return '<tr class="swiss-deal-row frt-grouped-deal" data-frt-group-id="'+groupId+'"><td class="deal-store" data-frt-copy-text="'+escapeHtml(names.join('、'))+'">'+
    '<div class="frt-group-list">'+list(false)+(count>1?tail(false):'')+'</div>'+button+'</td>'+
    '<td class="deal-product">'+escapeHtml(item.product_name)+'</td>'+
    '<td class="deal-prices"><span class="deal-price-before">'+money(item.original_price)+'</span> <span class="deal-price-arrow">→</span> <span class="deal-price-after">'+money(item.current_price)+'</span></td>'+
    '<td class="deal-discount">−'+discount+'%</td><td class="deal-saving">'+money(item.savings_amount)+'</td>'+
    '<td class="deal-actions"><div class="frt-group-list">'+list(true)+(count>1?tail(true):'')+'</div></td></tr>';
}
let frtDealAlignmentFrame=0;
function frtScheduleDealAlignment(){
  if(frtDealAlignmentFrame)return;
  frtDealAlignmentFrame=requestAnimationFrame(()=>{
    frtDealAlignmentFrame=0;
    const pairs=[];
    for(const row of document.querySelectorAll('#discounts-grid .frt-grouped-deal')){
      const stores=Array.from(row.querySelectorAll('.deal-store .frt-group-member')).filter(el=>!el.closest('[hidden]'));
      const actions=Array.from(row.querySelectorAll('.deal-actions .frt-group-member')).filter(el=>!el.closest('[hidden]'));
      stores.forEach((store,i)=>{
        if(actions[i])pairs.push([store,actions[i]]);
      });
    }
    // Read natural content heights, not previously imposed wrapper heights.
    const heights=pairs.map(([a,b])=>Math.ceil(Math.max(a.firstElementChild.getBoundingClientRect().height,b.firstElementChild.getBoundingClientRect().height)));
    pairs.forEach(([a,b],i)=>{a.style.minHeight=b.style.minHeight=heights[i]+'px';});
  });
}
window.addEventListener('resize',frtScheduleDealAlignment);
document.fonts?.ready.then(frtScheduleDealAlignment);
document.addEventListener('click',async event=>{
  const button=event.target.closest?.('button.frt-group-extra');
  if(!button)return;
  const row=button.closest('.frt-grouped-deal');
  const tails=Array.from(row.querySelectorAll('.frt-group-tail'));
  const status=row.querySelector('.frt-group-status');
  let id;
  try{id=JSON.parse(row.dataset.frtGroupId);}catch(_){return;}
  const item=(APP_STATE.discounts||[]).find(p=>p.store_uuid===id[0]&&p.product_uuid===id[1]);
  if(!item)return;
  const opening=button.getAttribute('aria-expanded')!=='true';
  button.setAttribute('aria-expanded',String(opening));
  button.textContent=opening?'收合店家 ▴':'另有 '+(item.group_count-1)+' 家店 ▾';
  tails.forEach(t=>{t.hidden=!opening;});
  if(!opening){status.textContent='';frtScheduleDealAlignment();return;}
  const fill=()=>{
    tails[0].innerHTML=item.group_members.slice(1).map(m=>frtRenderDealMember(item,m,false)).join('');
    tails[1].innerHTML=item.group_members.slice(1).map(m=>frtRenderDealMember(item,m,true)).join('');
    status.textContent='';
    frtScheduleDealAlignment();
  };
  if(item.group_members.length>=item.group_count){fill();return;}
  if(row.dataset.loading)return;
  if(!item.group_lookup){status.textContent='無法讀取店家資料。';return;}
  row.dataset.loading='1';
  status.textContent='讀取中…';
  try{
    const generation=window.__FRT_SQL_RELEASE__?.generation;
    const client=await getCatalogClient();
    const expanded=await client.expandDiscountGroup(item.group_lookup);
    if(!row.isConnected)return;
    if(generation!==window.__FRT_SQL_RELEASE__?.generation||expanded?.store_uuid!==item.store_uuid||
       expanded?.product_uuid!==item.product_uuid||expanded.group_count!==item.group_count||
       expanded.group_members?.length!==item.group_count)throw Error('商品資料已更新');
    item.group_members=expanded.group_members;
    fill();
  }catch(_){
    if(row.isConnected&&button.getAttribute('aria-expanded')==='true')status.textContent='無法讀取，請收合後重新展開。';
  }finally{delete row.dataset.loading;}
});

function renderSingleDiscountCard(item) {''')
        edit(web/"app.js", "clean(cell.innerText)", "clean(cell.dataset.frtCopyText ?? cell.innerText)")
        with (web/"style.css").open("a",encoding="utf-8") as style:
            style.write("\n.swiss-deals-table .frt-grouped-deal :is(.deal-store,.deal-actions){vertical-align:top}.frt-group-list{width:100%;min-width:0}.frt-group-member{display:flex;align-items:center;min-width:0;box-sizing:content-box;padding:6px 0;overflow-wrap:anywhere}.frt-group-member+.frt-group-member,.frt-group-tail .frt-group-member:first-child{border-top:1px solid var(--swiss-line)}.frt-member-content{width:100%;min-width:0}.frt-member-actions{display:flex;flex-direction:column;align-items:flex-end;justify-content:center;gap:0}.frt-group-extra{cursor:pointer;font-size:13px;font-weight:600;padding:5px 0;margin-top:4px;color:var(--swiss-ink);text-decoration:underline}.frt-group-tail[hidden]{display:none!important}.frt-group-status{font-size:12px;color:var(--swiss-muted)}\n@media(max-width:900px){html #tab-discounts .swiss-deals-table .frt-grouped-deal .deal-store{grid-column:1;grid-row:1;align-self:start}html #tab-discounts .swiss-deals-table .frt-grouped-deal .deal-actions{grid-column:2;grid-row:1;display:block!important;align-self:start;min-width:0}html #tab-discounts .frt-grouped-deal .frt-member-actions :is(button,a){min-height:44px;white-space:nowrap}html #tab-discounts .frt-group-extra{min-height:44px}}\n")

    apply_discount_header_sort(web)
    apply_global_header_sort(web)

    # Build the mobile disclosure into the delivered HTML, before first paint.
    from static_filter_layout import render_mobile_filter_layout
    html.write_text(render_mobile_filter_layout(html.read_text(encoding="utf-8")),encoding="utf-8")
    edit(html, "</body>", r"""
<script>
(function(){
  for(const bar of document.querySelectorAll('.frt-filter-bar')){
    const button=bar.querySelector('.frt-filter-toggle'),summary=bar.querySelector('.frt-filter-summary');
    function update(){
      const parts=Array.from(bar.querySelectorAll('select'),s=>s.selectedOptions[0]?.textContent.trim()).filter(Boolean);
      const direction=bar.querySelector('[data-direction]');
      if(direction)parts.push(direction.textContent.trim());
      summary.textContent=parts.join(' · ');
    }
    button.addEventListener('click',()=>{
      const open=bar.classList.toggle('frt-filter-open');
      button.setAttribute('aria-expanded',String(open));
      update();
    });
    bar.addEventListener('change',update);
    const observer=new MutationObserver(update);
    bar.querySelectorAll('select,[data-direction]').forEach(el=>observer.observe(el,{childList:true,subtree:true,attributes:true,attributeFilter:['data-direction','selected']}));
    update();
  }
})();
</script>
"""+"</body>")
    with (web/"style.css").open("a",encoding="utf-8") as style:
        style.write(r"""
/* Mobile filters only: leave desktop, location, metrics and product rows unchanged. */
.frt-filter-toggle,.frt-filter-summary{display:none!important}
@media(max-width:767px){
 html .tab-content>.frt-filter-panel{padding:7px!important}
 html .tab-content:has(.frt-filter-bar)>.swiss-table-wrap{margin-top:8px!important}
 html :is(#tab-discounts,#tab-stores,#tab-products,#tab-promos,#tab-global-search) .frt-filter-bar{grid-template-columns:minmax(0,1fr) auto!important;gap:5px 6px!important;align-items:center;overflow:visible!important}
 html :is(#tab-discounts,#tab-stores,#tab-products,#tab-promos,#tab-global-search) .frt-filter-bar>.frt-filter-search{grid-column:1!important;grid-row:1!important;min-width:0}
 html .frt-filter-bar .frt-filter-search input{min-height:44px;padding-right:6px!important}
 html .frt-filter-bar .frt-filter-search input::placeholder{font-size:14px}
 html :is(#tab-discounts,#tab-stores,#tab-products,#tab-promos,#tab-global-search) .frt-filter-bar>.frt-filter-toggle{grid-column:2!important;grid-row:1!important;display:inline-flex!important;align-items:center;justify-content:center;gap:4px;min-height:44px;padding:0 8px;white-space:nowrap;font-size:13px;font-weight:700;color:#fff;background:#047857;border:1px solid #047857;border-radius:4px}
 .frt-filter-toggle svg{width:15px;height:15px;flex:none}
 .frt-filter-toggle[aria-expanded=true]>span:last-child{transform:rotate(180deg)}
 html :is(#tab-discounts,#tab-stores,#tab-products,#tab-promos,#tab-global-search) .frt-filter-bar>.frt-filter-summary{grid-column:1/-1!important;grid-row:2!important;display:block!important;font-size:12px;line-height:1.4;color:var(--swiss-muted);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
 html .frt-filter-bar:not(.frt-filter-open)>.frt-filter-extra{display:none!important}
 html :is(#tab-discounts,#tab-stores,#tab-products,#tab-promos,#tab-global-search) .frt-filter-bar.frt-filter-open>.frt-filter-extra{grid-column:1/-1!important;min-width:0}
 html .frt-filter-bar.frt-filter-open>[data-sort-control]{display:grid!important;grid-template-columns:auto minmax(0,1fr) auto;align-items:center;gap:6px!important}
 html .frt-filter-bar.frt-filter-open>[data-sort-control] select{width:100%;min-width:0}
 html .frt-filter-bar.frt-filter-open>.discount-copy-button{justify-self:end}
}
@media(min-width:360px) and (max-width:767px){
 html :is(#tab-discounts,#tab-stores,#tab-products,#tab-promos,#tab-global-search) .frt-filter-bar.frt-filter-open{
   grid-template-columns:repeat(4,minmax(0,1fr)) repeat(2,minmax(55px,1fr))!important
 }
 html :is(#tab-discounts,#tab-stores,#tab-products,#tab-promos,#tab-global-search) .frt-filter-bar.frt-filter-open>.frt-filter-search{grid-column:1/5!important}
 html :is(#tab-discounts,#tab-stores,#tab-products,#tab-promos,#tab-global-search) .frt-filter-bar.frt-filter-open>.frt-filter-toggle{grid-column:5/-1!important}
 html :is(#tab-discounts,#tab-stores,#tab-products,#tab-promos,#tab-global-search) .frt-filter-bar.frt-filter-open>.frt-filter-extra:has(>select):not([data-sort-control]){
   grid-column:span 3!important
 }
}
""")

    # Keep the table's sort controls visible when the mobile results use cards.
    with (web/"style.css").open("a", encoding="utf-8") as style:
        style.write(r"""
#tab-discounts .frt-discount-sort{display:inline-flex;align-items:center;gap:6px;white-space:nowrap;color:inherit;font:inherit;background:transparent;border:0;padding:0;cursor:pointer;max-width:100%}
#tab-discounts .frt-sort-icon{display:inline-flex;align-items:center;justify-content:center;width:24px;height:22px;flex:none;border-radius:5px;background:#484848;color:#fff}
#tab-discounts .frt-sort-icon svg{width:12px;height:12px;display:block}
#tab-discounts .frt-discount-sort[data-direction="asc"] svg{transform:rotate(180deg)}
#tab-discounts .frt-discount-sort[aria-pressed="true"] .frt-sort-icon{background:#2563eb}
#tab-discounts .frt-discount-sort:focus-visible{outline:2px solid #93c5fd;outline-offset:3px;border-radius:3px}
#tab-discounts .frt-discount-sort:hover .frt-sort-icon{box-shadow:0 0 0 1px #fff}
@media(min-width:1091px){
 html #tab-discounts .discount-filter-row{grid-template-columns:minmax(170px,2fr) minmax(140px,1fr) minmax(155px,1fr) auto!important}
}
@media(min-width:901px) and (max-width:1090px){
 #tab-discounts .swiss-deals-table th{padding-inline:6px}
 #tab-discounts .frt-discount-sort{gap:4px}
 #tab-discounts .frt-sort-icon{width:20px}
}
@media(max-width:900px){
 html #tab-discounts .swiss-deals-table thead{display:block!important}
 html #tab-discounts .swiss-deals-table thead tr{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,105px),1fr));gap:0 4px;padding:4px 8px}
 html #tab-discounts .swiss-deals-table thead th{display:block;padding:0;min-width:0}
 html #tab-discounts .swiss-deals-table thead th:last-child{display:none}
 html #tab-discounts .frt-discount-sort{min-height:44px;width:100%;justify-content:center;font-size:13px;gap:5px}
 html #tab-discounts .frt-sort-icon{width:22px;height:20px}
}
""")
    # Product boundaries are stronger than the thin per-store dividers inside a group.
    with (web/"style.css").open("a", encoding="utf-8") as style:
        style.write(r"""
html{--frt-product-divider:#969b95}
@media(min-width:901px){
  html :is(#discounts-grid,#new-products-grid,#promos-grid,#global-products-grid)>tr>td{
    border-bottom:2px solid var(--frt-product-divider)!important;
  }
}
@media(max-width:900px){
  html :is(#discounts-grid,#new-products-grid,#promos-grid,#global-products-grid)>tr{
    border-bottom:2px solid var(--frt-product-divider)!important;
  }
  html :is(#discounts-grid,#new-products-grid,#promos-grid,#global-products-grid)>tr>td{
    border-bottom:0!important;
  }
}
""")
    # Compact discount rows; only the representative store is visible until expanded.
    with (web/"style.css").open("a", encoding="utf-8") as style:
        style.write(r"""
html{--frt-deal-stripe:#f3f3ef;--frt-deal-divider:#a5aaa4}
#discounts-grid>tr:nth-child(even){background:var(--frt-deal-stripe)}
#discounts-grid .frt-group-member{padding:2px 0}
#discounts-grid .frt-group-extra{display:block;margin-top:0;padding:2px 0;font-size:13px;font-weight:500;color:var(--swiss-muted);text-decoration:underline;text-underline-offset:2px}
#discounts-grid .frt-group-status:empty{display:none}
#discounts-grid .frt-group-tail .frt-group-member{padding:5px 0}
@media(min-width:901px){
  html #discounts-grid>tr.swiss-deal-row>td{padding-top:9px;padding-bottom:9px;border-bottom:1px solid var(--frt-deal-divider)!important}
}
@media(max-width:900px){
  html #discounts-grid>tr.swiss-deal-row{padding-top:10px;padding-bottom:10px;border-bottom:1px solid var(--frt-deal-divider)!important}
  html #tab-discounts #discounts-grid .frt-group-extra{min-height:44px}
}
""")
    with (web/"style.css").open("a", encoding="utf-8") as style:
        style.write(r"""
#frt-location-form input[aria-invalid="true"]{border:2px solid var(--swiss-red)!important}
#frt-location-status{display:block;flex:0 0 100%;width:100%;text-align:center;line-height:1.5}
#frt-location-status:empty{display:none}
#frt-manual[hidden]{display:none!important}
@media(max-width:600px){
  html #frt-manual:not([hidden]){display:grid;width:100%;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
  html #frt-manual label{display:flex;flex-direction:column;align-items:stretch;min-width:0}
  html #frt-manual input{width:100%;box-sizing:border-box;font-size:16px!important;min-height:44px}
  html #frt-search-location{grid-column:1/-1;width:100%;min-height:44px}
  html #frt-location-panel{scroll-margin-top:12px;scroll-margin-bottom:max(16px,env(safe-area-inset-bottom))}
}
""")
    # FRT address-first entry: coordinates are internal only; preserve shared IDs.
    source = html.read_text(encoding="utf-8")
    source, toggles = re.subn(r'<button type="button" id="frt-manual-toggle"[^>]*>.*?</button>', '', source, count=1, flags=re.S)
    source, panels = re.subn(r'<div id="frt-manual" hidden>.*?</div>', '''<div id="frt-manual" class="frt-address-entry">
          <label for="frt-address" class="frt-address-label">或直接輸入地址</label>
          <div class="frt-address-row"><input id="frt-address" type="search" autocomplete="off" enterkeyhint="search" placeholder="輸入縣市、道路及門牌" aria-describedby="frt-location-status"><button type="submit" id="frt-search-location">搜尋</button></div>
          <div id="frt-address-candidates" aria-label="地址搜尋結果"></div>
          <input id="frt-lat" type="hidden"><input id="frt-lon" type="hidden">
          <p id="frt-location-label" hidden></p>
          <a class="frt-address-source" href="https://lab-google.github.io/Address/" target="_blank" rel="noopener">地址資料來源</a>
        </div>''', source, count=1, flags=re.S)
    if toggles != 1 or panels != 1:
        raise RuntimeError("FRT address entry contract changed")
    html.write_text(source.replace("取得位置後，自動搜尋附近優惠","取得目前位置後自動搜尋附近優惠"), encoding="utf-8")
    shutil.copy2(ROOT/"frt"/"address-search-v1.mjs", web/"frt-address-search-v1.mjs")
    with (web/"style.css").open("a", encoding="utf-8") as style:
        style.write(r"""
html #frt-location-panel #frt-manual:not([hidden]){display:flex;flex:0 0 100%;flex-direction:column;align-items:stretch;width:min(100%,560px);max-width:100%;gap:7px;margin:8px auto 0}
html #frt-manual .frt-address-label{display:block;text-align:center;font-size:14px;color:var(--swiss-muted)}
html #frt-manual .frt-address-row{display:flex;width:100%;gap:8px;align-items:stretch}
html #frt-manual #frt-address{flex:1 1 auto;width:0;min-width:0;border:1px solid var(--swiss-line);border-radius:8px;padding:10px 12px;font-size:16px!important;min-height:44px}
html #frt-manual #frt-search-location{flex:0 0 auto;width:auto;min-width:64px;white-space:nowrap}
#frt-address-candidates{display:flex;flex-direction:column;text-align:left;max-height:260px;overflow:auto}
#frt-address-candidates:empty{display:none}
#frt-address-candidates button{border:1px solid var(--swiss-line);border-bottom:0;background:#fff;color:var(--swiss-ink);padding:10px 12px;text-align:left;min-height:44px;overflow-wrap:anywhere}
#frt-address-candidates button:last-child{border-bottom:1px solid var(--swiss-line)}
#frt-address-candidates button:focus,#frt-address-candidates button:hover{background:#e8f5ec}
#frt-location-label{margin:0;overflow-wrap:anywhere;font-size:14px;text-align:center}
.frt-address-source{font-size:12px;text-align:center;color:var(--swiss-muted);text-decoration:underline}
html #frt-location-panel .location-settings{grid-template-columns:repeat(2,minmax(0,1fr))}
""")
    print("FRT shared FR web revision:",SHA)

if __name__ == "__main__":
    main()
