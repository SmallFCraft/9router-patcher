(function(){
  "use strict";
  const q = id => document.getElementById(id);
  let pending = false;
  function updateControls(){
    if (!q('ua-auto')) return;
    q('ua-auto').disabled = q('ua-refresh').disabled = pending;
    q('ua-auto').closest('section').setAttribute('aria-busy', String(pending));
    q('ua-msg').textContent = pending ? 'Đang xử lý…' : '';
  }
  document.addEventListener('9r:page', updateControls);
  async function save(toggle){
    if (pending) return;
    const checked = q('ua-auto').checked;
    pending = true;
    updateControls();
    try {
      const response = await fetch(toggle ? '/api/ua-versions/auto' : '/api/ua-versions/refresh', {
        method:'POST', credentials:'same-origin',
        headers:{'Content-Type':'application/x-www-form-urlencoded'},
        body:toggle ? 'auto=' + Number(checked) : ''
      });
      const data = await response.json();
      if (data.ok === false) throw new Error(data.error || 'Không lưu được cài đặt');
      q('ua-auto').checked = data.auto;
      q('ua-codex').textContent = data.effective.codex;
      q('ua-cli').textContent = data.effective.cli;
      q('ua-state').textContent = data.error ? 'Lần kiểm tra gần nhất gặp lỗi ' + data.error
        : !data.auto ? 'Chế độ tự cập nhật phiên bản đang tắt.'
        : data.fetchedAt ? 'Đã kiểm tra lúc ' + data.fetchedAt + ' (UTC)' + (data.stale ? ' · Sắp kiểm tra lại' : '')
        : 'Chưa kiểm tra npm.';
      if (data.error) toast(data.error, 'bad');
      else toast(toggle ? (data.auto ? 'Đã bật tự lấy phiên bản UA' : 'Đã tắt tự lấy phiên bản UA') : 'Đã kiểm tra npm');
    } catch (err) {
      if (toggle) q('ua-auto').checked = !checked;
      toast(err.message || 'Lỗi mạng', 'bad');
    } finally {
      pending = false;
      updateControls();
    }
  }
  document.addEventListener('change', event => {
    if (event.target.id === 'ua-auto') save(true);
  });
  document.addEventListener('click', event => {
    if (event.target.closest('#ua-refresh')) save(false);
  });
})();
