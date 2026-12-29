/* Fingerprint model (Dubias / lm.ikale.io). Mọi handler gắn trên document để sống qua
   lần auto-refresh vẽ lại <main>; state (danh sách model, job) giữ trong closure. */
(function(){
  "use strict";
  function q(id){ return document.getElementById(id); }
  function el(tag, cls, text){ var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function pct(p){ return Number.isFinite(p) ? (100 * p).toLocaleString("vi-VN", {maximumFractionDigits:2}) + "%" : ""; }
  function form(){ return q("fingerprint-form"); }
  function live(j){ return !!j && j.finished == null; }

  var loading = null, restored = false, starting = false, stopping = false, unconfirmed = false;
  var models = null, job = null, timer = null, mounted = null;
  // Chọn lựa của người dùng: auto-refresh của base.html vẽ lại <main> mỗi 15 s, nên giữ ở đây rồi đổ lại.
  var kept = {chosen:null, filter:"", kind:"auto", kindPinned:false,
              rounds:form().elements.rounds.value, threshold:form().elements.threshold.value};
  const router = kept, direct = {...kept};
  let routerExpires = 0, polling = false;
  let custom = false, lastResult = null, sourceChosen = false;
  var LABEL = {real:["Khớp mô hình đã chọn","ok"], fake:["Khớp mô hình khác","bad"], unsure:["Chưa đủ tin cậy","warn"],
               unlisted:["Chưa có mẫu đối chiếu","info"], not_model:["Câu trả lời có quy luật","warn"],
               unscorable:["Không đủ mẫu hợp lệ","warn"], blocked:["Yêu cầu bị từ chối","warn"],
               failed:["Kiểm tra thất bại","bad"], cancelled:["Đã dừng",""]};
  var STATE = {starting:"Đang bắt đầu", package:"Đang chuẩn bị bộ chấm điểm", sampling:"Đang lấy mẫu",
               scoring:"Đang so sánh mẫu"};
  var FORM = {"Content-Type":"application/x-www-form-urlencoded"};

  function post(url, params, done){
    fetch(url, {method:"POST", credentials:"same-origin", headers:FORM,
                body:new URLSearchParams(params).toString()})
      .then(r => r.json())
      .then(done, () => done({ok:false, disconnected:true, error:'Lỗi mạng'}));
  }

  let updatingBank = false;
  function showBank(result) {
    const area = q('fp-bank');
    if (!area) return;
    if (result?.bank) area.dataset.state = JSON.stringify(result.bank);
    const bank = JSON.parse(area.dataset.state);
    const check = q('fp-bank-check'), rollback = q('fp-bank-rollback'), status = q('fp-bank-status');
    const busy = live(job) || starting;
    check.hidden = !!bank.custom;
    rollback.hidden = !bank.previous;
    check.disabled = rollback.disabled = busy || updatingBank;
    setText(q('fp-bank-count'), bank.models ? bank.models + ' mô hình · ' + bank.version : '');
    const time = bank.checked ? new Date(bank.checked * 1000).toLocaleString('vi-VN',
      {hour:'2-digit', minute:'2-digit', day:'2-digit', month:'2-digit', year:'numeric'}) : '';
    const error = result?.error || bank.error;
    status.toggleAttribute('data-error', !!error && !updatingBank && !busy);
    setText(status, bank.custom ? 'Đang dùng gói đã ghim riêng. Tự cập nhật đã tắt.' :
      updatingBank ? 'Đang kiểm tra dữ liệu tham chiếu…' :
      busy ? 'Có thể cập nhật sau khi kiểm tra mô hình xong.' :
      error || (bank.hold ? 'Đã khôi phục. Tự động bỏ qua bản ' + bank.hold + '.' :
        'Tự kiểm tra mỗi 24 giờ' + (time ? ' · Lần cuối ' + time : ' sau khi cài bộ chấm điểm.')));
    const added = q('fp-bank-added');
    added.hidden = !bank.added?.length;
    setText(added, added.hidden ? '' : 'Mới thêm · ' + bank.added.join(', '));
  }
  document.addEventListener('click', event => {
    const button = event.target.closest('#fp-bank button');
    if (!button || button.disabled || updatingBank || starting || live(job)) return;
    updatingBank = true;
    showBank();
    const action = button.id === 'fp-bank-rollback' ? 'rollback' : 'check';
    post('/api/fingerprint/bank', {action}, result => {
      updatingBank = false;
      showBank(result);
    });
  });

  let active = -1;
  const normalize = value => value.toLowerCase().normalize('NFD').replace(/\p{M}/gu, '').replaceAll('đ', 'd');

  function endpointChoice(){
    const select = form().elements.kind;
    const presets = [...select.options].filter(o => o.dataset.path);
    const detect = path => presets.find(o => path.endsWith(o.dataset.path));
    const base = custom ? q('fp-base').value.trim() : 'http://127.0.0.1:20128';
    const manual = custom && select.value === 'other';
    const path = manual ? q('fp-endpoint').value.trim() : '';
    const route = '/' + path.replace(/^\/|\/+$/g, '');
    const known = detect(route);
    const needsFormat = manual && route !== '/' && !known;
    const invalid = /[\\?#\s]/.test(base) || (custom && !/^https:\/\/[^/]+/i.test(base)) ||
      /[\\:?#\s]|^\/\/|(?:^|\/)\.\.(?:\/|$)/.test(path);
    let url;
    if (!invalid && URL.canParse(base)) {
      const parsed = new URL(base);
      if (!parsed.username && !parsed.password) url = parsed;
    }
    const prefix = url?.pathname.replace(/\/+$/, '') || '';
    const pasted = detect(prefix);
    const root = pasted ? prefix.slice(0, -pasted.dataset.path.length) : prefix;
    const auto = custom ? pasted?.value || 'chat' : kept.chosen?.kind;
    const kind = manual ? known?.value || q('fp-format').value : select.value === 'auto' ? auto : select.value;
    const preset = presets.find(o => o.value === kind);
    // A pasted endpoint or versioned base already defines the provider's prefix.
    const hasPrefix = pasted || /\/v\d[\w.-]*$/i.test(root);
    const version = hasPrefix && !root.endsWith('/v1') ? '' : '/v1';
    const endpoint = manual ? path : preset ? version + preset.dataset.path : '';
    let suffix = manual ? route : endpoint;
    if (root.endsWith('/v1') && suffix.startsWith('/v1/')) suffix = suffix.slice(3);
    return {endpoint, kind, needsFormat, label:preset?.dataset.label,
            url:url && preset && (!manual || route !== '/') ? url.origin + root + suffix : ''};
  }

  function connection(){
    if (!custom) {
      const {upstream, provider, kind} = form().elements;
      return {upstream:upstream.value, provider:provider.value, kind:kind.value};
    }
    const {endpoint, kind} = endpointChoice();
    return {base_url:q('fp-base').value.trim(), api_key:q('fp-key').value.trim(), endpoint, kind};
  }

  function missingConnection(){
    if (!custom) return '';
    if (!q('fp-base').value.trim() || !q('fp-base').validity.valid) return 'fp-base';
    if (!q('fp-key').value.trim()) return 'fp-key';
    if (kept.kind === 'other' && !q('fp-endpoint').value.trim()) return 'fp-endpoint';
    return q('fp-format').required && !q('fp-format').value ? 'fp-format' : '';
  }

  function showEndpoint(){
    q('fp-override').hidden = q('fp-override').disabled = !custom || kept.kind !== 'other';
    const {url, kind, label, needsFormat} = endpointChoice();
    const format = q('fp-format'), preview = q('fp-preview');
    format.parentNode.hidden = !needsFormat;
    format.required = needsFormat;
    const messages = kind === 'messages';
    const ua = q(messages ? 'ua-cli' : 'ua-codex')?.textContent || '';
    const version = ua.match(/^(?:claude-cli|codex_cli_rs)\/(\d+\.\d+\.\d+)/)?.[1];
    const client = messages ? 'Claude Code' : 'Codex CLI';
    preview.hidden = !url;
    preview.firstElementChild.textContent = url ? 'POST ' + url : '';
    const source = custom ? 'UA mặc định từ Cài đặt' : 'Qua 9router';
    preview.lastElementChild.textContent = url ? label + ' · ' + source +
      (custom && version ? ' · ' + client + ' ' + version : '') : '';
  }

  function clearModels(){
    loading?.abort();
    loading = models = null;
    closeList();
    q('fp-list-status').textContent = '';
    q('fp-error').textContent = '';
  }

  async function loadModels(explicit = false, force = false){
    if (loading || !form() || document.hidden || document.documentElement.dataset.page !== 'fingerprint') return;
    // Only an explicit click may send the user's key to a provider.
    if (!explicit && (custom || (!force && models && performance.now() < routerExpires))) return;
    if (explicit && (starting || live(job) || missingConnection())) return;
    if (custom) clearModels();
    else {
      // Keep the visible list while fetching, but only a successful refresh can re-enable runs.
      router.models = null;
      if (explicit) q('fp-error').textContent = '';
    }
    const request = loading = new AbortController();
    const options = {credentials:'same-origin', signal:request.signal};
    q('fp-list-status').textContent = 'Đang tải danh sách mô hình…';
    reading();
    try {
      const response = await (custom
        ? fetch('/api/fingerprint/custom/models', {...options, method:'POST', headers:FORM, body:new URLSearchParams(connection()).toString()})
        : fetch('/api/fingerprint/models', options));
      const result = await response.json();
      if (loading !== request) return;
      if (!result.ok || !Array.isArray(result.models)) {
        q('fp-list-status').textContent = (result.error || 'Không tải được danh sách.') +
          (custom ? ' Bạn có thể nhập ID mô hình.' : ' Hãy tải lại danh sách.');
        return;
      }
      models = custom ? result.models.map(m => ({full:m.id})) : result.models;
      if (!custom) {
        router.models = models;
        routerExpires = performance.now() + 60000;
      }
      const old = kept.chosen;
      if (old) {
        kept.chosen = models.find(m => m.full === old.full && m.provider === old.provider && m.upstream === old.upstream);
        if (!kept.chosen && custom && !kept.filter) kept.filter = old.full;
      }
      q('fp-list-status').textContent = models.length ? 'Đã tải ' + models.length + ' mô hình.' :
        custom ? 'Danh sách trống. Hãy nhập ID mô hình.' : 'Chưa có mô hình đang bật.';
    } catch {
      if (loading === request) q('fp-list-status').textContent = 'Mất kết nối. Hãy tải lại danh sách.';
    } finally {
      if (loading === request) {
        loading = null;
        if (!custom) models = router.models;
        restore();
        if (explicit && models?.length && document.documentElement.dataset.page === 'fingerprint' &&
            [document.body, q('fp-fetch')].includes(document.activeElement)) q('fp-filter').focus();
      }
    }
  }

  function syncModels(){
    if (document.documentElement.dataset.page !== 'fingerprint') {
      if (custom) clearModels();
      else closeList();
      q('fp-key').value = '';
    } else if (!custom) loadModels();
    else reading();
  }
  document.addEventListener('visibilitychange', syncModels);
  document.addEventListener('dashboard:manual-refresh', () => loadModels(false, true));

  function selectSource(fromApi, result){
    if (custom !== fromApi) {
      clearModels();
      q('fp-key').value = '';
      if (!unconfirmed) q('fp-progress-note').textContent = '';
      custom = fromApi;
      kept = custom ? direct : router;
      if (!custom) models = router.models;
    }
    job = result;
    if (job && custom && !kept.chosen && !kept.filter) {
      kept.filter = job.target.model;
      if (!kept.kindPinned) {
        kept.kind = job.kind || 'auto';
        kept.kindPinned = true;
      }
    }
    restore();
    syncModels();
    render();
  }

  function highlight(index){
    const list = q('fp-model'), input = q('fp-filter');
    list.children[active]?.setAttribute('aria-selected','false');
    active = index;
    const option = list.children[active];
    if (!option) { input.removeAttribute('aria-activedescendant'); return; }
    input.setAttribute('aria-activedescendant', option.id);
    option.setAttribute('aria-selected','true');
    option.scrollIntoView({block:'nearest'});
  }

  function fillSelect(){
    const list = q('fp-model'), input = q('fp-filter');
    if (!list || document.activeElement !== input) return;
    if (custom && !models?.length) { closeList(); return; }
    const terms = normalize(kept.filter).trim().split(/\s+/);
    list.replaceChildren();
    input.setAttribute('aria-expanded','true');
    list.parentNode.hidden = false;
    for (const [i,m] of (models || []).entries()) {
      const name = normalize([m.full, m.node, m.upstream].join(' '));
      if (!terms.every(word => name.includes(word))) continue;
      const option = el('div','fp-option');
      option.id = 'fp-opt-' + i;
      option.dataset.index = i;
      option.setAttribute('role','option');
      option.append(el('span','',m.full));
      if (m.node) option.append(el('small','',m.node));
      list.append(option);
    }
    const count = list.childElementCount;
    q('fp-found').textContent = loading ? 'Đang tải mô hình…' : !models ? 'Không tải được danh sách' :
      count ? count + ' mô hình' : models.length ? 'Không tìm thấy mô hình phù hợp' : 'Chưa có mô hình đang bật';
    highlight(kept.filter && count ? 0 : -1);
    list.scrollTop = 0;
  }

  function closeList(){
    const input = q('fp-filter');
    if (!input) return;
    input.setAttribute('aria-expanded','false');
    input.removeAttribute('aria-activedescendant');
    q('fp-model').parentNode.hidden = true;
    q('fp-model').replaceChildren();
    active = -1;
  }

  function choose(option){
    const m = models?.[option?.dataset.index];
    if (!m) return;
    kept.chosen = m;
    kept.filter = '';
    closeList();
    pick();
    q('fp-filter').select();
  }

  function restore(){
    const f = form();
    if (!f) return;
    q('fp-router').setAttribute('aria-pressed', !custom);
    q('fp-custom').setAttribute('aria-pressed', custom);
    q('fp-connection').hidden = q('fp-connection').disabled = !custom;
    q('fp-other').hidden = q('fp-other').disabled = !custom;
    q('fp-filter').placeholder = custom ? 'Nhập ID hoặc tìm mô hình' : 'Tìm theo tên mô hình hoặc nhà cung cấp';
    q('fp-model').setAttribute('aria-label', custom ? 'Mô hình từ API' : 'Mô hình đang bật');
    q('fp-via').textContent = custom ? 'gửi trực tiếp đến API.' : 'qua 9router.';
    for (const name of ['kind','rounds','threshold']) {
      f.elements[name].value = kept[name];
    }
    pick();
    fillSelect();
  }

  function pick(){
    const f = form();
    if (!f) return;
    const m = !kept.filter && kept.chosen;
    q('fp-filter').value = kept.filter || (m ? [m.full,m.node].filter(Boolean).join(' · ') : '');
    f.elements.model.value = m?.full || (custom ? kept.filter.trim() : '');
    f.elements.upstream.value = m?.upstream || '';
    f.elements.provider.value = m?.provider || '';
    f.elements.kind.value = kept.kindPinned ? kept.kind : (m?.kind || 'auto');
    kept.kind = f.elements.kind.value;
    showEndpoint();
    q('fp-count').textContent = (3 * Number(f.elements.rounds.value)) + ' yêu cầu mẫu';
    reading();
  }

  // Reuse one portrait across dashboard refreshes. The text and dial work without WebGL.
  let portrait;
  async function showBot(){
    const src = q('home')?.dataset.deviceScript;
    if (document.documentElement.classList.contains('compact')) {
      portrait?.canvas.remove();
      return;
    }
    if (portrait === null || !src || document.documentElement.dataset.page !== 'fingerprint' || document.hidden) return;
    try {
      if (!portrait) await import(src);
      const host = q('fp-bot');
      if (portrait === null || !host?.getClientRects().length || document.hidden || document.documentElement.classList.contains('compact')) return;
      portrait ??= window.createFingerprintBot();
      if (portrait.canvas.parentNode !== host) host.append(portrait.canvas);
      portrait.pose(q('fp-stage').dataset.state);
    } catch {
      portrait?.canvas.remove();
      portrait = null;
    }
  }
  document.addEventListener('dashboard:layout', showBot);
  document.addEventListener('visibilitychange', showBot);

  function reading(){
    const f = form(), stage = q('fp-stage');
    if (!stage || !f) return;
    const selected = f.elements.model.value;
    const busy = starting || live(job);
    const disabled = busy || !!loading || !!missingConnection();
    f.querySelector('button[type=submit]').disabled = disabled || unconfirmed || !selected || (!custom && !models);
    q('fp-fetch').disabled = disabled;
    q('fp-router').disabled = q('fp-custom').disabled = busy;
    f.querySelectorAll('input:not([type=hidden]), select').forEach(field => field.disabled = busy);
    const v = job?.verdict || {}, best = v.top?.[0];
    const state = starting ? 'starting' : !job ? 'idle' : live(job) ? job.state : v.verdict || 'failed';
    const samples = job?.rounds.flatMap(r => r.samples) || [];
    const done = samples.filter(accepted).length;
    const tally = done + '/' + samples.length + ' mẫu';
    let title = STATE[state], score = '', fraction = 0, detail = '';
    let match = (starting ? selected : job?.target.model) || selected || 'Tìm mô hình để bắt đầu.';
    if (state === 'idle') {
      title = selected ? 'Sẵn sàng kiểm tra' : 'Chưa kiểm tra';
      detail = selected ? (custom ? 'API tùy chỉnh' : kept.chosen.node) : '';
    } else if (state === 'sampling' || state === 'scoring') {
      const errors = samples.filter(s => s.state === 'failed').length;
      score = tally;
      fraction = samples.length ? (done + errors) / samples.length : 0;
      if (errors) detail = errors + ' lỗi · Xem chi tiết ở bảng bên dưới.';
    } else if (!title) {
      title = (LABEL[state] || LABEL.failed)[0];
      if (state === 'blocked' && (v.source === 'guard' || job.guard?.reason)) title = 'Model Guard đã chặn';
      if (Number.isFinite(v.percent) && best) {
        if (state === 'unlisted') {
          const variant = /(^|[.:_-])uncensored($|[.:_-])/i.test((job.target.upstream || job.target.model).split('/').pop());
          if (variant) title = 'Chưa thể xác minh biến thể';
          score = 'Gần nhất · ' + pct(v.percent);
          match = best.name || best.model;
          detail = variant ? 'Ngân hàng chưa có mẫu riêng cho bản uncensored.' :
            'Ngân hàng chưa có mẫu cho ' + job.target.model + '.';
        } else {
          fraction = v.percent;
          score = pct(fraction);
          match = 'Độ khớp với ' + (best.name || best.model);
          detail = 'Đã chọn ' + job.target.model;
          if (state !== 'real' && Number.isFinite(v.named?.p)) detail += ' · ' + pct(v.named.p);
        }
        const round = job.rounds.findIndex(r => r.verdict?.verdict === state && r.verdict.percent === v.percent);
        if (job.rounds.length > 1 && round !== -1) detail += ' · Vòng ' + (round + 1);
      } else if (job.can_retry && samples.some(s => s.can_retry)) {
        score = tally;
        match = best ? 'Gần nhất với ' + (best.name || best.model) : 'Chưa đủ dữ liệu để so sánh.';
        detail = 'Bạn có thể đổi ngôn ngữ trước khi thử lại mẫu lỗi.';
      } else {
        detail = job.error ? '' : v.summary || 'Chưa có điểm tin cậy.';
      }
    }
    stage.dataset.state = state;
    q('fp-arc').style.strokeDashoffset = 100 - 100 * fraction;
    for (const [id,text] of Object.entries({'fp-state':title,'fp-score':score,'fp-match':match,'fp-context':detail})) {
      if (q(id).textContent !== text) q(id).textContent = text;
    }
    showBot();
  }

  function start(){
    var f = form();
    if (!f) return;
    if (!f.elements.model.value) { toast("Chọn một model trước", "bad"); return; }
    if (f.querySelector('button[type=submit]').disabled || document.documentElement.dataset.page !== 'fingerprint') return;
    submitJob('/api/fingerprint/run', {
      model:f.elements.model.value, rounds:f.elements.rounds.value, threshold:f.elements.threshold.value
    });
  }

  function submitJob(url, params, button){
    if (starting || live(job) || unconfirmed) return;
    if (loading) {
      q('fp-progress-note').textContent = 'Đang tải mô hình. Hãy thử lại khi danh sách tải xong.';
      return;
    }
    const retry = !!params.id;
    const missing = missingConnection() ||
      (custom && retry && form().elements.model.value !== job.target.model ? 'fp-filter' : '');
    if (missing) {
      q('fp-error').textContent = 'Để thử lại, nhập đúng Base URL, endpoint, API key và mô hình của lượt này.';
      q(missing).focus();
      return;
    }
    if (custom) params.mode = 'custom';
    if (custom || !retry) Object.assign(params, connection());
    starting = true;
    const result = q('fp-result');
    q('fp-error').textContent = q('fp-progress-note').textContent = q('fp-list-status').textContent = '';
    result.setAttribute('aria-busy','true');
    const controls = result.querySelectorAll('[data-retry]:enabled, select:enabled');
    controls.forEach(control => control.disabled = true);
    render();
    post(url, params, async reply => {
      if (reply.disconnected) {
        // A lost response can hide a paid job. Only read the latest job, never replay the POST.
        reply.error = 'Mất kết nối. Chưa xác nhận được lượt kiểm tra. Hãy tải lại trang trước khi gửi tiếp.';
        try {
          const latest = await fetch('/api/fingerprint/job', {credentials:'same-origin'}).then(r => r.json());
          if (latest.ok && latest.job && latest.job.id !== job?.id &&
              (latest.job.mode === 'custom') === custom &&
              latest.job.target.model === (params.model || job?.target.model)) reply = latest;
        } catch { /* Keep the previous result and show the connection warning. */ }
      }
      starting = false;
      result.removeAttribute('aria-busy');
      if (reply.disconnected) {
        unconfirmed = true;
        q('fp-progress-note').textContent = reply.error;
        render();
        return;
      }
      controls.forEach(control => control.disabled = false);
      if (reply.ok && reply.job) job = reply.job;
      render();
      if (!reply.ok || !reply.job) {
        q(button ? 'fp-progress-note' : 'fp-error').textContent = reply.error || 'Không bắt đầu được lượt kiểm tra.';
        button?.focus({preventScroll:true});
      } else {
        schedule();
        if (button && document.documentElement.dataset.page === 'fingerprint') result.focus({preventScroll:true});
      }
    });
  }

  document.addEventListener('visibilitychange', () => schedule(0));
  function schedule(delay = 1000){
    if (timer) { clearTimeout(timer); timer = null; }
    if (!live(job) || document.hidden || polling) return;
    timer = setTimeout(poll, delay);
  }

  async function poll(){
    timer = null;
    if (!live(job) || document.hidden) return;
    polling = true;
    const id = job.id;
    try {
      const response = await fetch('/api/fingerprint/job?id=' + encodeURIComponent(id), {credentials:'same-origin'});
      const result = await response.json();
      if (job?.id !== id) return;
      if (result.ok && result.job?.id === id) job = result.job;
      else if (response.status === 404) {
        job = {...job, finished:job.started, state:'failed', error:result.error};
      } else throw new Error();
      q('fp-progress-note').textContent = '';
    } catch {
      if (job?.id !== id) return;
      q('fp-progress-note').textContent = 'Tạm mất kết nối. Đang thử cập nhật tiến trình…';
      return;
    } finally {
      polling = false;
      schedule();
    }
    render();
  }

  function stopJob(){
    if (stopping || !live(job)) return;
    const id = job.id;
    stopping = true;
    q('fp-error').textContent = '';
    render();
    post('/api/fingerprint/stop', {id}, result => {
      if (!live(job) || job.id !== id) return;
      if (!result.ok || !result.stopped) {
        stopping = false;
        q('fp-error').textContent = result.error || 'Lượt này không còn chạy. Đang cập nhật kết quả…';
        render();
      }
    });
  }

  const languageNames = {
    en:'Tiếng Anh', vi:'Tiếng Việt', de:'Tiếng Đức', ja:'Tiếng Nhật', zh:'Tiếng Trung',
    es:'Tiếng Tây Ban Nha', fr:'Tiếng Pháp', ko:'Tiếng Hàn', it:'Tiếng Ý', pt:'Tiếng Bồ Đào Nha', ru:'Tiếng Nga'
  };
  function accepted(s){ return s.state === 'done' && s.accepted !== false; }

  function errorDetail(text){
    try {
      const data = JSON.parse(text);
      const error = data?.error || data;
      if (typeof error?.message === 'string' && error.message) {
        return [error.message, error.code || error.type].filter(Boolean).join(' · ');
      }
    } catch { /* The provider may return plain text or a truncated response. */ }
    return text;
  }

  function sampleStatus(s, running){
    if (s.state === 'waiting') return running ? 'Đang chờ' : 'Chưa gửi';
    if (s.state === 'sending') return 'Đang nhận';
    if (s.state === 'done') return s.accepted === false ? 'Không đủ số' : s.accepted ? 'Hợp lệ' : 'Đã nhận';
    if (/content[-_]blocked/i.test(s.error)) return 'Nội dung bị chặn';
    if (/MODEL_(MISMATCH|UNVERIFIED)/i.test(s.error)) return 'Model Guard đã chặn';
    if (s.http === 503) return 'Tạm thời không khả dụng';
    if (s.http === 429) return 'Quá giới hạn yêu cầu';
    return s.http ? 'Lỗi HTTP ' + s.http : 'Không lấy được mẫu';
  }

  function retryButton(ri, si, select){
    const whole = si == null, action = whole ? 'Chạy lại vòng' : 'Thử lại mẫu';
    const button = el('button', 'btn fp-retry', action);
    button.type = 'button';
    button.dataset.retry = whole ? 'round' : 'sample';
    const count = whole ? 3 : 1;
    const cost = count + ' yêu cầu';
    button.append(el('span', '', cost));
    button.setAttribute('aria-label', action + ' ' + (whole ? ri+1 : si+1 + ' của vòng ' + (ri+1)) + ', ' + cost);
    button.setAttribute('aria-describedby', 'fp-fee');
    button.onclick = () => {
      if (!job?.can_retry || (job.mode === 'custom') !== custom) return;
      const params = {id:job.id, round:ri};
      if (whole) params.whole = '1';
      else Object.assign(params,{sample:si,language:select.value});
      submitJob('/api/fingerprint/retry', params, button);
    };
    return button;
  }

  function renderRound(round, ri, group){
    const canRetry = job.can_retry;
    const unsupported = job.mode === 'custom' && !canRetry && !live(job) && job.state === 'done' &&
      !['blocked','cancelled'].includes(job.verdict?.verdict);
    const unavailable = s => unsupported && s.accepted === false;
    const v = round.verdict, candidates = round.samples.filter(accepted).length;
    const hasDetails = round.samples.some(s => s.reported || (canRetry && s.can_retry) || unavailable(s));
    if (!group) {
      group = el('section','fp-round');
      const heading = el('div','fp-round-head');
      heading.append(el('h3','', 'Vòng ' + (ri+1)),el('span','small'));
      const table = el('table','fp-table'), header = table.createTHead().insertRow();
      table.setAttribute('aria-label', 'Mẫu vòng ' + (ri+1));
      for (const label of ['Mẫu','Ngôn ngữ','Số đã nhận','Thời gian','Trạng thái','Chi tiết']) {
        const th = el('th','',label);
        th.scope = 'col';
        header.append(th);
      }
      table.createTBody();
      group.append(heading,table);
      q('fp-result').append(group);
    }
    const [heading, table] = group.children;
    const hint = [candidates + '/' + round.samples.length + ' mẫu',
      job.rounds.length > 1 && v && LABEL[v.verdict]?.[0],
      job.rounds.length > 1 && v?.top?.[0]?.name, job.rounds.length > 1 && pct(v?.percent)];
    setText(heading.children[1], hint.filter(Boolean).join(' · '));
    if (canRetry) heading.append(retryButton(ri));
    table.tHead.rows[0].cells[5].hidden = !hasDetails;
    const body = table.tBodies[0];
    round.samples.forEach((s,si) => {
      let row = body.rows[si];
      if (!row) {
        row = body.insertRow();
        row.className = 'fp-sample';
        const index = el('th','',si+1);
        index.scope = 'row';
        row.append(index);
        for (let i=0; i<5; i++) row.insertCell();
      }
      const [,lang,count,time,status,actions] = row.cells;
      row.dataset.state = s.accepted === false ? 'failed' : s.state;
      setText(lang, languageNames[s.lang] || s.lang || '—');
      setText(count, s.expected_count ? s.count + '/' + s.expected_count : '—');
      setText(time, s.ms ? (s.ms / 1000).toLocaleString('vi-VN',{maximumFractionDigits:1}) + ' s' : '—');
      const text = sampleStatus(s, live(job));
      if (s.error) {
        // Keep the native disclosure, focus and text selection while other samples stream.
        let detail = status.querySelector('details');
        if (!detail) {
          detail = el('details');
          detail.append(el('summary'), el('p'));
          status.replaceChildren(detail);
        }
        setText(detail.firstChild, text);
        setText(detail.lastChild, errorDetail(s.error));
      } else if (!status.querySelector('span')) status.replaceChildren(el('span','',text));
      else setText(status.firstChild, text);
      if (s.attempts > 1) {
        if (!status.querySelector('small')) status.append(el('small'));
        setText(status.lastChild, s.attempts + ' lần gửi');
      }
      actions.hidden = !hasDetails;
      if (s.reported) {
        if (!actions.firstChild) actions.append(el('span','fp-reported'));
        setText(actions.firstChild, 'ID · ' + s.reported);
      } else if (actions.firstChild) actions.replaceChildren();
      if (canRetry && s.can_retry) {
        const select = el('select');
        select.setAttribute('aria-label','Ngôn ngữ thử lại mẫu ' + (si+1) + ' vòng ' + (ri+1));
        for (const [code,name] of Object.entries(languageNames)) select.add(new Option(name, code));
        select.value = s.lang;
        const bar = el('div','fp-retry-actions');
        bar.append(select, retryButton(ri,si,select));
        actions.append(bar);
      } else if (unavailable(s)) {
        const button = retryButton(ri,si);
        button.disabled = true;
        actions.append(button, el('small','','Patcher đang chạy chưa hỗ trợ thử lại mẫu này. Khởi động lại sẽ xóa kết quả hiện tại.'));
      }
    });
  }

  function setText(node, text){
    if (node.textContent !== text) node.textContent = text;
  }

  function render(){
    const box = q('fp-result'), stop = q('fp-stop');
    if (!box) return;
    const running = live(job);
    reading();
    showBank();
    if (!running) stopping = false;
    stop.hidden = !running;
    stop.disabled = !running || stopping;
    setText(stop.lastChild, stopping ? 'Đang dừng…' : 'Dừng');
    box.hidden = !job;
    if (!job) return;
    if (box.dataset.job !== String(job.id)) {
      box.replaceChildren();
      delete box.dataset.complete;
      box.dataset.job = job.id;
    }
    if (starting) return;
    if (job.package?.state === 'ready') setText(q('fp-package'), 'Bộ chấm điểm · lmfpd ' + job.package.version);
    if (box.dataset.complete) return;
    const v = job.verdict || {}, flags = job.flags || {};
    if (!box.firstChild) {
      const title = el('div','fp-result-head');
      title.append(el('h2'), el('strong','',job.target.model), el('span','small'));
      box.append(title);
    }
    const title = box.firstChild;
    setText(title.firstChild,running ? 'Tiến trình' : 'Kết quả');
    const settings = [job.mode === 'custom' ? 'API tùy chỉnh' : 'Qua 9router', job.kind, pct(job.threshold) && 'Ngưỡng ' + pct(job.threshold),
      Number.isInteger(job.requests) && job.requests + ' yêu cầu đã xong', job.retried && job.retried + ' lần tự gửi lại'];
    setText(title.lastChild,settings.filter(Boolean).join(' · '));
    const rounds = box.querySelectorAll('.fp-round');
    for (const [i,round] of job.rounds.entries()) renderRound(round,i,rounds[i]);
    if (running) return;
    box.dataset.complete = '1';
    if (job.error) title.after(el('p','fp-note',job.error));
    if (v.verdict === 'fake' && job.mode !== 'custom') box.append(blockRow(job));
    const extras = [flags.rea && 'REA Allow',flags.custom && 'Custom Prompt',
      v.note?.includes('9R_FP_KEEP_REWRITE') && '9R_FP_KEEP_REWRITE'].filter(Boolean);
    if (extras.length) box.append(el('p','fp-note',extras.join(' và ') + ' có thể làm câu trả lời khác với mẫu tham chiếu.'));
    if (v.top?.length) {
      const details = el('details','fp-verdict'), list = el('ol');
      details.append(el('summary','','Xếp hạng tham chiếu (' + v.top.length + ')'));
      for (const c of v.top) {
        const item = el('li');
        item.append(el('span','', (c.name || c.model) + (c.family ? ' · ' + c.family : '')));
        if (Number.isFinite(c.p)) {
          const meter = el('meter');
          meter.setAttribute('aria-hidden','true');
          meter.value = c.p;
          item.append(meter,el('strong','',pct(c.p)));
        }
        list.append(item);
      }
      details.append(list);
      if (job.bank?.models) details.append(el('small','', job.bank.models + ' mô hình tham chiếu · ' +
        String(job.bank.built_at || '').slice(0,10)));
      box.append(details);
    }
  }

  function blockRow(j){
    var row = el("div", "toolbar");
    var top = (j.verdict.top && j.verdict.top[0]) || {};
    var input = el("input");
    input.setAttribute("aria-label", "id provider");
    input.placeholder = "id provider — phần cuối URL trang provider trên dashboard 9router";
    input.value = (j.guard && j.guard.provider) || j.target.provider || "";
    input.className = 'fp-provider';
    var b = el("button", "btn btn-danger", "Chặn cặp này trong Model Guard");
    b.type = "button";
    b.addEventListener("click", async function(){
      if (!guardReady()) return;
      var provider = input.value.trim();
      if (!provider) { toast("Nhập id provider trước", "bad"); input.focus(); return; }
      b.disabled = true;
      let config;
      try {
        const result = await (await fetch('/api/model-guard', {credentials:'same-origin'})).json();
        if (!result.ok) throw new Error();
        config = result.config;
      } catch {
        toast('Không đọc được chế độ Model Guard. Chưa chặn mô hình.', 'bad');
        return;
      } finally {
        b.disabled = false;
      }
      // Saving creates a pair rule, which takes precedence over the provider rule.
      const key = provider + '/' + j.target.upstream;
      config.rules = {...config.rules, [key]:config.rules?.[key] || {}};
      const mode = effectiveGuardMode(config, provider, j.target.upstream);
      if (!guardReady() || !window.confirm("Chặn " + key + "? " + guardEffect(mode))) return;
      b.disabled = true;
      post("/api/fingerprint/block", {
        provider:provider, model:j.target.upstream,
        note:"khớp " + (top.name || top.model || "?") + (j.verdict.percent != null ? " " + pct(j.verdict.percent) : "") +
             " · " + new Date().toISOString().slice(0, 16).replace("T", " ")
      }, function(x){
        b.disabled = false;
        if (!x.ok) { toast(x.error || "Lỗi khi chặn", "bad"); return; }
        toast("Đã lưu quy tắc " + x.key + '. ' + guardEffect(x.mode || mode));
        syncGuard(x.blocked);
      });
    });
    row.appendChild(input);
    row.appendChild(b);
    return row;
  }

  function guardReady(){
    if (!q('model-guard-form')?.dataset.dirty) return true;
    toast('Hãy lưu thay đổi trong Model Guard trước khi sửa danh sách chặn.', 'bad');
    return false;
  }

  function effectiveGuardMode(config, provider, model){
    if (config.mode === 'off') return 'off';
    const rule = (config.rules || {})[provider + '/' + model] || (config.rules || {})[provider] || {};
    if (['off','monitor','balanced','strict'].includes(rule.mode)) return rule.mode;
    return model.trim().toLowerCase().replace(/^models\//, '') === 'auto' ? 'monitor' : config.mode;
  }

  function guardEffect(mode){
    return mode === 'off' ? 'Model Guard đang tắt cho cặp này. Quy tắc chưa có hiệu lực.'
      : mode === 'monitor' ? 'Model Guard chỉ ghi nhật ký, không chặn yêu cầu.'
      : mode === 'balanced' ? 'Cân bằng · Trong phạm vi kiểm tra, chặn phản hồi có ID, kể cả ID khớp. Cho qua nếu thiếu ID.'
      : mode === 'strict' ? 'Nghiêm ngặt · Trong phạm vi kiểm tra, chặn cả phản hồi có ID lẫn thiếu ID.'
      : 'Quy tắc đã lưu, chưa xác định được chế độ Model Guard.';
  }

  // A block can also expand the guard's model scope. Update both editors before another save.
  async function syncGuard(items){
    renderBlocked(items);
    const guard = q('model-guard-form');
    if (!guard) return;
    const save = guard.querySelector('[type=submit]');
    save.disabled = true;
    try {
      const result = await (await fetch('/api/model-guard', {credentials:'same-origin'})).json();
      if (!result.ok || guard.dataset.dirty) throw new Error();
      const {models, rules} = result.config;
      guard.elements.models.value = models.join('\n');
      guard.elements.rules.value = Object.keys(rules).length ? JSON.stringify(rules, null, 2) : '';
      renderBlocked(items, result.config);
    } catch {
      toast('Không đồng bộ được Model Guard. Hãy tải lại trang trước khi lưu.', 'bad');
    } finally {
      save.disabled = false;
    }
  }

  function renderBlocked(items, config){
    var box = q("fp-blocked");
    if (!box) return;
    box.textContent = "";
    box.dataset.json = JSON.stringify(items || []);
    const mirror = q('guard-blocked');
    if (mirror) mirror.textContent = 'Chưa có mô hình nào bị chặn qua Fingerprint.';
    if (!items || !items.length) return;
    box.appendChild(el("div", "muted", "Quy tắc đã lưu qua Fingerprint"));
    items.forEach(function(it){
      var row = el("div", "toolbar");
      row.appendChild(el("span", "mono", it.key));
      const mode = config ? effectiveGuardMode(config, it.provider, it.model) : it.mode;
      row.appendChild(el("span", "muted", guardEffect(mode)));
      if (it.note) row.appendChild(el("span", "muted", "— " + it.note));
      var b = el("button", "btn btn-sm", "Gỡ");
      b.type = "button";
      b.setAttribute("data-unblock", it.provider + "\n" + it.model);
      row.appendChild(b);
      box.appendChild(row);
    });
    if (mirror) mirror.replaceChildren(...Array.from(box.children).slice(1).map(row => row.cloneNode(true)));
  }
  document.addEventListener('9r:guard-saved', event => renderBlocked(event.detail));

  document.addEventListener("submit", function(e){
    if (e.target && e.target.id === "fingerprint-form") { e.preventDefault(); if (!live(job)) start(); }
  });
  document.addEventListener('keydown', event => {
    if (event.isComposing) return;
    const input = event.target;
    // Selecting a result must never implicitly start a paid run.
    if (event.key === 'Enter' && input.matches('#fingerprint-form input')) event.preventDefault();
    if (input.id !== 'fp-filter') return;
    const list = q('fp-model');
    if (event.key === 'Escape') {
      event.preventDefault();
      if (kept.chosen || !custom) kept.filter = '';
      closeList();
      pick();
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (list.parentNode.hidden) fillSelect();
      const n = list.childElementCount;
      if (n) highlight(event.key === 'ArrowDown' ? (active+1)%n : active<=0 ? n-1 : active-1);
    } else if (event.key === 'Enter') {
      choose(list.children[active]);
    }
  });
  document.addEventListener('focusin', e => {
    if (e.target.id !== 'fp-filter') return;
    loadModels();
    if (!kept.filter) e.target.select();
    fillSelect();
  });
  document.addEventListener('focusout', e => { if (e.target.id === 'fp-filter') closeList(); });
  document.addEventListener('mousedown', e => {
    if (e.target.closest('#fp-model')) e.preventDefault();
  });
  document.addEventListener('change', e => {
    const t = e.target;
    if (!t.closest('#fingerprint-form')) return;
    if (t.name === 'kind') kept.kindPinned = true;
    if (['kind','rounds','threshold'].includes(t.name)) kept[t.name] = t.value;
    if (t.name === 'kind') {
      showEndpoint();
      if (custom) { clearModels(); reading(); }
    }
    if (t.name === 'rounds') pick();
  });
  document.addEventListener('input', e => {
    if (e.target.closest('#fingerprint-form')) q('fp-error').textContent = '';
    if (custom && e.target.closest('#fp-override')) { showEndpoint(); clearModels(); reading(); }
    if (custom && e.target.closest('#fp-connection')) {
      if (e.target.id === 'fp-base') {
        q('fp-key').value = '';
        kept.chosen = null;
      }
      clearModels();
      pick();
    }
    if (e.target.name === 'threshold' && e.target.closest('#fingerprint-form')) kept.threshold = e.target.value;
    if (e.target.id === 'fp-filter') {
      kept.filter = e.target.value;
      if (!kept.filter) kept.chosen = null;
      pick();
      fillSelect();
    }
  });
  document.addEventListener("click", function(e){
    var t = e.target;
    if (!t || !t.closest) return;
    if (t.id === 'fp-fetch') { loadModels(true); return; }
    if (t.id === 'fp-router' || t.id === 'fp-custom') {
      const fromApi = t.id === 'fp-custom';
      if (custom === fromApi || starting || live(job)) return;
      sourceChosen = true;
      if (job) lastResult = job;
      selectSource(fromApi, lastResult && (lastResult.mode === 'custom') === fromApi ? lastResult : null);
      return;
    }
    if (t.id === 'fp-filter') {
      if (!kept.filter) t.select();
      if (q('fp-model').parentNode.hidden) fillSelect();
      return;
    }
    const option = t.closest('.fp-option');
    if (option) { choose(option); return; }
    if (t.closest("#fp-stop")) { stopJob(); return; }
    var b = t.closest("#fp-blocked [data-unblock], #guard-blocked [data-unblock]");
    if (b) {
      if (!guardReady()) return;
      var parts = b.getAttribute("data-unblock").split("\n");
      post("/api/fingerprint/unblock", {provider:parts[0], model:parts[1]}, function(j){
        if (!j.ok) { toast(j.error || "Không gỡ được", "bad"); return; }
        toast("Đã gỡ " + parts[0] + "/" + parts[1]);
        syncGuard(j.blocked);
      });
    }
  });

  window.__9rFingerprintRehydrate = function(){
    if (!form() || mounted === form()) return;
    if (mounted) {
      const previous = mounted.closest('#fingerprint-card');
      q('fp-result').replaceWith(previous.querySelector('#fp-result'));
      q('fp-progress-note').textContent = previous.querySelector('#fp-progress-note').textContent;
      q('fp-error').textContent = mounted.querySelector('#fp-error').textContent;
      q('fp-list-status').textContent = mounted.querySelector('#fp-list-status').textContent;
      if (custom) {
        for (const id of ['fp-base','fp-endpoint','fp-format','fp-key']) q(id).value = mounted.querySelector('#' + id).value;
      }
    }
    mounted = form();
    var box = q("fp-blocked");
    if (box && box.dataset.json) { try { renderBlocked(JSON.parse(box.dataset.json)); } catch (e) {} }
    restore();
    render();
    if (!timer) schedule();
  };
  document.addEventListener('9r:page', event => {
    window.__9rFingerprintRehydrate();
    syncModels();
    if (event.detail.page !== 'fingerprint' || !form()) return;
    showEndpoint();
    if (restored) return;
    restored = true;
    fetch('/api/fingerprint/job', {credentials:'same-origin'})
      .then(response => response.json())
      .then(result => {
        if (result.ok && result.job && !job && !lastResult && !starting) {
          const fromApi = result.job.mode === 'custom';
          if (fromApi !== custom && sourceChosen && !live(result.job)) {
            lastResult = result.job;
            return;
          }
          selectSource(fromApi, result.job);
          schedule();
        }
      })
      .catch(() => { restored = false; });
  });
  window.__9rFingerprintRehydrate();
})();
