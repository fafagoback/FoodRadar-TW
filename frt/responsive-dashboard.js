(() => {
  const headings = [...document.querySelectorAll('#tab-discounts [data-frt-discount-sort]')];
  const select = document.getElementById('frt-compact-field');
  const direction = document.getElementById('frt-compact-direction');
  for (const heading of headings) {
    select.add(new Option(heading.querySelector('.frt-sort-label').textContent, heading.dataset.frtDiscountSort));
  }
  function sync() {
    const active = headings.find(heading => heading.getAttribute('aria-pressed') === 'true');
    if (!active) return;
    select.value = active.dataset.frtDiscountSort;
    const ascending = active.dataset.direction === 'asc';
    direction.textContent = ascending ? '↑ 升冪' : '↓ 降冪';
    direction.setAttribute('aria-label', ascending ? '目前升冪，切換降冪' : '目前降冪，切換升冪');
  }
  select.addEventListener('change', () => {
    headings.find(heading => heading.dataset.frtDiscountSort === select.value)?.click();
  });
  direction.addEventListener('click', () => {
    headings.find(heading => heading.dataset.frtDiscountSort === select.value)?.click();
  });
  const observer = new MutationObserver(sync);
  for (const heading of headings) {
    observer.observe(heading, {attributes:true, attributeFilter:['aria-pressed','data-direction']});
  }
  sync();
})();

// Route FRT pagination through the original loaders and keep the results in view as each page loads.
(() => {
  const pagination = [
    ['changeDiscountsPage', 'tab-discounts', fetchDiscounts],
    ['changeStoresPage', 'tab-stores', fetchNewStores],
    ['changeProductsPage', 'tab-products', fetchNewProducts],
    ['changePromosPage', 'tab-promos', fetchPromotions],
    ['changeGlobalPage', 'tab-global-search', fetchGlobalProducts]
  ];
  for (const [handler, tabId, loadPage] of pagination) {
    window[handler] = async page => {
      const tab = document.getElementById(tabId);
      const table = tab.querySelector('.swiss-table-wrap');
      const header = document.querySelector('body > header');
      const headerHeight = header?.getBoundingClientRect().height || 0;

      // Keep the results reachable on short last pages and while rows reload.
      table.style.minHeight = `calc(100dvh - ${headerHeight + 8}px)`;
      const pending = loadPage(page);
      const resultsStart = [...tab.querySelectorAll('.frt-compact-sort, .swiss-table-wrap thead, .swiss-table-wrap tbody')]
        .find(element => element.getClientRects().length);
      if (resultsStart) {
        const top = window.scrollY + resultsStart.getBoundingClientRect().top - headerHeight - 8;
        window.scrollTo({top, behavior:'instant'});
      }
      return Promise.resolve(pending).finally(() => { table.style.minHeight = ''; });
    };
  }
})();
