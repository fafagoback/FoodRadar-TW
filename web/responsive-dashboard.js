(() => {
  function bindCompactSort(prefix, ctrl) {
  const summaryValue = document.getElementById(prefix+'-compact-summary-value');
  const toggleBtn = document.getElementById(prefix+'-compact-toggle');
  const panel = document.getElementById(prefix+'-compact-panel');
  const rowsContainer = document.getElementById(prefix+'-compact-rows');
  const addBtn = document.getElementById(prefix+'-compact-add');
  const clearBtn = document.getElementById(prefix+'-compact-clear');
  const doneBtn = document.getElementById(prefix+'-compact-done');
  const presetBtns = [...document.querySelectorAll(`#${prefix}-compact-panel [data-frt-preset]`)];
  if (!summaryValue || !toggleBtn || !panel || !rowsContainer) return;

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

    function render(nextSnap) {
      snap = nextSnap;
      const rules = snap.rules;

      if (!rules.length) {
        const match = snap.defaultSort.match(/^(.+)_(asc|desc)$/);
        summaryValue.textContent = match ? `已清除（預設${labelOf(match[1])} ${match[2] === 'asc' ? '↑' : '↓'}）` : '已清除排序';
      } else {
        summaryValue.textContent = rules
          .map(r => `${labelOf(r.key)} ${r.dir === 'asc' ? '↑' : '↓'}`)
          .join(' · ');
      }

      rowsContainer.innerHTML = '';
      if (!rules.length) {
        const empty = document.createElement('div');
        empty.className = 'frt-compact-empty';
        empty.textContent = '已清除排序，點下方「+ 新增順位」或上方常用組合即可重新設定';
        rowsContainer.appendChild(empty);
      } else {
        const usedKeys = new Set(rules.map(r => r.key));
        rules.forEach((rule, idx) => {
          const row = document.createElement('div');
          row.className = 'frt-compact-row';

          const rank = document.createElement('span');
          rank.className = 'frt-compact-rank';
          rank.textContent = String(idx + 1);

          const select = document.createElement('select');
          select.setAttribute('aria-label', `第 ${idx + 1} 順位欄位`);
          for (const col of snap.columns) {
            if (col.key !== rule.key && usedKeys.has(col.key)) continue;
            select.add(new Option(col.label, col.key));
          }
          select.value = rule.key;
          select.addEventListener('change', () => {
            const next = snap.rules.map(r => ({ ...r }));
            next[idx] = { key: select.value, dir: next[idx].dir };
            ctrl.setRules(next, next.length > 1 ? true : snap.multiMode);
          });

          const dirBtn = document.createElement('button');
          dirBtn.type = 'button';
          dirBtn.className = 'frt-compact-dir';
          const isAsc = rule.dir === 'asc';
          dirBtn.textContent = isAsc ? '↑ 升' : '↓ 降';
          dirBtn.setAttribute('aria-label', `第 ${idx + 1} 順位目前${isAsc ? '升冪' : '降冪'}，切換`);
          dirBtn.addEventListener('click', () => {
            const next = snap.rules.map(r => ({ ...r }));
            next[idx].dir = next[idx].dir === 'asc' ? 'desc' : 'asc';
            ctrl.setRules(next, next.length > 1 ? true : snap.multiMode);
          });

          const upBtn = document.createElement('button');
          upBtn.type = 'button';
          upBtn.className = 'frt-compact-move';
          upBtn.textContent = '↑';
          upBtn.disabled = idx === 0;
          upBtn.setAttribute('aria-label', `將第 ${idx + 1} 順位往前移`);
          upBtn.addEventListener('click', () => {
            if (idx <= 0) return;
            const next = snap.rules.map(r => ({ ...r }));
            [next[idx - 1], next[idx]] = [next[idx], next[idx - 1]];
            ctrl.setRules(next, next.length > 1 ? true : snap.multiMode);
          });

          const delBtn = document.createElement('button');
          delBtn.type = 'button';
          delBtn.className = 'frt-compact-del';
          delBtn.textContent = '×';
          delBtn.setAttribute('aria-label', `移除第 ${idx + 1} 順位`);
          delBtn.addEventListener('click', () => {
            const next = snap.rules.filter((_, i) => i !== idx);
            ctrl.setRules(next, next.length > 1 ? true : snap.multiMode);
          });

          row.append(rank, select, dirBtn, upBtn, delBtn);
          rowsContainer.appendChild(row);
        });
      }

      const remaining = snap.columns.filter(c => !rules.some(r => r.key === c.key));
      if (addBtn) addBtn.disabled = remaining.length === 0;
      if (clearBtn) clearBtn.disabled = rules.length === 0;

      const serialized = rules.map(r => `${r.key}_${r.dir}`).join(',');
      for (const btn of presetBtns) {
        btn.setAttribute('aria-pressed', String(btn.dataset.frtPreset === serialized));
      }
    }

    addBtn?.addEventListener('click', () => {
      const used = new Set(snap.rules.map(r => r.key));
      const nextCol = snap.columns.find(c => !used.has(c.key));
      if (!nextCol) return;
      const next = [...snap.rules.map(r => ({ ...r })), { key: nextCol.key, dir: 'desc' }];
      ctrl.setRules(next, next.length > 1);
    });

    clearBtn?.addEventListener('click', () => {
      if (!snap.rules.length) return;
      ctrl.setRules([], snap.multiMode);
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

  initWithController(ctrl);
  }
  function boot() {
    const controllers = window.__FRT_TABLE_SORTS__;
    if (!controllers) return;
    for (const [tab, prefix] of Object.entries({'tab-discounts':'frt','tab-stores':'frt-store','tab-products':'frt-product','tab-promos':'frt-promo'})) {
      if (controllers[tab]) bindCompactSort(prefix, controllers[tab]);
    }
  }
  if (window.__FRT_TABLE_SORTS__?.['tab-promos']) boot();
  else window.addEventListener('frt-table-sorts-ready', boot, { once: true });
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
