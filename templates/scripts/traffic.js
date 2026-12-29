(() => {
  'use strict';
  const field = document.querySelector('#home .device-field');
  if (!field) return;
  const $ = s => field.querySelector(s);
  const pause = $('#traffic-pause'), providers = $('#traffic-providers'), clients = $('#traffic-clients');
  const retry = $('.traffic-retry'), scene = $('.traffic-scene');
  const interval = 3000;
  let data, timer, controller, expires = 0;

  function trace() {
    if (!scene.clientWidth) return;
    const area = scene.getBoundingClientRect(), pivot = $('#product').getBoundingClientRect();
    const x = pivot.left + pivot.width / 2 - area.left, y = pivot.top + pivot.height / 2 - area.top;
    const stacked = providers.getBoundingClientRect().top >= pivot.bottom;
    let active = '', peers = '', requests = '', responses = '';
    for (const node of scene.querySelectorAll('.traffic-node')) {
      const left = node.parentElement === providers;
      const confirmed = left || node.classList.contains('active');
      const box = node.getBoundingClientRect();
      let path;
      if (stacked) {
        // Stacked columns share a single lead above the first row.
        if (node.previousElementSibling) continue;
        const a = box.left + box.width / 2 - area.left, b = box.top - area.top;
        if (confirmed) {
          const dy = left ? 5 : -5;
          requests += `M${a-4} ${b-35-dy/2}l4 ${dy} 4 ${-dy}`;
          responses += `M${a-4} ${b-35+dy/2}l4 ${-dy} 4 ${dy}`;
        }
        path = left ? `M${a} ${b} V${y+54} Q${a} ${y} ${x} ${y}`
                    : `M${x} ${y} Q${a} ${y} ${a} ${y+54} V${b}`;
      } else {
        const a = (left ? box.right : box.left) - area.left, b = box.top + box.height / 2 - area.top;
        const tip = left ? a+10 : a-10;
        if (confirmed) {
          requests += `M${tip+2} ${b-4}l-5 4 5 4`;
          responses += `M${tip-2} ${b-4}l5 4 -5 4`;
        }
        path = left ? `M${a} ${b} H${tip} C${a+40} ${b} ${x-60} ${y} ${x} ${y}`
                    : `M${x} ${y} C${x+60} ${y} ${a-40} ${b} ${tip} ${b} H${a}`;
      }
      if (confirmed) active += path;
      else if (node.classList.contains('peer')) peers += path;
    }
    for (const el of scene.querySelectorAll('.traffic-track,.traffic-pulse')) el.setAttribute('d', active);
    $('.traffic-peer').setAttribute('d', peers);
    $('.traffic-arrows.request').setAttribute('d', requests);
    $('.traffic-arrows:not(.request)').setAttribute('d', responses);
  }

  function paint(refreshing = false) {
    const stale = refreshing || !!data?.lastActive;
    const rows = data?.available ? data.active : data?.lastActive || [];
    const error = !refreshing && data?.error;
    const state = !data || refreshing ? 'loading' : stale ? 'stale' : !data.available ? 'missing' : rows.length ? 'active' : error ? 'error' : 'idle';
    field.dataset.trafficState = state;
    const total = rows.reduce((n, r) => n + r.count, 0);
    const status = {loading:'Đang đọc dữ liệu luồng…', active:total + ' yêu cầu đang xử lý',
      stale:'Dữ liệu tạm gián đoạn · Đang thử lại',
      error:'Nhà cung cấp gặp lỗi', idle:'Không có yêu cầu đang xử lý', missing:'Chưa đọc được dữ liệu luồng'};
    $('#traffic-status').textContent = status[state];
    $('#traffic-error').hidden = !error;
    $('#traffic-error').textContent = error ? error + ' vừa gặp lỗi · Xem nhật ký' : '';
    // Several apps can share a route. Count each request once on either side.
    const routes = new Map(), apps = new Map();
    let unknown = 0;
    for (const {provider, model, client, count} of rows) {
      const key = JSON.stringify([provider, model]);
      if (!routes.has(key)) routes.set(key, {provider, model, count:0});
      routes.get(key).count += count;
      if (client) apps.set(client, (apps.get(client) || 0) + count);
      else unknown += count;
    }
    const sources = routes.size ? [...routes.values()] : [{provider: error || '—'}];
    providers.replaceChildren(...sources.map(row => {
      const node = $('#traffic-provider').content.firstElementChild.cloneNode(true);
      node.querySelector('strong').textContent = row.provider;
      node.querySelector('.traffic-model').textContent = row.model || '';
      node.querySelector('small').textContent = stale ? 'Lần gần nhất' : row.count ? row.count + ' yêu cầu' : error ? 'Vừa gặp lỗi' : '';
      return node;
    }));
    // A connected app may have an idle socket. Only confirmed clients get request counts.
    if (unknown) apps.set('Chưa rõ ứng dụng', unknown);
    for (const app of data?.connectedApps || []) if (!apps.has(app)) apps.set(app, 0);
    if (!apps.size) apps.set('—', null);
    clients.replaceChildren(...Array.from(apps, ([name, count]) => {
      const node = $('#traffic-client').content.firstElementChild.cloneNode(true);
      node.querySelector('strong').textContent = name === 'Codex' ? 'ChatGPT (Codex)' : name;
      if (stale) {
        node.querySelector('small').textContent = 'Lần gần nhất';
      } else if (count !== null) {
        node.classList.add(count ? 'active' : 'peer');
        node.querySelector('small').textContent = count ? count + ' yêu cầu' : 'Đã kết nối';
      }
      return node;
    }));
    pause.disabled = state !== 'active';
    retry.hidden = state !== 'missing';
    const fp = !refreshing && data?.fingerprint, link = $('#traffic-fingerprint');
    link.hidden = !fp;
    link.querySelector('span').textContent = fp ? 'Vòng ' + fp.round + ' · Đang gửi mẫu ' + fp.sample + '/' + fp.samples : '';
    field.dataset.requests = !refreshing && data?.available ? String(total) : '';
    document.dispatchEvent(new Event('dashboard:traffic'));
    trace();
  }

  async function load() {
    if (controller || !visible()) return;
    clearTimeout(timer);
    timer = null;
    const request = controller = new AbortController();
    let fresh = {available:false};
    try {
      const response = await fetch('/api/traffic', {cache:'no-store', signal:request.signal});
      if (!response.ok) throw Error(response.status);
      const next = await response.json();
      if (Array.isArray(next?.active)) fresh = next;
    } catch { /* Show unavailable until the next successful read. */ }
    if (request.signal.aborted) return;
    controller = null;
    // Keep the route for one missed poll only. Never carry forward live counts or sampling progress.
    if (!fresh.available && data?.available && data.active.length) fresh.lastActive = data.active;
    expires = performance.now() + interval;
    if (field.dataset.trafficState === 'loading' || JSON.stringify(fresh) !== JSON.stringify(data)) {
      data = fresh;
      paint();
    }
    timer = setTimeout(load, interval);
  }
  function visible() {
    return field.dataset.view === 'flow' && !document.hidden && field.getClientRects().length;
  }
  function watch() {
    if (!visible()) {
      clearTimeout(timer);
      controller?.abort();
      timer = controller = null;
    } else if (!timer && !controller) {
      const remaining = expires - performance.now();
      if (remaining > 0) timer = setTimeout(load, remaining);
      else {
        paint(true);
        load();
      }
    }
  }
  pause.onclick = () => {
    const paused = pause.getAttribute('aria-pressed') !== 'true';
    field.dataset.trafficPaused = String(paused);
    pause.setAttribute('aria-pressed', String(paused));
    pause.setAttribute('aria-label', paused ? 'Tiếp tục chuyển động' : 'Dừng chuyển động');
  };
  retry.onclick = load;
  const sizing = new ResizeObserver(trace);
  for (const element of [scene, providers, clients]) sizing.observe(element);
  document.addEventListener('dashboard:layout', watch);
  document.addEventListener('dashboard:manual-refresh', load);
  document.addEventListener('visibilitychange', watch);
})();
