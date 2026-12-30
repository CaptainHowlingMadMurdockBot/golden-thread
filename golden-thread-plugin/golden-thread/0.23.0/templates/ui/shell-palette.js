  // ---- the command palette: pages, settings and the console's commands -------------------------------------
  function openSetting(name) {
    if (!byId.settings) { return; }
    var rec = activate("settings");
    tell(rec, { gt: "find", q: name });
    rec.frame.focus();
  }
  function palEntries(d) {
    var out = [];
    (d.pages || nav).forEach(function (p) {
      out.push({ kind: "page", k: "Page", t: p.label, d: p.title === p.label ? "Open " + p.label : "Open " + p.title,
                 id: p.id, hay: (p.label + " " + p.title + " " + p.id).toLowerCase() });
    });
    (d.settings || []).forEach(function (s) {
      out.push({ kind: "setting", k: "Setting", t: s.name, d: s.summary || "", id: s.name, mono: true,
                 hay: (s.name + " " + (s.summary || "") + " " + (s.group || "")).toLowerCase() });
    });
    (d.commands || []).forEach(function (c) {
      out.push({ kind: "command", k: "Command", t: c.cmd, d: c.does || "", id: c.cmd, mono: true,
                 hay: (c.cmd + " " + (c.does || "")).toLowerCase() });
    });
    [["Dock console: tab", "dock", "tab"], ["Dock console: bottom", "dock", "bottom"], ["Dock console: side", "dock", "side"],
     ["New console", "new", ""], ["Toggle sidebar", "sidebar", ""], ["Toggle Explorer", "explorer", ""],
     ["Stop all console sessions", "stopall", ""], ["Close this tab", "closetab", ""]].forEach(function (a) {
      out.push({ kind: "action", k: "Action", t: a[0], d: "", id: a[1], arg: a[2], hay: a[0].toLowerCase() + " workbench" });
    });
    if (byId.claude) {
      [["Console: find in scrollback", "find", "Ctrl+F"], ["Console: reverse history search", "rsearch", "Ctrl+R"],
       ["Console: clear view", "clear", "Ctrl+L; the session log is untouched"], ["Console: stop turn", "stop", "Ctrl+C"],
       ["Console: copy all", "copyall", "the transcript at the current view"], ["Console: export as text", "export-text", ""],
       ["Console: export as Markdown", "export-md", ""], ["Console: fold all", "fold", "tool calls and long output"],
       ["Console: unfold all", "unfold", ""], ["Console: toggle timestamps", "timestamps", ""],
       ["Console: show intro", "intro", ""], ["Console: help", "help", "F1: keys and commands"],
       ["Console: menu", "menu", "appearance, view, session"], ["Console: appearance", "appearance", "font, size, theme"],
       ["Console: refresh status", "status", "/status"], ["Console: reset layout", "reset", ""],
       ["Console: pane buttons", "pane", "show or hide the gt pane at the right: your buttons and figures (/gt-pane)"],
       ["Console: session mode", "mode", "Ask, Accept edits, Auto or Plan (Shift+Tab)"],
       ["Console: attach to a terminal session", "attach", "follow a terminal Claude session here and type into it"],
       ["Console: attach to an open console session", "attach", "view another console tab's session here too: the same log, prompts and approval cards"],
       ["Console: sessions list", "sessions", "live and ended console sessions: view one, or continue an ended one in a new session"],
       ["Console: detach from the terminal session", "detach", "back to this console's own session"]].forEach(function (a) {
        out.push({ kind: "action", k: "Console", t: a[0], d: a[2], id: "con", arg: a[1], hay: (a[0] + " " + a[2]).toLowerCase() });
      });
    }
    if (d.commands_locked) {
      out.push({ kind: "console", k: "Commands", t: byId.claude ? "Open the console to search its commands" : "Console commands are off",
                 d: byId.claude ? "The console's commands are listed once it is unlocked (one Touch ID)." :
                   "They exist only while ui_claude_requests is on.", id: "", hay: "console commands command / claude" });
    }
    return out;
  }
  function palRank(all, q) {
    if (!q) { return all.filter(function (x) { return x.kind === "page" || x.kind === "console" || (x.kind === "action" && x.id !== "con"); }); }
    var scored = [];
    all.forEach(function (x, n) {
      var t = x.t.toLowerCase(), s = -1;
      if (t.indexOf(q) === 0) { s = 0; }
      else if (t.indexOf(q) > 0) { s = 1; }
      else if (x.hay.indexOf(q) >= 0) { s = 2; }
      else if (q.split(/\s+/).every(function (w) { return x.hay.indexOf(w) >= 0; })) { s = 3; }
      if (s >= 0) { scored.push({ x: x, s: s, n: n }); }
    });
    scored.sort(function (a, b) { return a.s - b.s || a.n - b.n; });
    return scored.slice(0, 60).map(function (o) { return o.x; });
  }
  function palPaint() {
    var list = $("wb-pal-list"), input = $("wb-pal-input");
    var q = input.value.trim().toLowerCase();
    clear(list);
    pal.items = pal.data ? palRank(palEntries(pal.data), q) : [];
    pal.at = pal.items.length ? 0 : -1;
    pal.items.forEach(function (x, n) {
      var li = el("li", "wb-pal-opt");
      li.id = "wb-pal-opt-" + n;
      li.setAttribute("role", "option");
      li.setAttribute("aria-selected", n === pal.at ? "true" : "false");
      li.appendChild(el("span", "k", x.k));
      li.appendChild(el("span", "t" + (x.mono ? " mono" : ""), x.t));
      if (x.d) { li.appendChild(el("span", "d", x.d)); }
      li.addEventListener("pointerdown", function (ev) { ev.preventDefault(); palPick(n); });
      list.appendChild(li);
    });
    if (pal.at >= 0) { input.setAttribute("aria-activedescendant", "wb-pal-opt-0"); } else { input.removeAttribute("aria-activedescendant"); }
    var hint = $("wb-pal-hint");
    if (!pal.data) { hint.textContent = "Reading…"; }
    else if (!pal.items.length) { hint.textContent = q ? "Nothing matches “" + input.value.trim() + "”." : "Type to search."; }
    else {
      var extra = pal.data.settings_locked ? " Settings are listed once the status page is unlocked." :
        (!(pal.data.settings || []).length ? " Settings are still being read; open this again in a moment to search them." : "");
      hint.textContent = (q ? pal.items.length + " found. " : "Type to search settings and commands too. ") +
        "Up and Down choose, Enter opens, Esc closes." + extra;
    }
  }
  function palMove(by) {
    if (!pal.items.length) { return; }
    pal.at = (pal.at + by + pal.items.length) % pal.items.length;
    Array.prototype.forEach.call($("wb-pal-list").childNodes, function (n, k) {
      n.setAttribute("aria-selected", k === pal.at ? "true" : "false");
    });
    $("wb-pal-input").setAttribute("aria-activedescendant", "wb-pal-opt-" + pal.at);
    var o = $("wb-pal-opt-" + pal.at);
    if (o && o.scrollIntoView) { o.scrollIntoView({ block: "nearest" }); }
  }
  function palOpen() {
    if (!$("wb-palette").hidden) { $("wb-pal-input").focus(); return; }
    pal.opener = document.activeElement;
    pal.data = null;
    $("wb-palette").hidden = false;
    $("wb-pal-input").value = "";
    $("wb-pal-input").focus();
    menu(false);
    palPaint();
    var mine = ++pal.seq;
    G.read("/api/palette").then(function (r) {
      if (mine !== pal.seq) { return; }
      if (r.status !== 200) { $("wb-pal-hint").textContent = "Could not read the list: " + (r.data.error || ("HTTP " + r.status)); return; }
      pal.data = r.data;
      palPaint();
    }).catch(function () { $("wb-pal-hint").textContent = "The page could not reach its server."; });
  }
  function palClose(back) {
    $("wb-palette").hidden = true;
    pal.seq += 1;
    if (back && pal.opener && pal.opener.focus && document.body.contains(pal.opener)) { pal.opener.focus(); }
  }
  function palPick(n) {
    var x = pal.items[n];
    if (!x) { return; }
    palClose(false);
    if (x.kind === "page") {
      if (x.id === "claude") { showConsole(true); return; }
      var rec = activate(x.id); if (rec) { rec.frame.focus(); } return;
    }
    if (x.kind === "action") {
      if (x.id === "dock") { setDock(x.arg, true); }
      else if (x.id === "new") { newConsole(); }
      else if (x.id === "sidebar") { setCollapsed(!document.body.classList.contains("wb-collapsed"), true); }
      else if (x.id === "explorer") { setTree(!tree.open); }
      else if (x.id === "stopall") { $("wb-sb-stopall").click(); }
      else if (x.id === "closetab") { if (active) { closeTab(active, true); } }
      else if (x.id === "con") { conDo(x.arg); }
      return;
    }
    if (x.kind === "setting") { openSetting(x.id); return; }
    if (x.kind === "command") {
      // fills the console's line; the person presses Enter, sees the preview and sends it themselves
      showConsole(false);
      tell(con.rec, { gt: "fill", q: x.id + " " });
      if (con.rec) { con.rec.frame.focus(); }
      return;
    }
    if (byId.claude) { showConsole(true); } else { openSetting("ui_claude_requests"); }
  }
  $("wb-pal-open").addEventListener("click", palOpen);
  $("wb-pal-input").addEventListener("input", palPaint);
  $("wb-pal-input").addEventListener("keydown", function (ev) {
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") { ev.preventDefault(); palMove(ev.key === "ArrowDown" ? 1 : -1); }
    else if (ev.key === "Enter") { ev.preventDefault(); palPick(pal.at); }
    else if (ev.key === "Escape") { ev.preventDefault(); palClose(true); }
    else if (ev.key === "Tab") { ev.preventDefault(); }       // focus stays in the dialog
  });
  $("wb-palette").addEventListener("pointerdown", function (ev) { if (ev.target === $("wb-palette")) { palClose(true); } });

  // ---- keys: here, and passed up from any frame ------------------------------------------------------------
  function onKey(k) {
    if (k === "palette") { palOpen(); }
    else if (k === "panel") { toggleConsole(); }
    else if (k === "panel-escape" && panel.open && con.dock === "bottom") { setPanel(false, true); }
    else if (k === "sidebar") { setCollapsed(!document.body.classList.contains("wb-collapsed"), true); }
    else if (k === "explorer") { setTree(!tree.open); }
    else if (k === "newconsole") { newConsole(); }
  }
  document.addEventListener("keydown", function (ev) {
    if (!$("wb-palette").hidden) { return; }
    if (ev.key === "Escape" && document.body.classList.contains("wb-nav-open")) { ev.preventDefault(); menu(false); $("wb-menu").focus(); return; }
    var k = G.hotkey(ev);
    if (k) { ev.preventDefault(); onKey(k); }
  });
  $("wb-menu").appendChild(icon("menu"));
  $("wb-menu").addEventListener("click", function () { menu(!document.body.classList.contains("wb-nav-open")); });
  function fromFrame(src) {
    if (panel.rec && panel.rec.frame.contentWindow === src) { return panel.rec; }
    var hit = null;
    Object.keys(frames).forEach(function (k) { if (frames[k].frame.contentWindow === src) { hit = frames[k]; } });
    return hit;
  }
  function frameId(src) {                                   // which tab sent it ("claude" for the first Console)
    if (con.rec && con.rec.frame.contentWindow === src) { return "claude"; }
    var hit = null;
    Object.keys(frames).forEach(function (k) { if (frames[k].frame.contentWindow === src) { hit = k; } });
    return hit;
  }
  function fromPage(id, d) {
    if (d.gt === "newconsole" && GTWB.isConsole(id)) { newConsole(); return true; }   // a busy console: a moved terminal session opens in a new tab
    if (d.gt === "dock" && id === "claude" && GTWB.DOCKS.indexOf(d.dock) >= 0) { setDock(d.dock, true); return true; }
    if (d.gt === "rename" && GTWB.isConsole(id) && typeof d.q === "string") { applyName(id, d.q); return true; }   // /rename NAME in a console
    if (d.gt === "label" && GTWB.isConsole(id) && typeof d.q === "string") { saveName(id, d.q); return true; }     // ... and its name, saved on the session
    if (d.gt === "cards" && GTWB.isConsole(id) && typeof d.n === "number" && d.n >= 0 && d.n < 1000) {
      if (d.n) { cards[id] = d.n; } else { delete cards[id]; }
      paintCards();
      return true;
    }
    if (d.gt === "session" && GTWB.isConsole(id) && (d.sid === null || (typeof d.sid === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(d.sid)))) {
      var before = (sess[id] && sess[id].sid) || (extra[id] ? extra[id].sid : id === "claude" ? con.sid : null) || null;
      sess[id] = { sid: d.sid, state: typeof d.state === "string" ? d.state.slice(0, 20) : "",
                   att: typeof d.att === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(d.att) ? d.att : null,
                   started: !!d.sid || !!(sess[id] || {}).started, draft: d.draft === true, window: d.window === true,
                   viewing: !!d.sid && d.viewing === true, act: GTWB.actOf(d.act),
                   ctx: typeof d.ctx === "string" && /^(calm|warn|alert)$/.test(d.ctx) ? d.ctx : "",
                   question: d.question === true, stale: d.stale === true,
                   running: Array.isArray(d.running) ? d.running.filter(function (s) { return typeof s === "string"; }).slice(0, 10).map(function (s) { return s.slice(0, 80); }) : [] };
      if (extra[id]) { extra[id].sid = d.sid; extra[id].viewing = sess[id].viewing; }
      if (id === "claude") { con.sid = d.sid; con.viewing = sess[id].viewing; }
      paintCards();
      save();
      paintMarks();
      var fresh = GTWB.freshName(before, d, (byId[id] || {}).label);   // a new session in a named tab takes the tab's name
      if (fresh) { saveName(id, fresh, true); }
      return true;
    }
    if (d.gt === "view" && GTWB.isConsole(id) && typeof d.sid === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(d.sid)) {
      newConsole({ sid: d.sid });                                   // a console busy with its own session: a new tab views it
      return true;
    }
    if (d.gt === "note" && typeof d.path === "string" && prefs.vault_view) { openNote(d.path, typeof d.name === "string" ? d.name : null); return true; }
    if (d.gt === "run" && typeof d.q === "string" && byId.claude) {
      showConsole(false);
      tell(con.rec, { gt: "run", q: d.q.slice(0, 500) });           // the status page's line runs in the Console
      return true;
    }
    if (d.gt === "ask" && typeof d.q === "string" && byId.claude) {
      showConsole(false);
      tell(con.rec, { gt: "fill", q: d.q.slice(0, 500) });          // fills the line only: the person sends it
      return true;
    }
    return false;
  }
  window.addEventListener("message", function (ev) {
    if (ev.origin !== location.origin || !ev.source || !fromFrame(ev.source)) { return; }   // our own frames only
    var d = ev.data;
    if (!d || typeof d !== "object") { return; }
    if (d.gt === "card") {                                    // a console's approval request: this page's own modal dialog shows it
      var rec = fromFrame(ev.source);
      if (!GTWB.isConsole(frameId(ev.source))) { return; }
      if (d.card) { G.card.ask(rec, d.card, function (c) { tell(rec, { gt: "card", c: c }); }); } else { G.card.drop(rec); }
      return;
    }
    if (fromPage(frameId(ev.source), d)) { return; }
    if (d.gt === "flow" && typeof d.name === "string") { openFlow(d.name); return; }
    if (d.gt === "edit" && typeof d.name === "string") { openEdit(d.name, d.s, d.sec); return; }
    if (d.gt === "open" && typeof d.page === "string" && byId[d.page]) {
      if (d.page === "claude") { showConsole(true); return; }
      var rec = activate(d.page);
      if (d.page === "active" && typeof d.job === "string" && /^[A-Za-z0-9._-]{1,80}$/.test(d.job)) { tell(rec, { gt: "job", name: d.job }); }
      if (d.page !== "active" && typeof d.item === "string" && d.item.length >= 1 && d.item.length <= 80 && !/[\u0000-\u001f\u007f]/.test(d.item)) { tell(rec, { gt: "item", name: d.item }); }
      focusTab(d.page);
    } else if (d.gt === "key" && typeof d.key === "string") {
      if (!$("wb-palette").hidden || G.card.shows()) { return; }   // the approval dialog is modal: no shortcut runs behind it
      onKey(d.key);
    }
  });

  // The brand icon: the favicon (the window's and the tab's icon) and the header badge. Made here, not in the markup, because
  // the page rules keep link and image tags out of the template text; the badge stays the text "gt" until the image has loaded.
  ["32", "16"].forEach(function (n) {
    var k = document.createElement("link");
    k.rel = "icon";
    k.type = "image/png";
    k.setAttribute("sizes", n + "x" + n);
    k.href = "/icon/" + n + ".png";
    document.head.appendChild(k);
  });
  (function () {
    var l = document.querySelector(".logo");
    if (!l) { return; }
    var i = document.createElement("img");
    i.className = "logo";
    i.alt = "";
    i.width = 32;
    i.height = 32;
    i.addEventListener("load", function () { if (l.parentNode) { l.parentNode.replaceChild(i, l); } });
    i.src = "/icon/64.png";
  })();

  // ---- the status bar ---------------------------------------------------------------------------------------
  function paint() {
    if (!wb) { return; }
    var gone = (Date.now() - wbAt) / 1000, g = wb.gate || {}, c = wb.cache || {};
    var small = window.innerWidth < 600;                  // one line at phone width: the same facts, fewer words
    var gate = $("wb-sb-gate"), words, warn = false;
    if (!g.needed) { words = small ? "No lock" : "Lock: none needed"; }
    else if (g.state === "unlocked") {
      var left = (g.expires_in_s || 0) - gone;
      words = (small ? "Unlocked " : "Unlocked: asks to continue in ") + mmss(left);
      if (left <= 0 && !repoll) { repoll = true; setTimeout(poll, 1500); }
    } else if (g.state === "prompt") {
      var lk = (g.locks_in_s || 0) - gone;
      words = (small ? "Locks in " : "Idle: locks in ") + mmss(lk);
      warn = true;
      if (lk <= 0 && !repoll) { repoll = true; setTimeout(poll, 1500); }
    } else { words = "Locked"; }
    gate.textContent = words;
    gate.classList.toggle("warn", warn);
    var next = c.next_refresh_in_s;
    $("wb-sb-refresh").textContent = c.refreshing ? (small ? "Refreshing" : "Status: refreshing now…") :
      (next === null || next === undefined) ? (small ? "No status yet" : "Status: not read yet") :
      (small ? "Refresh " : "Status " + (c.as_of ? "as of " + c.as_of + ", " : "") + "refresh in ") + mmss(next - gone);
    $("wb-sb-requests").textContent = (small ? "Requests " : "Claude requests ") + (wb.claude_requests ? "on" : "off");
    $("wb-sb-requests").title = "ui_claude_requests is " + (wb.claude_requests ? "on" : "off");
    $("wb-sb-version").textContent = "gt " + (wb.version || "");
  }
  function applyNav(pages) {
    var sig = JSON.stringify(pages.map(function (p) { return [p.id, p.label, p.icon]; }));
    if (sig === JSON.stringify(nav.map(function (p) { return [p.id, p.label, p.icon]; }))) { return; }
    nav = pages;
    byId = {};
    nav.forEach(function (p) { byId[p.id] = p; });
    var nm1 = byId.claude ? String(lsGet(NAME1_KEY) || "").replace(/\s+/g, " ").trim().slice(0, 40) : "";
    if (nm1) { byId.claude = { id: "claude", label: nm1, title: nm1, icon: byId.claude.icon }; }   // a copy: nav keeps the server's label
    Object.keys(extra).forEach(function (id) {               // notes and extra consoles live while their source is on
      var m = extra[id];
      if ((m.kind === "note" && prefs.vault_view) || (m.kind === "console" && byId.claude)) {
        byId[id] = { id: id, label: m.label, title: m.kind === "note" ? m.path : m.label, icon: m.kind === "note" ? "page" : "console" };
      }
      if (m.kind === "flow") { byId[id] = { id: id, label: m.label, title: "Workflow flow: " + m.name, icon: "workflow-view" }; }
      if (m.kind === "wf" && byId.workflows) { byId[id] = { id: id, label: m.label, title: "Edit workflow: " + m.name, icon: "workflows" }; }
    });
    tabs.slice().forEach(function (id) { if (!byId[id]) { closeTab(id, false, true); } });
    renderActivity();
    renderTabs();
    if (panel.open) { buildPanel(); }
  }
  function schedule() {
    clearTimeout(pollT);
    if (document.visibilityState === "visible") { pollT = setTimeout(poll, 10000); }
  }
  var fallbackAt = null;                                    // the window_fallback `at` already told in this page
  function poll() {
    repoll = false;
    return G.read("/api/workbench" + (document.hasFocus() ? "?f=1" : "")).then(function (r) {
      if (r.status !== 200) { $("wb-sb-gate").textContent = "Server: " + (r.data.error || ("HTTP " + r.status)); schedule(); return; }
      wb = r.data;
      var fb = wb ? wb.window_fallback : null;
      if (fb && typeof fb === "object" && typeof fb.why === "string" && fb.why &&
          typeof fb.at === "string" && fb.at !== fallbackAt) {
        fallbackAt = fb.at;                                 // once per recorded failure: a dismissal stays dismissed
        G.notice("The gt window did not open, so this is a browser window: " + fb.why, "warn");
      }
      wbAt = Date.now();
      if (window.GTLOOK) { window.GTLOOK.seen(wb.look); }
      GTTOAST.paint(wb.notifications, wb.notifications_more);
      var hadVault = prefs.vault_view;
      prefs = wb.prefs || {};
      if (tree.open && hadVault !== prefs.vault_view) { tree.data = null; paintTree(); }
      applyNav(wb.pages || []);
      paintCap();
      var un = !!(wb.gate || {}).unlocked;
      if (lastUnlocked !== null && un !== lastUnlocked) {
        // unlocked or locked from another frame: every page that shows a lock card checks again
        Object.keys(frames).forEach(function (k) { tell(frames[k], { gt: "gate" }); });
        if (frames.claude !== con.rec) { tell(con.rec, { gt: "gate" }); }
        say(un ? "Unlocked." : "Locked.");
      }
      lastUnlocked = un;
      paint();
      schedule();
    }).catch(function () { $("wb-sb-gate").textContent = "The page could not reach its server."; schedule(); });
  }
  document.addEventListener("visibilitychange", function () { if (document.visibilityState === "visible") { poll(); pollProcs(); } });
  setInterval(paint, 1000);
  // the top bar's counts: Claude N · Background M (GET /api/processes, cached by the server), every 5 s while shown
  var procT = null;
  function pollProcs() {
    clearTimeout(procT);
    if (document.visibilityState !== "visible") { return; }
    G.read("/api/processes").then(function (r) {
      var d = r.data || {}, box = $("wb-procs");
      if (r.status === 200) {
        var n = function (v) { return typeof v === "number" ? String(v) : "?"; };
        box.textContent = "Claude " + n(d.claude) + " · " +
          (window.innerWidth < 600 ? "Bg " : "Background ") + n(d.background);
        box.title = "Claude: " + n(d.claude) + ", Background: " + n(d.background) + ". " +
          String(d.what || "").replace(/^./, function (c) { return c.toUpperCase(); }) + ". Every 5 s while this tab shows.";
      }
      procT = setTimeout(pollProcs, 5000);
    }).catch(function () { procT = setTimeout(pollProcs, 5000); });
  }

  // ---- start: the page in the URL first, then the tabs this browser tab had open --------------------------
  if (!token) { $("wb-boot").hidden = true; return; }
  pollProcs();
  poll().then(function () {
    $("wb-boot").hidden = true;
    if (!nav.length) { return; }
    try { start(); } catch (e) {
      bootProblem("restoring the open tabs", e);
      try { if (!active) { activate(nav[0].id); } } catch (x) { bootProblem("the first tab", x); }
    }
    setTimeout(poll, 3000);               // the first page read fills the status cache: show its countdown soon
  }).catch(function (e) { $("wb-boot").hidden = true; bootProblem("start", e); });
  // gt-window-load:start
  function windowPick(hash, sessions, act) {
    var h = String(hash);
    if (h.charAt(0) !== "#") { return false; }
    var sid = new URLSearchParams(h.slice(1)).get("s");
    if (sid === null || !/^[A-Za-z0-9_-]{1,64}$/.test(sid)) { return false; }
    var list = sessions || {};
    var held = function (id) { return !!list[id] && list[id].sid === sid; };
    if (held("claude")) { act.showConsole(); return true; }
    var ids = Object.keys(list);
    for (var i = 0; i < ids.length; i++) {
      if (ids[i] !== "claude" && held(ids[i])) { act.showTab(ids[i]); return true; }
    }
    act.viewSession(sid);
    return true;
  }
  // gt-window-load:end
  function start() {
    var saved = restore();                                  // validated: see GTWB.layoutLoad
    if (saved.main) { con.sid = saved.main.sid; con.viewing = saved.main.viewing; con.gone = saved.main.gone; }
    Object.keys(saved.extra).forEach(function (id) {        // reload: note tabs and extra consoles come back
      extra[id] = saved.extra[id];
      var k = extra[id].kind;
      byId[id] = { id: id, label: extra[id].label, title: k === "note" ? extra[id].path : k === "flow" ? "Workflow flow: " + extra[id].name : k === "wf" ? "Edit workflow: " + extra[id].name : extra[id].label,
                   icon: k === "note" ? "page" : k === "flow" ? "workflow-view" : k === "wf" ? "workflows" : "console" };
    });
    saved.tabs.forEach(function (id) { if (byId[id] && tabs.indexOf(id) < 0) { tabs.push(id); } });
    if (saved.sidsDropped) { say("The gt_ui server restarted since this page was open: the tabs are back; their sessions ended with it."); }
    if (saved.h > 0) { panel.h = saved.h; }
    setCollapsed(GTWB.collapsedFor(window.innerWidth, lsGet(SIDE_KEY), prefs.sidebar_collapsed), false);
    var tsaved = null;
    try { tsaved = JSON.parse(lsGet(TREE_KEY) || "null"); } catch (e) { tsaved = null; }
    tree.w = GTWB.treeWidth(tsaved && tsaved.w);
    if (tsaved && typeof tsaved.section === "string") { tree.section = tsaved.section; }
    tree.openDirs = GTWB.treeDirs(tsaved && tsaved.dirs);
    con.dock = GTWB.dockFor(window.innerWidth, lsGet(DOCK_KEY), prefs.console_dock);
    var first = byId[G.page] ? G.page : nav[0].id;
    if (first === "claude" && con.dock !== "tab") { first = nav[0].id === "claude" ? (nav[1] || nav[0]).id : nav[0].id; }
    if (con.dock !== "tab") { tabs = tabs.filter(function (id) { return id !== "claude"; }); }
    activate(typeof saved.active === "string" && byId[saved.active] && saved.active !== "claude" ? saved.active : first);
    if (saved.active === "claude" && con.dock === "tab" && byId.claude) { activate("claude"); }
    if (byId.claude && con.dock === "bottom" && saved.panel === true) { setPanel(true, false); }
    if (byId.claude && con.dock === "side" && saved.side === true) { setSide(true); }
    ensureConsole();                                      // the first Console runs from the start: its cards are seen
    Object.keys(extra).forEach(function (id) { if (extra[id].kind === "console") { tabFrame(id); } });   // re-attach
    if (window.innerWidth >= 600 && GTWB.treeOpenFor(tsaved, prefs.tree_panel)) { setTree(true, false); }
    var held = { claude: { sid: con.sid } };
    Object.keys(extra).forEach(function (id) { if (extra[id].kind === "console") { held[id] = { sid: extra[id].sid }; } });
    windowPick(location.hash, held, {
      showConsole: function () { showConsole(true); },
      showTab: function (id) { activate(id); focusTab(id); },
      viewSession: function (sid) { newConsole({ sid: sid }); }
    });
    try {
      if (new URLSearchParams(String(location.hash).slice(1)).has("s")) {
        history.replaceState(null, "", location.pathname + "#t=" + encodeURIComponent(token));
      }
    } catch (e) { /* the address stays as it is */ }
  }
})();
