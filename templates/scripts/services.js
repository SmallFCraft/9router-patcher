(function(){
  "use strict";
  // Nút Bật/Tắt 9router + headroom: fetch (Accept: application/json) -> server trả 202 và chạy
  // nền; trang poll /action/status 1.5s/lần để toast + cập nhật chip từng service realtime.
  var pollTimer = null, lingerUntil = 0, POLL_MS = 1500, LINGER_MS = 20000;
  var lastState = { router: null, headroom: null };

  function toast(msg, kind){
    if (window.toast) window.toast(msg, kind);
  }

  // Cả hai nút Tắt/Bật của 9router + headroom khóa/mở cùng nhau: một action đụng cả stack.
  function setStackButtonsDisabled(disabled){
    const control = document.getElementById('services');
    if (control) {
      control.disabled = disabled;
      control.setAttribute('aria-busy', String(disabled));
    }
    var btns = document.querySelectorAll('#service-dialog button[type="submit"]');
    for (const btn of btns) {
      btn.disabled = disabled;
      if (!disabled) {
        btn.classList.remove('is-loading');
        btn.removeAttribute('aria-busy');
      }
    }
  }

  document.addEventListener('click', function(e){
    if (e.target.closest('#services')) document.getElementById('service-dialog').showModal();
  });
  function paintOne(service, st){
    const card = document.querySelector('article[data-service="' + service + '"]');
    if (!card || !st) return;
    const label = card.querySelector('[data-updown]');
    if (service === 'router') {
      const trouble = Number(st.hung) > 0;
      card.classList.toggle('stopped', !st.up);
      card.classList.toggle('trouble', !!st.up && trouble);
      card.dataset.up = st.up ? '1' : '0';
      card.dataset.trouble = trouble ? '1' : '0';
      label.textContent = !st.up ? '9router đã dừng' : trouble ? '9router đang xử lý' : '9router đang chạy';
      document.querySelector('[data-hung]').textContent = st.up && typeof st.hung === 'number' ? st.hung : 'Chưa rõ';
      document.dispatchEvent(new Event('dashboard:layout'));
    } else if (label) {
      label.className = st.up ? 'badge ok' : 'badge warn';
      label.textContent = st.up ? 'Đang chạy' : 'Đã dừng';
      card.dataset.up = st.up ? '1' : '0';
      if (st.detail) document.querySelector('[data-hrdetail]').textContent = st.detail;
      document.dispatchEvent(new Event('dashboard:layout'));
    }
  }

  // So trạng thái mới với lần poll trước: đổi -> toast riêng cho service đó + cần swap nút.
  function noteTransition(service, up){
    var prev = lastState[service];
    lastState[service] = up;
    if (prev === null || prev === up) return false;
    toast(service === "router"
            ? (up ? "9router đã khởi động" : "9router đã dừng")
            : (up ? "Headroom đã khởi động" : "Headroom đã dừng"));
    return true;
  }

  function refreshCards(){
    // paintOne updates labels optimistically. Reconcile controls even if the service reverted.
    document.getElementById('home').dataset.rev = '';
    document.dispatchEvent(new Event('9r:updated'));
  }
  window.__9rRefreshCards = refreshCards;

  function finalToast(s){
    var ru = s.router && s.router.up, hu = s.headroom && s.headroom.up;
    if (s.name === "router-start") {
      if (ru && !hu && document.querySelector('[data-installed="0"]')) toast("Đã bật 9router");
      else if (ru && hu) toast("Đã bật 9router và Headroom");
      else if (ru) toast("9router đang chạy. Đang chờ Headroom khởi động.");
      else toast("9router chưa khởi động được. Hãy thử lại.", "bad");
      return;
    }
    if (s.name === "router-stop") {
      toast(!ru && !hu ? "Đã dừng dịch vụ"
                       : "Vẫn còn dịch vụ đang chạy. Hãy kiểm tra lại.",
            !ru && !hu ? "" : "bad");
    } else if (s.name === "headroom-stop") {
      toast(hu ? "Headroom vẫn đang chạy" : "Đã dừng Headroom", hu ? "bad" : "");
    } else if (s.name === "headroom-start") {
      toast(hu ? "Đã bật Headroom" : "Đang chờ Headroom khởi động");
    }
  }

  // Mục tiêu của action: stop -> serviceDOWN; start -> UP. Đạt mục tiêu thì dừng poll sớm,
  // không giữ nút khóa thêm nữa (bẫy đã gặp: Tắt xong mà nút vẫn disabled cả 20s).
  function goalReached(name, s){
    var ru = s.router && s.router.up, hu = s.headroom && s.headroom.up;
    if (name === "router-stop")    return !ru && !hu;
    if (name === "router-start")   return ru && (hu || document.querySelector('[data-installed="0"]'));
    if (name === "headroom-stop")  return !hu;
    if (name === "headroom-start") return hu;
    return true;
  }

  function finalize(){
    stopPoll();
    setStackButtonsDisabled(false);           // phòng hờ refresh thất bại
    refreshCards();
  }

  let checking = false;
  function poll(){
    if (checking || document.hidden) return;
    checking = true;
    fetch("/action/status", {credentials: "same-origin", signal:AbortSignal.timeout(5000)})
      .then(function(r){ return r.json() })
      .then(function(s){
        var changed = noteTransition("router", !!(s.router && s.router.up));
        if (noteTransition("headroom", !!(s.headroom && s.headroom.up))) changed = true;
        paintOne("router", s.router);
        paintOne("headroom", s.headroom);
        if (!s.running && s.done) {
          if (lingerUntil === 0) {
            lingerUntil = Date.now() + LINGER_MS;  // linger CHỈ để báo service bind chậm
            finalToast(s);
            setStackButtonsDisabled(false);        // xong việc -> nút dùng được ngay
            if (goalReached(s.name, s)) finalize();
            else refreshCards();
            return;
          }
          if (Date.now() >= lingerUntil || goalReached(s.name, s)) { finalize(); return; }
          if (changed) refreshCards();
        }
      }).catch(function(){}).finally(() => { checking = false; });
  }
  document.addEventListener('visibilitychange', () => { if (pollTimer) poll(); });

  function stopPoll(){
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    lingerUntil = 0;
    lastState = { router: null, headroom: null };   // action sau phải thiết lập baseline lại
  }

  document.addEventListener("submit", function(e){
    // The update panel handles its own align form through /update/start and SSE.
    if (e.target.closest('.update-page')) return;
    var a = (e.target.getAttribute("action") || "");
    if (a.indexOf("/router/") !== 0 && a.indexOf("/headroom/") !== 0) return;
    var s = e.submitter;
    e._9rHandled = true;   // đặt TRƯỚC confirm: user Cancel thì base.html cũng không được hỏi lại
    if (s && s.hasAttribute && s.hasAttribute("data-confirm") &&
        !window.confirm(s.getAttribute("data-confirm"))) {
      e.preventDefault();
      return;
    }
    e.preventDefault();
    var b = s || e.target.querySelector("button");
    var isAlign = a.endsWith("/router/align-target");
    if (isAlign) {
      toast("Đang cài đặt phiên bản tương thích… (có thể mất 30–60s)");
    } else {
      document.getElementById('service-dialog').close();
      toast(a.indexOf("stop") > 0 ? "Đang dừng dịch vụ…" : "Đang khởi động dịch vụ…");
      setStackButtonsDisabled(true);            // một action đụng cả stack: khóa nút 2 card
    }
    if (b) { b.classList.add("is-loading"); b.setAttribute("aria-busy", "true"); }
    fetch(a, {method: "POST", credentials: "same-origin",
              headers: {"Accept": "application/json"}, body: new FormData(e.target)})
      .then(function(r){
        return r.json().then(function(j){ return {status: r.status, body: j}; });
      })
      .then(function(res){
        if (isAlign) {
          if (res.status === 200 && (!res.body || res.body.ok !== false)) {
            toast("Đã căn chỉnh 9router về phiên bản tương thích");
            setTimeout(function(){ window.location.reload(); }, 1000);
          } else {
            toast((res.body && (res.body.error || res.body.message)) || ("Lỗi " + res.status), "bad");
            if (b) { b.classList.remove("is-loading"); b.removeAttribute("aria-busy"); }
          }
          return;
        }
        if (res.status === 202) {
          stopPoll();
          poll();
          pollTimer = setInterval(poll, POLL_MS);
        } else {
          toast((res.body && res.body.error) || ("Lỗi " + res.status), "bad");
          setStackButtonsDisabled(false);
          if (b) { b.classList.remove("is-loading"); b.removeAttribute("aria-busy"); }
        }
      })
      .catch(function(){
        toast("Không gọi được dashboard — thử lại", "bad");
        if (!isAlign) setStackButtonsDisabled(false);
        if (b) { b.classList.remove("is-loading"); b.removeAttribute("aria-busy"); }
      });
  }, true);

  // Toggle chống spam refresh token nền của 9router (patch P55 đọc flag file).
  document.addEventListener("change", function(e){
    if (!e.target || e.target.id !== "bg-refresh-toggle") return;
    var el = e.target;
    el.disabled = true;
    el.setAttribute('aria-busy', 'true');
    fetch("/settings/bg-refresh", {
      method: "POST", credentials: "same-origin",
      headers: {"Content-Type": "application/x-www-form-urlencoded"},
      body: "enabled=" + (el.checked ? "1" : "0")
    }).then(function(r){ return r.json(); })
      .then(function(j){
        if (j.ok) {
          toast(j.enabled ? "Đã bật làm mới token nền" : "Đã tắt làm mới token nền");
          el.removeAttribute('aria-busy');
          if (window.__9rRefreshCards) window.__9rRefreshCards();
        } else {
          el.checked = !el.checked;
          toast(j.error || "Lỗi lưu cài đặt", "bad");
        }
      })
      .catch(function(){
        el.checked = !el.checked;
        toast("Lỗi mạng khi lưu cài đặt", "bad");
      })
      .finally(function(){ el.disabled = false; el.removeAttribute('aria-busy'); });
  });
})();
