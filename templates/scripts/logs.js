/* Logs page: tabs / search+highlight / level filter / line numbers / wrap / download.
   Handlers are delegated on `document` and re-query the DOM at call time, so the
   page keeps working if anything ever swaps <main> innerHTML (same trap that
   killed the patch-list controls on the dashboard). */
(function(){
  "use strict";
  var TABS = ["doctor", "update", "app", "router", "headroom"];
  var K_TAB = "9r_logs_tab", K_NUM = "9r_logs_num", K_WRAP = "9r_logs_wrap";

  function q(id){ return document.getElementById(id); }
  function lsGet(k){ try { return localStorage.getItem(k); } catch(e){ return null; } }
  function lsSet(k, v){ try { localStorage.setItem(k, v); } catch(e){} }
  function pane(name){ return q("pane-" + name); }
  function scrollBox(){ var p = pane(current); return p ? p.querySelector("[data-logscroll]") : null; }

  var current = "doctor";
  var level = "all";
  var query = "";
  var matches = [];      // elements currently matching the query (navigation order)
  var matchIdx = -1;
  var highlighted = [];  // elements whose <mark> we must undo on the next pass
  var INDEX = {};        // pane name -> [{el, text}] built once per render
  var debounce = null;
  const slot = q("logs");

  // ---- index: lowercase haystack per element, so filtering never re-reads layout ----
  function buildIndex(){
    INDEX = {};
    TABS.forEach(function(name){
      var p = pane(name);
      if (!p) return;
      var sel = (name === "update") ? ".history-run" : ".logline";
      INDEX[name] = Array.prototype.slice.call(p.querySelectorAll(sel)).map(function(el){
        var raw = (name === "update") ? (el.textContent || "") : (el.getAttribute("data-text") || "");
        return { el: el, text: raw.toLowerCase() };
      });
    });
  }

  function lineKind(el){
    if (el.classList.contains("log-err")) return "err";
    if (el.classList.contains("log-warn")) return "warn";
    return "";
  }

  function resetHighlights(){
    highlighted.forEach(function(el){ el.textContent = el.getAttribute("data-text") || ""; });
    highlighted = [];
  }

  // textContent-only DOM build: log content is never parsed as HTML
  function paintHighlight(el, term){
    var text = el.getAttribute("data-text") || "";
    var lower = text.toLowerCase();
    var i = 0, idx, frag = document.createDocumentFragment();
    while ((idx = lower.indexOf(term, i)) !== -1){
      if (idx > i) frag.appendChild(document.createTextNode(text.slice(i, idx)));
      var m = document.createElement("mark");
      m.className = "lhit";
      m.textContent = text.slice(idx, idx + term.length);
      frag.appendChild(m);
      i = idx + term.length;
    }
    if (i < text.length) frag.appendChild(document.createTextNode(text.slice(i)));
    el.textContent = "";
    el.appendChild(frag);
    highlighted.push(el);
  }

  // ---- filter + highlight for the active pane ----
  function applyFilter(){
    var p = pane(current);
    if (!p) return;
    // NOTE: never name a local `q` here — it shadows the q(id) DOM helper.
    var needle = query.trim().toLowerCase();
    var items = INDEX[current] || [];
    var shown = 0;

    resetHighlights();
    matches = [];
    matchIdx = -1;

    items.forEach(function(rec){
      var okLevel = (current === "update") || level === "all" || lineKind(rec.el) === level;
      var hit = !needle || rec.text.indexOf(needle) !== -1;
      var show = okLevel && hit;
      rec.el.style.display = show ? "" : "none";
      rec.el.classList.remove("lcur");
      if (show) shown++;
      if (needle && show) matches.push(rec.el);
    });

    if (needle && current !== "update"){
      matches.forEach(function(el){ paintHighlight(el, needle); });
    }

    var count = q("log-search-count");
    if (count){
      var unit = current === "update" ? " lần chạy" : " dòng";
      count.textContent = shown + "/" + items.length + unit;
      q("log-empty").hidden = !items.length || shown > 0;
    }
    paintTabCounts(needle);
    paintNav();
  }

  // per-tab hit counts while searching -> shows which tab actually holds the hit
  function paintTabCounts(needle){
    TABS.forEach(function(name){
      var tab = document.querySelector('.tab[data-tab="' + name + '"]');
      var badge = tab ? tab.querySelector(".tcount") : null;
      if (!badge) return;
      if (!needle){ badge.hidden = true; badge.textContent = ""; return; }
      var recs = INDEX[name] || [];
      var n = 0;
      for (var i = 0; i < recs.length; i++){
        // same level gate as applyFilter, else the badge promises hits the pane won't show
        if (name !== "update" && level !== "all" && lineKind(recs[i].el) !== level) continue;
        if (recs[i].text.indexOf(needle) !== -1) n++;
      }
      badge.hidden = false;
      badge.textContent = String(n);
    });
  }

  function paintNav(){
    var prev = q("log-prev"), next = q("log-next");
    var usable = matches.length > 0;
    if (prev) prev.disabled = !usable;
    if (next) next.disabled = !usable;
  }

  function goMatch(step){
    if (!matches.length) return;
    if (matchIdx >= 0 && matches[matchIdx]) matches[matchIdx].classList.remove("lcur");
    if (matchIdx === -1 && step < 0) matchIdx = 0;
    matchIdx = (matchIdx + step + matches.length) % matches.length;
    var el = matches[matchIdx];
    el.classList.add("lcur");
    el.scrollIntoView({ block: "center", behavior: "smooth" });
    var count = q("log-search-count");
    if (count) count.textContent = (matchIdx + 1) + "/" + matches.length + " khớp";
  }

  // ---- tabs ----
  function show(name){
    if (TABS.indexOf(name) === -1) name = "doctor";
    current = name;
    // the header clear button always targets the tab in view
    var sc = q("log-clear-scope"), cb = q("btn-clear-scope");
    if (sc) sc.value = name;
    if (cb) cb.setAttribute("data-confirm",
      "Xóa nhật ký trong thẻ này? Thao tác này không thể hoàn tác.");
    TABS.forEach(function(k){
      var p = pane(k);
      if (!p) return;
      var on = (k === name);
      p.hidden = !on;
      var source = {doctor: "boot", update: "history"}[k] || k;
      q("btn-copy-" + source).hidden = !on;
      p.classList.toggle("active", on);
    });
    Array.prototype.slice.call(document.querySelectorAll(".logtabs .tab")).forEach(function(t){
      var on = (t.getAttribute("data-tab") === name);
      t.tabIndex = on ? 0 : -1;
      t.classList.toggle("active", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
    });
    // level chips are line-oriented; the update tab filters whole runs instead
    var lv = q("log-levels");
    if (lv){
      lv.querySelectorAll(".fchip").forEach(function(c){
        c.disabled = (name === "update");
        c.title = (name === "update") ? "Dùng ô tìm kiếm để lọc các lần cập nhật" : "";
      });
    }
    lsSet(K_TAB, name);
    applyFilter();
    var box = scrollBox();
    if (box) box.scrollTop = 0;
  }

  // ---- prefs: line numbers / wrap ----
  function setNum(on){
    document.querySelectorAll(".logs-panel .codewrap").forEach(function(w){
      w.classList.toggle("shownum", on);
    });
    var b = q("log-num");
    if (b) b.setAttribute("aria-pressed", on ? "true" : "false");
    lsSet(K_NUM, on ? "1" : "0");
  }
  function setWrap(on){
    document.querySelectorAll(".logs-panel .codewrap").forEach(function(w){
      w.classList.toggle("nw", !on);
    });
    var b = q("log-wrap");
    if (b) b.setAttribute("aria-pressed", on ? "true" : "false");
    lsSet(K_WRAP, on ? "1" : "0");
  }

  // ---- copy payloads: built from data-text so a filtered view never truncates a copy ----
  function textOf(preId){
    var pre = q(preId);
    if (!pre) return "";
    var lines = pre.querySelectorAll(".logline");
    if (lines.length){
      return Array.prototype.map.call(lines, function(l){
        return l.getAttribute("data-text") || "";
      }).join("\n");
    }
    return pre.innerText || pre.textContent || "";
  }

  // Payload is resolved at click time, not baked into the attribute at load: a 10 MB log
  // tree kept as data-copy strings lived in the DOM for the whole session.
  function wire(btnId, srcId){
    var btn = q(btnId);
    if (btn) btn.setAttribute("data-copy-src", srcId);
  }

  function wireAll(){
    wire("btn-copy-boot", "boot-log-pre");
    wire("btn-copy-app", "app-log-pre");
    wire("btn-copy-router", "router-log-pre");
    wire("btn-copy-headroom", "headroom-log-pre");
    wire("btn-copy-history", "history-container");
    wire("btn-copy-all", "all-logs-export");
  }

  // Capture phase: materialise data-copy before base.html's bubble-phase copy handler reads it.
  document.addEventListener("click", function(e){
    var b = e.target && e.target.closest ? e.target.closest("[data-copy-src]") : null;
    if (!b) return;
    var srcId = b.getAttribute("data-copy-src");
    var src = q(srcId);
    b.setAttribute("data-copy", srcId.indexOf("-log-pre") !== -1
      ? textOf(srcId)
      : (src ? (src.innerText || src.textContent || "") : ""));
  }, true);

  function download(){
    var srcId = { doctor: "boot-log-pre", app: "app-log-pre", router: "router-log-pre", headroom: "headroom-log-pre" }[current];
    var text;
    if (srcId) text = textOf(srcId);
    else {
      var box = q("history-container");
      text = box ? (box.innerText || box.textContent || "") : "";
    }
    var stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
    var blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "9router-" + current + "-" + stamp + ".txt";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function(){ URL.revokeObjectURL(a.href); }, 60000);
    if (window.toast) window.toast("Đã tải " + current + ".txt");
  }

  // ---- restore persisted view ----
  function requestedTab(){
    if (slot?.hidden) return null;
    const name = slot ? location.hash.split("/")[1] : location.hash.slice(1);
    return TABS.includes(name) ? name : null;
  }
  function paintLevel(){
    q("log-levels").querySelectorAll("[data-level]").forEach(chip => {
      const on = chip.dataset.level === level;
      chip.classList.toggle("on", on);
      chip.setAttribute("aria-pressed", String(on));
    });
  }
  function rehydrate(){
    clearTimeout(debounce);
    buildIndex();
    setNum(lsGet(K_NUM) === "1");
    setWrap(lsGet(K_WRAP) !== "0");
    q("log-search").value = query;
    paintLevel();
    show(requestedTab() || lsGet(K_TAB) || current);
    wireAll();
  }

  if (!slot) {
    rehydrate();
    window.addEventListener("hashchange", () => show(requestedTab()));
  } else {
    let expires = 0;
    async function loadLogs(){
      if (slot.hidden || slot.hasAttribute("aria-busy")) return;
      slot.setAttribute("aria-busy", "true");
      if (!q("log-search")) slot.textContent = "Đang tải nhật ký…";
      try {
        const response = await fetch("/logs", {cache:"no-store"});
        if (!response.ok) throw Error();
        const doc = new DOMParser().parseFromString(await response.text(), "text/html");
        const panel = doc.querySelector(".logs-panel"), dump = doc.getElementById("all-logs-export");
        if (!panel?.querySelector("#log-search") || !dump) throw Error();
        slot.replaceChildren(panel, dump);
        rehydrate();
        expires = performance.now() + 15000;
      } catch {
        const message = "Không tải được nhật ký. Chọn Làm mới để thử lại.";
        if (!q("log-search")) slot.textContent = message;
        else window.toast(message, "bad");
      } finally {
        slot.removeAttribute("aria-busy");
      }
    }
    document.addEventListener("9r:page", event => {
      if (event.detail.page !== "logs") return;
      const tab = requestedTab();
      if (tab && tab !== current && pane(tab)) show(tab);
      if (performance.now() >= expires) loadLogs();
    });
    document.addEventListener("dashboard:manual-refresh", loadLogs);
  }

  // ================= delegated handlers =================
  document.addEventListener("click", function(e){
    var t = e.target;
    if (!t || !t.closest) return;

    var tab = t.closest(".logtabs .tab[data-tab]");
    if (tab){
      var name = tab.getAttribute("data-tab");
      show(name);
      history.replaceState(null, "", (slot ? "#logs/" : "#") + name);
      return;
    }

    var chip = t.closest("#log-levels .fchip[data-level]");
    if (chip){
      level = chip.getAttribute("data-level") || "all";
      paintLevel();
      applyFilter();
      return;
    }

    if (t.closest("#log-prev")){ goMatch(-1); return; }
    if (t.closest("#log-next")){ goMatch(1); return; }
    if (t.closest("#log-clear")){
      var inp = q("log-search");
      if (inp){ inp.value = ""; inp.focus(); }
      query = "";
      applyFilter();
      return;
    }
    if (t.closest("#log-num")){ setNum(q("log-num").getAttribute("aria-pressed") !== "true"); return; }
    if (t.closest("#log-wrap")){ setWrap(q("log-wrap").getAttribute("aria-pressed") !== "true"); return; }
    if (t.closest("#log-bottom")){
      var box = scrollBox();
      if (box) box.scrollTop = box.scrollHeight;
      return;
    }
    if (t.closest("#log-download")){ download(); return; }
  });

  document.addEventListener("input", function(e){
    if (!e.target || e.target.id !== "log-search") return;
    query = e.target.value;
    if (debounce) clearTimeout(debounce);
    debounce = setTimeout(applyFilter, 120);
  });

  document.addEventListener("keydown", function(e){
    var inp = q("log-search");
    if (!inp || slot?.hidden || e.ctrlKey || e.altKey || e.metaKey || document.querySelector("dialog[open]")) return;
    var tab = e.target.closest(".logtabs [role=tab]");
    if (tab && ["ArrowRight", "ArrowLeft", "Home", "End"].includes(e.key)) {
      e.preventDefault();
      var next = (TABS.indexOf(current) + (e.key === "ArrowRight" ? 1 : -1) + TABS.length) % TABS.length;
      if (e.key === "Home") next = 0;
      if (e.key === "End") next = TABS.length - 1;
      var target = q("tab-" + TABS[next]);
      target.focus();
      target.click();
      return;
    }
    var tag = (document.activeElement || {}).tagName;
    if (e.key === "/" && document.activeElement !== inp &&
        tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT"){
      e.preventDefault();
      inp.focus();
      inp.select();
      return;
    }
    if (e.key === "Escape" && document.activeElement === inp){
      inp.value = "";
      query = "";
      applyFilter();
      inp.blur();
      return;
    }
    if (e.key === "Enter" && document.activeElement === inp){
      e.preventDefault();
      goMatch(e.shiftKey ? -1 : 1);
    }
  });

  // POST /logs/clear redirects back with ?cleared=N&freed=B -> report it, then clean the URL
  // so a later F5 does not re-toast.
  // base.html's script sets window.toast at the end of the <body>, so poll until defined.
  (function reportCleared(){
    if (slot) return;
    var m = /[?&]cleared=(\d+)(?:&freed=(\d+))?/.exec(location.search);
    if (!m) return;
    var n = parseInt(m[1], 10);
    var bytes = m[2] ? parseInt(m[2], 10) : 0;
    try { history.replaceState(null, "", location.pathname + location.hash); } catch(x){}
    if (n <= 0) return;
    var mb = bytes / (1024 * 1024);
    var text = "Đã xóa " + n + " file log — giải phóng " +
      (mb >= 0.1 ? mb.toFixed(1) + " MB" : Math.max(1, Math.round(bytes / 1024)) + " KB");
    function fire(){
      if (typeof window.toast === "function") { window.toast(text); return; }
      setTimeout(fire, 50);
    }
    fire();
  })();
})();
