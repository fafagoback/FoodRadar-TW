const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const elements = new Map();
const opened = [];
let clipboardAccesses = 0;
let document;

function element(id) {
  if (!elements.has(id)) {
    const classes = new Set(id === 'price-history-modal' ? ['hidden'] : []);
    elements.set(id, {
      textContent: '',
      innerHTML: '',
      href: '#',
      isConnected: true,
      classList: {
        add: name => classes.add(name),
        remove: name => classes.delete(name),
        contains: name => classes.has(name),
      },
      querySelector: selector => selector === '#modal-close-btn' ? element('modal-close-btn') : null,
      closest: () => null,
      getClientRects: () => [{}],
      focus() { document.activeElement = this; },
      getContext: () => ({}),
    });
  }
  return elements.get(id);
}

document = {
  readyState: 'loading',
  addEventListener() {},
  getElementById: element,
  querySelectorAll: () => [element('main')],
  documentElement: element('root'),
};

class Chart {
  constructor(_context, {data}) {
    this.data = data;
  }

  destroy() {}
}

const context = vm.createContext({
  console,
  URL,
  setTimeout,
  clearTimeout,
  document,
  localStorage: {removeItem() {}},
  window: {
    addEventListener() {},
    location: {href: 'https://discount.monsterport.com/', pathname: '/'},
    UBER_RADAR_CONFIG: {ENABLE_SQLITE: false},
    isSecureContext: true,
    Chart,
    open: (...args) => opened.push(args),
  },
  navigator: {
    get clipboard() {
      clipboardAccesses++;
      throw new Error('Clipboard unavailable');
    },
  },
  Chart,
});

for (const file of ['data-contract.js', 'app-pricing.js', 'app-ui.js', 'app-history.js', 'app.js']) {
  vm.runInContext(fs.readFileSync('web/' + file, 'utf8'), context);
}

const chart = () => vm.runInContext('APP_STATE.chartInstance', context);

(async () => {
  const root = document.documentElement;
  root.classList.add('dark');
  context.initTheme();
  assert.equal(root.classList.contains('dark'), false);

  const modal = element('price-history-modal');
  const opener = element('history-link');
  const orderButton = element('modal-order-btn');
  const orderUrl = 'https://www.ubereats.com/tw/store/test';
  const click = {preventDefault() {}, stopPropagation() {}};

  await context.showPriceHistoryModal('s', 'p', '商品', '店家', orderUrl, '', opener);
  assert.equal(modal.classList.contains('hidden'), false);
  assert.equal(element('main').inert, true);
  assert.equal(document.activeElement, element('modal-close-btn'));
  assert.equal(element('modal-product-name').textContent, '商品');
  assert.match(element('modal-store-name').innerHTML, /href="https:\/\/www\.google\.com\/maps\/search\/\?api=1&amp;query=/);
  assert.match(element('modal-store-name').innerHTML, />店家<\/a>/);
  assert.equal(chart().data.datasets[0].data.length, 0);

  context.showToast = () => {};
  orderButton.onclick(click);
  assert.deepEqual(opened.pop(), [orderUrl, '_blank', 'noopener,noreferrer']);

  context.hidePriceHistoryModal();
  assert.equal(modal.classList.contains('hidden'), true);
  assert.equal(element('main').inert, false);
  assert.equal(document.activeElement, opener);
  assert.equal(chart(), null);

  vm.runInContext(`APP_STATE.allProducts = [
    {store_id:'wrong',product_id:'p',price:999},
    {store_id:'s',product_id:'p',price:100,quantity:2,promo_type:'買1送1',effective_price:50,
      eff_price:50,price_evidence_status:'VERIFIED_MENU',is_open:1}
  ]`, context);
  await context.showPriceHistoryModal('s', 'p', '商品', '店家', '');
  assert.equal(chart().data.datasets[0].data[0], 50);

  orderButton.onclick(click);
  assert.deepEqual(opened.pop(), [
    'https://www.ubereats.com/tw/search?q=' + encodeURIComponent('店家'),
    '_blank',
    'noopener,noreferrer',
  ]);
  assert.equal(clipboardAccesses, 0);

  context.window.UBER_RADAR_CONFIG.ENABLE_SQLITE = true;
  let resolveHistory;
  context.getCatalogClient = async () => ({
    packedCurrentProduct: async () => null,
    packedHistory: () => new Promise(resolve => { resolveHistory = resolve; }),
  });
  const pending = context.showPriceHistoryModal('s', 'p', '商品', '店家', '');
  await new Promise(setImmediate);
  context.hidePriceHistoryModal();
  resolveHistory([]);
  await pending;
  assert.equal(modal.classList.contains('hidden'), true);
  assert.equal(chart(), null);

  console.log('PASS: light theme, price history modal, store identity, stale history cancellation, and ordering without clipboard');
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
