(function(){
  "use strict";
  const slot = document.getElementById('update');
  if (!slot) {
    mountUpdate(document.querySelector('.update-page'));
    return;
  }

  const placeholder = slot.firstElementChild;
  const message = slot.querySelector('[role=status]');
  const retry = slot.querySelector('[data-retry]');
  let loading = false;
  async function loadUpdate(refresh = false) {
    if (loading || (!refresh && slot.querySelector('.update-page'))) return;
    loading = true;
    retry.hidden = true;
    message.textContent = 'Đang tải thông tin cập nhật…';
    try {
      const response = await fetch('/update', {cache: 'no-store'});
      if (!response.ok) throw new Error();
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      const view = doc.querySelector('.update-page');
      if (!view?.querySelector('#con-copy')) throw new Error();
      // Import only the panel. The shell already runs navigation and status polling.
      const root = document.importNode(view, true);
      slot.replaceChildren(root);
      mountUpdate(root);
    } catch {
      if (refresh) {
        window.toast('Không tải được kết quả. Hãy thử lại.', 'bad');
        return;
      }
      slot.replaceChildren(placeholder);
      message.textContent = 'Không tải được thông tin cập nhật.';
      retry.hidden = false;
    } finally {
      loading = false;
    }
  }
  retry.addEventListener('click', () => loadUpdate());
  document.addEventListener('9r:page', event => {
    if (event.detail.page === 'update') loadUpdate();
  });

  function mountUpdate(root) {
    {% include 'scripts/locks.js' %}

    // Copy toàn bộ một lần chạy: nút gắn data-copy bằng nội dung text của container lúc tải trang.
    root.querySelectorAll(".hist-copy").forEach(function(b){
      var run = b.closest(".history-run");
      if (run) b.setAttribute("data-copy", run.innerText);
    });
    var latest = root.querySelector("#latest-steps");
    var latestBtn = root.querySelector("#latest-copy");
    if (latest && latestBtn) latestBtn.setAttribute("data-copy", latest.innerText);

    // Chọn lần chạy trong lịch sử
    var sel = root.querySelector("#history-select");
    if (sel) sel.addEventListener("change", function(){
      root.querySelectorAll(".history-run").forEach(function(el){
        el.hidden = el.getAttribute("data-idx") !== sel.value;
      });
    });

    // Self-update exe: toggle switch tự động nền + nút kiểm tra thủ công.
    var autoToggle = root.querySelector("#auto-update-toggle");
    if (autoToggle) {
      autoToggle.addEventListener("change", function(){
        fetch("/settings/auto-update", {
          method: "POST", credentials: "same-origin",
          headers: {"Content-Type": "application/x-www-form-urlencoded"},
          body: "enabled=" + (autoToggle.checked ? "1" : "0")
        }).then(function(r){ return r.json(); })
          .then(function(j){
            if (!j.ok) throw new Error();
            window.toast(j.auto_update ? "Đã bật tự động cập nhật nền"
                                       : "Đã tắt tự động cập nhật nền");
          })
          .catch(function(){
            autoToggle.checked = !autoToggle.checked;
            window.toast("Lỗi lưu cài đặt", "bad");
          });
      });
    }

    // Auto-start cùng Windows: dùng thư mục Startup (chỉ hoạt động trên bản exe).
    var autoStartToggle = root.querySelector("#auto-start-toggle");
    if (autoStartToggle) {
      autoStartToggle.addEventListener("change", function(){
        fetch("/settings/auto-start", {
          method: "POST", credentials: "same-origin",
          headers: {"Content-Type": "application/x-www-form-urlencoded"},
          body: "enabled=" + (autoStartToggle.checked ? "1" : "0")
        }).then(function(r){ return r.json(); })
          .then(function(j){
            if (j.ok) {
              window.toast(j.auto_start ? "Đã bật khởi động cùng Windows"
                                        : "Đã tắt khởi động cùng Windows");
            } else {
              autoStartToggle.checked = !autoStartToggle.checked;
              window.toast(j.error || "Lỗi lưu cài đặt khởi động", "bad");
            }
          })
          .catch(function(){
            autoStartToggle.checked = !autoStartToggle.checked;
            window.toast("Lỗi mạng khi lưu cài đặt", "bad");
          });
      });
    }

    var selfBtn = root.querySelector("#self-update-btn");
    if (selfBtn) {
      selfBtn.addEventListener("click", function(){
        window.__9rManualUpdate = true;
        selfBtn.disabled = true; selfBtn.classList.add("is-loading");
        var msg = root.querySelector("#self-update-msg");
        if (msg) msg.textContent = "Đang kiểm tra máy chủ…";
        fetch("/update/self", {
          method: "POST", credentials: "same-origin",
          headers: {"Content-Type": "application/x-www-form-urlencoded"},
          body: "trigger=1"
        }).then(function(r){ return r.json(); })
          .then(function(j){
            selfBtn.disabled = false; selfBtn.classList.remove("is-loading");
            if (!j.ok) {
              window.toast(j.error || "Cập nhật thất bại", "bad");
              if (msg) msg.textContent = j.error || "";
            } else {
              var pending=j.state&&j.state.applied_version&&j.state.applied_version!=="{{ app_version }}";
              if(pending){
                window.showRestartNotice(j.state);
                var ready="Đã tải v"+j.state.applied_version+". Bấm nút khởi động lại patcher ở thanh trên để áp dụng.";
                window.toast(ready);
                if(msg) msg.textContent=ready;
              }else{
                var latest=j.message||"Đã là bản mới nhất";
                window.toast(latest);
                if(msg) msg.textContent=latest;
              }
            }
          }).catch(function(){
            selfBtn.disabled = false; selfBtn.classList.remove("is-loading");
            window.toast("Lỗi mạng khi kiểm tra cập nhật. Hãy thử lại.", "bad");
            if(msg) msg.textContent="Không kết nối được. Hãy thử lại.";
          }).finally(function(){window.__9rManualUpdate=false});
      });
    }

    var form = root.querySelector("#update-form");
    var alignForm = root.querySelector("#align-target-form");
    var panelBox = root.querySelector("#console-panel");
    var con = root.querySelector("#console");
    var statusEl = root.querySelector("#con-status");
    var elapsedEl = root.querySelector("#con-elapsed");
    var reloadBtn = root.querySelector("#con-reload");
    var copyBtn = root.querySelector("#con-copy");
    if (slot) reloadBtn.onclick = async () => {
      const enabled = root.querySelectorAll('button:enabled, input:enabled, select:enabled');
      enabled.forEach(el => { el.disabled = true; });
      try { await loadUpdate(true); }
      finally { enabled.forEach(el => { el.disabled = false; }); }
    };
    var timer = null, t0 = 0;

    function ts(){
      var d = new Date();
      function p(n){ return (n < 10 ? "0" : "") + n }
      return p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
    }
    function addLine(text, cls){
      var row = document.createElement("div");
      row.className = "c-line" + (cls ? " " + cls : "");
      var t = document.createElement("span");
      t.className = "c-t"; t.textContent = ts();
      row.appendChild(t);
      row.appendChild(document.createTextNode(text));
      con.appendChild(row);
      con.scrollTop = con.scrollHeight;
    }
    copyBtn.addEventListener("click", function(){ copyBtn.setAttribute("data-copy", con.innerText); });
    function startClock(){
      t0 = Date.now();
      timer = setInterval(function(){
        elapsedEl.textContent = Math.round((Date.now() - t0) / 1000) + "s";
      }, 500);
    }

    function startUpdateJob(btn, autostop, skipGate, startMsg){
      if (btn.disabled) return;
      reloadBtn.disabled = true;
      var updatingButtons = root.querySelectorAll("#align-target-form button, #update-form button");
      updatingButtons.forEach(function(b){ b.disabled = true; });
      btn.classList.add("is-loading");
      var label = btn.querySelector(".btn-label");
      var original = label ? Array.from(label.childNodes) : [];
      if (label) label.textContent = "Đang bắt đầu…";
      function resetBtn(keepDisabled = false){
        reloadBtn.disabled = false;
        updatingButtons.forEach(function(b){ b.disabled = keepDisabled; });
        btn.classList.remove("is-loading");
        if (label) label.replaceChildren(...original);
      }

      fetch("/update/start", {
        method: "POST",
        credentials: "same-origin",
        headers: {"Content-Type": "application/x-www-form-urlencoded"},
        body: "autostop=" + autostop + "&skip_gate=" + skipGate
      }).then(function(r){
        return r.json().then(function(j){ return {status: r.status, j: j}; });
      }).then(function(res){
        if (!res.j || res.j.ok !== true) {
          window.toast(res.j && res.j.error || "Không thể bắt đầu cập nhật", "bad");
          resetBtn();
          return;
        }
        panelBox.hidden = false;
        con.textContent = "";
        reloadBtn.hidden = true;
        if (copyBtn) copyBtn.hidden = false;
        statusEl.textContent = "đang chạy"; statusEl.className = "badge warn";
        startClock();
        addLine(startMsg, "c-step");
        panelBox.scrollIntoView({behavior: "smooth", block: "nearest"});

        var es = new EventSource("/update/stream");
        es.onmessage = function(m){
          var ev;
          try { ev = JSON.parse(m.data); } catch (x) { return; }
          if (ev.type === "step-start") {
            addLine("── " + ev.title, "c-step");
            if (ev.hint) addLine("   (" + ev.hint + ")", "c-hint");
          } else if (ev.type === "line") {
            addLine(ev.text);
          } else if (ev.type === "step-end") {
            addLine(ev.ok ? "✔ hoàn thành: " + ev.title : "✘ FAIL: " + ev.title,
                    ev.ok ? "c-ok" : "c-fail");
          } else if (ev.type === "done") {
            es.close();
            clearInterval(timer);
            if (ev.ok) {
              statusEl.textContent = "thành công"; statusEl.className = "badge ok";
              addLine("✔ HOÀN TẤT sau " + Math.round((Date.now() - t0) / 1000) + "s", "c-ok");
              if (slot) {
                // The old version and install buttons stay read-only until results are loaded.
                resetBtn(true);
                reloadBtn.hidden = false;
                window.toast('Đã cập nhật 9router. Chọn Nạp kết quả để xem chi tiết.');
              } else {
                setTimeout(function(){ location.reload(); }, 1500);
              }
            } else {
              statusEl.textContent = "thất bại"; statusEl.className = "badge bad";
              addLine("✘ Cập nhật thất bại. Xem chi tiết ở trên.", "c-fail");
              reloadBtn.hidden = false;
              resetBtn();
            }
            // A failed update can still have changed the installed version.
            if (slot) document.dispatchEvent(new Event('9r:updated'));
          }
        };
        es.onerror = function(){
          if (statusEl.textContent === "đang chạy") {
            statusEl.textContent = "mất kết nối"; statusEl.className = "badge warn";
            addLine("Mất kết nối — tải lại trang để xem trạng thái.", "c-hint");
          }
        };
      }).catch(function(){
        window.toast("Không thể kết nối để cập nhật", "bad");
        resetBtn();
      });
    }

    if (alignForm) {
      alignForm.addEventListener("submit", function(e){
        var btn = e.submitter || alignForm.querySelector("button[type='submit']");
        e._9rHandled = true;
        if (btn && btn.hasAttribute("data-confirm") && !window.confirm(btn.getAttribute("data-confirm"))) {
          e.preventDefault();
          return;
        }
        e.preventDefault();
        // Cài bản chuẩn: /update/start với skip_gate=0 mặc định ghim npm về engine.target_version()
        // — đúng việc align-target làm, nhưng chạy nền + SSE nên console hiện tiến trình thật.
        startUpdateJob(btn, "1", "0",
                       "Bắt đầu cài đặt phiên bản tương thích (ghim bản chuẩn, tự khởi động lại tiến trình).");
      }, true);
    }

    if (form) {
      form.addEventListener("submit", function(e){
        e.preventDefault();
        var btn = form.querySelector("button[type='submit']");
        var autostop = form.querySelector("input[name='autostop']").checked ? "1" : "0";
        var skipGate = form.querySelector("input[name='skip_gate']");
        var skip = skipGate && skipGate.checked ? "1" : "0";
        startUpdateJob(btn, autostop, skip,
                       "Đã bắt đầu cập nhật (autostop=" + autostop + (skip === "1" ? ", skip_gate=1" : "") + ").");
      });
    }
  }
})();
