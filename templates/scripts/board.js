(() => {
  'use strict';
  const $ = (s, r=document) => r.querySelector(s);
  const $$ = (s, r=document) => [...r.querySelectorAll(s)];
  const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const number = n => String(n + 1).padStart(2, '0');
  const labels = {applied:'Đã áp dụng', clean:'Chưa áp dụng', partial:'Một phần', 'dead-anchor':'Lỗi vị trí vá'};
  const tone = state => state === 'applied' ? 'ready' : state === 'clean' ? 'pending' : state === 'partial' ? 'partial' : 'error';
  const known = {
    'combo-retryable-over-rejection':'Xử lý lỗi khi chuyển mô hình',
    'retry-after-honor':'Tôn trọng thời gian chờ khi thử lại',
    'responses-effort-normalize':'Chuẩn hóa mức suy luận',
  };
  const svg = path => '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' + path + '"/></svg>';
  const chip = 'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3';
  let selected = '';

  function title(card, name) {
    return known[name] || $('.patch-summary', card)?.textContent.trim() || name;
  }

  function bindBoard(lab, cards) {
    const keys = $$('.lab-key', lab);
    const detail = $('.lab-detail', lab);
    function choose(pos, focus=false) {
      const key = keys[pos], card = cards[pos];
      if (!key || key.disabled) return;
      const previous = $('.lab-key[aria-pressed=true]', lab);
      if (previous) {
        previous.tabIndex = -1;
        previous.setAttribute('aria-pressed', 'false');
      }
      selected = card.dataset.gname;
      key.tabIndex = 0;
      key.setAttribute('aria-pressed', 'true');
      if (focus) key.focus();
      const rows = $$('.patch-summary', card);
      const state = card.dataset.state, heading = title(card, selected);
      const summary = rows[0]?.textContent.trim();
      const statusClass = ({applied:'ok','dead-anchor':'bad'})[state] || 'warn';
      detail.innerHTML = '<div class="lab-meta">' + svg(chip) + 'Nhóm ' + number(pos) + ' · ' + rows.length + ' bản vá <span class="badge ' + statusClass + '">' + labels[state] + '</span></div>' +
        '<h3>' + esc(heading) + '</h3><code class="quiet">' + esc(selected) + '</code>' +
        (rows.length === 1 && summary !== heading ? '<p>' + esc(summary) + '</p>' : '') +
        (rows.length > 1 ? '<details class="lab-members"><summary>Xem ' + rows.length + ' bản vá trong nhóm</summary>' + rows.map(row => '<div>' + esc(row.textContent) + '</div>').join('') + '</details>' : '') +
        '<div class="lab-action"></div>';
      const actions = $('.lab-action', detail);
      if (state === 'dead-anchor') {
        actions.innerHTML = '<a class="link" href="#update">Kiểm tra phiên bản ' + svg('M4 12h16m-6-6 6 6-6 6') + '</a>';
        return;
      }
      // Forward to the original submitter so disabled states and confirmation stay in force.
      for (const original of $$('.gactions button', card)) {
        const button = original.cloneNode(true);
        button.type = 'button';
        button.dataset.boardAction = original.form.getAttribute('action').slice(1);
        button.classList.remove('btn-sm');
        button.classList.replace('btn-ghost','btn-primary');
        button.append(' nhóm');
        button.onclick = () => original.click();
        actions.append(button);
      }
    }
    function filter() {
      keys.forEach((key,i) => { key.disabled = cards[i].style.display === 'none'; });
      const first = keys.findIndex(key => !key.disabled);
      lab.hidden = first < 0;
      if (lab.hidden) return;
      const index = keys.findIndex(key => !key.disabled && key.dataset.labId === selected);
      choose(index < 0 ? first : index);
    }
    lab.onclick = event => {
      const key = event.target.closest('.lab-key');
      if (key) choose(keys.indexOf(key));
    };
    lab.onkeydown = event => {
      const i = keys.indexOf(event.target);
      if (i < 0 || event.ctrlKey || event.metaKey || event.altKey) return;
      const step = {ArrowLeft:-1,ArrowRight:1,ArrowUp:-11,ArrowDown:11}[event.key];
      if (!step && !['Home','End'].includes(event.key)) return;
      event.preventDefault();
      if (!step) {
        choose(event.key === 'Home' ? keys.findIndex(k => !k.disabled) : keys.findLastIndex(k => !k.disabled), true);
        return;
      }
      let next = i + step;
      while (keys[next]?.disabled) next += step;
      if (!keys[next] && Math.abs(step) > 1) {
        next = i + Math.sign(step);
        while (keys[next]?.disabled) next += Math.sign(step);
      }
      choose(next, true);
    };
    filter();
    return filter;
  }

  function renderBoard() {
    const lab = $('#chipLab');
    if (!lab || lab.childElementCount || document.documentElement.dataset.page !== 'patches' ||
        document.documentElement.classList.contains('compact')) return;
    const cards = $$('.gcard');
    const keys = cards.map((card, i) => {
      const id = card.dataset.gname, state = card.dataset.state;
      const label = esc('Nhóm ' + number(i) + ' · ' + title(card, id) + ' · ' + labels[state]);
      return '<button type="button" class="lab-key lab-' + tone(state) + '" data-lab-id="' + esc(id) + '" aria-label="' + label + '" title="' + label + '" tabindex="-1" aria-pressed="false" ' + (card.style.display === 'none' ? 'disabled' : '') + '><span>' + number(i) + '</span></button>';
    }).join('');
    const traces = Array.from({length:5}, (_, i) => '<path d="M' + (10+i*5) + ' 12v' + (58-i*6) + 'l26 26h40"/><circle cx="' + (10+i*5) + '" cy="12" r="1.8"/>').join('');
    const corners = ['','translate(600 0) scale(-1 1)','translate(0 396) scale(1 -1)','translate(600 396) scale(-1 -1)'].map(image =>
      '<g transform="' + image + '">' + traces + '<circle cx="14" cy="126" r="4"/><path d="M18 126h9l13 13h31M11 142v36l22 22h26M18 142v28l22 22h16"/></g>').join('');
    lab.innerHTML = '<div class="lab-wrap"><div class="lab-board"><svg aria-hidden="true" viewBox="0 0 600 396" preserveAspectRatio="none">' + corners + '</svg>' +
      '<div class="lab-grid" role="group" aria-label="Sơ đồ nhóm bản vá. Dùng các phím mũi tên để chọn nhóm.">' + keys + '</div></div></div>' +
      '<div class="lab-detail" aria-live="polite" aria-atomic="true"></div>';
    lab.refreshFilter = bindBoard(lab, cards);
  }

  document.addEventListener('dashboard:layout', renderBoard);
  document.addEventListener('9r:patches-filter', () => $('#chipLab')?.refreshFilter?.());
  document.addEventListener('9r:group-open', event => {
    selected = event.detail.group;
    $('#chipLab')?.refreshFilter?.();
  });
})();
