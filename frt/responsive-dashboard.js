(() => {
  const summaryValue = document.getElementById('frt-compact-summary-value');
  const toggleBtn = document.getElementById('frt-compact-toggle');
  const panel = document.getElementById('frt-compact-panel');
  const primarySelect = document.getElementById('frt-compact-primary-field');
  const primaryDir = document.getElementById('frt-compact-primary-dir');
  const secondarySelect = document.getElementById('frt-compact-secondary-field');
  const secondaryDir = document.getElementById('frt-compact-secondary-dir');
  const swapBtn = document.getElementById('frt-compact-swap');
  const doneBtn = document.getElementById('frt-compact-done');
  const presetBtns = [...document.querySelectorAll('#frt-compact-panel [data-frt-preset]')];
  if (!summaryValue || !toggleBtn || !panel || !primarySelect || !secondarySelect) return;

  let panelOpen = false;
  function setPanelOpen(next) {
    panelOpen = Boolean(next);
    panel.hidden = !panelOpen;
    toggleBtn.setAttribute('aria-expanded', String(panelOpen));
    toggleBtn.textContent = panelOpen ? '收合 ▴' : '調整 ▾';
  }
  toggleBtn.addEventListener('click', () => setPanelOpen(!panelOpen));
  doneBtn?.addEventListener('click', () => setPanelOpen(false));

  function initWithController(ctrl) {
    let snap = ctrl.getSnapshot();
    const labelOf = (key) => snap.columns.find(c => c.key === key)?.label || key;

    function fillSelect(el, selectedKey, includeNone, excludeKey) {
      el.innerHTML = '';
      if (includeNone) el.add(new Option('（無）', ''));
      for (const col of snap.columns) {
        if (col.key === excludeKey) continue;
        el.add(new Option(col.label, col.key));
      }
      el.value = selectedKey || '';
    }

    function render(nextSnap) {
      snap = nextSnap;
      const effective = snap.rules.length ? snap.rules : [{ key: 'discount', dir: 'desc' }];
      const primary = effective[0];
      const secondary = effective[1] || null;

      summaryValue.textContent = effective
        .slice(0, 2)
        .map(r => `${labelOf(r.key)} ${r.dir === 'asc' ? '↑' : '↓'}`)
        .join(' · ');

      fillSelect(primarySelect, primary.key, false, null);
      fillSelect(secondarySelect, secondary ? secondary.key : '', true, primary.key);

      const pAsc = primary.dir === 'asc';
      primaryDir.textContent = pAsc ? '↑ 升冪' : '↓ 降冪';
      primaryDir.setAttribute('aria-label', pAsc ? '第1順位目前升冪，切換降冪' : '第1順位目前降冪，切換升冪');

      if (secondary) {
        const sAsc = secondary.dir === 'asc';
        secondaryDir.disabled = false;
        secondaryDir.textContent = sAsc ? '↑ 升冪' : '↓ 降冪';
        secondaryDir.setAttribute('aria-label', sAsc ? '第2順位目前升冪，切換降冪' : '第2順位目前降冪，切換升冪');
      } else {
        secondaryDir.disabled = true;
        secondaryDir.textContent = '—';
        secondaryDir.setAttribute('aria-label', '尚未設定第2順位');
      }
      if (swapBtn) swapBtn.disabled = !secondary;

      const serialized = effective.map(r => `${r.key}_${r.dir}`).join(',');
      for (const btn of presetBtns) {
        btn.setAttribute('aria-pressed', String(btn.dataset.frtPreset === serialized));
      }
    }

    primarySelect.addEventListener('change', () => {
      const key = primarySelect.value;
      const cur = snap.rules.length ? snap.rules.map(r => ({ ...r })) : [{ key: 'discount', dir: 'desc' }];
      if (cur[1]?.key === key) {
        ctrl.setRules([cur[1], cur[0], ...cur.slice(2)], true);
      } else {
        cur[0] = { key, dir: cur[0].dir };
        ctrl.setRules(cur, cur.length > 1 ? true : snap.multiMode);
      }
    });

    primaryDir.addEventListener('click', () => {
      const cur = snap.rules.length ? snap.rules.map(r => ({ ...r })) : [{ key: 'discount', dir: 'desc' }];
      cur[0].dir = cur[0].dir === 'asc' ? 'desc' : 'asc';
      ctrl.setRules(cur, snap.multiMode);
    });

    secondarySelect.addEventListener('change', () => {
      const key = secondarySelect.value;
      const cur = snap.rules.length ? snap.rules.map(r => ({ ...r })) : [{ key: 'discount', dir: 'desc' }];
      if (!key) {
        ctrl.setRules([cur[0]], false);
      } else if (key !== cur[0].key) {
        const next = [cur[0], { key, dir: cur[1]?.dir || 'desc' }];
        ctrl.setRules(next, true);
      }
    });

    secondaryDir.addEventListener('click', () => {
      if (snap.rules.length < 2) return;
      const cur = snap.rules.map(r => ({ ...r }));
      cur[1].dir = cur[1].dir === 'asc' ? 'desc' : 'asc';
      ctrl.setRules(cur, true);
    });

    swapBtn?.addEventListener('click', () => {
      if (snap.rules.length < 2) return;
      const cur = snap.rules.map(r => ({ ...r }));
      ctrl.setRules([cur[1], cur[0], ...cur.slice(2)], true);
    });

    for (const btn of presetBtns) {
      btn.addEventListener('click', () => {
        const next = String(btn.dataset.frtPreset || '')
          .split(',')
          .map(part => {
            const m = part.trim().match(/^(.+)_(asc|desc)$/);
            return m ? { key: m[1], dir: m[2] } : null;
          })
          .filter(Boolean);
        if (next.length) ctrl.setRules(next, next.length > 1);
      });
    }

    ctrl.subscribe(render);
  }

  function boot() {
    if (window.__FRT_DISCOUNT_SORT__) {
      initWithController(window.__FRT_DISCOUNT_SORT__);
    } else {
      window.addEventListener('DOMContentLoaded', () => {
        if (window.__FRT_DISCOUNT_SORT__) initWithController(window.__FRT_DISCOUNT_SORT__);
      }, { once: true });
    }
  }
  boot();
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
