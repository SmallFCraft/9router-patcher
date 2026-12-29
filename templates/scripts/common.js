(function(){
  "use strict";
  function $(s,c){return (c||document).querySelector(s)}
  function $$(s,c){return Array.prototype.slice.call((c||document).querySelectorAll(s))}

  function toast(msg,kind){
    var box=$("#toasts"); if(!box) return;
    var t=document.createElement("div");
    t.className="toast"+(kind?" "+kind:"");
    t.textContent=msg;
    box.appendChild(t);
    setTimeout(function(){t.classList.add("out"); setTimeout(function(){t.remove()},220)},3200);
  }

  var tt=$("#theme-toggle");
  if(tt) tt.addEventListener("click",function(){
    var next=document.documentElement.dataset.theme==="dark"?"light":"dark";
    document.documentElement.dataset.theme=next;
    try{localStorage.setItem("9r.theme",next)}catch(e){}
  });

  var ex=$("#app-exit"), restart=$("#app-restart"), status=$("#patcher-status"),
      notice=$("#restart-patcher-notice"), controls=$(".patcher-controls"),
      instance=controls.getAttribute("data-instance"), lifecycle="running", actionAt=0,
      restartSupported=false, operation=null, polling=false;
  function paintStatus(text, kind){
    status.hidden = text === "Đang chạy";
    if(!status.hidden && status.textContent!=="Patcher: "+text) status.textContent="Patcher: "+text;
    status.className="badge "+kind;
    var busy=lifecycle!=="running"||!!operation;
    ex.disabled=busy;
    restart.disabled=busy||!restartSupported;
  }
  function showRestartNotice(s){
    var pending=!!s.applied_version && s.applied_version!=="{{ app_version }}";
    notice.hidden=!pending;
    if(pending) notice.textContent="Cần khởi động lại · v"+s.applied_version;
    restart.classList.toggle("restart-pending",pending);
    var badge=$("#self-update-badge");
    if(badge&&pending){
      badge.className="badge warn";
      badge.textContent="Đã tải v"+s.applied_version+" — cần khởi động lại";
    }
  }
  window.showRestartNotice=showRestartNotice;
  async function requestAction(url){
    var r=await fetch(url,{method:"POST",credentials:"same-origin",
      headers:{"Content-Type":"application/x-www-form-urlencoded"},body:"trigger=1"});
    var j=await r.json();
    if(!r.ok||!j.ok) throw new Error(j.error||"HTTP "+r.status);
    return j;
  }
  function restartPatcher(){
    if(lifecycle!=="running"||restart.disabled) return;
    if(!confirm("Khởi động lại patcher để áp dụng bản exe trên đĩa?")) return;
    lifecycle="restarting"; actionAt=Date.now();
    paintStatus("Đang khởi động lại…","warn");
    requestAction("/update/self/restart").then(function(){
      if(suModal) suModal.close();
      toast("Đang khởi động lại patcher. Tab này sẽ tự kết nối lại.");
    }).catch(function(e){
      lifecycle="running"; paintStatus("Đang chạy","ok");
      toast("Không khởi động lại được: "+e.message,"bad");
    });
  }
  restart.addEventListener("click",restartPatcher);
  ex.addEventListener("click",function(){
    if(lifecycle!=="running"||!confirm("Thoát patcher? Mở lại ứng dụng để sử dụng dashboard.")) return;
    lifecycle="stopping"; actionAt=Date.now(); paintStatus("Đang tắt…","warn");
    requestAction("/shutdown").then(function(){
      lifecycle="stop-accepted";
      toast("Đã nhận lệnh tắt patcher. Mở exe để bật lại.");
    }).catch(function(e){
      lifecycle="running"; paintStatus("Đang chạy","ok");
      toast("Không thoát được: "+e.message,"bad");
    });
  });

  document.addEventListener("click",function(e){
    var b=e.target.closest("[data-copy]"); if(!b) return;
    var v=b.getAttribute("data-copy");
    function ok(){toast("Đã sao chép")}
    function fallback(){
      var ta=document.createElement("textarea");
      ta.value=v; ta.style.position="fixed"; ta.style.opacity="0";
      document.body.appendChild(ta); ta.select();
      try{document.execCommand("copy"); ok()}catch(x){toast("Không thể sao chép","bad")}
      ta.remove();
    }
    if(navigator.clipboard&&navigator.clipboard.writeText)
      navigator.clipboard.writeText(v).then(ok,fallback);
    else fallback();
  });

  document.addEventListener("submit",function(e){
    if(e._9rHandled) return;   // form Tắt/Bật: index.html đã tự confirm + gửi fetch nền
    var s=e.submitter;
    if(s&&s.hasAttribute&&s.hasAttribute("data-confirm")&&!window.confirm(s.getAttribute("data-confirm")))
      e.preventDefault();
  });

  function rel(sec){
    if(isNaN(sec)) return "";
    if(sec<15) return "vừa xong";
    if(sec<3600) return Math.max(1,Math.round(sec/60))+" phút trước";
    if(sec<86400) return Math.round(sec/3600)+" giờ trước";
    return new Date(Date.now()-sec*1000).toLocaleString();
  }
  function renderTimes(){
    $$("[data-epoch]").forEach(function(el){
      var t=parseFloat(el.getAttribute("data-epoch"));
      if(!isNaN(t)) el.textContent=rel(Date.now()/1000-t);
    });
  }
  renderTimes();
  setInterval(() => { if (!document.hidden) renderTimes(); },30000);

  const refreshButton = $('#scan');
  if (refreshButton) refreshButton.onclick = () => autoRefresh(true);
  // A completed job invalidates even a scan that is already in flight.
  let refreshPending = false;
  function resumeRefresh() {
    if (refreshPending) autoRefresh();
  }
  document.addEventListener('9r:updated', () => {
    refreshPending = true;
    resumeRefresh();
  });
  document.addEventListener('9r:page', resumeRefresh);
  document.addEventListener('focusout', () => {
    if (refreshPending) setTimeout(resumeRefresh, 0);
  });
  document.addEventListener('close', resumeRefresh, true);

  // Only replace a snapshot after successful rendering. Keep the WebGL context alive.
  function replaceSnapshot(cur, fresh) {
    const device = cur.querySelector('.device-field');
    const next = document.importNode(fresh, true);
    const open = new Set($$('details[open][data-key]', cur).map(el => el.dataset.key));
    $$('details[data-key]', next).forEach(el => { el.open = open.has(el.dataset.key); });
    const draft = cur.querySelector('#model-guard-form[data-dirty]');
    if (draft) next.querySelector('#model-guard-form')?.replaceWith(draft);
    // Fingerprint owns this list even when only the Guard panel changes.
    const blocked = cur.querySelector('#guard-blocked');
    if (blocked) next.querySelector('#guard-blocked').replaceWith(blocked);
    // The renderer, its pose and pointer listeners live with the device field.
    if (device) next.querySelector('.device-field')?.replaceWith(device);
    next.hidden = cur.hidden;
    cur.replaceWith(next);
  }
  function applyPanels(doc) {
    const main = $('main', doc);
    const epoch = main?.dataset.scanEpoch || $('#summary', doc)?.dataset.scanEpoch;
    if (!epoch) throw Error('Missing dashboard');
    const changed = $$('main > [data-page][data-rev]', doc);
    if ($('#home', doc)) {
      $$('main > .banner, #home-align-target-form').forEach(el => el.remove());
      $('#home').before(...$$('main > .banner, #home-align-target-form', doc));
    }
    for (const panel of changed) replaceSnapshot(document.getElementById(panel.id), panel);
    $('#summary').dataset.scanEpoch = $('#scanStamp time').dataset.epoch = epoch;
    if (main.dataset.scanSeconds && $('#scan-seconds')) $('#scan-seconds').textContent = main.dataset.scanSeconds;
    renderTimes();
    if (changed.some(panel => panel.id === 'patches')) window.__9rPatchRehydrate();
    if (changed.length) document.dispatchEvent(new Event('dashboard:refresh'));
  }
  const AUTO_MS = 15000;
  let autoTimer, refreshed = performance.now();
  function syncAuto(){
    var ar=$("#autorefresh"); if(!ar) return;
    var want=null; try{want=localStorage.getItem("9r.autorefresh")}catch(e){}
    ar.checked=want==="1";
  }
  document.addEventListener("change",function(e){
    if(e.target&&e.target.id==="autorefresh"){
      try{localStorage.setItem("9r.autorefresh",e.target.checked?"1":"0")}catch(x){}
      scheduleAuto();
    }
  });
  function scheduleAuto(){
    clearTimeout(autoTimer);
    if (!document.hidden && $("#autorefresh")?.checked) {
      autoTimer = setTimeout(() => {
        refreshed = performance.now();
        scheduleAuto();
        autoRefresh();
      }, Math.max(0, AUTO_MS - (performance.now() - refreshed)));
    }
  }
  async function autoRefresh(manual = false) {
    if (!refreshButton || refreshButton.disabled || document.hidden) return;
    const afterUpdate = refreshPending;
    if (manual) document.dispatchEvent(new Event('dashboard:manual-refresh'));
    if (document.documentElement.dataset.page === 'logs' && !afterUpdate) return;
    // Logs and the update console are never swapped by applyPanels.
    const busy = () => (!afterUpdate && document.documentElement.dataset.page === 'update') ||
      $('main > [data-rev] :is([aria-busy=true], dialog[open], #fingerprint-card:focus-within, #model-guard-form:focus-within, input:focus, textarea:focus, select:focus)');
    if (busy()) {
      if (manual) toast('Đang xử lý thao tác khác. Vui lòng thử lại sau.');
      return;
    }
    refreshPending = false;
    refreshButton.disabled = true;
    try {
      const headers = {'X-Dashboard-Panels': $$('main > [data-rev]').map(el => el.dataset.rev).join(',')};
      if (manual) headers['X-Dashboard-Refresh'] = 'manual';
      const response = await fetch('/', {credentials:'same-origin', cache:'no-store', headers});
      if (!response.ok) throw Error(response.status);
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      if (refreshPending) return;
      if (busy()) {
        refreshPending = afterUpdate;
        return;
      }
      applyPanels(doc);
      refreshed = performance.now();
      scheduleAuto();
      if (manual) toast('Đã làm mới dữ liệu');
    } catch {
      if (manual || afterUpdate) toast('Không thể làm mới. Kiểm tra kết nối với Patch Manager.', 'bad');
    } finally {
      refreshButton.disabled = false;
      resumeRefresh();
    }
  }
  document.addEventListener("visibilitychange",function(){
    scheduleAuto();
    if(!document.hidden){
      renderTimes();
      resumeRefresh();
    }
  });

  syncAuto();
  scheduleAuto();

  // self-update popup: every page polls /api/self-update/status, shows modal
  // in two global states (dismiss remembered per-version in sessionStorage):
  //   ready                          -> restart exe into the new version
  //   has_update + remote_version     -> server has a newer build, open /update
  var suModal=$("#self-update-modal"), suTitle=$("#self-update-modal-title"),
      suDesc=$("#self-update-modal-desc"), suVer=$("#self-update-modal-ver"),
      suRestart=$("#btn-self-update-restart"), suOpen=$("#btn-self-update-open"),
      suDismiss=$("#btn-self-update-dismiss"), suMode="";
  function suShow(mode, ver){
    suMode=mode;
    if(suTitle) suTitle.textContent = mode === "ready"
      ? "Đã tải bản cập nhật" : "Có phiên bản mới";
    if(suVer) suVer.textContent = "v" + ver;
    // Rebuild desc every time: the modal is shared, a previous mode's wording
    // must not leak into the next show. suVer node is re-attached after clearing.
    if(suDesc){
      suDesc.innerHTML = "";
      suDesc.appendChild(document.createTextNode(mode === "ready" ? "Bản mới " : "Server đã có phiên bản "));
      suDesc.appendChild(suVer);
      suDesc.appendChild(document.createTextNode(mode === "ready"
        ? " đã tải xong, sẵn sàng áp dụng." : ". Mở trang cập nhật để áp dụng."));
    }
    if(suRestart){
      suRestart.style.display = mode === "ready" ? "" : "none";
      suRestart.disabled = false;
      suRestart.textContent = "Khởi động lại ngay";
    }
    if(suOpen) suOpen.style.display = mode === "ready" ? "none" : "";
    suModal.showModal();
    suDismiss.focus();
  }
  let nextStatus = 0, statusTimer;
  function scheduleStatus(){
    clearTimeout(statusTimer);
    if (!document.hidden && !polling) statusTimer = setTimeout(suCheck, Math.max(0, nextStatus - performance.now()));
  }
  async function suCheck(){
    if(document.hidden||polling) return;
    polling=true;
    try{
      var r=await fetch("/api/self-update/status",{credentials:"same-origin",cache:"no-store",signal:AbortSignal.timeout(3000)});
      if(!r.ok) throw new Error("HTTP "+r.status);
      var s=await r.json();
      if(!s.ok||!s.instance) throw new Error("Phản hồi trạng thái không hợp lệ");
      if(s.instance!==instance){location.reload();return}
      restartSupported=s.restart_supported;
      operation=s.operation;
      restart.title=restartSupported?"Khởi động lại patcher":"Chỉ bản exe hỗ trợ khởi động lại";
      showRestartNotice(s);
      if(lifecycle==="restarting"||lifecycle==="stopping"||lifecycle==="stop-accepted"){
        if(Date.now()-actionAt<90000) return;
        lifecycle="offline";
        toast("Không nhận được xác nhận từ patcher. Tải lại trang để kiểm tra trạng thái.","bad");
        return;
      }
      lifecycle="running"; paintStatus("Đang chạy","ok");
      if(window.__9rManualUpdate||$('dialog[open]')) return;
      var dismissed=null; try{dismissed=sessionStorage.getItem("_9r_dismissed_update")}catch(e){}
      if(s.applied_version){
        if(dismissed!=="ready:"+s.applied_version) suShow("ready",s.applied_version);
        return;
      }
      if(s.has_update && s.remote_version && dismissed!=="has_update:"+s.remote_version)
        suShow("has_update",s.remote_version);
    }catch(e){
      if(lifecycle==="stop-accepted"||lifecycle==="stopped"){
        lifecycle="stopped";paintStatus("Đã tắt","bad");
      }else if(lifecycle==="restarting"&&Date.now()-actionAt<90000){
        paintStatus("Đang khởi động lại…","warn");
      }else{
        lifecycle="offline";paintStatus("Mất kết nối","bad");
      }
    }finally{
      polling=false;
      nextStatus = performance.now() + 3000;
      scheduleStatus();
    }
  }
  suCheck();
  document.addEventListener("visibilitychange", scheduleStatus);
  if(suDismiss) suDismiss.addEventListener("click", () => suModal.close());
  suModal.addEventListener('close',function(){
    try{sessionStorage.setItem("_9r_dismissed_update",suMode+":"+suVer.textContent.replace(/^v/,""))}catch(e){}
  });
  if(suRestart) suRestart.addEventListener("click",restartPatcher);

  window.toast=toast;
})();
