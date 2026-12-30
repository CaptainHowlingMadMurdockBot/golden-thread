  // ---- the bottom panel: the console (the Claude page in panel view) ---------------------------------------
  // ---- the Console: ONE frame (the Claude page in panel view) in #wb-console, laid over wherever it is docked ----
  function ensureConsole() {
    if (!byId.claude) { return null; }
    if (!con.rec) {
      // the session it had before a reload rides in the fragment (s), so it re-attaches to its own session
      con.rec = makeFrame($("wb-console"), frameSrc("claude", "panel") + (con.sid ? "&s=" + encodeURIComponent(con.sid) : "") +
                          (con.sid && con.viewing ? "&v=1" : "") + (con.gone ? "&e=1" : ""), "Console");
      sendOwners.last = null;
      paintCap.last = null;
      tell(con.rec, { gt: "dock", q: con.dock });
      panel.rec = con.rec;
    }
    return con.rec;
  }
  function consoleTarget() {
    if (!con.rec) { return null; }
    if (con.dock === "tab") { return active === "claude" && frames.claude === con.rec ? $("wb-main") : null; }
    if (con.dock === "bottom") { return panel.open ? $("wb-panel-body") : null; }
    return side.open ? $("wb-side-body") : null;
  }
  function placeConsole() {
    var host = $("wb-console"), t = consoleTarget(), mid = $("wb-mid");
    if (!host || !mid) { return; }
    con.visible = !!t;
    host.hidden = !t;
    if (t) {
      var r = t.getBoundingClientRect(), m = mid.getBoundingClientRect();
      host.style.left = (r.left - m.left) + "px";
      host.style.top = (r.top - m.top) + "px";
      host.style.width = r.width + "px";
      host.style.height = r.height + "px";
    }
    paintCards();
  }
  window.addEventListener("resize", function () {
    if (window.innerWidth < 600 && con.dock !== "tab") { setDock("tab", false, true); }   // phone: only a tab
    placeConsole();
  });
  if (window.ResizeObserver) {
    var ro = new ResizeObserver(function () { placeConsole(); });
    ["wb-main", "wb-panel-body", "wb-side-body", "wb-mid"].forEach(function (k) {
      var n = $(k);
      if (n && n.nodeType === 1) { try { ro.observe(n); } catch (e) { bootProblem("resize watch", e); } }
    });
  }
  function setSide(open) {
    side.open = open && !!byId.claude;
    $("wb-side").hidden = !side.open;
    if (side.open) { ensureConsole(); }
    placeConsole();
    save();
  }
  // dock the first Console: "tab" (the default), "bottom" or "side". The same frame follows: nothing reloads.
  function setDock(v, focus, transient) {
    v = GTWB.dockFor(window.innerWidth, v, prefs.console_dock);
    con.dock = v;
    if (!transient) { lsSet(DOCK_KEY, v); }
    ensureConsole();
    tell(con.rec, { gt: "dock", q: v });
    if (v === "tab") {
      if (panel.open) { setPanel(false, false); }
      if (side.open) { setSide(false); }
      if (byId.claude) { activate("claude"); if (focus) { focusTab("claude"); } }
    } else {
      if (tabs.indexOf("claude") >= 0) { closeTab("claude", false, true); }   // a move, not a close: no question
      if (v === "bottom") { if (side.open) { setSide(false); } setPanel(true, !!focus); }
      else { if (panel.open) { setPanel(false, false); } setSide(true); }
    }
    placeConsole();
    say("The console is docked " + (v === "tab" ? "as a tab" : v === "bottom" ? "in the bottom panel" : "at the side") + ".");
  }
  function showConsole(focus) {
    if (!byId.claude) { openSetting("ui_claude_requests"); return; }
    if (con.dock === "tab") { activate("claude"); if (focus) { focusTab("claude"); } }
    else if (con.dock === "bottom") { setPanel(true, !!focus); }
    else { setSide(true); }
    if (focus && con.rec) { con.rec.frame.focus(); tell(con.rec, { gt: "focus" }); }
  }
  function toggleConsole() {
    if (con.dock === "tab") { if (active === "claude") { reselectTab(); } else { showConsole(true); } }
    else if (con.dock === "bottom") { setPanel(!panel.open, true); }
    else { setSide(!side.open); }
  }
  // approval cards waiting: a badge on their console's tab (and the Console icon), the total in the status bar
  function paintCards() {
    var n = GTWB.cardsTotal(cards, sess), b = $("wb-sb-cards");
    b.hidden = !n;
    b.textContent = n ? n + " approval card" + (n > 1 ? "s" : "") + " waiting: show" : "";
    var live = Object.keys(sess).some(function (k) { return sess[k] && sess[k].state && sess[k].state !== "ended"; });
    $("wb-sb-stopall").hidden = !live;
    syncUnload();
    paintCap();
    syncNames();                                                     // a tab that got a session (or another one) saves its title on it
    if (paintCards.last !== JSON.stringify(cards)) { paintCards.last = JSON.stringify(cards); renderTabs(); renderActivity(); }
  }
  // the console cap (ui_session_max, owner batch 3: "maybe 10"): live sessions only. At the cap New console is
  // off with the reason, the status bar says "10 of 10 consoles open", and every console's New session is off
  function capNow() { return GTWB.capOf(GTWB.liveSids(sess).length, wb && typeof wb.sessions_live === "number" ? wb.sessions_live : 0, prefs.session_max); }
  function paintCap() {
    var c = capNow(), b = $("wb-tab-new"), sb = $("wb-sb-cap");
    b.disabled = c.full;
    b.title = c.full ? c.words + ": stop or close one to open another" : "Open new console (Ctrl+Shift+`)";
    sb.hidden = !c.full;
    sb.textContent = c.full ? c.words : "";
    var sig = c.n + "/" + c.max;
    if (paintCap.last === sig) { return; }
    paintCap.last = sig;
    var recs = [];
    if (con.rec) { recs.push(con.rec); }
    Object.keys(frames).forEach(function (k) { if (GTWB.isConsole(k) && recs.indexOf(frames[k]) < 0) { recs.push(frames[k]); } });
    recs.forEach(function (r) { tell(r, { gt: "cap", n: c.n, max: c.max }); });
  }
  $("wb-sb-cards").addEventListener("click", function () {
    var first = Object.keys(cards).filter(function (k) { return cards[k] > 0; })[0];
    if (first === "claude") { showConsole(true); } else if (first) { activate(first); focusTab(first); }
  });
  $("wb-sb-stopall").addEventListener("click", function () {
    G.send("/api/session/stop", { session_id: "all" }).then(function (r) {
      say(r.status === 200 ? "Every console session stopped; everything waiting was denied." : "Stop all failed.");
    }).catch(function () { say("Stop all failed: the page could not reach its server."); });
  });
  // a new console tab; view: {sid} opens it VIEWING that session (another tab's), from a console's attach picker
  function newConsole(view) {
    if (!byId.claude) { openSetting("ui_claude_requests"); return; }
    if (tabs.length >= GTWB.MAX_TABS) { say("Twelve tabs are open: close one first."); return; }
    var cp = capNow();
    if (cp.full && !(view && view.sid)) { say(cp.words + ": stop or close one to open another."); return; }
    var n = GTWB.nextConsole(tabs.concat(Object.keys(extra)));
    var id = "console:" + n;
    var sid = view && typeof view.sid === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(view.sid) ? view.sid : null;
    extra[id] = { kind: "console", n: n, label: "Console " + n, sid: sid, viewing: !!sid };
    byId[id] = { id: id, label: extra[id].label, title: extra[id].label, icon: "console" };
    activate(id);
    focusTab(id);
  }
  $("wb-tab-new").addEventListener("click", function () { newConsole(); });
  // a console action (palette or gear): to the console tab in front, else the first Console, shown
  function conDo(what) {
    if (!byId.claude) { openSetting("ui_claude_requests"); return; }
    var rec = active && GTWB.isConsole(active) && frames[active] && (active !== "claude" || con.dock === "tab") ? frames[active] : null;
    if (!rec) { showConsole(false); rec = con.rec; }
    if (!rec) { return; }
    tell(rec, { gt: "do", q: what });
    try { rec.frame.focus(); } catch (e) { /* the frame is gone */ }
  }
  $("wb-tab-gear").appendChild(icon("settings"));
  $("wb-tab-gear").addEventListener("click", function () { conDo("menu"); });
  function openNote(path, name) {
    if (typeof path !== "string" || path.length > 1024) { return; }
    var id = "note:" + path;
    if (!extra[id]) {
      var label = String(name || path.split("/").pop().replace(/\.md$/i, "")).slice(0, 80);
      extra[id] = { kind: "note", path: path, label: label };
      byId[id] = { id: id, label: label, title: path, icon: "page" };
    }
    activate(id);
    if (window.innerWidth < 600) { setTree(false); }
  }

  function buildPanel() {
    var body = $("wb-panel-body");
    var want = !!byId.claude;
    if (panel.console === want && (panel.rec || !want)) { return; }
    panel.console = want;
    clear(body);
    panel.rec = null;
    $("wb-panel-tab").hidden = !want;
    if (want) {
      panel.rec = ensureConsole();               // "claude", "panel": the same frame, laid over this body
      return;
    }
    var off = el("div", "wb-off");
    off.appendChild(el("h3", null, "The console is off"));
    off.appendChild(el("p", null, "It exists only while ui_claude_requests is on. Turn it on in Settings (it asks for Touch ID), or in a terminal or Claude:"));
    off.appendChild(el("pre", "cmd", "/gt:gt-settings ui_claude_requests on"));
    var go = el("button", null, "Open Settings");
    go.type = "button";
    go.addEventListener("click", function () { openSetting("ui_claude_requests"); });
    off.appendChild(go);
    body.appendChild(off);
  }
  function bounds() {
    var h = $("wb-work").getBoundingClientRect().height;
    return { min: MIN_PANEL, max: Math.max(MIN_PANEL, Math.round(h - 160)) };
  }
  function sizePanel(h) {
    var b = bounds();
    if (!h) { h = Math.round($("wb-work").getBoundingClientRect().height * 0.4); }
    h = Math.max(b.min, Math.min(b.max, Math.round(h)));
    panel.h = h;
    $("wb-panel").style.height = h + "px";
    var sash = $("wb-sash");
    sash.setAttribute("aria-valuemin", String(b.min));
    sash.setAttribute("aria-valuemax", String(b.max));
    sash.setAttribute("aria-valuenow", String(h));
    sash.setAttribute("aria-valuetext", h + " pixels high");
  }
  function setPanel(open, focus) {
    panel.open = open;
    $("wb-panel").hidden = !open;
    $("wb-sash").hidden = !open;
    document.body.classList.toggle("wb-panel-open", open);
    $("wb-sb-panel").setAttribute("aria-pressed", open ? "true" : "false");
    if (open) {
      buildPanel();
      sizePanel(panel.h);
      if (focus) {
        if (panel.rec) { panel.rec.frame.focus(); tell(panel.rec, { gt: "focus" }); } else { $("wb-panel-close").focus(); }
      }
    } else if (focus) {
      if (active) { focusTab(active); } else { $("wb-sb-panel").focus(); }
    }
    placeConsole();
    save();
  }
  $("wb-sb-panel").addEventListener("click", function () { toggleConsole(); });
  $("wb-panel-close").appendChild(icon("close"));
  $("wb-panel-close").addEventListener("click", function () { setPanel(false, true); });
  $("wb-panel-tab").addEventListener("click", function () { setDock("tab", true); });
  $("wb-panel-side").addEventListener("click", function () { setDock("side", true); });
  $("wb-side-tab").addEventListener("click", function () { setDock("tab", true); });
  $("wb-side-close").appendChild(icon("close"));
  $("wb-side-close").addEventListener("click", function () { setSide(false); });

  // gt-window-listen:start
  function windowEvent(ev, act) {
    if (!ev || typeof ev !== "object") { return "ignored"; }
    if (ev.type === "close") { act.close(); return "closed"; }
    if (ev.type !== "show") { return "ignored"; }
    var page = ev.page, sid = ev.sid;
    if (typeof page !== "string" || !/^[a-z][a-z0-9-]{0,31}$/.test(page)) { return "ignored"; }
    if (sid !== null && (typeof sid !== "string" || !/^[A-Za-z0-9_-]{1,64}$/.test(sid))) { return "ignored"; }
    if (sid !== null) {
      var all = act.sessions() || {}, hit = null, id;
      for (id in all) {
        if (all[id] && all[id].sid === sid) { hit = id; break; }
      }
      if (hit === null) { act.viewSession(sid); }
      else if (hit === "claude") { act.showConsole(); }
      else { act.showTab(hit); }
    } else if (page === "claude") {
      act.showConsole();
    } else if (act.has(page)) {
      act.showTab(page);
    }
    act.front();
    return "shown";
  }
  function windowListen(io) {
    var version = "", ack = 0, have = false;
    function path() {
      return "/api/window/wait?w=" + encodeURIComponent(io.wid) + "&v=" + encodeURIComponent(version) +
             (have ? "&ack=" + encodeURIComponent("" + ack) : "");
    }
    function deliver(ev) { try { io.handle(ev); } catch (e) { /* a failing handler must not stop the loop */ } }
    function retry() { io.later(step, 5000); }
    function good(ev) {
      if (!ev || typeof ev !== "object") { return false; }
      if (typeof ev.n !== "number" || !(ev.n > 0) || ev.n % 1 !== 0) { return false; }
      if (ev.type === "close") { return true; }
      if (ev.type !== "show") { return false; }
      if (typeof ev.page !== "string" || !/^[a-z][a-z0-9-]{0,31}$/.test(ev.page)) { return false; }
      if (ev.sid !== null && (typeof ev.sid !== "string" || !/^[A-Za-z0-9_-]{1,64}$/.test(ev.sid))) { return false; }
      return true;
    }
    function step() {
      if (!version) { version = io.version() || ""; }
      if (!version) { io.later(step, 1000); return; }
      var p;
      try { p = io.read(path()); } catch (e) { retry(); return; }
      p.then(function (r) {
        var st = r && r.status;
        if (st === 400 || st === 401 || st === 404) { return; }
        if (st !== 200) { retry(); return; }
        var ev = r.data && typeof r.data === "object" ? r.data.event : null;
        if (good(ev)) {
          ack = ev.n;
          have = true;
          if (ev.type === "show") { deliver(ev); step(); return; }
          var fin = function () { deliver(ev); };
          try { io.read(path()).then(fin, fin); } catch (e) { fin(); }
          return;
        }
        step();
      }, retry);
    }
    step();
  }
  // gt-window-listen:end
  if (G.embed === "") {
    setTimeout(function () {
      var bytes = new Uint8Array(16), wid = "";
      crypto.getRandomValues(bytes);
      for (var i = 0; i < bytes.length; i++) { wid += (bytes[i] < 16 ? "0" : "") + bytes[i].toString(16); }
      windowListen({
        wid: wid,
        version: function () { return (wb && wb.version) || ""; },
        read: function (p) { return G.read(p); },
        later: function (fn, ms) { return setTimeout(fn, ms); },
        handle: function (ev) {
          windowEvent(ev, {
            sessions: function () { return sess; },
            has: function (page) { return !!byId[page]; },
            showConsole: function () { showConsole(true); },
            showTab: function (id) { activate(id); focusTab(id); },
            viewSession: function (sid) { newConsole({ sid: sid }); },
            front: function () { window.focus(); },
            close: function () { window.close(); }
          });
        }
      });
    }, 1000);
  }
