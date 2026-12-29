/* Listeners stay on document so filters survive replacement of the dashboard snapshot. */
(function initPatchControls(){
  "use strict";
  function q(id){ return document.getElementById(id); }
  function lsGet(k){ try { return localStorage.getItem(k); } catch(e){ return null; } }
  function lsSet(k, v){ try { localStorage.setItem(k, v); } catch(e){} }
  function all(sel){ return Array.prototype.slice.call(document.querySelectorAll(sel)); }
  function cards(){ return all(".gcard"); }

  var K_VIEW = "9r_patch_view", K_FOLDED = "9r_patch_folded";
  // view model lives here, never in the (replaceable) DOM nodes
  var currentState = "all";
  var currentQuery = "";

  function setView(mode){
    var grid = document.querySelector(".ggrid");
    if (grid) grid.classList.toggle("view-compact", mode === "compact");
    all(".fview .seg").forEach(function(b){
      b.classList.toggle("on", b.getAttribute("data-view") === mode);
      b.setAttribute('aria-pressed', String(b.classList.contains('on')));
    });
    lsSet(K_VIEW, mode);
  }

  function paintFold(card, isFolded){
    card.classList.toggle("is-folded", isFolded);
    var b = card.querySelector(".gfold");
    if (b) b.setAttribute("aria-expanded", isFolded ? "false" : "true");
  }

  function saveFolded(){
    var out = {};
    cards().forEach(function(c){
      if (c.classList.contains("is-folded")) out[c.getAttribute("data-gname")] = true;
    });
    lsSet(K_FOLDED, JSON.stringify(out));
  }

  function syncFoldAllLabel(){
    var fb = q("fold-all");
    if (!fb) return;
    var anyOpen = cards().some(function(c){ return !c.classList.contains("is-folded"); });
    fb.querySelector('span').textContent = anyOpen ? 'Thu gọn' : 'Mở rộng';
  }

  function applyFilter(){
    all('.fchip[data-state]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.state === currentState)));
    var qy = (currentQuery || "").trim().toLowerCase();
    var shown = 0, list = cards();
    list.forEach(function(card){
      var st = card.getAttribute("data-state") || "";
      var gname = (card.getAttribute("data-gname") || "").toLowerCase();
      var okState = currentState === "all" || st === currentState || (currentState === "pending" && st !== "applied");
      var okText = true;
      if (qy){
        if (gname.indexOf(qy) !== -1) okText = true;
        else {
          var body = card.querySelector(".gbody");
          okText = body ? body.textContent.toLowerCase().indexOf(qy) !== -1 : false;
        }
      }
      var show = okState && okText;
      card.style.display = show ? "" : "none";
      if (show) shown++;
    });
    var emptyMsg = q("patch-empty"), foundMsg = q("filter-found"), clearBtn = q("patch-search-clear");
    if (emptyMsg) emptyMsg.hidden = shown > 0;
    if (foundMsg) foundMsg.textContent = (qy || currentState !== "all") ? shown + "/" + list.length + " nhóm" : "";
    if (clearBtn) clearBtn.hidden = !qy;
    document.dispatchEvent(new Event("9r:patches-filter"));
  }

  // Repaint a freshly swapped-in <main> from the saved view model.
  function rehydrate(){
    if (!document.querySelector(".ggrid")) return;
    if (!all('.fchip[data-state]').some(b => b.dataset.state === currentState)) currentState = 'all';
    setView(lsGet(K_VIEW) || "card");
    var folded = null;
    try { folded = JSON.parse(lsGet(K_FOLDED) || "null"); } catch(e){ folded = null; }
    if (folded === null){
      // Expand outstanding groups by default, then respect saved choices.
      folded = {};
      cards().forEach(function(c){
        if (c.getAttribute("data-state") === "applied") folded[c.getAttribute("data-gname")] = true;
      });
      lsSet(K_FOLDED, JSON.stringify(folded));
    }
    cards().forEach(function(c){
      var n = c.getAttribute("data-gname");
      paintFold(c, !!(n && folded[n]));
    });
    syncFoldAllLabel();
    all(".fchip[data-state]").forEach(function(b){
      b.classList.toggle("on", b.getAttribute("data-state") === currentState);
    });
    var inp = q("patch-search");
    if (inp && inp.value !== currentQuery) inp.value = currentQuery;
    applyFilter();
  }
  // base.html calls this right after it swaps <main> innerHTML.
  window.__9rPatchRehydrate = rehydrate;
  rehydrate();

  window.__9rOpenGroup = function(key){
    try { key = decodeURIComponent(key).toLowerCase(); } catch { return; }
    const card = cards().find(el => el.dataset.gname === key);
    currentState = card ? 'all' : key === 'pending' ? 'pending' : key === 'errors' ? 'dead-anchor' : 'all';
    currentQuery = '';
    rehydrate();
    if (card){
      paintFold(card, false);
      saveFolded();
      syncFoldAllLabel();
      card.focus({preventScroll:true});
      card.scrollIntoView({block:'center'});
    }
    if (card) document.dispatchEvent(new CustomEvent("9r:group-open", {detail:{group: card.dataset.gname}}));
  };

  document.addEventListener("click", function(e){
    var t = e.target;
    if (!t || !t.closest) return;

    if (t.closest('[data-clear-patch-filter]')) {
      window.__9rOpenGroup('all');
      q('patch-search').focus();
      return;
    }

    var btn = t.closest(".gfold");
    if (btn){
      var card = btn.closest(".gcard");
      if (card){
        paintFold(card, !card.classList.contains("is-folded"));
        saveFolded();
        syncFoldAllLabel();
      }
      return;
    }

    if (t.closest("#fold-all")){
      var list = cards();
      var anyOpen = list.some(function(c){ return !c.classList.contains("is-folded"); });
      list.forEach(function(c){ paintFold(c, anyOpen); });
      saveFolded();
      syncFoldAllLabel();
      return;
    }

    var seg = t.closest(".fview .seg");
    if (seg){ setView(seg.getAttribute("data-view")); return; }

    var chip = t.closest(".fchip[data-state]");
    if (chip){
      currentState = chip.getAttribute("data-state") || "all";
      all(".fchip[data-state]").forEach(function(b){ b.classList.toggle("on", b === chip); });
      applyFilter();
      return;
    }

    if (t.closest("#patch-search-clear")){
      var s = q("patch-search");
      if (s){ s.value = ""; s.focus(); }
      currentQuery = "";
      applyFilter();
    }
  });

  document.addEventListener("input", function(e){
    if (e.target && e.target.id === "patch-search"){
      currentQuery = e.target.value;
      applyFilter();
    }
  });

  document.addEventListener("keydown", function(e){
    if (document.documentElement.dataset.page === 'logs') return;
    var inp = q("patch-search");
    if (!inp) return;
    var tag = (document.activeElement || {}).tagName;
    if (e.key === "/" && document.activeElement !== inp &&
        tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT"){
      e.preventDefault();
      if (document.querySelector('dialog[open]') || e.ctrlKey || e.altKey || e.metaKey) return;
      if (document.documentElement.dataset.page !== 'patches') location.hash = 'patches';
      requestAnimationFrame(() => { inp.focus(); inp.select(); });
    } else if (e.key === "Escape" && document.activeElement === inp){
      inp.value = ""; currentQuery = ""; inp.blur(); applyFilter();
    }
  });
})();
