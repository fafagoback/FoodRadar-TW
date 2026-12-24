/**
 * FoodRadar - 前端分析儀表板核心互動邏輯
 * 資料唯一來源：Hugging Face 壓縮 SQLite (compact-web-v2 + sql.js-httpvfs)
 */

const PAGE_SIZE = 50;

let APP_STATE = {
  loadedTabs: new Set(),
  currentTab: 'tab-discounts',
  stats: {},

  // Tab 1: 今日大特價
  discounts: [],
  discountsTotal: 0,
  discountsHasNext: false,
  discountsPage: 1,

  // Tab 2: 新進店家
  filteredStores: [],
  storesTotal: 0,
  storesHasNext: false,
  storesPage: 1,

  // Tab 3: 老店新菜
  filteredProducts: [],
  productsTotal: 0,
  productsHasNext: false,
  productsPage: 1,

  // Tab 4: 促銷活動
  filteredPromotions: [],
  promosTotal: 0,
  promosHasNext: false,
  promosPage: 1,

  // Tab 5: 全庫檢索
  allProducts: [],
  globalProducts: [],
  globalPage: 1,
  globalTotalPages: 1,
  globalTotalItems: 0,
  globalHasNext: false,

  chartInstance: null,
  locationFilter: {
    latitude: null,
    longitude: null,
    radiusKm: 3,
    enabled: false
  },
  filters: {
    discountMinPct: 30,
    discountMinSavings: 0,
    discountSort: 'discount_desc',
    discountSearch: '',

    storeSearch: '',
    storeScope: 'new',
    storeCity: '全部',
    storeSort: 'new_desc',

    productSearch: '',
    productDays: 7,
    productPrice: 'all',
    productPromo: 'all',
    productSort: 'new_desc',

    promoSearch: '',
    promoType: '全部',
    promoSort: 'price_asc',

    globalSearch: '',
    globalDays: 0,
    globalPrice: 'all',
    globalPromo: 'all',
    globalSort: 'price_asc'
  }
};

// -----------------------------------------------------------------------------
// 0. 版本追蹤與即時發佈自動偵測
// -----------------------------------------------------------------------------
// -----------------------------------------------------------------------------
// 1. SQLite Catalog 客戶端與首頁載入
// -----------------------------------------------------------------------------
const CATALOG_URL = new URL('./frt-static-client.js', document.currentScript?.src || window.location.href).href;
let CATALOG_CLIENT = null;
let storeSearchSequence = 0;
let discountsSearchSequence = 0;
let newProductsSearchSequence = 0;
let promotionsRequestSequence = 0;
let globalSearchSequence = 0;

async function getCatalogClient() {
  if (!frtHasLocation() || window.FRT_DATA_PENDING) throw Error('請先設定搜尋位置並等待正式資料');
  if (!CATALOG_CLIENT) {
    CATALOG_CLIENT = await import(CATALOG_URL);
  }
  return CATALOG_CLIENT;
}

// Shared fresh-document lifecycle (FR and FRT).
// The only retained query results live in APP_STATE of this document.
const DASHBOARD_VIEWS = {
  'tab-discounts': 'discounts',
  'tab-stores': 'new-stores',
  'tab-products': 'new-products',
  'tab-promos': 'promos',
  'tab-global-search': 'global-products'
};
const DASHBOARD_LOADING_IDS=['batch-time-text','stat-big-discounts','stat-max-savings',
  'stat-new-stores','stat-total-stores','stat-new-products','stat-promotions',
  'new-stores-counter','new-products-counter','promos-counter','global-counter','discounts-counter'];
function dashboardScope() {
  const f=APP_STATE.locationFilter;
  return JSON.stringify([Boolean(f?.enabled),f?.enabled?Number(f.latitude):null,
    f?.enabled?Number(f.longitude):null,f?.enabled?Number(f.radiusKm):null]);
}
function initDashboardLoading(){
  for(const id of DASHBOARD_LOADING_IDS){
    const el=document.getElementById(id);
    if(!el)continue;
    const sync=()=>el.classList.toggle('frt-loading-text',/^(?:讀取|載入|計算)中[.…]*$/.test(el.textContent.trim()));
    sync();
    new MutationObserver(sync).observe(el,{childList:true,characterData:true,subtree:true});
  }
}
function setViewLoading(tab){
  const prefix=DASHBOARD_VIEWS[tab];
  if(!prefix)return;
  const grid=document.getElementById(prefix+'-grid');
  if(grid){
    grid.style.opacity='1';
    grid.setAttribute('aria-busy','true');
    const row=document.createElement('tr'),td=document.createElement('td');
    td.colSpan=grid.closest('table')?.tHead?.rows[0]?.cells.length||8;
    td.className='py-12 text-center frt-loading-text';
    td.textContent='讀取中…';
    row.appendChild(td);
    grid.replaceChildren(row);
  }
  document.getElementById(prefix+'-empty')?.classList.add('hidden');
  const pagination=document.getElementById(prefix==='global-products'?'global-pagination':prefix+'-pagination');
  if(pagination)pagination.replaceChildren();
  const counter=document.getElementById(prefix==='global-products'?'global-counter':prefix+'-counter');
  if(counter)counter.textContent='讀取中…';
}
function markDashboardLoading(){
  for(const id of DASHBOARD_LOADING_IDS){
    const el=document.getElementById(id);
    if(el)el.textContent='讀取中…';
  }
  for(const tab of Object.keys(DASHBOARD_VIEWS))setViewLoading(tab);
}
async function startDashboard(){
  // Discard the legacy persisted rendering once; never read or write it.
  try{sessionStorage.removeItem('foodradar-view-v1:'+(window.location?.pathname||'/'));}catch{}
  APP_STATE.loadedTabs.clear();
  markDashboardLoading();
  APP_STATE.loadedTabs.add('tab-discounts');
  const task=async()=>{
    try{
      const ok=await loadDashboardData();
      if(ok!==true)APP_STATE.loadedTabs.delete('tab-discounts');
      return ok;
    }catch(error){
      APP_STATE.loadedTabs.delete('tab-discounts');
      return showDatabaseUnavailable(error);
    }
  };
  return typeof frtRunDashboard==='function'?frtRunDashboard(task):task();
}
// End shared fresh-document lifecycle.

async function bootstrap() {
  if (window.__FR_ENTRY_READY__ && !await window.__FR_ENTRY_READY__) return;
  initTheme();
  initEventListeners();
  try { initFRTLocation(); } finally { if(typeof frtFinishLocationStartup==='function')frtFinishLocationStartup(); }
  if (frtHasLocation() && !window.FRT_DATA_PENDING) {
    const ok=await startDashboard();
    if(ok===true && !window.__FR_LAST_LOAD_ERROR__) frtShowDataNotice(null);
  }
  if(window.lucide) lucide.createIcons();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', bootstrap);
} else {
  bootstrap();
}

function showDatabaseUnavailable(error, gridId) {
  if (!gridId) frtShowDataNotice('error', error);
  console.error('FoodRadar dataset query failed:', error);
  if (!gridId) window.__FR_LAST_LOAD_ERROR__ = String(error?.message || error);
  const scopeTooWide = /查詢範圍過大/.test(String(error?.message || ''));
  const message = scopeTooWide
    ? '搜尋範圍太廣，請增加關鍵字或縮小地區。'
    : '資料暫時無法載入，請稍後重新查詢。';
  for (const id of gridId ? [gridId] : ['discounts-grid', 'new-stores-grid', 'new-products-grid', 'promos-grid', 'global-products-grid']) {
    const el = document.getElementById(id);
    if (el) {
      el.style.opacity = '1';
      el.removeAttribute('aria-busy');
      const tab=Object.keys(DASHBOARD_VIEWS).find(t=>DASHBOARD_VIEWS[t]+'-grid'===id);
      if(tab)APP_STATE.loadedTabs.delete(tab);
      el.innerHTML = '';
      if(el.tagName==='TBODY'){
        const row=document.createElement('tr'),td=document.createElement('td');
        td.colSpan=el.closest('table')?.tHead?.rows[0]?.cells.length || 6;td.className='py-12 text-center';td.textContent=message;
        if(gridId&&tab&&!scopeTooWide)frtAppendQueryRetry(td,tab);
        row.appendChild(td);el.appendChild(row);
      }else{
        const hint=document.createElement('p');
        hint.className='col-span-full py-12 text-center';
        hint.textContent=message;
        if(gridId&&tab&&!scopeTooWide)frtAppendQueryRetry(hint,tab);
        el.append(hint);
      }
    }
  }
  if (!gridId) {
    updateStatsUI({ latest_batch_formatted: '資料載入失敗', intelligence_unavailable: true });
    const totalEl = document.getElementById('stat-total-stores');
    if (totalEl) totalEl.textContent = '資料暫時無法取得';
  }
  return false;
}

async function loadDashboardData() {
  if (!frtHasLocation() || window.FRT_DATA_PENDING) return false;
  if (!window.UBER_RADAR_CONFIG?.ENABLE_SQLITE) {
    return showDatabaseUnavailable(new Error('FoodRadar SQLite dataset is not configured'));
  }
  try {
    window.__FR_LAST_LOAD_ERROR__ = null;
    const rawClient = await getCatalogClient();
    const overview = window.UBER_RADAR_CONFIG?.SINGLE_POINT && APP_STATE.locationFilter.enabled ? rawClient.frScopedOverview(APP_STATE.locationFilter) : null;
    const client = overview ? {...rawClient,metadata:async()=>(await overview).meta,fastSummary:async()=>(await overview).summary} : rawClient;
    const scope = dashboardScope();
    const {meta, summary} = await client.scopedOverview(APP_STATE.locationFilter);
    if (scope !== dashboardScope()) return false;
    updateStatsUI({
      latest_batch: meta.latest_batch,
      latest_batch_formatted: meta.latest_processed_at || formatBatchDate(meta.latest_batch),
      discovery_started_at: meta.discovery_started_at || null,
      active_products: Number(meta.published_searchable_products || meta.active_products || 0),
      current_verified_products: Number(meta.current_verified_products || 0),
      active_comparable_products: Number(meta.active_comparable_products || 0),
      seven_day_reference_products: Number(meta.seven_day_reference_products || 0),
      seven_day_verified_dates: meta.seven_day_verified_dates || [],
      seven_day_history_incomplete: Boolean(meta.seven_day_history_incomplete),
      active_platform_promotions: Number(meta.active_platform_promotions || 0),
      total_monitored_stores: Number(meta.source_counts?.stores || 0),
      total_monitored_products: Number(meta.source_counts?.products || 0),
      big_discounts_count: Number(summary.deals || 0), 
      new_stores_count: Number(summary.stores || 0),
      new_products_count: Number(summary.newProducts || 0),
      promotions_count: Number(summary.promotions || 0),
      max_savings_twd: Number(summary.maxSavings || 0)
    });
    if(frtReadyScope===null)APP_STATE.loadedTabs.delete('tab-discounts');
    frtReadyScope = scope;
    return (await frtLoadShownPanel()) !== false;
  } catch (error) {
    return showDatabaseUnavailable(error);
  }
}

function formatDisplayBatchTime(value) {
  const raw = String(value || '').trim();
  if (!raw) return '已載入';
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) {
    const match = raw.match(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})[ T](\d{1,2}):(\d{2})/);
    return match ? `${match[1]}/${match[2].padStart(2, '0')}/${match[3].padStart(2, '0')} ${match[4].padStart(2, '0')}:${match[5]}` : raw;
  }
  const formatter = new Intl.DateTimeFormat('en-US', {
    timeZone: 'Asia/Taipei', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
  });
  const parts = Object.fromEntries(formatter.formatToParts(date).map(({type, value}) => [type, value]));
  return `${parts.year}/${parts.month}/${parts.day} ${parts.hour}:${parts.minute}`;
}

const FRT_TAIPEI_DATETIME_FMT = new Intl.DateTimeFormat('en-US', {
  timeZone: 'Asia/Taipei', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
});
const FRT_TAIPEI_SHORT_DATE_FMT = new Intl.DateTimeFormat('en-US', {
  timeZone: 'Asia/Taipei', month: 'numeric', day: 'numeric'
});
function formatDiscoveryUpdateTime(value) {
  if (!value || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(String(value))) return '更新時間尚未記錄';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '更新時間尚未記錄';
  const parts = Object.fromEntries(FRT_TAIPEI_DATETIME_FMT.formatToParts(date).map(({type, value}) => [type, value]));
  return `更新至${parts.year}/${parts.month}/${parts.day} ${parts.hour}:${parts.minute}`;
}

function updateStatsUI(stats) {
  APP_STATE.stats = stats;
  document.getElementById('batch-time-text').textContent = stats.intelligence_unavailable ? '資料載入失敗' : formatDiscoveryUpdateTime(stats.discovery_started_at);
  document.getElementById('stat-big-discounts').textContent = (stats.big_discounts_count ?? 0).toLocaleString();
  const coverage = document.getElementById('discounts-coverage');
  if (coverage) {
    if (stats.intelligence_unavailable) {
      coverage.textContent = '無法驗證本批可比較價格，請稍後重試。';
    } else {
      const current = Number(stats.active_products || 0);
      const promos = Number(stats.active_platform_promotions || 0);
      const week = Number(stats.seven_day_reference_products || 0);
      const days = (stats.seven_day_verified_dates || []).length;
      coverage.textContent = `已收錄 ${current.toLocaleString()} 件商品，${Number(stats.current_verified_products || 0).toLocaleString()} 件最近可外送；${week.toLocaleString()} 件可比較七日價格，${promos.toLocaleString()} 件有平台優惠。`;
      if (stats.seven_day_history_incomplete) {
        coverage.textContent += ' 部分商品的價格紀錄尚不足七天，實際售價請以下單頁面為準。';
      }
    }
  }
  document.getElementById('stat-new-stores').textContent = (stats.new_stores_count ?? stats.total_stores ?? 0).toLocaleString();
  document.getElementById('stat-new-products').textContent = (stats.new_products_count ?? 0).toLocaleString();
  document.getElementById('stat-promotions').textContent = (stats.promotions_count ?? 0).toLocaleString();
  document.getElementById('stat-max-savings').textContent = stats.max_savings_twd > 0 ? `現省最高 ${window.UBER_DATA_CONTRACT.unitMoney(stats.max_savings_twd)}` : '暫無資料';
  if (stats.intelligence_unavailable) {
    for (const id of ['stat-big-discounts', 'stat-new-stores', 'stat-new-products', 'stat-promotions']) {
      document.getElementById(id).textContent = '待同步';
    }
  }
  document.getElementById('stat-total-stores').textContent = `總監控 ${(stats.total_monitored_stores || stats.total_stores || 0).toLocaleString()} 間`;
}

// -----------------------------------------------------------------------------
// 2. TAB 1: 今日大特價 (-30%+)
// -----------------------------------------------------------------------------
async function fetchDiscounts(page = 1, onCount = null) {
  if(!frtStartPanelQuery('tab-discounts',page))return;
  setViewLoading('tab-discounts');
  const requestId = ++discountsSearchSequence;
  const { discountMinPct, discountMinSavings, discountSort, discountSearch } = APP_STATE.filters;
  try {
    const client = await getCatalogClient();
    const response = await client.searchProductsPage({
      kind: 'discounts',
      isCurrent: () => requestId === discountsSearchSequence && frtPanelIsCurrent('tab-discounts'),
      page,
      keyword: discountSearch.trim(),
      minDiscount: discountMinPct,
      minSavings: discountMinSavings,
      sort: discountSort,
      location: APP_STATE.locationFilter,
      onCount: typeof onCount === 'function' ? onCount : undefined,
      shouldCount: () => requestId === discountsSearchSequence
    });
    if (requestId !== discountsSearchSequence) return;
    APP_STATE.discounts = response.rows;
    APP_STATE.discountsTotal = response.total;
    APP_STATE.discountsHasNext = response.hasNext;
    renderDiscounts();
    APP_STATE.loadedTabs.add('tab-discounts');
    return true;
  } catch (err) {
    if (requestId !== discountsSearchSequence) return;
    return err?.name === 'FRTStaleProductRequest' || !frtPanelIsCurrent('tab-discounts') ? undefined : showDatabaseUnavailable(err, 'discounts-grid');
  }
}

function changeDiscountsPage(page) {
  fetchDiscounts(page);
  smoothScrollToTab('tab-discounts');
}

function renderPagedSection({
  gridId,
  emptyId,
  paginationId,
  counterId = null,
  counterUnit = '',
  items = [],
  page = 1,
  rawTotal = null,
  hasNext = false,
  onPageChange,
  renderCard
}) {
  const container = document.getElementById(gridId);
  container?.removeAttribute('aria-busy');
  const emptyView = document.getElementById(emptyId);
  const unknownTotal = rawTotal == null;
  const total = rawTotal ?? items.length;
  const totalPages = unknownTotal ? page + (hasNext ? 1 : 0) : (Math.ceil(total / PAGE_SIZE) || 1);

  if (counterId) {
    const counterEl = document.getElementById(counterId);
    if (counterEl) {
      counterEl.textContent = unknownTotal
        ? `至少 ${((page - 1) * PAGE_SIZE + items.length).toLocaleString()} ${counterUnit}`
        : `${total.toLocaleString()} ${counterUnit}`;
    }
  }

  if (total === 0) {
    container.innerHTML = '';
    emptyView.classList.remove('hidden');
    renderPaginationComponent({
      containerId: paginationId,
      currentPage: 1,
      totalPages: 0,
      totalItems: 0,
      pageSize: PAGE_SIZE,
      onPageChange
    });
    return;
  }

  emptyView.classList.add('hidden');
  container.innerHTML = items.map(renderCard).join('');
  renderPaginationComponent({
    containerId: paginationId,
    currentPage: page,
    totalPages,
    totalItems: unknownTotal ? null : total,
    hasNextPage: Boolean(hasNext),
    pageSize: PAGE_SIZE,
    onPageChange
  });
  if (window.lucide) lucide.createIcons();
}


function swissShortDate(raw) {
  const text = String(raw ?? '').trim();
  if (!text) return '';
  // Compact crawl timestamps are YYYYMMDD or YYYYMMDDHHmmss, not ISO dates.
  if (/^\d{8}(?:\d{6})?$/.test(text)) {
    const month = Number(text.slice(4, 6));
    const day = Number(text.slice(6, 8));
    return month >= 1 && month <= 12 && day >= 1 && day <= 31 ? `${month}/${day}` : '';
  }
  const date = /^\d{10}$/.test(text) ? new Date(Number(text) * 1000) : new Date(text);
  if (!Number.isFinite(date.getTime())) return '';
  return FRT_TAIPEI_SHORT_DATE_FMT.format(date);
}
function swissReferenceDate(item) {
  const direct = item.seven_day_reference_at || item.seven_day_reference_date ||
    item.reference_price_date || item.reference_price_at || item.baseline_date;
  if (direct) return swissShortDate(direct);
  // recent_prices is already part of the compact store record; no additional request.
  try {
    const value = typeof item.recent_prices === 'string' ? JSON.parse(item.recent_prices) : item.recent_prices;
    if (!Array.isArray(value)) return '';
    const target = Number(item.original_price);
    const possible = value.map(row => {
      if (Array.isArray(row)) return {date: row[0], price: Number(row[1])};
      if (row && typeof row === 'object') return {
        date: row.date || row.day || row.observed_at || row.timestamp || row.at,
        price: Number(row.effective_price ?? row.price ?? row.unit_price)
      };
      return null;
    }).filter(row => row && row.date && Number.isFinite(row.price) && Math.abs(row.price - target) < 0.01);
    const match = possible.find(row => swissShortDate(row.date));
    return match ? swissShortDate(match.date) : '';
  } catch (_) {
    return '';
  }
}
// Google Maps search links use the existing shop address, never a separate API.
function storeMapAddress(row) {
  const street = String(row.street_address || row.address || '').trim();
  const parts = [row.city, row.locality, street].map(v => String(v || '').trim()).filter(Boolean);
  return parts.filter((part, i) => !parts.some((other, j) => i !== j && other.includes(part) && (other !== part || j < i))).join(' ');
}

function storeMapLink(row) {
  const name = String(row.store_name || row.name || '').trim();
  const address = storeMapAddress(row);
  const query = [name, address].filter(Boolean).join(' ');
  if (!query) return '—';
  const url = 'https://www.google.com/maps/search/?api=1&query=' + encodeURIComponent(query);
  return '<a class="text-blue-600 dark:text-blue-400 underline" href="' + escapeHtml(url) + '" target="_blank" rel="noopener noreferrer" title="在 Google Maps 查看店家及評論">' + escapeHtml(name || address) + '</a>' + (row.delivery_observed_outside_radius ? ' <small title="搜尋半徑內至少三個不同探索點曾共同觀測，實際配送以 Uber Eats 為準">遠距觀測</small>' : '');
}

function frtRenderDealMember(item,m,actions=false) {
  const orderUrl=m.order_action_url||'#';
  const historyArgs=escapeHtml(JSON.stringify([m.store_uuid,m.product_uuid,item.product_name,m.store_name,orderUrl,storeMapAddress(m)]));
  const orderArgs=escapeHtml(JSON.stringify([orderUrl,item.product_name,m.store_name]));
  const label=escapeHtml(m.store_name);
  const actionButtons='<button type="button" aria-label="價格歷史：'+label+'" data-action="history" data-args=\''+historyArgs+'\'>價格歷史</button>'+
    '<a aria-label="前往下單：'+label+'" href="'+escapeHtml(safeOrderUrl(orderUrl))+'" target="_blank" rel="noopener noreferrer" data-action="order" data-args=\''+orderArgs+'\'>前往下單</a>';
  if(!actions){
    const date=swissShortDate(m.discount_started_at);
    return '<div class="frt-group-member"><div class="frt-member-content">'+storeMapLink(m)+(date?' <small>('+escapeHtml(date)+')</small>':'')+
      '<div class="frt-mobile-member-actions">'+actionButtons+'</div></div></div>';
  }
  return '<div class="frt-group-member"><div class="frt-member-content frt-member-actions">'+actionButtons+'</div></div>';
}
function renderDiscountCard(item) {
  const members=item.group_members;
  if(!Array.isArray(members)||!members.length)return renderSingleDiscountCard(item);
  const count=Number(item.group_count)||members.length;
  if(count<2)return renderSingleDiscountCard(item);
  const money=window.UBER_DATA_CONTRACT.unitMoney;
  const discount=Number(item.discount_pct).toLocaleString('zh-TW',{maximumFractionDigits:1});
  const dealDate=swissShortDate(item.discount_started_at);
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
    '<td class="deal-time">'+(dealDate?escapeHtml(dealDate):'—')+'</td>'+
    '<td class="deal-discount">−'+discount+'%</td><td class="deal-saving">'+money(item.savings_amount)+'</td>'+
    '<td class="deal-actions"><div class="frt-group-list">'+list(true)+(count>1?tail(true):'')+'</div></td></tr>';
}
let frtDealAlignmentFrame=0;
let frtDealResizeTimer=0;
function frtScheduleDealAlignment(){
  if(frtDealAlignmentFrame)return;
  frtDealAlignmentFrame=requestAnimationFrame(()=>{
    frtDealAlignmentFrame=0;
    const isMobile=typeof window.matchMedia==='function'&&window.matchMedia('(max-width: 900px)').matches;
    if(isMobile){
      for(const el of document.querySelectorAll('#discounts-grid .frt-grouped-deal .frt-group-member')){
        if(el.style.minHeight)el.style.minHeight='';
      }
      return;
    }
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
window.addEventListener('resize',()=>{
  clearTimeout(frtDealResizeTimer);
  frtDealResizeTimer=setTimeout(frtScheduleDealAlignment,150);
});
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
    const client=await getCatalogClient();
    const expanded=await client.expandDiscountGroup(item.group_lookup);
    if(!row.isConnected)return;
    if(expanded?.store_uuid!==item.store_uuid||
       expanded?.product_uuid!==item.product_uuid||expanded.group_count!==item.group_count||
       expanded.group_members?.length!==item.group_count)throw Error('商品資料已更新');
    item.group_members=expanded.group_members;
    fill();
  }catch(_){
    if(row.isConnected&&button.getAttribute('aria-expanded')==='true')status.textContent='無法讀取，請收合後重新展開。';
  }finally{delete row.dataset.loading;}
});

function renderSingleDiscountCard(item) {
  const orderUrl=item.order_action_url||'#';
  const oldDate=swissReferenceDate(item);
  const currentDate=swissShortDate(item.discount_started_at);
  const discount=Number(item.discount_pct).toLocaleString('zh-TW',{maximumFractionDigits:1});
  const money=window.UBER_DATA_CONTRACT.unitMoney;
  return `
    <tr class="swiss-deal-row">
      <td class="deal-store">${storeMapLink(item)}</td>
      <td class="deal-product">${escapeHtml(item.product_name)}</td>
      <td class="deal-prices">
        <span class="deal-price-before">${money(item.original_price)}${oldDate ? ` (${oldDate})` : ''}</span>
        <span class="deal-price-arrow">→</span>
        <span class="deal-price-after">${money(item.current_price)}</span>
      </td>
      <td class="deal-time">${currentDate ? escapeHtml(currentDate) : '—'}</td>
      <td class="deal-discount">−${discount}%</td>
      <td class="deal-saving">${money(item.savings_amount)}</td>
      <td class="deal-actions">
        <button type="button" data-action="history" data-args='${escapeHtml(JSON.stringify([item.store_uuid || item.store_id || '', item.product_uuid || item.product_id,item.product_name,item.store_name,orderUrl,storeMapAddress(item)]))}'>價格歷史</button>
        <a href="${escapeHtml(safeOrderUrl(orderUrl))}" target="_blank" rel="noopener noreferrer" data-action="order" data-args='${escapeHtml(JSON.stringify([orderUrl,item.product_name,item.store_name]))}'>前往下單</a>
      </td>
    </tr>`;
}

async function copyListTable(gridId) {
  const body = document.getElementById(gridId);
  if (body?.getAttribute('aria-busy')==='true') {window.analytics?.track('table_copied',{row_count:0,success:false,error_reason:'loading'});showToast('資料讀取中','請等目前搜尋完成後再複製。','info',2000);return;}
  const header=body?.closest('table')?.tHead?.rows[0];
  const rows=header&&body.getClientRects().length
    ? Array.from(body.rows).filter(row=>row.cells.length===header.cells.length) : [];
  if (!rows.length) {window.analytics?.track('table_copied',{row_count:0,success:false,error_reason:'empty'});showToast('沒有可複製的資料','請先完成搜尋。','info',2000);return;}
  const clean = v=>String(v??'').replace(/[\t\r\n]+/g,' ').trim();
  const cells = row=>Array.from(row.cells).slice(0,-1).map(cell=>clean(cell.dataset.frtCopyText ?? (cell.tagName==='TH' ? cell.querySelector('[data-frt-table-sort] .frt-sort-label')?.textContent ?? cell.innerText : cell.innerText))).join('\t');
  const tsv = [cells(header), ...rows.map(cells)].join('\n');
  try {await navigator.clipboard.writeText(tsv);window.analytics?.track('table_copied',{row_count:rows.length,success:true});showToast('已複製','本頁 '+rows.length+' 筆可貼到 Excel。','check-circle',2500);}
  catch (_) {window.analytics?.track('table_copied',{row_count:rows.length,success:false,error_reason:'clipboard_failed'});showToast('無法自動複製','請直接選取表格內容複製。','alert-triangle',3500);}
}

function renderDiscounts() {
  const items = APP_STATE.discounts || [];
  renderPagedSection({
    gridId: 'discounts-grid',
    emptyId: 'discounts-empty',
    paginationId: 'discounts-pagination',
    items,
    page: APP_STATE.discountsPage || 1,
    rawTotal: APP_STATE.discountsTotal,
    hasNext: APP_STATE.discountsHasNext,
    onPageChange: 'changeDiscountsPage',
    renderCard: renderDiscountCard
  });
}

// -----------------------------------------------------------------------------
// 3. TAB 2: 新進店家速報
// -----------------------------------------------------------------------------
async function fetchNewStores(page = 1) {
  if(!frtStartPanelQuery('tab-stores',page))return;
  setViewLoading('tab-stores');
  const sequence = ++storeSearchSequence;
  const { storeSearch, storeCity, storeSort, storeScope } = APP_STATE.filters;
  try {
    const client = await getCatalogClient();
    const result = await client.searchStoresPage({
      page,
      keyword: storeSearch,
      city: storeCity,
      newOnly: storeScope !== 'all',
      sort: storeSort,
      location: APP_STATE.locationFilter
    });
    if (sequence !== storeSearchSequence || !frtPanelIsCurrent('tab-stores')) return;
    APP_STATE.filteredStores = result.rows;
    APP_STATE.storesTotal = result.total;
    APP_STATE.storesHasNext = result.hasNext;
    renderNewStores();
    APP_STATE.loadedTabs.add('tab-stores');
    return true;
  } catch (err) {
    if (sequence === storeSearchSequence && frtPanelIsCurrent('tab-stores')) return showDatabaseUnavailable(err, 'new-stores-grid');
  }
}

function changeStoresPage(page) {
  fetchNewStores(page);
  smoothScrollToTab('tab-stores');
}

function renderStoreCard(store) {
  const count = v => v == null ? '—' : Number(v).toLocaleString('zh-TW');
  const orderUrl = store.order_action_url || store.store_url || '';
  return `<tr>
    <td class="deal-product">${storeMapLink(store)}</td>
    <td>${escapeHtml([store.locality,store.street_address].filter(Boolean).join(' ') || '—')}</td>
    <td>${escapeHtml(store.cuisines || '特色餐飲')}</td>
    <td>${escapeHtml(formatListingDate(store.first_seen))}</td>
    <td>${store.rating_value ? escapeHtml(String(store.rating_value))+' ('+count(store.review_count || 0)+')' : '尚無評分'}</td>
    <td>${count(store.total_menu_items)}</td>
    <td class="deal-actions"><a href="${escapeHtml(safeOrderUrl(orderUrl || '#'))}" target="_blank" rel="noopener noreferrer" data-action="order" data-args='${escapeHtml(JSON.stringify([orderUrl,'',store.store_name]))}'>瀏覽店家</a></td>
  </tr>`;
}

function renderNewStores() {
  renderPagedSection({
    gridId: 'new-stores-grid',
    emptyId: 'new-stores-empty',
    paginationId: 'new-stores-pagination',
    counterId: 'new-stores-counter',
    counterUnit: '間店家',
    items: APP_STATE.filteredStores || [],
    page: APP_STATE.storesPage || 1,
    rawTotal: APP_STATE.storesTotal,
    hasNext: APP_STATE.storesHasNext,
    onPageChange: 'changeStoresPage',
    renderCard: renderStoreCard
  });
}

// -----------------------------------------------------------------------------
// 4. TAB 3: 老店新菜推薦
// -----------------------------------------------------------------------------
async function fetchNewProducts(page = 1) {
  if(!frtStartPanelQuery('tab-products',page))return;
  setViewLoading('tab-products');
  const requestId = ++newProductsSearchSequence;
  const { productSearch, productSort, productDays, productPrice, productPromo } = APP_STATE.filters;
  try {
    const client = await getCatalogClient();
    const result = await client.searchProductsPage({
      kind: 'newProducts',
      isCurrent: () => requestId === newProductsSearchSequence && frtPanelIsCurrent('tab-products'),
      page,
      keyword: productSearch.trim(),
      newDays: productDays,
      priceRange: productPrice,
      newPromo: productPromo,
      sort: productSort,
      location: APP_STATE.locationFilter
    });
    if (requestId !== newProductsSearchSequence) return;
    APP_STATE.filteredProducts = result.rows;
    APP_STATE.productsTotal = result.total;
    APP_STATE.productsHasNext = result.hasNext;
    renderNewProducts();
    APP_STATE.loadedTabs.add('tab-products');
    return true;
  } catch (err) {
    if (requestId === newProductsSearchSequence) return err?.name === 'FRTStaleProductRequest' || !frtPanelIsCurrent('tab-products') ? undefined : showDatabaseUnavailable(err, 'new-products-grid');
  }
}

function changeProductsPage(page) {
  fetchNewProducts(page);
  smoothScrollToTab('tab-products');
}

function renderNewProductCard(prod) {
  const info = productPromo(prod);
  const orderUrl = prod.order_action_url || '';
  const promo = [info.isPromo ? prod.promo_type : '', info.discountText ? '折合 '+info.discountText : ''].filter(Boolean).join(' · ');
  return `<tr>
    <td class="deal-store">${storeMapLink(prod)}</td>
    <td class="deal-product">${escapeHtml(prod.product_name)}</td>
    <td class="deal-prices ${info.isPromo?'list-promo-price':''}">${window.UBER_DATA_CONTRACT.unitMoney(info.displayPrice)}${info.totalQty>1?' /件':''}</td>
    <td>${escapeHtml(formatListingDate(prod.listing_started_at || prod.first_seen))}</td>
    <td>${escapeHtml(formatListingDate(prod.store_first_seen))}</td>
    <td>${promo?'<span class="list-promo-price">'+escapeHtml(promo)+'</span>':''}${prod.description?'<div class="list-secondary">'+escapeHtml(prod.description)+'</div>':(!promo?'—':'')}</td>
    <td class="deal-actions"><a href="${escapeHtml(safeOrderUrl(orderUrl || '#'))}" target="_blank" rel="noopener noreferrer" data-action="order" data-args='${escapeHtml(JSON.stringify([orderUrl,prod.product_name,prod.store_name]))}'>前往點餐</a></td>
  </tr>`;
}

function renderNewProducts() {
  renderPagedSection({
    gridId: 'new-products-grid',
    emptyId: 'new-products-empty',
    paginationId: 'new-products-pagination',
    counterId: 'new-products-counter',
    counterUnit: '道新品',
    items: APP_STATE.filteredProducts || [],
    page: APP_STATE.productsPage || 1,
    rawTotal: APP_STATE.productsTotal,
    hasNext: APP_STATE.productsHasNext,
    onPageChange: 'changeProductsPage',
    renderCard: renderNewProductCard
  });
}

// -----------------------------------------------------------------------------
// 5. TAB 4: 折扣活動專區
// -----------------------------------------------------------------------------
async function fetchPromotions(page = 1) {
  if(!frtStartPanelQuery('tab-promos',page))return;
  setViewLoading('tab-promos');
  const requestId = ++promotionsRequestSequence;
  const counter = document.getElementById('promos-counter');
  if (counter) {
    counter.textContent = '讀取中…';
    counter.dataset.filterReady = 'false';
  }
  const { promoSearch, promoType, promoSort } = APP_STATE.filters;
  try {
    const client = await getCatalogClient();
    const result = await client.searchProductsPage({
      kind: 'promos',
      isCurrent: () => requestId === promotionsRequestSequence && frtPanelIsCurrent('tab-promos'),
      page,
      keyword: promoSearch.trim(),
      promoType,
      sort: promoSort,
      location: APP_STATE.locationFilter
    });
    if (requestId !== promotionsRequestSequence) return;
    APP_STATE.filteredPromotions = result.rows;
    APP_STATE.promosTotal = result.total;
    APP_STATE.promosHasNext = result.hasNext;
    renderPromotions();
    APP_STATE.loadedTabs.add('tab-promos');
    if (counter) {
      counter.dataset.filterReady = 'true';
      counter.dataset.filterType = promoType || '全部';
    }
    return true;
  } catch (err) {
    if (requestId === promotionsRequestSequence) return err?.name === 'FRTStaleProductRequest' || !frtPanelIsCurrent('tab-promos') ? undefined : showDatabaseUnavailable(err, 'promos-grid');
  }
}

function changePromosPage(page) {
  fetchPromotions(page);
  smoothScrollToTab('tab-promos');
}

function renderPromotionCard(p) {
  const info = productPromo(p);
  const multi = info.totalQty > 1;
  const money = window.UBER_DATA_CONTRACT.unitMoney;
  const percent = Number(p.discount_pct).toLocaleString('zh-TW',{maximumFractionDigits:1});
  const label = isPlatformPromotion(p) ? (p.promo_type && p.promo_type !== '無' ? p.promo_type : '多件優惠') : '省錢怪獸實質降價 '+percent+'%';
  const orderUrl = p.order_action_url || '';
  return `<tr>
    <td class="deal-store">${storeMapLink(p)}</td>
    <td class="deal-product">${escapeHtml(p.product_name)}</td>
    <td class="deal-prices">${money(p.price)}${multi?'（共 '+info.totalQty+' 件）':''}${p.display_original_price>p.price?'<div class="list-secondary">平台參考價 <s>'+money(p.display_original_price)+'</s>（非歷史價）</div>':''}</td>
    <td class="deal-prices list-promo-price">${money(multi?info.effPrice:p.price)}${multi?' /件':''}</td>
    <td><span class="list-promo-price">${escapeHtml(label)}</span>${multi&&info.discountText?'<div class="list-secondary">折合 '+escapeHtml(info.discountText)+'</div>':''}${isVerifiedPriceDeal(p)&&isPlatformPromotion(p)?'<div class="list-promo-price">另有實質降價 '+percent+'%</div>':''}${p.cart_promo_label?'<div class="list-secondary">另有滿額活動：'+escapeHtml(p.cart_promo_label)+'（不計入單品折扣）</div>':''}</td>
    <td class="deal-actions"><a href="${escapeHtml(safeOrderUrl(orderUrl || '#'))}" target="_blank" rel="noopener noreferrer" data-action="order" data-args='${escapeHtml(JSON.stringify([orderUrl,p.product_name,p.store_name]))}'>前往搶購</a></td>
  </tr>`;
}

function renderPromotions() {
  renderPagedSection({
    gridId: 'promos-grid',
    emptyId: 'promos-empty',
    paginationId: 'promos-pagination',
    counterId: 'promos-counter',
    counterUnit: '筆特惠',
    items: APP_STATE.filteredPromotions || [],
    page: APP_STATE.promosPage || 1,
    rawTotal: APP_STATE.promosTotal,
    hasNext: APP_STATE.promosHasNext,
    onPageChange: 'changePromosPage',
    renderCard: renderPromotionCard
  });
}

// -----------------------------------------------------------------------------
// 6. TAB 5: 全庫商品即時檢索
// -----------------------------------------------------------------------------
async function fetchGlobalProducts(page = 1) {
  if(!frtStartPanelQuery('tab-global-search',page))return;
  setViewLoading('tab-global-search');
  const sequence = ++globalSearchSequence;
  const sortMode = APP_STATE.filters.globalSort || 'price_asc';
  const rawSearch = (APP_STATE.filters.globalSearch || '').trim();
  const cityFilter = '全部';

  try {
    const client = await getCatalogClient();
    const updateExactCount = total => {
      if (sequence !== globalSearchSequence || APP_STATE.globalPage !== page) return;
      APP_STATE.globalTotalItems = total;
      APP_STATE.globalTotalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
      APP_STATE.globalHasNext = page * PAGE_SIZE < total;
      renderPaginationComponent({
        containerId: 'global-pagination',
        currentPage: page,
        totalPages: APP_STATE.globalTotalPages,
        totalItems: total,
        pageSize: PAGE_SIZE,
        hasNextPage: APP_STATE.globalHasNext,
        onPageChange: 'changeGlobalPage'
      });
    };
    const response = await client.searchProductsPage({
      kind: 'global',
      isCurrent: () => sequence === globalSearchSequence && frtPanelIsCurrent('tab-global-search') && document.getElementById('global-search-input')?.value.trim() === rawSearch,
      page,
      keyword: rawSearch,
      city: cityFilter,
      newDays: APP_STATE.filters.globalDays,
      priceRange: APP_STATE.filters.globalPrice,
      newPromo: APP_STATE.filters.globalPromo,
      sort: sortMode,
      location: APP_STATE.locationFilter,
      onCount: updateExactCount,
      shouldCount: () => sequence === globalSearchSequence
    });
    if (sequence !== globalSearchSequence) return;
    APP_STATE.globalProducts = response.rows;
    APP_STATE.globalTotalItems = response.total;
    APP_STATE.globalTotalPages = response.total === null ? page + (response.hasNext ? 1 : 0) : Math.max(1, Math.ceil(response.total / PAGE_SIZE));
    APP_STATE.globalHasNext = response.hasNext ?? (page * PAGE_SIZE < response.total);
    renderGlobalProducts();
    APP_STATE.loadedTabs.add('tab-global-search');
    return true;
  } catch (err) {
    if (sequence === globalSearchSequence) return err?.name === 'FRTStaleProductRequest' || !frtPanelIsCurrent('tab-global-search') ? undefined : showDatabaseUnavailable(err, 'global-products-grid');
  }
}

function changeGlobalPage(page) {
  fetchGlobalProducts(page);
  smoothScrollToTab('tab-global-search');
}

function renderGlobalProducts() {
  syncGlobalHeaderSort();
  const container = document.getElementById('global-products-grid');
  if (!container) return;
  container.removeAttribute('aria-busy');
  const items = APP_STATE.globalProducts || [];
  const totalItems = APP_STATE.globalTotalItems ?? null;
  container.style.opacity = '1';
  container.innerHTML = items.length ? items.map(p => {
    const info = productPromo(p);
    const promo = [info.isPromo ? p.promo_type : '', info.discountText ? '折合 '+info.discountText : ''].filter(Boolean).join(' · ');
    const status = p.is_sold_out === true ? '最近採集時售罄' : p.is_available === false ? '最近採集時不可購買' : p.delivery_available === true ? '可購買' : '—';
    const order = String(p.order_action_url || '');
    const args = escapeHtml(JSON.stringify([String(p.store_uuid || p.store_id || ''), String(p.product_uuid || p.product_id), String(p.product_name), String(p.store_name), order, storeMapAddress(p)]));
    const orderArgs = escapeHtml(JSON.stringify([order,String(p.product_name),String(p.store_name)]));
    const reference = p.display_original_price > p.price ? '<div class="list-secondary">平台參考價 '+window.UBER_DATA_CONTRACT.unitMoney(p.display_original_price)+'</div>' : '';
    return '<tr>'+
      '<td class="deal-store">'+storeMapLink(p)+(p.rating_value?'<div class="list-secondary">評分 '+escapeHtml(String(p.rating_value))+'</div>':'')+'</td>'+
      '<td class="deal-product">'+escapeHtml(p.product_name)+'</td>'+
      '<td class="deal-prices '+(info.isPromo?'list-promo-price':'')+'">'+window.UBER_DATA_CONTRACT.unitMoney(info.displayPrice)+(info.totalQty>1?' /件':'')+'</td>'+
      '<td>'+escapeHtml(p.city||'—')+'</td>'+
      '<td>'+escapeHtml(formatListingDate(p.first_seen))+'</td>'+
      '<td>'+(promo?'<span class="list-promo-price">'+escapeHtml(promo)+'</span>':'—')+reference+(p.cart_promo_label?'<div class="list-secondary">另有滿額活動（不計入單品折扣）</div>':'')+'</td>'+
      '<td>'+escapeHtml(status)+'</td>'+
      '<td class="deal-actions"><button type="button" data-action="history" data-args="'+args+'" class="underline">走勢</button> <a href="'+escapeHtml(safeOrderUrl(order||'#'))+'" target="_blank" rel="noopener noreferrer" data-action="order" data-args="'+orderArgs+'">'+(p.delivery_available===true?'前往點餐':'查看菜單')+'</a></td></tr>';
  }).join('') : '<tr><td colspan="8" class="py-12 text-center">查無相符商品，請調整篩選條件。</td></tr>';
  renderPaginationComponent({
    containerId:'global-pagination', currentPage:items.length?(APP_STATE.globalPage||1):1,
    totalPages:items.length?(APP_STATE.globalTotalPages||1):0,
    totalItems:items.length?totalItems:0, pageSize:PAGE_SIZE,
    hasNextPage:items.length>0&&Boolean(APP_STATE.globalHasNext), onPageChange:'changeGlobalPage'
  });
}

 // -----------------------------------------------------------------------------
// 7. 事件監聽與排序控制器綁定
// -----------------------------------------------------------------------------
function bindTableHeaderSort(reload, {tabId, filter, defaultSort, prefix, storageKey}, state=APP_STATE.filters, root=document) {
  const STORAGE_KEY=storageKey;
  const buttons=Array.from(root.querySelectorAll(`#${tabId} [data-frt-discount-sort], #${tabId} [data-frt-table-sort]`));
  const keyOf=b=>b.dataset.frtTableSort || b.dataset.frtDiscountSort;
  const validKeys=new Set(buttons.map(b=>keyOf(b)));
  const labelMap=new Map(buttons.map(b=>[keyOf(b), b.querySelector('.frt-sort-label')?.textContent||'']));
  const multiToggle=root.getElementById(prefix+'-multi-toggle');
  const clearBtn=root.getElementById(prefix+'-multi-clear');
  const readoutEl=root.getElementById(prefix+'-multi-readout');
  const listeners=new Set();

  function parseRuleString(raw){
    const out=[], seen=new Set();
    for(const part of String(raw||'').split(',')){
      const t=part.trim();
      const m=t.match(/^(.+)_(asc|desc)$/);
      if(!m||!validKeys.has(m[1])||seen.has(m[1]))continue;
      seen.add(m[1]);
      out.push({key:m[1], dir:m[2]});
    }
    return out;
  }

  let rules=parseRuleString(state[filter]||defaultSort);
  if(!rules.length)rules=parseRuleString(defaultSort);
  let multiMode=rules.length>1;

  try{
    const saved=JSON.parse(window.localStorage?.getItem(STORAGE_KEY)||'null');
    if(saved&&Array.isArray(saved.rules)){
      const restored=saved.rules.filter(r=>r&&validKeys.has(r.key)&&(r.dir==='asc'||r.dir==='desc'));
      if(restored.length){
        rules=restored;
        multiMode=Boolean(saved.multiMode)||restored.length>1;
      }
    }
  }catch(_){}

  function serialize(list){
    return list.length?list.map(r=>r.key+'_'+r.dir).join(','):defaultSort;
  }

  function persist(){
    state[filter]=serialize(rules);
    try{
      if(rules.length){
        window.localStorage?.setItem(STORAGE_KEY, JSON.stringify({rules, multiMode}));
      }else{
        window.localStorage?.removeItem(STORAGE_KEY);
      }
    }catch(_){}
  }

  function sync(){
    state[filter]=serialize(rules);
    const headings=new Set(buttons.map(b=>b.closest('th')));
    for(const th of headings)th.removeAttribute('aria-sort');
    for(const button of buttons){
      const key=keyOf(button);
      const idx=rules.findIndex(r=>r.key===key);
      const active=idx>=0;
      const direction=active?rules[idx].dir:'desc';
      button.dataset.direction=direction;
      button.dataset.rank=active?String(idx+1):'';
      button.setAttribute('aria-pressed',String(active));
      const rankEl=button.querySelector('.frt-sort-rank');
      if(rankEl)rankEl.textContent=(active&&(multiMode||rules.length>1))?String(idx+1):'';
      const th=button.closest('th');
      if(active && idx===0)th.setAttribute('aria-sort',direction==='asc'?'ascending':'descending');
      const label=labelMap.get(key)||'';
      const dirText=direction==='asc'?'升冪':'降冪';
      const nextText=direction==='asc'?'降冪':'升冪';
      button.setAttribute('aria-label',label+'：'+(active?(multiMode?'第'+(idx+1)+'順位，':'')+'目前'+dirText+'，切換為'+nextText:'降冪排序'));
    }
    if(multiToggle){
      multiToggle.setAttribute('aria-pressed', String(multiMode));
      const textEl=multiToggle.querySelector('.frt-multi-text');
      if(textEl)textEl.textContent=multiMode?'多欄排序：開':'多欄排序：關';
    }
    if(clearBtn){
      clearBtn.disabled=rules.length===0;
    }
    if(readoutEl){
      if(!rules.length){
        readoutEl.textContent='已清除排序 — 請依序點擊表頭設定第 1、2… 順位';
        readoutEl.classList.add('is-empty');
      }else{
        readoutEl.classList.remove('is-empty');
        readoutEl.textContent=rules.map((r,i)=>(i+1)+'. '+(labelMap.get(r.key)||r.key)+' '+(r.dir==='asc'?'↑':'↓')).join(' → ');
      }
    }
    for(const fn of listeners){try{fn(getSnapshot());}catch(_){}}
  }

  function getSnapshot(){
    return {
      rules: rules.map(r=>({...r})),
      multiMode,
      defaultSort,
      columns: buttons.map(b=>({key:keyOf(b), label:labelMap.get(keyOf(b))||''})),
    };
  }

  function applyAndReload(nextRules, nextMultiMode){
    rules=nextRules.map(r=>({key:r.key, dir:r.dir==='asc'?'asc':'desc'})).filter(r=>validKeys.has(r.key));
    if(typeof nextMultiMode==='boolean')multiMode=nextMultiMode;
    else if(rules.length>1)multiMode=true;
    persist();
    sync();
    reload(1);
  }

  for(const button of buttons){
    button.addEventListener('click',()=>{
      const key=keyOf(button);
      const idx=rules.findIndex(r=>r.key===key);
      if(multiMode){
        if(idx>=0){
          rules[idx].dir=rules[idx].dir==='desc'?'asc':'desc';
        }else{
          rules.push({key, dir:'desc'});
        }
      }else{
        if(idx===0&&rules.length===1){
          rules[0].dir=rules[0].dir==='desc'?'asc':'desc';
        }else{
          rules=[{key, dir:'desc'}];
        }
      }
      persist();
      sync();
      reload(1);
    });
  }

  if(multiToggle){
    multiToggle.addEventListener('click',()=>{
      multiMode=!multiMode;
      let shouldReload=false;
      if(!multiMode){
        if(rules.length>1){rules=[rules[0]]; shouldReload=true;}
        else if(!rules.length){rules=parseRuleString(defaultSort); shouldReload=true;}
      }
      persist();
      sync();
      if(shouldReload)reload(1);
    });
  }

  if(clearBtn){
    clearBtn.addEventListener('click',()=>{
      if(!rules.length)return;
      rules=[];
      persist();
      sync();
      reload(1);
    });
  }

  const controller={
    getSnapshot,
    setRules(nextRules, nextMultiMode){applyAndReload(nextRules, nextMultiMode);},
    subscribe(fn){listeners.add(fn); fn(getSnapshot()); return ()=>listeners.delete(fn);},
  };

  sync();
  return controller;
}

function bindDiscountHeaderSort(reload, state=APP_STATE.filters, root=document) {
  const ctrl=bindTableHeaderSort(reload,{tabId:'tab-discounts',filter:'discountSort',defaultSort:'discount_desc',prefix:'frt',storageKey:'frt_discount_sort_v1'},state,root);
  window.__FRT_DISCOUNT_SORT__=ctrl;
  return ctrl;
}

function syncGlobalHeaderSort(state=APP_STATE.filters, root=document) {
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

function initEventListeners() {
  document.querySelectorAll('.nav-tab').forEach(tab => {
    tab.addEventListener('click', () => {
      document.querySelectorAll('.nav-tab').forEach(t => {
        t.classList.remove('active', 'bg-red-500', 'text-white', 'shadow-md');
        t.classList.add('text-slate-600', 'dark:text-slate-400');
      });
      tab.classList.add('active', 'bg-red-500', 'text-white', 'shadow-md');
      tab.classList.remove('text-slate-600', 'dark:text-slate-400');

      const target = tab.getAttribute('data-target');
      document.querySelectorAll('.tab-content').forEach(c => c.classList.add('hidden'));
      document.getElementById(target).classList.remove('hidden');
      APP_STATE.currentTab = target;

      frtLoadShownPanel().catch(err => console.error(err));
    });
  });

  document.getElementById('stat-card-discount')?.addEventListener('click', () => switchTab('tab-discounts'));
  document.getElementById('stat-card-stores')?.addEventListener('click', () => {
    APP_STATE.filters.storeScope = 'new';
    APP_STATE.filters.storeSearch = '';
    APP_STATE.filters.storeCity = '全部';
    document.getElementById('store-scope-select').value = 'new';
    document.getElementById('store-search-input').value = '';
    document.getElementById('store-city-select').value = '全部';
    document.getElementById('new-stores-grid').innerHTML = '';
    document.getElementById('new-stores-empty').classList.add('hidden');
    document.getElementById('new-stores-counter').textContent = '讀取中…';
    APP_STATE.storesPage=1;
    APP_STATE.loadedTabs.delete('tab-stores');
    frtPanelLoads.delete('tab-stores');
    switchTab('tab-stores');
  });
  document.getElementById('stat-card-products')?.addEventListener('click', () => {
    APP_STATE.filters.productSearch = '';
    APP_STATE.filters.productDays = 7;
    APP_STATE.filters.productPrice = 'all';
    APP_STATE.filters.productPromo = 'all';
    document.getElementById('product-search-input').value = '';
    document.getElementById('product-days-select').value = '7';
    document.getElementById('product-price-select').value = 'all';
    document.getElementById('product-promo-select').value = 'all';
    document.getElementById('new-products-grid').innerHTML = '';
    document.getElementById('new-products-empty').classList.add('hidden');
    document.getElementById('new-products-counter').textContent = '讀取中…';
    APP_STATE.productsPage=1;
    APP_STATE.loadedTabs.delete('tab-products');
    frtPanelLoads.delete('tab-products');
    switchTab('tab-products');
  });
  document.getElementById('stat-card-promos')?.addEventListener('click', () => switchTab('tab-promos'));

  // Tab 1 filters
  document.getElementById('discount-pct-select')?.addEventListener('change', e => {
    APP_STATE.filters.discountMinPct = parseFloat(e.target.value);
    fetchDiscounts(1);
  });
  document.getElementById('discount-savings-select')?.addEventListener('change', e => {
    APP_STATE.filters.discountMinSavings = parseFloat(e.target.value);
    fetchDiscounts(1);
  });
  window.__FRT_TABLE_SORTS__ = { 'tab-discounts': bindDiscountHeaderSort(fetchDiscounts) };
  (() => {
    const el = document.getElementById('discount-search-input');
    if (!el) return;
    let t = null;
    const run = () => {
      clearTimeout(t);
      if (APP_STATE.filters.discountSearch === el.value) return;
      APP_STATE.filters.discountSearch = el.value;
      fetchDiscounts(1);
    };
    const schedule = e => {
      clearTimeout(t);
      if (!e.isComposing) t = setTimeout(run, 250);
    };
    el.addEventListener('input', schedule);
    el.addEventListener('compositionstart', () => clearTimeout(t));
    el.addEventListener('compositionend', schedule);
    el.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing) run(); });
  })();

  // Tab 2 filters
  (() => {
    const el = document.getElementById('store-search-input');
    if (!el) return;
    let t = null;
    const run = () => {
      clearTimeout(t);
      if (APP_STATE.filters.storeSearch === el.value) return;
      APP_STATE.filters.storeSearch = el.value;
      fetchNewStores(1);
    };
    const schedule = e => {
      clearTimeout(t);
      if (!e.isComposing) t = setTimeout(run, 250);
    };
    el.addEventListener('input', schedule);
    el.addEventListener('compositionstart', () => clearTimeout(t));
    el.addEventListener('compositionend', schedule);
    el.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing) run(); });
  })();
  document.getElementById('store-city-select')?.addEventListener('change', e => {
    APP_STATE.filters.storeCity = e.target.value;
    fetchNewStores(1);
  });
  window.__FRT_TABLE_SORTS__['tab-stores']=bindTableHeaderSort(fetchNewStores,{tabId:'tab-stores',filter:'storeSort',defaultSort:'new_desc',prefix:'frt-store',storageKey:'frt_store_sort_v1'});
  document.getElementById('store-scope-select')?.addEventListener('change', e => {
    APP_STATE.filters.storeScope = e.target.value;
    document.getElementById('new-stores-grid').innerHTML = '';
    document.getElementById('new-stores-empty').classList.add('hidden');
    document.getElementById('new-stores-counter').textContent = '讀取中…';
    fetchNewStores(1);
  });

  // Tab 3 filters
  for (const [id, key] of [['product-days-select','productDays'], ['product-price-select','productPrice'], ['product-promo-select','productPromo']]) {
    document.getElementById(id)?.addEventListener('change', e => {
      APP_STATE.filters[key] = key === 'productDays' ? Number(e.target.value) : e.target.value;
      fetchNewProducts(1);
    });
  }
  window.__FRT_TABLE_SORTS__['tab-products']=bindTableHeaderSort(fetchNewProducts,{tabId:'tab-products',filter:'productSort',defaultSort:'new_desc',prefix:'frt-product',storageKey:'frt_product_sort_v1'});
  (() => {
    const el = document.getElementById('product-search-input');
    if (!el) return;
    let t = null;
    const run = () => {
      clearTimeout(t);
      if (APP_STATE.filters.productSearch === el.value) return;
      APP_STATE.filters.productSearch = el.value;
      fetchNewProducts(1);
    };
    const schedule = e => {
      clearTimeout(t);
      if (!e.isComposing) t = setTimeout(run, 250);
    };
    el.addEventListener('input', schedule);
    el.addEventListener('compositionstart', () => clearTimeout(t));
    el.addEventListener('compositionend', schedule);
    el.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing) run(); });
  })();

  // Tab 4 filters
  (() => {
    const el = document.getElementById('promo-search-input');
    if (!el) return;
    let t = null;
    const run = () => {
      clearTimeout(t);
      if (APP_STATE.filters.promoSearch === el.value) return;
      APP_STATE.filters.promoSearch = el.value;
      fetchPromotions(1);
    };
    const schedule = e => {
      clearTimeout(t);
      if (!e.isComposing) t = setTimeout(run, 250);
    };
    el.addEventListener('input', schedule);
    el.addEventListener('compositionstart', () => clearTimeout(t));
    el.addEventListener('compositionend', schedule);
    el.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing) run(); });
  })();
  document.getElementById('promo-type-select')?.addEventListener('change', e => {
    APP_STATE.filters.promoType = e.target.value;
    fetchPromotions(1);
  });
  window.__FRT_TABLE_SORTS__['tab-promos']=bindTableHeaderSort(fetchPromotions,{tabId:'tab-promos',filter:'promoSort',defaultSort:'price_asc',prefix:'frt-promo',storageKey:'frt_promo_sort_v1'});

  window.dispatchEvent(new Event('frt-table-sorts-ready'));

  // Tab 5 filters
  const globalInput = document.getElementById('global-search-input');
  if (globalInput) {
    let keywordTimer,pendingKeyword,pendingSearch;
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
    });
  }
  for (const [id,key] of [['global-days-select','globalDays'],['global-price-select','globalPrice'],['global-promo-select','globalPromo']]) {
    document.getElementById(id)?.addEventListener('change', e => {
      APP_STATE.filters[key] = key === 'globalDays' ? Number(e.target.value) : e.target.value;
      fetchGlobalProducts(1);
    });
  }
  bindGlobalHeaderSort(fetchGlobalProducts);

  // A full-page refresh always opens the latest published immutable DB.
  const clearUpdateTime = () => {
    const el = document.getElementById('batch-time-text');
    if (el) el.textContent = '讀取中…';
  };
  document.getElementById('btn-refresh')?.addEventListener('click', () => {
    clearUpdateTime();
    window.location.reload();
  });
  window.addEventListener('pageshow', event => {
    if (!event.persisted || !frtHasLocation()) return;
    getCatalogClient().then(client => client.checkLatestGeneration?.()).then(hasUpdate => {
      if (hasUpdate) frtRefreshDashboardScope(true).catch(() => {});
    }).catch(() => {});
  });

  // Modal close handlers
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') hidePriceHistoryModal();
    else frtTrapHistoryTab(e);
  });
  document.getElementById('modal-close-btn')?.addEventListener('click', hidePriceHistoryModal);
  document.getElementById('price-history-modal')?.addEventListener('click', e => {
    if (e.target.id === 'price-history-modal') hidePriceHistoryModal();
  });
}

// Dataset text is data, never executable HTML event-handler code.
document.addEventListener('click', event => {
  const element = event.target.closest('[data-action][data-args]');
  if (!element) return;
  try {
    const args = JSON.parse(element.dataset.args);
    if (element.dataset.action === 'history') showPriceHistoryModal(...args,element);
    else if (element.dataset.action === 'order') openUberEatsOrder(event, ...args);
  } catch (error) {
    console.error('Invalid action data', error);
  }
});

let frtScopeRefresh=null;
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
async function frtRefreshDashboardScope(forceRefresh=false){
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
    if(forceRefresh){
      const client=await getCatalogClient();
      client.resetGeneration();
    }
    return frtRunDashboard(async()=>{
      const ok=await loadDashboardData();
      if(ok!==true)return false;
      frtShowDataNotice(null);
      return true;
    });
  })().finally(()=>{frtScopeRefresh=null;});
  return frtScopeRefresh;
}
