  // --- power keys: Ctrl+R history search, Ctrl+F find, Ctrl+L clear the view, copy and export ----------------
  var rs = { at: -1, draft: "" };
  function openRsearch() {
    rs.draft = input.value;
    rs.at = -1;
    $("cl-rsearch").hidden = false;
    $("cl-rs-q").value = "";
    $("cl-rs-hit").textContent = history.length ? "" : "no history yet";
    $("cl-rs-q").focus();
  }
  function rsFind(older) {
    var qv = $("cl-rs-q").value;
    var i = GTCON.histFind(history, qv, older && rs.at >= 0 ? rs.at : history.length);
    if (i >= 0 || !older) { rs.at = i; }
    $("cl-rs-hit").textContent = rs.at >= 0 ? history[rs.at] : (qv ? "no match" : "");
  }
  function closeRsearch(accept) {
    input.value = accept && rs.at >= 0 ? history[rs.at] : rs.draft;
    $("cl-rsearch").hidden = true;
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
    grow();
  }
  $("cl-rs-q").addEventListener("input", function () { rsFind(false); });
  $("cl-rs-q").addEventListener("keydown", function (ev) {
    var ctl = ev.ctrlKey && !ev.metaKey && !ev.altKey;
    if (ctl && (ev.code === "KeyR" || ev.key === "r")) { ev.preventDefault(); rsFind(true); return; }
    if (ev.key === "Enter" || ev.key === "Tab" || ev.key === "ArrowRight") { ev.preventDefault(); closeRsearch(true); return; }
    if (ev.key === "Escape" || (ctl && (ev.code === "KeyG" || ev.key === "g"))) { ev.preventDefault(); ev.stopPropagation(); closeRsearch(false); }
  });
  $("cl-rs-q").addEventListener("blur", function () { if (!$("cl-rsearch").hidden) { setTimeout(function () { if (document.activeElement !== $("cl-rs-q")) { $("cl-rsearch").hidden = true; } }, 0); } });

  var find = { open: false, ranges: [], at: -1 };
  var HL = window.CSS && CSS.highlights && window.Highlight ? CSS.highlights : null;
  function openFind() {
    find.open = true;
    $("cl-find").hidden = false;
    $("cl-find-q").focus();
    $("cl-find-q").select();
    unfold(!!$("cl-find-q").value);
    refind(false);
  }
  function closeFind() {
    find.open = false;
    $("cl-find").hidden = true;
    find.ranges = [];
    if (HL) { HL.delete("cl-find"); HL.delete("cl-find-cur"); }
    unfold(false);
    input.focus();
  }
  function refind(keep) {
    var qv = $("cl-find-q").value;
    find.ranges = [];
    if (qv) {
      var w = document.createTreeWalker(scroller, NodeFilter.SHOW_TEXT), n;
      while ((n = w.nextNode())) {
        var p = n.parentElement;
        if (!p || p.closest("[hidden], .sr-only, .cl-ts, button")) { continue; }
        GTCON.findRanges(n.data, qv).forEach(function (r) {
          if (find.ranges.length >= 2000) { return; }
          var rg = document.createRange();
          rg.setStart(n, r[0]);
          rg.setEnd(n, r[1]);
          find.ranges.push(rg);
        });
      }
    }
    if (!keep || find.at >= find.ranges.length) { find.at = find.ranges.length - 1; }   // the newest first, as a terminal does
    paintFind(!keep);
  }
  function paintFind(scroll) {
    var n = find.ranges.length;
    $("cl-find-n").textContent = n ? (find.at + 1) + " of " + n : ($("cl-find-q").value ? "no match" : "");
    if (HL) {
      var all = new Highlight(), cur = new Highlight();
      find.ranges.forEach(function (r) { all.add(r); });
      if (find.at >= 0) { cur.add(find.ranges[find.at]); }
      HL.set("cl-find", all);
      HL.set("cl-find-cur", cur);
    }
    if (scroll && find.at >= 0) {
      var box = find.ranges[find.at].getBoundingClientRect(), sb = scroller.getBoundingClientRect();
      if (box.top < sb.top || box.bottom > sb.bottom) { scroller.scrollTop += box.top - sb.top - sb.height / 2; }
      if (!HL) { try { var sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(find.ranges[find.at]); } catch (e) { /* no selection */ } }
    }
  }
  function findStep(by) {
    var n = find.ranges.length;
    if (!n) { return; }
    find.at = (find.at + by + n) % n;
    paintFind(true);
  }
  $("cl-find-q").addEventListener("input", function () { unfold(!!$("cl-find-q").value); refind(false); });
  $("cl-find-q").addEventListener("keydown", function (ev) {
    if (ev.key === "Enter") { ev.preventDefault(); findStep(ev.shiftKey ? 1 : -1); }   // Enter goes further back (up)
    else if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); closeFind(); }
  });
  $("cl-find-prev").addEventListener("click", function () { findStep(-1); });
  $("cl-find-next").addEventListener("click", function () { findStep(1); });
  $("cl-find-close").addEventListener("click", closeFind);

  function clearView() {
    cleared = { seq: att && att.on ? att.last : sess.last, n: localSeq };
    banner.hidden = true;
    paintBannerBox();
    $("cl-intro").hidden = true;
    var all = el("button", null, "Show it all again");
    all.type = "button";
    all.addEventListener("click", function () { cleared = { seq: 0, n: 0 }; banner.hidden = false; paintBannerBox(); paintOut(false); });
    say([el("span", "cl-dim", "View cleared (Ctrl+L): the session log is untouched; /status shows the banner again."), all]);
    input.focus();
  }
  function scrollText() {
    return GTCON.scrubFigures(GTCON.mask(log.innerText || "", sess.shapes));
  }
  function copyAll() {
    var list = shownStore().list;
    var text = list.length ? GTCON.exportTranscript(list, view, "text", sess.shapes) : scrollText();
    copyText(text, "Copied the transcript (view " + view.level + ").");
  }
  function exportAs(fmt) {
    var md = fmt === "md";
    var list = shownStore().list;
    var text = list.length ? GTCON.exportTranscript(list, view, fmt, sess.shapes) : scrollText();
    var t = new Date(), stamp = t.getFullYear() + pad(t.getMonth() + 1) + pad(t.getDate()) + "-" + pad(t.getHours()) + pad(t.getMinutes());
    var a = el("a");
    a.href = "data:text/" + (md ? "markdown" : "plain") + ";charset=utf-8," + encodeURIComponent(text);
    a.download = "gt-console-" + stamp + (md ? ".md" : ".txt");
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    sayStatus("Exported the transcript (view " + view.level + ", credential-shaped lines hidden).");
  }
  function resetLayout() {
    prefs = GTCON.prefsDefaults();
    savePrefs();
    applyPrefs();
    pickLevel(sess.viewDefault || "typical");
    cleared = { seq: 0, n: 0 };
    folds = {};
    rows = {};
    banner.hidden = false;
    bannerCollapsed = false;
    paintBannerBox();
    paintOut(false);
    if (find.open) { closeFind(); }
    if (CID === 1 && G.up && G.embed === "panel") { G.up({ gt: "dock", dock: "tab" }); }
    sayStatus("Layout reset: appearance, view, folds and the banner are back to their defaults.");
  }
  // keys for the whole console (capture: before the prompt's own); the workbench's keys still pass up
  document.addEventListener("keydown", function (ev) {
    if (mode !== "open") { return; }
    var ctl = ev.ctrlKey && !ev.metaKey && !ev.altKey;
    if (ev.key === "F1" || (ctl && (ev.key === "/" || ev.code === "Slash"))) { ev.preventDefault(); toggleHelp(!helpOpen()); return; }
    if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && !ev.shiftKey && (ev.code === "KeyF" || ev.key === "f")) { ev.preventDefault(); openFind(); return; }
    if (ctl && !ev.shiftKey && (ev.code === "KeyL" || ev.key === "l")) { ev.preventDefault(); clearView(); return; }
    if (ctl && !ev.shiftKey && (ev.code === "KeyC" || ev.key === "c") && ev.target !== input && !hasSelection() &&
        sessionLive() && sess.state !== "idle") { ev.preventDefault(); stopTurn("Ctrl+C"); return; }
    if (ev.key === "Escape") {
      if (helpOpen()) { ev.preventDefault(); ev.stopPropagation(); toggleHelp(false); return; }
      if (!modeMenu.hidden) { ev.preventDefault(); ev.stopPropagation(); toggleModeMenu(false); return; }
      if (menuOpen()) { ev.preventDefault(); ev.stopPropagation(); toggleMenu(false); input.focus(); return; }
      if (gp.drawer && paneShown()) { ev.preventDefault(); ev.stopPropagation(); closePane(); return; }
    }
  }, true);

  // --- caret at the end of a text field when it regains focus; a click keeps the clicked place ---
  function caretEnd(doc) {
    var held = null;
    doc.addEventListener("pointerdown", function (ev) { held = ev.target; }, true);
    doc.addEventListener("pointerup", function () { held = null; }, true);
    doc.addEventListener("pointercancel", function () { held = null; }, true);
    doc.addEventListener("focusin", function (ev) {
      var t = ev.target;
      if (!t) { return; }
      var tag = String(t.tagName || "").toUpperCase();
      var ty = "";
      if (tag === "INPUT") { ty = String(t.type || (t.getAttribute && t.getAttribute("type")) || "text").toLowerCase(); }
      var ok = tag === "TEXTAREA" || (tag === "INPUT" && (ty === "text" || ty === "search" || ty === "url" || ty === "tel" || ty === "password"));
      if (!ok) { return; }
      if (held && t === held) { return; }
      try { t.setSelectionRange(t.value.length, t.value.length); } catch (e) { /* not selectable */ }
    });
  }
  caretEnd(document);
