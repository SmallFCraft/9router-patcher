(() => {
  'use strict';
  // Fallback stills share the real renderer's camera presets (tools/dashboard/device.js).
  const $ = (s, r=document) => r.querySelector(s);
  const $$ = (s, r=document) => [...r.querySelectorAll(s)];
  const field = () => $('.device-field');
  const scene = {
    case:{yaw:.47,slope:.55,center:0,rise:0,fit:2.98}, layers:{yaw:.47,slope:.63,center:1.88,rise:.64,fit:4.60},
    board:{yaw:.16,slope:1.94,center:.55,rise:.69,fit:3.03},
  };
  const parts = ['Router','Headroom','Bản vá'];
  const hints = ['Mở nhật ký router','Điều khiển Headroom','Mở bảng chip bản vá'];
  const tones = {on:'#0bb780',wait:'#fa791a',off:'#87909b',bad:'#e24144'};
  const leds = {on:0x59ffb7,wait:0xffa024,off:0x484d58,bad:0xff3541};
  let renderer, pose = 'case', modelPose = pose, fallback = false, loading;
  let modelScale = 1, flowScale = 1, autoScale = 1;

  function zoom(factor) {
    const flow = field().dataset.view === 'flow';
    const current = flow ? flowScale : modelScale, limit = flow ? 1.32 : 1.65;
    const next = Math.max(.75, Math.min(limit, current * factor));
    $('#plus').disabled = next >= limit;
    $('#minus').disabled = next <= .75;
    if (flow) {
      flowScale = next;
      field().style.setProperty('--flow-scale', next);
    } else if (current !== next) {
      modelScale = next;
      if (renderer) renderer.zoom(factor); else drawStill();
    }
    return next !== current;
  }

  field()?.addEventListener('wheel', event => {
    if (!event.deltaY || event.ctrlKey || event.metaKey || event.shiftKey ||
        event.target.closest('button,a,.traffic-readout,#traffic-providers,#traffic-clients')) return;
    const pixels = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 120 : 1);
    if (zoom(Math.exp(Math.max(-.15, Math.min(.15, -pixels / 850))))) event.preventDefault();
  }, {passive:false});

  function read() {
    const hero = $('.hero'), summary = $('#summary'), started = hero.dataset.up === '1';
    const live = field().dataset.view === 'flow' && field().dataset.requests;
    const requests = Number(live || $('[data-hung]').textContent);
    const working = live ? requests > 0 : hero.dataset.trouble === '1';
    const service = $('[data-service="headroom"]');
    const hrInstalled = service?.dataset.installed === '1';
    const hrUp = hrInstalled && service.dataset.up === '1';
    const remaining = Number(summary.dataset.pending), total = Number(summary.dataset.total);
    const scanError = summary.dataset.scanError === '1', dead = Number(summary.dataset.errors);
    const busy = requests > 0 ? requests + ' yêu cầu đang xử lý' : 'Đang xử lý';
    const incompatible = summary.dataset.incompatible === '1';
    return [
      {tone:!started ? 'off' : working ? 'wait' : 'on', text:!started ? 'Đã dừng' : working ? busy : 'Đang chạy'},
      {tone:hrUp ? 'on' : 'off', text:!hrInstalled ? 'Chưa cài đặt' : hrUp ? 'Đang chạy' : 'Đã dừng'},
      {tone:scanError ? 'off' : dead ? 'bad' : incompatible || remaining ? 'wait' : 'on',
       text:scanError ? 'Chưa quét được' : dead ? 'Có lỗi' : incompatible ? 'Lệch phiên bản' : remaining ? remaining + ' chờ áp dụng' : total ? 'Đủ ' + total + ' bản vá' : 'Chưa có bản vá'},
    ];
  }
  function decorate(state) {
    field().dataset.connected = String(state[0].tone !== 'off');
    const live = field().dataset.view === 'flow' && field().dataset.requests;
    const hero = $('.hero'), working = live ? Number(live) > 0 : hero.dataset.trouble === '1';
    hero.classList.toggle('trouble', working);
    $('#liveTitle').textContent = hero.dataset.up !== '1' ? '9router đã dừng' :
      working ? '9router đang xử lý' : '9router đang chạy';
    for (const [index, s] of state.entries()) {
      for (const element of $$('[data-part="' + index + '"]')) {
        element.classList.remove('on', 'off', 'wait', 'bad');
        element.classList.add(s.tone);
        element.dataset.tone = s.tone;
        element.title = hints[index];
        element.setAttribute('aria-label', parts[index] + ', ' + s.text + '. ' + hints[index]);
      }
      $('.partRow[data-part="' + index + '"] .partStatus span').textContent = s.text;
    }
    if (renderer) renderer.update(state.map(s => leds[s.tone]));
    drawStill();
  }
  function drawStill() {
    if (!fallback) return;
    const host = $('#product'); if (!host) return;
    let image = $('img', host);
    if (!image) { image = document.createElement('img'); image.alt = 'Mô hình 9router'; host.replaceChildren(image); }
    const home = $('#home'), key = {case:'deviceCase',layers:'deviceArt',board:'deviceBoard'}[pose];
    const src = home.dataset[key];
    if (image.getAttribute('src') !== src) image.src = src;
    const w = host.clientWidth, h = host.clientHeight, s = scene[pose];
    if (!w || !h) return;
    const sin = Math.sin(s.yaw), cos = Math.cos(s.yaw), cs = 1/Math.hypot(s.slope,1), sn = s.slope * cs;
    // Match object-fit: contain for the 990 x 526 exports.
    image.style.scale = modelScale;
    const unit = modelScale * Math.min(h, w * 526 / 990) / (2 * s.fit);
    const projected = [[-1.73,.32,.47],[.75,.23,-1.11],[2.07,.25,.66]].map(([x,y,z]) => [
      w/2 + (x*cos - z*sin)*unit, h/2 + ((x*sin+z*cos)*sn - (y+s.rise-s.center)*cs)*unit,
    ]);
    project({coords:projected,guides:[],pose,w,h,scale:modelScale,animating:false});
  }
  function project({coords, guides, pose: mode, scale=1, w, h, animating}) {
    const pins = $('#pins'), lines = $('#guides');
    if (!pins || !lines) return;
    if (field().dataset.view === 'model') {
      modelScale = scale;
      $('#plus').disabled = scale >= 1.65;
      $('#minus').disabled = scale <= .75;
    }
    pins.hidden = animating || mode === 'case';
    if (pins.hidden) { lines.replaceChildren(); return; }
    const strokes = [];
    if (mode === 'layers') guides.forEach(([a,b]) => strokes.push('<path class="axis" d="M'+a.join(' ')+'L'+b.join(' ')+'"/>'));
    coords.forEach(([x,y], i) => {
      const pin = pins.children[i]; if (!pin) return;
      const right = i === 1 && mode === 'board' ? w-62 : w-24;
      const side = i ? 1 : -1, endX = Math.min(right, Math.max(24, w/2 + side * Math.min(w/2.8,h/2.45) * (mode === 'layers' ? 1.22 : 1.53)));
      const endY = Math.min(h-30, Math.max(22, h * (mode === 'layers' ? [.56,.46,.78] : [.32,.19,.68])[i]));
      pin.style.left = endX + 'px'; pin.style.top = endY + 'px'; pin.hidden = x<0 || x>w || y<0 || y>h;
      if (pin.hidden) return;
      const bend = (endX+x)/2, color = tones[pin.dataset.tone], path = 'M'+x+' '+y+'L'+bend+' '+endY+'H'+endX;
      strokes.push('<path class="wire" d="'+path+'"/><path class="spark" style="stroke:'+color+'" d="'+path+'"/><circle cx="'+x+'" cy="'+y+'" r="3.6" fill="'+color+'" stroke="white" stroke-width="1.3"/>');
    });
    lines.innerHTML = strokes.join('');
  }
  function lit(id) { $$('[data-part]').forEach(el => el.classList.toggle('lit', el.dataset.part === String(id))); }
  function fallbackNow() {
    if (fallback) return;
    renderer?.destroy();
    renderer = null; fallback = true;
    $('#renderHint').textContent = 'Ảnh dựng 3D';
    new ResizeObserver(drawStill).observe($('#product'));
    drawStill();
  }
  function sync() {
    const host = $('#product'); if (!host) return;
    if (document.hidden || !host.getClientRects().length) {
      renderer?.pause();
      return;
    }
    decorate(read());
    if (!renderer && !fallback && !loading) {
      loading = import($('#home').dataset.deviceScript).then(() => {
        if (document.hidden || !host.isConnected || !host.getClientRects().length) return;
        try {
          const current = window.mountDevice(host);
          if (!current) { fallbackNow(); return; }
          renderer = current;
          if (pose !== 'case') renderer.change(pose);
          if (modelScale !== 1) renderer.zoom(modelScale);
          renderer.update(read().map(s => leds[s.tone]));
          $('#renderHint').title = 'Kéo hoặc dùng phím mũi tên để xoay';
        } catch { fallbackNow(); }
      }).catch(fallbackNow).finally(() => { loading = null; });
    }
    renderer?.resume();
  }
  function change(next, reset=false) {
    if (!scene[next]) return;
    pose = next;
    modelScale = 1;
    if (reset && field().dataset.view === 'flow') flowScale = autoScale;
    zoom(1);
    field().dataset.mode = next;
    $$('.model-poses [data-pose]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.pose === next)));
    if (renderer) renderer.change(next, reset); else drawStill();
  }
  document.addEventListener('dashboard:layout', sync);
  document.addEventListener('dashboard:traffic', () => {
    const fit = Math.max(.8, 1.16 - .12 * Math.max(0, $('#traffic-providers').childElementCount - 1));
    if (field().dataset.trafficState !== 'loading' && fit !== autoScale) {
      flowScale = autoScale = fit;
      zoom(1);
    }
    sync();
  });
  field()?.addEventListener('dblclick', event => {
    if (event.target.closest('#product') && (fallback || field().dataset.view === 'flow')) change(pose, true);
  });
  field()?.addEventListener('keydown', event => {
    if (event.key === 'Home' && event.target.closest('#product')) change(pose, true);
  });
  document.addEventListener('visibilitychange', sync);
  document.addEventListener('9r:project', event => project(event.detail));
  document.addEventListener('9r:device-unavailable', fallbackNow);
  document.addEventListener('click', event => {
    const t = event.target;
    const view = t.closest('[data-device-view]');
    if (view && view.getAttribute('aria-pressed') !== 'true') {
      const field = view.closest('.device-field'), flow = view.dataset.deviceView === 'flow';
      field.dataset.view = view.dataset.deviceView;
      $$('[data-device-view]', field).forEach(button => button.setAttribute('aria-pressed', String(button === view)));
      $('#traffic-flow', field).hidden = !flow;
      $('.model-poses', field).hidden = flow;
      change(flow ? 'case' : modelPose);
      document.dispatchEvent(new Event('dashboard:layout'));
      return;
    }
    const tab = t.closest('[data-pose]');
    if (tab) { modelPose = tab.dataset.pose; change(modelPose); return; }
    if (t.closest('#resetModel')) { change(pose, true); return; }
    const step = t.closest('#plus, #minus'); if (step) {
      zoom(step.id === 'plus' ? 1.15 : 1/1.15);
      return;
    }
    const part = t.closest('[data-part]');
    if (part) clickPart(Number(part.dataset.part));
  });
  function clickPart(index) {
    if (index === 0) { location.hash = 'logs/router'; return; }
    if (index === 1) { $('#services').click(); return; }
    location.hash = '#patches';
  }
  document.addEventListener('pointerover', event => { const part = event.target.closest?.('.partRow,.pin'); if (part) lit(part.dataset.part); });
  document.addEventListener('pointerout', event => { if (event.target.closest('[data-part]')) lit(null); });
  document.addEventListener('focusin', event => { const part = event.target.closest('.partRow,.pin'); if (part) lit(part.dataset.part); });
  document.addEventListener('focusout', event => { if (event.target.closest('.partRow')) lit(null); });
})();
