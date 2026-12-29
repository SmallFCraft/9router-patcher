  const panel = root.querySelector('#lock-panel');
  if (panel) {
    const result = panel.querySelector('[data-lock-result]');
    const check = panel.querySelector('a');
    async function probeLocks() {
      if (panel.dataset.checking) return;
      panel.dataset.checking = '1';
      check.setAttribute('aria-disabled', 'true');
      const note = document.createElement('p');
      note.className = 'small muted';
      note.textContent = 'Đang kiểm tra trong nền. Thường mất khoảng 40–70 giây.';
      result.replaceChildren(note);
      try {
        const response = await fetch('/update/locks', {cache: 'no-store'});
        if (!response.ok) throw new Error();
        const d = await response.json();
        if (d.job_running || window.__9rManualUpdate) {
          note.textContent = '9router đang cập nhật. Hãy kiểm tra lại sau khi hoàn tất.';
        } else if (d.error !== '' || !Array.isArray(d.locks)) {
          throw new Error();
        } else if (!d.locks.length) {
          note.textContent = 'Không phát hiện tiến trình nào đang giữ thư mục cài đặt.';
        } else {
          const list = document.createElement('div');
          list.className = 'locklist';
          for (const lock of d.locks) {
            const badge = document.createElement('span');
            badge.className = 'badge warn mono';
            badge.textContent = lock.name + ' · PID ' + lock.pid;
            list.append(badge);
          }
          note.textContent = 'Đóng các tiến trình bên dưới trước khi cập nhật hoặc bật tùy chọn tự khởi động lại.';
          result.append(list);
        }
      } catch {
        note.className = 'banner';
        note.textContent = 'Không thể kiểm tra tệp đang bị khóa. Hãy thử lại.';
      } finally {
        delete panel.dataset.checking;
        delete panel.dataset.probe;
        check.removeAttribute('aria-disabled');
        check.querySelector('span').textContent = 'Kiểm tra lại';
      }
    }
    check.addEventListener('click', event => {
      event.preventDefault();
      probeLocks();
    });
    if (panel.dataset.probe === 'pending') probeLocks();
  }
