(function(){
  "use strict";
  let advancedOpen = false;
  function describeMode(){
    const mode = document.querySelector('#model-guard-form [name=mode]');
    if (mode) document.getElementById('guard-mode-note').textContent = mode.selectedOptions[0].dataset.note;
  }
  document.addEventListener('toggle', event => {
    if (event.target.matches('#model-guard-form details')) advancedOpen = event.target.open;
  }, true);
  window.__9rGuardRehydrate = function(){
    describeMode();
    const details = document.querySelector('#model-guard-form details');
    if (details && advancedOpen) details.open = true;
  };
  document.addEventListener('9r:page', window.__9rGuardRehydrate);
  describeMode();

  function markDirty(event){
    const form = event.target.closest('#model-guard-form');
    if (!form) return;
    form.dataset.dirty = '1';
    document.getElementById('model-guard-msg').textContent = 'Chưa lưu thay đổi';
    if (event.target.name === 'mode') describeMode();
  }
  document.addEventListener('input', markDirty);
  document.addEventListener('change', markDirty);

  function serialize(form){
    const body = new URLSearchParams(new FormData(form));
    for (const input of form.querySelectorAll('input[type=checkbox]')) {
      body.set(input.name, input.checked ? '1' : '0');
    }
    return body.toString();
  }
  document.addEventListener('submit', async event => {
    const form = event.target;
    if (form.id !== 'model-guard-form') return;
    event.preventDefault();
    const button = form.querySelector('[type=submit]');
    const msg = document.getElementById('model-guard-msg');
    if (button.disabled) return;
    button.disabled = true;
    form.setAttribute('aria-busy', 'true');
    const body = serialize(form);
    try {
      const response = await fetch('/settings/model-guard', {
        method:'POST', credentials:'same-origin', body,
        headers:{'Content-Type':'application/x-www-form-urlencoded'}
      });
      const result = await response.json();
      if (!result.ok) {
        msg.textContent = result.error || 'Không lưu được Model Guard';
        toast(msg.textContent, 'bad');
        return;
      }
      if (serialize(form) === body) {
        delete form.dataset.dirty;
        msg.textContent = 'Đã lưu';
      }
      if (Array.isArray(result.blocked)) {
        document.dispatchEvent(new CustomEvent('9r:guard-saved', {detail:result.blocked}));
      }
      toast('Đã lưu Model Guard');
    } catch {
      msg.textContent = 'Lỗi mạng khi lưu Model Guard';
      toast(msg.textContent, 'bad');
    } finally {
      button.disabled = false;
      form.removeAttribute('aria-busy');
    }
  });
})();
