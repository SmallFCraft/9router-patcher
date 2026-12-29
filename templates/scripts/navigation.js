(() => {
  const $ = selector => document.querySelector(selector);
  const root = document.documentElement;
  const layout = $('#layout-toggle');
  const nav = [...document.querySelectorAll('[data-nav]')];
  const smallScreen = matchMedia('(max-width: 1030px)');
  function menu(open) {
    const wasOpen = !$('#shade').hidden;
    document.body.classList.toggle('expanded', open);
    $('#shade').hidden = !open;
    $('#openNav').setAttribute('aria-expanded', String(open));
    $('#workspace').inert = open;
    if (open) $('#closeNav').focus();
    else if (wasOpen && smallScreen.matches) $('#openNav').focus();
  }
  $('#openNav').onclick = () => menu(true);
  $('#closeNav').onclick = $('#shade').onclick = () => menu(false);
  document.addEventListener('click', event => {
    const link = event.target.closest('a');
    if (!link || event.defaultPrevented || event.button !== 0 || link.target || link.hasAttribute('download') ||
        event.ctrlKey || event.shiftKey || event.altKey || event.metaKey) return;
    const rail = link.closest('#rail');
    if (rail && smallScreen.matches) menu(false);
    // Keep real links for direct visits, modified clicks and the standalone pages.
    if (!$('#home')) return;
    const href = link.getAttribute('href');
    if (href === '/logs' || href?.startsWith('/logs#')) {
      event.preventDefault();
      link.closest('dialog[open]')?.close();
      if (link.hash) location.hash = 'logs/' + link.hash.slice(1);
      else if ($('#logs').hidden) location.hash = 'logs';
    } else if (href === '/update') {
      event.preventDefault();
      link.closest('dialog[open]')?.close();
      if (location.hash !== '#update') location.hash = 'update';
    } else if (rail && href === '/') {
      event.preventDefault();
      if (location.hash) location.hash = '';
      else showPage(true);
    }
  });
  smallScreen.addEventListener('change', () => menu(false));
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !$('#shade').hidden) menu(false);
  });
  $('.skip').onclick = event => {
    event.preventDefault();
    $('#main').focus();
  };
  layout.setAttribute('aria-pressed', String(root.classList.contains('compact')));
  layout.onclick = () => {
    const compact = root.classList.toggle('compact');
    layout.setAttribute('aria-pressed', String(compact));
    try { localStorage.setItem('9r.layout', compact ? 'compact' : '3d'); } catch {}
    if (smallScreen.matches) menu(false);
    document.dispatchEvent(new Event('dashboard:layout'));
  };

  function showPage(jump) {
    const views = [...document.querySelectorAll('main [data-page]')];
    const [key, group] = location.hash.slice(1).split('/');
    const active = views.length
      ? views.find(view => view.dataset.page === key)?.dataset.page || 'home'
      : location.pathname.slice(1);
    for (const view of views) view.hidden = view.dataset.page !== active;
    for (const link of nav) {
      if (link.dataset.nav === active) {
        link.setAttribute('aria-current','page');
        if (views.length) {
          const name = link.querySelector('span').textContent;
          $('#heading').textContent = name;
          document.title = name + ' · 9router';
        }
      } else link.removeAttribute('aria-current');
    }
    if (!views.length) return;
    root.dataset.page = active;
    for (const el of document.querySelectorAll('#scanStamp, #scan, footer .switch, main > .banner')) {
      el.hidden = active === 'update' || (active === 'logs' && el.id !== 'scan');
    }
    document.dispatchEvent(new CustomEvent('9r:page', {detail: {page: active}}));
    const pending = Number($('#summary').dataset.pending);
    const count = $('#pending-count');
    count.hidden = !pending;
    count.textContent = String(pending);
    count.setAttribute('aria-label', pending + ' bản vá cần xử lý');
    document.dispatchEvent(new Event('dashboard:layout'));
    if (jump) {
      window.scrollTo(0, 0);
      if (active === 'patches' && group) window.__9rOpenGroup(group);
    }
  }
  window.addEventListener('hashchange', () => showPage(true));
  window.addEventListener('beforeunload', event => {
    if (!$('#model-guard-form[data-dirty]')) return;
    event.preventDefault();
    event.returnValue = true;
  });
  document.addEventListener('dashboard:refresh', () => showPage(false));
  showPage(true);
})();
