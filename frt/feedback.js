/* FRT user feedback widget: visible from landing screen, submits silently captured context to Supabase schema "FRT". */
(() => {
  const SUPABASE_URL = 'https://unapiwajmgqqtdkixaab.supabase.co';
  const SUPABASE_KEY = 'sb_publishable_L09XC4Tekm6cZaPTTczm3g_Aap-SOSy';
  const SUPABASE_SCHEMA = 'FRT';
  const FEEDBACK_ENDPOINT = `${SUPABASE_URL}/rest/v1/feedback`;
  const IMGBB_API_KEY = 'b4b27635234ffd87e62d656266984900';
  const IMGBB_UPLOAD_URL = `https://api.imgbb.com/1/upload?key=${IMGBB_API_KEY}`;
  const CF_TRACE_URL = '/cdn-cgi/trace';
  const IPIFY_URL = 'https://api64.ipify.org?format=json';
  const IP_FETCH_TIMEOUT_MS = 2000;
  const MAX_IMAGES = 3;
  const MAX_IMAGE_BYTES = 32 * 1024 * 1024;
  const MAX_IMAGE_WIDTH = 1280;
  const CATEGORIES = ['價格/優惠有誤', '功能許願', '介面或操作異常', '其他建議'];
  const MAX_LEN = 500;

  const TAB_LABELS = {
    'tab-discounts': '7 天低價',
    'tab-stores': '新進駐店家',
    'tab-products': '老店新菜',
    'tab-promos': '折扣活動',
    'tab-global-search': '全庫檢索'
  };

  const DISCOUNT_SORT_LABELS = {
    store_name: '店家',
    product_name: '商品',
    price: '價格變化',
    discount_started: '特價偵測日',
    discount: '降幅',
    savings: '現省'
  };

  let cachedClientIp = null;
  let clientIpPromise = null;

  function getDeviceType(width) {
    if (width < 640) return 'mobile';
    if (width <= 1024) return 'tablet';
    return 'desktop';
  }

  function isValidIp(value) {
    const ip = String(value || '').trim();
    if (!ip || ip.length > 64) return false;
    return /^(?:[0-9]{1,3}\.){3}[0-9]{1,3}$/.test(ip) || (ip.includes(':') && /^[0-9a-fA-F:]+$/.test(ip));
  }

  async function fetchWithTimeout(url, timeoutMs) {
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
    try {
      return await fetch(url, {
        method: 'GET',
        cache: 'no-store',
        signal: controller ? controller.signal : undefined
      });
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  async function resolveClientIp() {
    if (cachedClientIp) return cachedClientIp;
    if (clientIpPromise) return clientIpPromise;

    clientIpPromise = (async () => {
      try {
        const res = await fetchWithTimeout(CF_TRACE_URL, IP_FETCH_TIMEOUT_MS);
        if (res && res.ok) {
          const text = await res.text();
          const match = text.match(/^ip=([^\s]+)$/m);
          if (match && isValidIp(match[1])) {
            cachedClientIp = match[1].trim();
            return cachedClientIp;
          }
        }
      } catch (_) {}

      try {
        const res = await fetchWithTimeout(IPIFY_URL, IP_FETCH_TIMEOUT_MS);
        if (res && res.ok) {
          const data = await res.json();
          if (data && isValidIp(data.ip)) {
            cachedClientIp = data.ip.trim();
            return cachedClientIp;
          }
        }
      } catch (_) {}

      return null;
    })().finally(() => {
      clientIpPromise = null;
    });

    return clientIpPromise;
  }

  function parseUserAgent(uaString, opts = {}) {
    const ua = String(uaString || '');
    const maxTouchPoints = Number(opts.maxTouchPoints ?? (typeof navigator !== 'undefined' ? navigator.maxTouchPoints : 0)) || 0;

    let device = 'Unknown';
    let os = 'Unknown';

    if (/iPhone/i.test(ua)) {
      device = 'iPhone';
      const m = ua.match(/CPU iPhone OS (\d+[._\d]*)/i);
      os = m ? `iOS ${m[1].replace(/_/g, '.')}` : 'iOS';
    } else if (/iPad/i.test(ua) || (/Macintosh/i.test(ua) && maxTouchPoints > 1)) {
      device = 'iPad';
      const m = ua.match(/CPU OS (\d+[._\d]*)/i) || ua.match(/Mac OS X (\d+[._\d]*)/i);
      os = m ? `iPadOS ${m[1].replace(/_/g, '.')}` : 'iPadOS';
    } else if (/iPod/i.test(ua)) {
      device = 'iPod';
      const m = ua.match(/CPU iPhone OS (\d+[._\d]*)/i);
      os = m ? `iOS ${m[1].replace(/_/g, '.')}` : 'iOS';
    } else if (/Android/i.test(ua)) {
      const verMatch = ua.match(/Android\s+([\d.]+)/i);
      os = verMatch ? `Android ${verMatch[1]}` : 'Android';
      let model = '';
      const paren = ua.match(/\(([^)]+)\)/);
      if (paren) {
        const tokens = paren[1].split(';').map(t => t.trim()).filter(Boolean);
        for (const token of tokens) {
          if (/^(Linux|U|Android\b.*|wv|Mobile|Tablet|[a-z]{2}(?:-[A-Z]{2})?)$/i.test(token)) continue;
          const cleaned = token.replace(/\s+Build\/.*$/i, '').trim();
          if (!cleaned || cleaned === 'K') continue;
          model = cleaned;
          break;
        }
      }
      if (model) {
        device = `Android (${model})`;
      } else {
        device = /Mobile/i.test(ua) ? 'Android' : 'Android Tablet';
      }
    } else if (/CrOS/i.test(ua)) {
      device = 'Chromebook';
      os = 'ChromeOS';
    } else if (/Windows/i.test(ua)) {
      device = 'Windows';
      const m = ua.match(/Windows NT ([\d.]+)/i);
      const ntMap = { '10.0': 'Windows 10/11', '6.3': 'Windows 8.1', '6.2': 'Windows 8', '6.1': 'Windows 7' };
      os = (m && ntMap[m[1]]) ? ntMap[m[1]] : 'Windows';
    } else if (/Macintosh|Mac OS X/i.test(ua)) {
      device = 'Mac';
      const m = ua.match(/Mac OS X (\d+[._\d]*)/i);
      os = m ? `macOS ${m[1].replace(/_/g, '.')}` : 'macOS';
    } else if (/Linux/i.test(ua)) {
      device = 'Linux';
      os = 'Linux';
    }

    let browser = 'Unknown';
    if (/Line\//i.test(ua)) {
      browser = 'LINE';
    } else if (/FBAN|FBAV/i.test(ua)) {
      browser = 'Facebook';
    } else if (/Instagram/i.test(ua)) {
      browser = 'Instagram';
    } else if (/MicroMessenger/i.test(ua)) {
      browser = 'WeChat';
    } else if (/EdgA?\/|EdgiOS\//i.test(ua)) {
      browser = 'Edge';
    } else if (/OPR\/|OPT\/|Opera/i.test(ua)) {
      browser = 'Opera';
    } else if (/SamsungBrowser\//i.test(ua)) {
      browser = 'Samsung Internet';
    } else if (/DuckDuckGo\//i.test(ua)) {
      browser = 'DuckDuckGo';
    } else if (/CriOS\//i.test(ua)) {
      browser = 'Chrome';
    } else if (/FxiOS\/|Firefox\//i.test(ua)) {
      browser = 'Firefox';
    } else if (/Chrome\/|Chromium\//i.test(ua)) {
      browser = 'Chrome';
    } else if (/Safari\//i.test(ua)) {
      browser = 'Safari';
    } else if (/AppleWebKit/i.test(ua) && /iPhone|iPad|iPod/i.test(ua)) {
      browser = 'Safari (WebView)';
    }

    return { device, browser, os };
  }

  function selectedText(id) {
    const el = document.getElementById(id);
    if (!el || !el.options || el.selectedIndex < 0) return '';
    return String(el.options[el.selectedIndex]?.textContent || '').trim();
  }

  function parseRuleString(raw, labelMap) {
    const out = [];
    for (const part of String(raw || '').split(',')) {
      const m = part.trim().match(/^(.+)_(asc|desc)$/);
      if (!m) continue;
      out.push({
        key: m[1],
        dir: m[2],
        label: labelMap[m[1]] || m[1]
      });
    }
    return out;
  }

  function collectSortInfo(tab, filters) {
    if (tab === 'tab-discounts') {
      const ctrl = window.__FRT_DISCOUNT_SORT__;
      if (ctrl && typeof ctrl.getSnapshot === 'function') {
        const snap = ctrl.getSnapshot();
        const colMap = Object.fromEntries((snap.columns || []).map(c => [c.key, c.label]));
        const rules = (snap.rules || []).map(r => ({
          key: r.key,
          dir: r.dir,
          label: colMap[r.key] || DISCOUNT_SORT_LABELS[r.key] || r.key
        }));
        const mode = rules.map(r => `${r.key}_${r.dir}`).join(',') || '';
        const modeTag = snap.multiMode ? '多欄排序：開' : '單欄排序';
        const summary = rules.length
          ? `${rules.map(r => `${r.label} ${r.dir === 'asc' ? '↑' : '↓'}`).join(' · ')}（${modeTag}）`
          : `已清除（預設降幅 ↓，${modeTag}）`;
        return { mode: mode || 'discount_desc', multi_mode: Boolean(snap.multiMode), rules, summary };
      }
      const mode = String(filters.discountSort || 'discount_desc');
      const rules = parseRuleString(mode, DISCOUNT_SORT_LABELS);
      const summary = rules.map(r => `${r.label} ${r.dir === 'asc' ? '↑' : '↓'}`).join(' · ') || mode;
      return { mode, multi_mode: rules.length > 1, rules, summary };
    }

    if (tab === 'tab-global-search') {
      const mode = String(filters.globalSort || 'price_asc');
      const activeBtn = document.querySelector('#tab-global-search [data-frt-global-sort][aria-pressed="true"]');
      const label = activeBtn?.querySelector('.frt-sort-label')?.textContent?.trim();
      const dir = activeBtn?.dataset?.direction === 'asc' ? 'asc' : (mode.endsWith('_asc') ? 'asc' : 'desc');
      const summary = label ? `${label} ${dir === 'asc' ? '↑' : '↓'}` : mode;
      return {
        mode,
        multi_mode: false,
        rules: [{ key: mode.replace(/_(asc|desc)$/, ''), dir, label: label || mode }],
        summary
      };
    }

    const sortMap = {
      'tab-stores': { field: 'storeSort', control: 'store' },
      'tab-products': { field: 'productSort', control: 'product' },
      'tab-promos': { field: 'promoSort', control: 'promo' }
    };
    const meta = sortMap[tab];
    if (meta) {
      const mode = String(filters[meta.field] || '');
      const control = document.querySelector(`#${tab} [data-sort-control="${meta.control}"]`);
      const selectLabel = control?.querySelector('select')?.selectedOptions?.[0]?.textContent?.trim() || '';
      const dirBtn = control?.querySelector('[data-direction]');
      const dirText = dirBtn?.textContent?.trim() || '';
      const dir = dirBtn?.dataset?.direction || (mode.endsWith('_asc') ? 'asc' : 'desc');
      const summary = [selectLabel, dirText].filter(Boolean).join(' ') || mode;
      return {
        mode,
        multi_mode: false,
        rules: mode ? [{ key: mode.replace(/_(asc|desc)$/, ''), dir, label: selectLabel || mode }] : [],
        summary
      };
    }

    return { mode: null, multi_mode: false, rules: [], summary: null };
  }

  function collectFilterInfo(tab, filters) {
    if (tab === 'tab-discounts') {
      const pctText = selectedText('discount-pct-select') || `降幅 ${filters.discountMinPct ?? 30}% 以上`;
      const savText = selectedText('discount-savings-select') || (Number(filters.discountMinSavings) > 0 ? `現省 $${filters.discountMinSavings} 以上` : '現省金額不限');
      const parts = [pctText, savText];
      const keyword = String(filters.discountSearch || '').trim();
      if (keyword) parts.push(`關鍵字：${keyword}`);
      return {
        summary: parts.join(' / '),
        active: {
          discountMinPct: filters.discountMinPct,
          discountMinSavings: filters.discountMinSavings,
          discountSearch: keyword
        }
      };
    }

    if (tab === 'tab-stores') {
      const parts = [selectedText('store-scope-select'), selectedText('store-city-select')].filter(Boolean);
      const keyword = String(filters.storeSearch || '').trim();
      if (keyword) parts.push(`關鍵字：${keyword}`);
      return {
        summary: parts.join(' / ') || null,
        active: { storeScope: filters.storeScope, storeCity: filters.storeCity, storeSearch: keyword }
      };
    }

    if (tab === 'tab-products') {
      const parts = [
        selectedText('product-days-select'),
        selectedText('product-price-select'),
        selectedText('product-promo-select')
      ].filter(Boolean);
      const keyword = String(filters.productSearch || '').trim();
      if (keyword) parts.push(`關鍵字：${keyword}`);
      return {
        summary: parts.join(' / ') || null,
        active: {
          productDays: filters.productDays,
          productPrice: filters.productPrice,
          productPromo: filters.productPromo,
          productSearch: keyword
        }
      };
    }

    if (tab === 'tab-promos') {
      const parts = [selectedText('promo-type-select')].filter(Boolean);
      const keyword = String(filters.promoSearch || '').trim();
      if (keyword) parts.push(`關鍵字：${keyword}`);
      return {
        summary: parts.join(' / ') || null,
        active: { promoType: filters.promoType, promoSearch: keyword }
      };
    }

    if (tab === 'tab-global-search') {
      const parts = [
        selectedText('global-days-select'),
        selectedText('global-price-select'),
        selectedText('global-promo-select')
      ].filter(Boolean);
      const keyword = String(filters.globalSearch || '').trim();
      if (keyword) parts.push(`關鍵字：${keyword}`);
      return {
        summary: parts.join(' / ') || null,
        active: {
          globalDays: filters.globalDays,
          globalPrice: filters.globalPrice,
          globalPromo: filters.globalPromo,
          globalSearch: keyword
        }
      };
    }

    return { summary: null, active: {} };
  }

  function collectContext(clientIp = cachedClientIp) {
    const state = typeof APP_STATE !== 'undefined' && APP_STATE ? APP_STATE : {};
    const loc = state.locationFilter || {};
    const locationReady = document.documentElement.classList.contains('frt-location-ready')
      || Boolean(loc.enabled && Number.isFinite(Number(loc.latitude)) && Number.isFinite(Number(loc.longitude)));
    const pageStage = locationReady ? 'results' : 'landing';
    const currentTab = locationReady ? (state.currentTab || 'tab-discounts') : null;
    const filters = state.filters || {};

    const radiusInput = document.getElementById('frt-radius');
    const rawRadius = locationReady ? Number(loc.radiusKm) : Number(radiusInput?.value);
    const radiusKm = Number.isFinite(rawRadius) && rawRadius > 0 ? rawRadius : null;
    const latitude = locationReady && Number.isFinite(Number(loc.latitude)) ? Number(loc.latitude) : null;
    const longitude = locationReady && Number.isFinite(Number(loc.longitude)) ? Number(loc.longitude) : null;

    const sortInfo = locationReady ? collectSortInfo(currentTab, filters) : { mode: null, multi_mode: false, rules: [], summary: null };
    const filterInfo = locationReady ? collectFilterInfo(currentTab, filters) : { summary: null, active: {} };

    const width = window.innerWidth || 0;
    const height = window.innerHeight || 0;
    const deviceType = getDeviceType(width);
    const ua = navigator.userAgent || '';
    const parsedUa = parseUserAgent(ua, { maxTouchPoints: navigator.maxTouchPoints });
    const appVersion = typeof window.__APP_LOAD_TIME__ === 'string' && !window.__APP_LOAD_TIME__.startsWith('__')
      ? window.__APP_LOAD_TIME__
      : null;

    return {
      page_url: location.href,
      app_version: appVersion,
      client_ip: clientIp || null,
      device: parsedUa.device,
      browser: parsedUa.browser,
      context: {
        stage: pageStage,
        tab: currentTab,
        tab_label: currentTab ? (TAB_LABELS[currentTab] || currentTab) : '首頁定位畫面',
        location: {
          lat: latitude,
          lng: longitude,
          radius_km: radiusKm
        },
        filter_summary: filterInfo.summary,
        filters: filterInfo.active,
        sort: sortInfo,
        device: {
          type: deviceType,
          os: parsedUa.os,
          viewport: `${width}x${height}`,
          dpr: window.devicePixelRatio || 1,
          touch: navigator.maxTouchPoints > 0,
          ua
        }
      }
    };
  }

  async function compressImageForUpload(file) {
    if (!file || file.type === 'image/gif' || typeof document === 'undefined') {
      return file;
    }
    let tempUrl = '';
    try {
      tempUrl = URL.createObjectURL(file);
      const img = await new Promise((resolve, reject) => {
        const el = new Image();
        el.onload = () => resolve(el);
        el.onerror = () => reject(new Error('image_decode_failed'));
        el.src = tempUrl;
      });
      const origW = img.naturalWidth || img.width || 0;
      const origH = img.naturalHeight || img.height || 0;
      if (!origW || !origH) return file;

      const needsResize = origW > MAX_IMAGE_WIDTH;
      if (!needsResize && file.size <= 512 * 1024) {
        return file;
      }

      const targetW = needsResize ? MAX_IMAGE_WIDTH : origW;
      const targetH = needsResize ? Math.max(1, Math.round((origH * MAX_IMAGE_WIDTH) / origW)) : origH;

      const canvas = document.createElement('canvas');
      canvas.width = targetW;
      canvas.height = targetH;
      const ctx = canvas.getContext('2d');
      if (!ctx) return file;
      ctx.drawImage(img, 0, 0, targetW, targetH);

      const preferredType = file.type === 'image/png' || file.type === 'image/webp'
        ? 'image/webp'
        : 'image/jpeg';

      let blob = await new Promise(resolve => canvas.toBlob(resolve, preferredType, 0.85));
      if (!blob && preferredType !== 'image/jpeg') {
        blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.85));
      }
      if (!blob) return file;
      if (!needsResize && blob.size >= file.size) return file;

      const ext = blob.type === 'image/webp' ? 'webp' : 'jpg';
      const baseName = (file.name || 'screenshot').replace(/\.[^.]+$/, '');
      return new File([blob], `${baseName}.${ext}`, { type: blob.type });
    } catch (_) {
      return file;
    } finally {
      if (tempUrl) URL.revokeObjectURL(tempUrl);
    }
  }

  async function uploadImageToImgBB(file) {
    const uploadFile = await compressImageForUpload(file);
    const formData = new FormData();
    formData.append('image', uploadFile, uploadFile.name || 'screenshot.png');

    const response = await fetch(IMGBB_UPLOAD_URL, {
      method: 'POST',
      body: formData
    });

    let data = null;
    try {
      data = await response.json();
    } catch (_) {}

    if (!response.ok || !data?.success || !data?.data?.url) {
      const detail = data?.error?.message || `HTTP ${response.status}`;
      throw new Error(detail);
    }
    return data.data.url;
  }

  async function submitToSupabase(payload) {
    const post = body => fetch(FEEDBACK_ENDPOINT, {
      method: 'POST',
      headers: {
        apikey: SUPABASE_KEY,
        Authorization: `Bearer ${SUPABASE_KEY}`,
        'Content-Type': 'application/json',
        'Content-Profile': SUPABASE_SCHEMA,
        Prefer: 'return=minimal'
      },
      body: JSON.stringify(body)
    });

    let currentPayload = payload;
    let response = await post(currentPayload);
    const optionalCols = ['client_ip', 'device', 'browser', 'image_urls'];
    for (let attempt = 0; attempt < optionalCols.length && !response.ok; attempt += 1) {
      let errBody = null;
      try {
        errBody = await response.json();
      } catch (_) {}

      const msg = String(errBody?.message || '');
      const missingCol = response.status === 400 && errBody?.code === 'PGRST204'
        ? optionalCols.find(col => Object.prototype.hasOwnProperty.call(currentPayload, col) && msg.includes(col))
        : null;

      if (!missingCol) {
        throw new Error(msg || `HTTP ${response.status}`);
      }

      const nextPayload = { ...currentPayload };
      if (missingCol === 'client_ip' || missingCol === 'device' || missingCol === 'browser') {
        const nextCtx = { ...(nextPayload.context || {}) };
        if (missingCol === 'client_ip') {
          nextCtx.ip = nextPayload.client_ip;
        } else {
          nextCtx.device = {
            ...(nextCtx.device || {}),
            [missingCol === 'device' ? 'name' : 'browser']: nextPayload[missingCol]
          };
        }
        nextPayload.context = nextCtx;
      }
      delete nextPayload[missingCol];
      currentPayload = nextPayload;
      response = await post(currentPayload);
    }

    if (!response.ok) {
      let errBody = null;
      try {
        errBody = await response.json();
      } catch (_) {}
      throw new Error(errBody?.message || `HTTP ${response.status}`);
    }
    return true;
  }

  function mountWidget() {
    if (document.getElementById('frt-feedback-fab')) return;

    const fab = document.createElement('button');
    fab.type = 'button';
    fab.id = 'frt-feedback-fab';
    fab.setAttribute('aria-haspopup', 'dialog');
    fab.setAttribute('aria-controls', 'frt-feedback-dialog');
    fab.setAttribute('aria-expanded', 'false');
    fab.innerHTML =
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>' +
      '<path d="M8 10h.01M12 10h.01M16 10h.01"/>' +
      '</svg><span>意見回饋</span>';

    const backdrop = document.createElement('div');
    backdrop.id = 'frt-feedback-backdrop';
    backdrop.hidden = true;

    const dialog = document.createElement('section');
    dialog.id = 'frt-feedback-dialog';
    dialog.setAttribute('role', 'dialog');
    dialog.setAttribute('aria-modal', 'true');
    dialog.setAttribute('aria-labelledby', 'frt-feedback-title');
    dialog.setAttribute('tabindex', '-1');
    dialog.hidden = true;

    const chipsHtml = CATEGORIES.map((cat, idx) =>
      `<button type="button" class="frt-fb-chip" role="radio" aria-checked="${idx === 0 ? 'true' : 'false'}" data-frt-fb-cat="${cat}">${cat}</button>`
    ).join('');

    dialog.innerHTML =
      '<div class="frt-fb-header">' +
        '<div class="frt-fb-title-wrap">' +
          '<img src="monster-coin.svg" alt="" class="frt-fb-logo" width="28" height="28">' +
          '<h2 id="frt-feedback-title" class="frt-fb-title">意見回饋</h2>' +
        '</div>' +
        '<button type="button" class="frt-fb-close" id="frt-fb-close" aria-label="關閉意見回饋">' +
          '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>' +
        '</button>' +
      '</div>' +
      '<div class="frt-fb-body">' +
        '<form id="frt-fb-form" novalidate>' +
          '<div class="frt-fb-field">' +
            '<p class="frt-fb-label" id="frt-fb-cat-label">請問是哪種類型的回饋？</p>' +
            `<div class="frt-fb-categories" role="radiogroup" aria-labelledby="frt-fb-cat-label">${chipsHtml}</div>` +
          '</div>' +
          '<div class="frt-fb-field" style="margin-top:14px">' +
            '<textarea id="frt-fb-message" class="frt-fb-textarea" maxlength="500" rows="4" required aria-label="回饋內容" placeholder="告訴怪獸哪裡可以更好，或是哪家店的價格怪怪的..."></textarea>' +
            '<div class="frt-fb-counter" id="frt-fb-counter">0 / 500</div>' +
          '</div>' +
          '<div class="frt-fb-field" style="margin-top:8px">' +
            '<div id="frt-fb-dropzone" class="frt-fb-dropzone" role="button" tabindex="0" aria-label="附加截圖（選填，支援點擊、拖曳或 Ctrl+V 貼上，最多 3 張，單張最大 32MB）">' +
              '<input id="frt-fb-file-input" class="frt-fb-file-input" type="file" accept="image/*" multiple hidden>' +
              '<div id="frt-fb-previews" class="frt-fb-previews" hidden></div>' +
              '<p id="frt-fb-drop-hint" class="frt-fb-drop-hint">📷 附加截圖（選填，支援點擊、拖曳或 Ctrl+V 貼上，最多 3 張，單張最大 32MB）</p>' +
            '</div>' +
          '</div>' +
          '<div class="frt-fb-field" style="margin-top:10px">' +
            '<input id="frt-fb-contact" class="frt-fb-input" type="text" maxlength="200" aria-label="聯絡方式（選填）" placeholder="聯絡方式（選填，需要回覆再填 Email 或 LINE）">' +
          '</div>' +
          '<p id="frt-fb-status" class="frt-fb-status" role="alert" aria-live="polite" style="margin-top:10px"></p>' +
          '<button type="submit" id="frt-fb-submit" class="frt-fb-submit" style="margin-top:14px">' +
            '<span>送出回饋</span>' +
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/></svg>' +
          '</button>' +
        '</form>' +
        '<div id="frt-fb-success" class="frt-fb-success" hidden>' +
          '<div class="frt-fb-success-icon" aria-hidden="true">' +
            '<svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg>' +
          '</div>' +
          '<h3>感謝您的回饋！</h3>' +
          '<p>怪獸已經收到您的意見，我們會盡快查看並改善。</p>' +
          '<div class="frt-fb-success-actions">' +
            '<button type="button" id="frt-fb-another" class="frt-fb-secondary">再寫一則</button>' +
            '<button type="button" id="frt-fb-done" class="frt-fb-submit" style="flex:1;min-height:42px">完成</button>' +
          '</div>' +
        '</div>' +
      '</div>';

    document.body.append(backdrop, dialog, fab);

    const form = dialog.querySelector('#frt-fb-form');
    const closeBtn = dialog.querySelector('#frt-fb-close');
    const chips = Array.from(dialog.querySelectorAll('.frt-fb-chip'));
    const messageEl = dialog.querySelector('#frt-fb-message');
    const counterEl = dialog.querySelector('#frt-fb-counter');
    const dropzoneEl = dialog.querySelector('#frt-fb-dropzone');
    const fileInputEl = dialog.querySelector('#frt-fb-file-input');
    const previewsEl = dialog.querySelector('#frt-fb-previews');
    const dropHintEl = dialog.querySelector('#frt-fb-drop-hint');
    const contactEl = dialog.querySelector('#frt-fb-contact');
    const statusEl = dialog.querySelector('#frt-fb-status');
    const submitBtn = dialog.querySelector('#frt-fb-submit');
    const submitLabel = submitBtn.querySelector('span');
    const successEl = dialog.querySelector('#frt-fb-success');
    const anotherBtn = dialog.querySelector('#frt-fb-another');
    const doneBtn = dialog.querySelector('#frt-fb-done');

    const DEFAULT_DROP_HINT = '📷 附加截圖（選填，支援點擊、拖曳或 Ctrl+V 貼上，最多 3 張，單張最大 32MB）';

    let selectedCategory = CATEGORIES[0];
    let submitting = false;
    let isOpen = false;
    let pendingImages = [];
    let imageSeq = 0;

    function updateCounter() {
      counterEl.textContent = `${messageEl.value.length} / ${MAX_LEN}`;
    }

    function setCategory(cat) {
      selectedCategory = cat;
      for (const chip of chips) {
        chip.setAttribute('aria-checked', String(chip.dataset.frtFbCat === cat));
      }
    }

    function renderPreviews() {
      previewsEl.innerHTML = '';
      if (!pendingImages.length) {
        previewsEl.hidden = true;
        dropzoneEl.classList.remove('has-images', 'is-full');
        dropHintEl.textContent = DEFAULT_DROP_HINT;
        return;
      }

      previewsEl.hidden = false;
      dropzoneEl.classList.add('has-images');
      const isFull = pendingImages.length >= MAX_IMAGES;
      dropzoneEl.classList.toggle('is-full', isFull);
      dropHintEl.textContent = isFull
        ? `已附加 ${MAX_IMAGES} / ${MAX_IMAGES} 張截圖`
        : `📷 還可再附加 ${MAX_IMAGES - pendingImages.length} 張（點擊、拖曳或 Ctrl+V 貼上）`;

      pendingImages.forEach((item, idx) => {
        const wrap = document.createElement('div');
        wrap.className = 'frt-fb-thumb';

        const img = document.createElement('img');
        img.src = item.previewUrl;
        img.alt = `預覽截圖 ${idx + 1}`;
        img.loading = 'lazy';

        const removeBtn = document.createElement('button');
        removeBtn.type = 'button';
        removeBtn.className = 'frt-fb-thumb-remove';
        removeBtn.setAttribute('aria-label', `移除第 ${idx + 1} 張截圖`);
        removeBtn.textContent = '×';
        removeBtn.addEventListener('click', e => {
          e.stopPropagation();
          if (submitting) return;
          removeImage(item.id);
        });

        wrap.append(img, removeBtn);
        previewsEl.appendChild(wrap);
      });
    }

    function removeImage(id) {
      const idx = pendingImages.findIndex(item => item.id === id);
      if (idx < 0) return;
      const [removed] = pendingImages.splice(idx, 1);
      if (removed?.previewUrl) URL.revokeObjectURL(removed.previewUrl);
      if (statusEl.textContent) statusEl.textContent = '';
      renderPreviews();
    }

    function clearImages() {
      for (const item of pendingImages) {
        if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
      }
      pendingImages = [];
      fileInputEl.value = '';
      renderPreviews();
    }

    function addImages(fileList) {
      const files = Array.from(fileList || []).filter(Boolean);
      if (!files.length) return;

      const errors = [];
      let added = 0;
      for (const file of files) {
        if (!file.type || !file.type.startsWith('image/')) {
          errors.push('僅支援上傳圖片格式檔案（如 JPG、PNG、WebP、GIF）。');
          continue;
        }
        if (file.size > MAX_IMAGE_BYTES) {
          errors.push('單張圖片大小不可超過 32MB。');
          continue;
        }
        if (pendingImages.length >= MAX_IMAGES) {
          errors.push(`最多只能附加 ${MAX_IMAGES} 張圖片。`);
          break;
        }
        pendingImages.push({
          id: ++imageSeq,
          file,
          previewUrl: URL.createObjectURL(file)
        });
        added += 1;
      }

      if (added > 0) renderPreviews();
      if (errors.length) {
        statusEl.textContent = Array.from(new Set(errors)).join(' ');
      } else if (added > 0 && statusEl.textContent) {
        statusEl.textContent = '';
      }
    }

    function resetToForm() {
      form.hidden = false;
      successEl.hidden = true;
      statusEl.textContent = '';
      messageEl.value = '';
      clearImages();
      updateCounter();
    }

    function syncMobileLock() {
      const mobile = window.innerWidth < 640;
      document.documentElement.classList.toggle('frt-feedback-open-mobile', isOpen && mobile);
    }

    function openDialog() {
      if (isOpen) return;
      isOpen = true;
      resolveClientIp();
      backdrop.hidden = false;
      dialog.hidden = false;
      fab.setAttribute('aria-expanded', 'true');
      requestAnimationFrame(() => backdrop.classList.add('is-open'));
      syncMobileLock();
      if (!form.hidden && window.matchMedia('(pointer:fine)').matches) {
        messageEl.focus({ preventScroll: true });
      } else {
        dialog.focus({ preventScroll: true });
      }
    }

    function closeDialog() {
      if (!isOpen) return;
      isOpen = false;
      backdrop.classList.remove('is-open');
      backdrop.hidden = true;
      dialog.hidden = true;
      fab.setAttribute('aria-expanded', 'false');
      document.documentElement.classList.remove('frt-feedback-open-mobile');
      if (!successEl.hidden) resetToForm();
      fab.focus({ preventScroll: true });
    }

    fab.addEventListener('click', () => (isOpen ? closeDialog() : openDialog()));
    closeBtn.addEventListener('click', closeDialog);
    doneBtn.addEventListener('click', closeDialog);
    backdrop.addEventListener('click', closeDialog);
    anotherBtn.addEventListener('click', () => {
      resetToForm();
      messageEl.focus({ preventScroll: true });
    });

    window.addEventListener('resize', syncMobileLock);
    document.addEventListener('keydown', e => {
      if (e.key === 'Escape' && isOpen) {
        e.preventDefault();
        closeDialog();
      }
    });

    document.addEventListener('paste', e => {
      if (!isOpen || form.hidden || submitting) return;
      const dt = e.clipboardData;
      if (!dt) return;
      const imageFiles = [];
      if (dt.items && dt.items.length) {
        for (const item of Array.from(dt.items)) {
          if (item.kind === 'file' && item.type && item.type.startsWith('image/')) {
            const f = item.getAsFile();
            if (f) imageFiles.push(f);
          }
        }
      } else if (dt.files && dt.files.length) {
        for (const f of Array.from(dt.files)) {
          if (f.type && f.type.startsWith('image/')) imageFiles.push(f);
        }
      }
      if (imageFiles.length) {
        e.preventDefault();
        addImages(imageFiles);
      }
    });

    function triggerFilePicker() {
      if (submitting) return;
      if (pendingImages.length >= MAX_IMAGES) {
        statusEl.textContent = `最多只能附加 ${MAX_IMAGES} 張圖片。`;
        return;
      }
      fileInputEl.click();
    }

    dropzoneEl.addEventListener('click', e => {
      if (e.target.closest('.frt-fb-thumb-remove')) return;
      triggerFilePicker();
    });

    dropzoneEl.addEventListener('keydown', e => {
      if (e.target !== dropzoneEl) return;
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        triggerFilePicker();
      }
    });

    fileInputEl.addEventListener('change', () => {
      addImages(fileInputEl.files);
      fileInputEl.value = '';
    });

    dropzoneEl.addEventListener('dragenter', e => {
      e.preventDefault();
      if (!submitting && pendingImages.length < MAX_IMAGES) {
        dropzoneEl.classList.add('is-dragover');
      }
    });

    dropzoneEl.addEventListener('dragover', e => {
      e.preventDefault();
      if (!submitting && pendingImages.length < MAX_IMAGES) {
        dropzoneEl.classList.add('is-dragover');
      }
    });

    dropzoneEl.addEventListener('dragleave', e => {
      if (!dropzoneEl.contains(e.relatedTarget)) {
        dropzoneEl.classList.remove('is-dragover');
      }
    });

    dropzoneEl.addEventListener('drop', e => {
      e.preventDefault();
      dropzoneEl.classList.remove('is-dragover');
      if (submitting) return;
      addImages(e.dataTransfer?.files);
    });

    for (const chip of chips) {
      chip.addEventListener('click', () => setCategory(chip.dataset.frtFbCat));
    }

    messageEl.addEventListener('input', () => {
      if (messageEl.value.length > MAX_LEN) {
        messageEl.value = messageEl.value.slice(0, MAX_LEN);
      }
      updateCounter();
      if (statusEl.textContent) statusEl.textContent = '';
    });

    form.addEventListener('submit', async e => {
      e.preventDefault();
      if (submitting) return;
      const text = messageEl.value.trim();
      if (!text) {
        statusEl.textContent = '請填寫回饋內容後再送出。';
        messageEl.focus();
        return;
      }
      if (text.length > MAX_LEN) {
        statusEl.textContent = `回饋內容請控制在 ${MAX_LEN} 字以內。`;
        messageEl.focus();
        return;
      }

      submitting = true;
      submitBtn.disabled = true;
      dropzoneEl.classList.add('is-disabled');
      statusEl.textContent = '';

      try {
        const uploadedUrls = [];
        if (pendingImages.length > 0) {
          for (let i = 0; i < pendingImages.length; i += 1) {
            submitLabel.textContent = pendingImages.length > 1
              ? `圖片上傳中 (${i + 1}/${pendingImages.length})…`
              : '圖片上傳中…';
            try {
              const url = await uploadImageToImgBB(pendingImages[i].file);
              uploadedUrls.push(url);
            } catch (uploadErr) {
              console.error('[FRT Feedback][ImgBB]', uploadErr);
              statusEl.textContent = '圖片上傳失敗，請稍後再試（已保留您輸入的內容）。';
              return;
            }
          }
        }

        submitLabel.textContent = '送出中…';
        const clientIp = await resolveClientIp();
        const env = collectContext(clientIp);
        const contact = contactEl.value.trim();
        const payload = {
          category: selectedCategory,
          message: text,
          image_urls: uploadedUrls,
          contact: contact || null,
          ...env
        };
        await submitToSupabase(payload);
        form.hidden = true;
        successEl.hidden = false;
        messageEl.value = '';
        clearImages();
        updateCounter();
      } catch (err) {
        console.error('[FRT Feedback]', err);
        statusEl.textContent = '送出失敗，請檢查網路連線後再試一次。';
      } finally {
        submitting = false;
        submitBtn.disabled = false;
        dropzoneEl.classList.remove('is-disabled');
        submitLabel.textContent = '送出回饋';
      }
    });

    window.__FRT_FEEDBACK__ = {
      open: openDialog,
      close: closeDialog,
      collectContext,
      parseUserAgent,
      resolveClientIp,
      endpoint: FEEDBACK_ENDPOINT,
      imgbbEndpoint: IMGBB_UPLOAD_URL,
      schema: SUPABASE_SCHEMA
    };
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mountWidget, { once: true });
  } else {
    mountWidget();
  }
})();
