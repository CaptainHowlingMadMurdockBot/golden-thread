  // ---- frames: one per open page, made the first time its tab is shown -------------------------------------
  function failed(rec, words) {
    var box = el("div", "wb-failed");
    box.setAttribute("role", "alert");
    box.appendChild(el("p", null, words));
    var again = el("button", null, "Load it again");
    again.type = "button";
    again.addEventListener("click", function () {
      rec.wait.hidden = false;
      rec.busy = true;
      renderTabs();
      rec.frame.src = rec.src;
    });
    box.appendChild(again);
    rec.host.appendChild(box);
  }
  function makeFrame(host, src, label) {
    var rec = { host: host, src: src, ready: false, busy: true, queue: [] };
    rec.wait = el("div", "wb-loading");
    rec.wait.setAttribute("role", "status");
    rec.wait.appendChild(el("span", "gt-spin"));
    rec.wait.appendChild(el("span", null, "Loading " + label + "…"));
    rec.frame = document.createElement("iframe");
    rec.frame.className = "wb-frame";
    rec.frame.title = label;
    rec.frame.src = src;                  // before it is in the document: no load of an empty frame first
    rec.frame.addEventListener("load", function () {
      var ok = false, blank = false;
      try {
        blank = rec.frame.contentWindow.location.href === "about:blank";
        ok = rec.frame.contentDocument.body.getAttribute("data-embed") !== null;
      } catch (e) { ok = false; }
      if (blank) { return; }
      G.card.drop(rec);                    // a frame that loaded again asks again when it has a request
      var old = rec.host.querySelector(".wb-failed");
      if (old) { old.parentNode.removeChild(old); }
      rec.ready = ok;
      rec.busy = false;
      rec.wait.hidden = true;
      renderTabs();
      if (!ok) { failed(rec, label + " could not be loaded. It may have been turned off, or the server stopped."); return; }
      var q = rec.queue;
      rec.queue = [];
      q.forEach(function (m) { tell(rec, m); });
    });
    host.appendChild(rec.wait);
    host.appendChild(rec.frame);
    return rec;
  }
  function tell(rec, msg) {
    if (!rec) { return; }
    if (!rec.ready) { rec.queue.push(msg); return; }
    try { rec.frame.contentWindow.postMessage(msg, location.origin); } catch (e) { /* the frame is gone */ }
  }
  function tabFrame(id) {
    if (frames[id]) { return frames[id]; }
    var tp = el("div", "wb-tabpanel");
    tp.id = "wb-tp-" + id;
    tp.setAttribute("role", "tabpanel");
    tp.setAttribute("aria-labelledby", "wb-tab-" + id);
    tp.hidden = true;
    $("wb-main").appendChild(tp);
    if (id === "claude") {                 // the first Console: its tab is a place; the frame is laid over it
      frames[id] = ensureConsole() || makeFrame(tp, frameSrc(id, "1"), byId[id].label);
    } else if (GTWB.isNote(id)) {
      frames[id] = makeFrame(tp, noteSrc(extra[id].path), byId[id].label);
    } else if (extra[id] && extra[id].kind === "flow") {
      frames[id] = makeFrame(tp, flowSrc(extra[id].name), byId[id].label);
    } else if (extra[id] && extra[id].kind === "wf") {
      frames[id] = makeFrame(tp, wfEditSrc(extra[id]), byId[id].label);
    } else if (extra[id] && extra[id].kind === "console") {
      frames[id] = makeFrame(tp, consoleSrc(extra[id]), byId[id].label);
      extra[id].gone = false;                                      // said once, by the frame
      tell(frames[id], { gt: "name", q: extra[id].label });
      sendOwners.last = null;
      paintCap.last = null;                                        // the new frame is told the cap too
    } else {
      frames[id] = makeFrame(tp, frameSrc(id, "1"), byId[id].label);
    }
    frames[id].tp = tp;
    return frames[id];
  }
  function dropFrame(id) {
    var rec = frames[id];
    if (rec && rec.tp && rec.tp.parentNode) { rec.tp.parentNode.removeChild(rec.tp); }
    if (id === "claude" && rec === con.rec) { rec.tp = null; }   // the Console itself lives on, hidden
    else if (rec) { G.card.drop(rec); }                           // a closed console's request leaves the approval dialog
    delete frames[id];
    placeConsole();
  }

  // ---- the activity bar -------------------------------------------------------------------------------------
  function renderActivity() {
    var box = $("wb-activity");
    clear(box);
    nav.forEach(function (p) {
      var a = el("a", "btn wb-act" + (p.id === active ? " current" : ""));
      a.href = "/p/" + encodeURIComponent(p.id) + location.hash;
      a.title = p.title === p.label ? p.label : p.label + " (" + p.title + ")";
      var n = p.id === "claude" ? GTWB.cardsTotal(cards, sess) : 0;
      a.setAttribute("aria-label", p.label + (n ? ", " + n + " approval card" + (n > 1 ? "s" : "") + " waiting" : ""));
      var iw = el("span", "wb-iconwrap");
      iw.appendChild(icon(p.icon));
      if (n) { iw.appendChild(el("span", "wb-badge", String(n))); }   // stays on the icon when the bar is collapsed
      a.appendChild(iw);
      a.appendChild(el("span", "wb-act-label", p.label));
      if (p.id === active) { a.setAttribute("aria-current", "page"); }
      a.addEventListener("click", function (ev) {
        if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.button) { return; }   // a new browser tab: let it
        ev.preventDefault();
        menu(false);
        if (p.id === "claude" && con.dock !== "tab") { showConsole(true); return; }
        if (p.id === active) { reselect(); return; }      // never a dead click: the page checks again
        activate(p.id);
      });
      box.appendChild(a);
    });
  }
  function reselect() {
    var m = $("wb-main");
    m.classList.add("flash");
    setTimeout(function () { m.classList.remove("flash"); }, 300);
    tell(frames[active], { gt: "reselect" });
    window.dispatchEvent(new CustomEvent("gtui:reselect"));
  }
  function menu(open) {
    document.body.classList.toggle("wb-nav-open", open);
    $("wb-menu").setAttribute("aria-expanded", open ? "true" : "false");
    if (open) { var first = $("wb-activity").querySelector("a"); if (first) { first.focus(); } }
  }

  // ---- tabs -------------------------------------------------------------------------------------------------
  function focusTab(id) { var t = $("wb-tab-" + id); if (t) { t.focus(); } }
  function renderTabs() {
    var box = $("wb-tabs");
    var had = document.activeElement && box.contains(document.activeElement) ? active : null;
    clear(box);
    tabs.forEach(function (id) {
      var p = byId[id];
      var on = id === active;
      var wrap = el("div", "wb-tabwrap" + (on ? " on" : ""));
      wrap.setAttribute("role", "presentation");
      var t = el("button", "wb-tab");
      t.type = "button";
      t.id = "wb-tab-" + id;
      t.setAttribute("role", "tab");
      t.setAttribute("aria-selected", on ? "true" : "false");
      t.setAttribute("aria-controls", "wb-tp-" + id);
      t.tabIndex = on ? 0 : -1;
      t.title = p.label + ". Delete closes it; Alt+Shift+Left or Right moves it.";
      t.appendChild(frames[id] && frames[id].busy ? el("span", "gt-spin") : icon(p.icon));
      var lab = el("span", null, p.label);
      t.appendChild(lab);
      if (GTWB.isConsole(id)) {                                      // the status mark: after the name, beside the X
        var mk = el("span", "wb-act");
        mk.hidden = true;
        t.appendChild(mk);
      }
      if (cards[id]) {
        t.appendChild(el("span", "wb-badge", String(cards[id])));
        t.setAttribute("aria-label", p.label + ", " + cards[id] + " approval card" + (cards[id] > 1 ? "s" : "") + " waiting");
      }
      if ((extra[id] && extra[id].kind === "console") || id === "claude") {
        t.title = p.label + ". Right-click or double-click renames it; Delete closes it (a running session asks first: keep it or end it).";
        t.addEventListener("dblclick", function (ev) { ev.preventDefault(); rename(id, lab); });
        t.addEventListener("contextmenu", function (ev) { ev.preventDefault(); rename(id, lab); });
      }
      if (!((extra[id] && extra[id].kind === "console") || id === "claude")) {
        t.addEventListener("contextmenu", function (ev) { ev.preventDefault(); ctxOpen(ev, id); });
        t.title = p.label + ". Right-click for Pop out; Delete closes it; Alt+Shift+Left or Right moves it.";
      }
      if (frames[id] && frames[id].busy) { t.setAttribute("aria-busy", "true"); }
      t.addEventListener("click", function () {
        if (on) { reselectTab(); focusInput(id); return; }
        activate(id);
        // after activate(): its renderTabs() refocuses the tab button, so the input focus must come last
        focusInput(id);
      });
      t.addEventListener("keydown", function (ev) { tabKey(ev, id); });
      var x = el("button", "wb-tabx");
      x.type = "button";
      x.tabIndex = -1;
      x.title = "Close tab";
      x.setAttribute("aria-label", "Close tab: " + p.label);
      x.appendChild(icon("close"));
      x.addEventListener("click", function (ev) { ev.stopPropagation(); closeTab(id, false); });
      wrap.addEventListener("auxclick", function (ev) { if (ev.button === 1) { ev.preventDefault(); closeTab(id, false); } });
      // drag a tab to a new place in the strip; the order is saved like Alt+Shift+arrow (the layout record, never a setting)
      wrap.draggable = true;
      wrap.addEventListener("dragstart", function (ev) {
        dragId = id;
        try { ev.dataTransfer.effectAllowed = "move"; ev.dataTransfer.setData("text/plain", id); } catch (e) { /* some browsers refuse */ }
      });
      wrap.addEventListener("dragover", function (ev) { if (dragId && dragId !== id) { ev.preventDefault(); wrap.classList.add("dropto"); } });
      wrap.addEventListener("dragleave", function () { wrap.classList.remove("dropto"); });
      wrap.addEventListener("drop", function (ev) { ev.preventDefault(); wrap.classList.remove("dropto"); dropTab(id); });
      wrap.addEventListener("dragend", function () { dragId = null; });
      wrap.appendChild(t);
      wrap.appendChild(x);
      box.appendChild(wrap);
    });
    $("wb-empty").hidden = tabs.length > 0 || !nav.length;
    paintMarks();
    if (had && tabs.indexOf(had) >= 0) { focusTab(active); }
    syncNames();                                                     // a title that changed is saved on its session
  }
  // Draw each open console tab's status mark (its shape says the state, its colour how full the context is) in place:
  // the strip is never painted again from here, since that would close an open rename box and save a half-typed name.
  function paintMarks() {
    tabs.forEach(function (id) {
      if (!GTWB.isConsole(id)) { return; }
      var t = $("wb-tab-" + id);
      var sp = t ? t.querySelector(".wb-act") : null;
      if (!sp) { return; }
      var m = GTWB.statusOf(sess[id]);
      var act = m ? GTWB.actOf((sess[id] || {}).act) : "";
      var now = m ? act + "|" + m.shape + "|" + m.tone : "";
      var was = sp.hidden ? "" : (sp.getAttribute("data-act") || "") + "|" + (sp.getAttribute("data-shape") || "") + "|" +
        (sp.getAttribute("data-tone") || "");
      if (was === now) { return; }                                   // only when the act, shape or tone changed
      clear(sp);
      if (m) {
        if (act) { sp.setAttribute("data-act", act); } else { sp.removeAttribute("data-act"); }
        sp.setAttribute("data-shape", m.shape);
        sp.setAttribute("data-tone", m.tone);
        sp.title = m.words;
        sp.hidden = false;
      } else {
        sp.removeAttribute("data-act");
        sp.removeAttribute("data-shape");
        sp.removeAttribute("data-tone");
        sp.removeAttribute("title");
        sp.hidden = true;
      }
      if (t.querySelector("input")) { return; }                      // a rename box is open: the span only
      var p = byId[id], n = cards[id];
      if (!p) { return; }
      if (m || n) {
        t.setAttribute("aria-label", p.label + (m ? ", " + m.words : "") +
          (n ? ", " + n + " approval card" + (n > 1 ? "s" : "") + " waiting" : ""));
      } else {
        t.removeAttribute("aria-label");
      }
    });
  }
  function reselectTab() {
    var m = $("wb-main");
    m.classList.add("flash");
    setTimeout(function () { m.classList.remove("flash"); }, 300);
  }
  function tabKey(ev, id) {
    var i = tabs.indexOf(id), to = null;
    if (ev.altKey && ev.shiftKey && (ev.key === "ArrowLeft" || ev.key === "ArrowRight")) {
      ev.preventDefault();
      move(id, ev.key === "ArrowLeft" ? -1 : 1);
      return;
    }
    if (ev.key === "ArrowLeft") { to = i - 1; }
    else if (ev.key === "ArrowRight") { to = i + 1; }
    else if (ev.key === "Home") { to = 0; }
    else if (ev.key === "End") { to = tabs.length - 1; }
    else if (ev.key === "Delete") { ev.preventDefault(); closeTab(id, true); return; }
    if (to === null) { return; }
    ev.preventDefault();
    to = (to + tabs.length) % tabs.length;
    activate(tabs[to]);
    focusTab(tabs[to]);
  }
  var dragId = null;
  function dropTab(onto) {
    var from = dragId;
    dragId = null;
    if (!from || from === onto || tabs.indexOf(from) < 0 || tabs.indexOf(onto) < 0) { return; }
    var j = tabs.indexOf(onto);
    tabs.splice(tabs.indexOf(from), 1);
    tabs.splice(j, 0, from);
    renderTabs();
    say("Moved " + byId[from].label + " to position " + (j + 1) + " of " + tabs.length + ".");
    save();
  }
  function move(id, by) {
    var i = tabs.indexOf(id), j = i + by;
    if (j < 0 || j >= tabs.length) { say(byId[id].label + " is already at the " + (by < 0 ? "start" : "end") + "."); return; }
    tabs.splice(i, 1);
    tabs.splice(j, 0, id);
    renderTabs();
    focusTab(id);
    say("Moved " + byId[id].label + " to position " + (j + 1) + " of " + tabs.length + ".");
    save();
  }
  // A console tab's new name (the box, the right-click, or /rename in the console). The first Console keeps its own name
  // in this browser (an empty name puts "Console" back); an added console keeps it in the layout record (empty: ignored).
  function applyName(id, raw) {
    var v = String(raw || "").replace(/\s+/g, " ").trim().slice(0, 40);
    if (id === "claude" && byId.claude) {
      var def = (nav.filter(function (x) { return x.id === "claude"; })[0] || {}).label || "Console";
      lsSet(NAME1_KEY, v);
      byId.claude = { id: "claude", label: v || def, title: v || def, icon: byId.claude.icon };
      tell(frames[id], { gt: "name", q: byId.claude.label });
    } else if (v && extra[id] && byId[id]) {
      extra[id].label = v; byId[id].label = v; byId[id].title = v;
      tell(frames[id], { gt: "name", q: v });
    } else { return; }
    sendOwners.last = null;
    save();
    renderTabs();
  }
  // Save a tab's name on its session (POST /api/session/label). fresh: a session that just appeared takes the tab's
  // name, unless it already has one; a failure is then silent. An empty name clears the first Console's; elsewhere: ignored.
  function saveName(id, raw, fresh) {
    var sid = GTWB.nameTarget(sess[id], extra[id] ? extra[id].sid : id === "claude" ? con.sid : null);
    if (!sid) { return; }
    var v = String(raw || "").replace(/\s+/g, " ").trim().slice(0, 40);
    if (!v && id !== "claude") { return; }
    var body = { session_id: sid, label: v || null };
    if (fresh === true) { body.fresh = true; }
    function failed() {
      if (fresh !== true) { say("The name was not saved on the session; it shows on this tab only."); }
    }
    try {
      var p = G.send("/api/session/label", body);
      if (p && typeof p.then === "function") {
        p.then(function (r) { if (!r || r.status !== 200) { failed(); } }, failed);
      }
    } catch (e) { failed(); }
  }
  // The phone's title for a session is the title on its console tab, always (default names too). So every console
  // tab's current title is kept saved on the session it has now (POST /api/session/label, never "fresh"): when the
  // tab gets a session, when the title changes and when the session changes (a /clear, a restart, an attach).
  // nameSync[tab id] holds what was last sent: key (session id + title), ok (the server took it), busy (in flight),
  // n (failures in a row), at (no retry before this time), told (the failure was said once). A save that fails is
  // tried again for as long as the tab has that title and session: the wait doubles up to NAME_RETRY_MAX and never
  // ends, so a server that comes back or a console that unlocks gets the title without anyone doing anything.
  var nameSync = null;
  var NAME_RETRY_MAX = 30000, NAME_REPLY_MAX = 15000;
  function syncNames() {
    if (!nameSync) { nameSync = {}; }
    var ids = tabs.filter(function (k) { return GTWB.isConsole(k); });
    if (byId.claude && ids.indexOf("claude") < 0) { ids.push("claude"); }   // the docked Console has no tab in the strip
    Object.keys(nameSync).forEach(function (k) {
      if (ids.indexOf(k) < 0 && !nameSync[k].busy) { delete nameSync[k]; }
    });
    ids.forEach(syncName);
  }
  function syncName(id) {
    var p = byId[id];
    if (!p || !p.label) { return; }
    var sid = GTWB.nameTarget(sess[id], extra[id] ? extra[id].sid : id === "claude" ? con.sid : null);
    if (!sid) { return; }
    var label = String(p.label).replace(/\s+/g, " ").trim().slice(0, 40);
    if (!label) { return; }
    var key = sid + "\n" + label;
    var st = nameSync[id];
    if (!st) { st = nameSync[id] = { key: null, ok: false, busy: false, n: 0, at: 0, told: false, saved: null }; }
    if (st.key !== key) { st.key = key; st.ok = false; st.n = 0; st.at = 0; }
    if (st.ok || st.busy || Date.now() < st.at) { return; }
    var fresh = st.saved !== sid;                                    // a session not yet saved here keeps a name it has
    st.busy = true;
    var settled = false;
    function holds() {
      var p2 = byId[id];
      var s2 = GTWB.nameTarget(sess[id], extra[id] ? extra[id].sid : id === "claude" ? con.sid : null);
      var l2 = p2 && p2.label ? String(p2.label).replace(/\s+/g, " ").trim().slice(0, 40) : "";
      return s2 === sid && l2 === label;
    }
    function done(ok, data) {
      if (settled) { return; }
      settled = true;
      clearTimeout(timer);
      st.busy = false;
      if (ok) { st.saved = sid; }
      if (st.key !== key || !holds()) { setTimeout(syncNames, 0); return; }   // the title or the session changed meanwhile
      if (ok) {
        st.ok = true;
        st.n = 0;
        if (st.told) { st.told = false; say("The name of " + label + " is saved on its session again."); }
        if (fresh) {
          var kept = GTWB.keptName(label, data);
          if (kept) {
            applyName(id, kept);                                     // the tab takes the name its session already had
          } else if (data && typeof data === "object" && typeof data.name === "string" && data.name !== label &&
                     /^Console(?: \d+)?$/.test(data.name)) {
            st.ok = false;                                           // a default kept: save the tab's title once more, not fresh
            setTimeout(function () { syncName(id); }, 0);
          }
        }
        return;
      }
      st.n += 1;
      st.at = Date.now() + Math.min(NAME_RETRY_MAX, 2000 * Math.pow(2, Math.min(st.n - 1, 10)));
      if (!st.told) {
        st.told = true;
        say("The name of " + label + " is not saved on its session yet; this page keeps trying until it is.");
      }
    }
    var timer = setTimeout(function () { done(false); }, NAME_REPLY_MAX);   // a reply that never comes is a failure
    try {
      var body = { session_id: sid, label: label };
      if (fresh) { body.fresh = true; }
      var q = G.send("/api/session/label", body);
      if (q && typeof q.then === "function") {
        q.then(function (r) { done(!!r && r.status === 200, r ? r.data : null); }, function () { done(false); });
      } else {
        done(false);
      }
    } catch (e) { done(false); }
  }
  setInterval(function () {                                          // retries, and a session that changed quietly
    try { syncNames(); } catch (e) { /* the shell is not up yet: the next tick tries again */ }
  }, 2000);
  function rename(id, lab) {
    var box = el("input");
    box.type = "text";
    box.maxLength = 40;
    box.value = byId[id].label;
    box.setAttribute("aria-label", "New name for " + byId[id].label);
    lab.textContent = "";
    lab.appendChild(box);
    box.focus();
    box.select();
    var done = false;
    function finish(keep) {
      if (done) { return; }
      done = true;
      if (keep) { applyName(id, box.value); }                        // its renderTabs() saves the title (syncNames)
      renderTabs();
      focusTab(id);
    }
    box.addEventListener("keydown", function (ev) {
      ev.stopPropagation();
      if (ev.key === "Enter") { ev.preventDefault(); finish(true); }
      else if (ev.key === "Escape") { ev.preventDefault(); finish(false); }
    });
    box.addEventListener("click", function (ev) { ev.stopPropagation(); });
    box.addEventListener("blur", function () { finish(true); });
  }
  // a click on a console tab puts the cursor in that console's input field (the page focuses its input on { gt: "focus" })
  function focusInput(id) {
    if (!GTWB.isConsole(id)) { return; }
    var rec = frames[id];
    if (!rec || !rec.frame) { return; }
    try { rec.frame.focus(); } catch (e) { /* a frame not yet attached */ }
    tell(rec, { gt: "focus" });
  }
  function activate(id) {
    if (!byId[id]) { return; }
    if (tabs.indexOf(id) < 0) { tabs.push(id); }
    active = id;
    var rec = tabFrame(id);
    Object.keys(frames).forEach(function (k) { if (frames[k].tp) { frames[k].tp.hidden = k !== id; } });
    renderTabs();
    renderActivity();
    $("wb-where").textContent = byId[id].title;
    $("wb-help").href = GTWB.helpHref(GTWB.helpFor(id, byId[id]));
    document.title = byId[id].label + " - gt";
    syncTreeHere();
    if (byId[id] && !extra[id]) {
      try { history.replaceState(null, "", "/p/" + encodeURIComponent(id) + location.hash); } catch (e) { /* a sandboxed view */ }
    }
    save();
    placeConsole();
    return rec;
  }
  function dartJobsNow() {
    return new Promise(function (resolve) {
      var settled = false;
      function finish(names) {
        if (settled) { return; }
        settled = true;
        clearTimeout(timer);
        resolve(names);
      }
      var timer = setTimeout(function () { finish([]); }, 1500);
      try {
        G.read("/api/page/active").then(function (r) {
          if (!r || r.status !== 200 || !r.data || !Array.isArray(r.data.farm_jobs)) {
            finish([]);
            return;
          }
          var names = [];
          r.data.farm_jobs.forEach(function (row) {
            if (names.length < 20 && row && row.type === "DART" && row.active === true && typeof row.name === "string") {
              names.push(row.name);
            }
          });
          finish(names);
        }, function () { finish([]); });
      } catch (e) { finish([]); }
    });
  }
  function closeTab(id, byKey, sure) {
    var i = tabs.indexOf(id);
    if (i < 0) { return; }
    if (!sure && GTWB.isConsole(id)) {                   // every console tab, the first one too (owner, batch 3)
      var sx = sess[id] || {};
      function makeAsk(jobs, live) {
        var labels = {};
        Object.keys(sess).forEach(function (k) { labels[k] = byId[k] ? byId[k].label : ""; });
        var ask = GTWB.closeAsk({ label: byId[id].label, started: !!sx.started, state: sx.state, draft: !!sx.draft,
                                  window: !!sx.window, cards: cards[id] || 0, viewing: sx.viewing === true,
                                  running: sx.running && live ? sx.running : [], jobs: jobs,
                                  others: GTWB.sharedWith(sess, labels, id) });
        if (!ask) { closeTab(id, byKey, true); return; }
        askClose(ask, function (how) {
          if (how === "cancel") { if (byKey) { focusTab(id); } return; }
          if (how === "keep" || !ask.running) { closeTab(id, byKey, true); return; }   // the session runs on (server)
          tell(frames[id], { gt: "stop" });              // the console stops its own session (and its window)
          setTimeout(function () { closeTab(id, byKey, true); }, 400);
        });
      }
      if (sx.started && sx.state && sx.state !== "ended") {
        dartJobsNow().then(function (jobs) {
          if (tabs.indexOf(id) < 0) { return; }
          sx = sess[id] || {};
          makeAsk(jobs, !!(sx.started && sx.state && sx.state !== "ended"));
        });
      } else {
        makeAsk([], false);
      }
      return;
    }
    tabs.splice(i, 1);
    var label = byId[id] ? byId[id].label : id;
    dropFrame(id);
    if (extra[id]) { delete extra[id]; delete byId[id]; delete cards[id]; delete sess[id]; paintCards(); sendOwners(); }
    if (active === id) {
      active = null;
      if (tabs.length) { activate(tabs[Math.min(i, tabs.length - 1)]); }
      else { renderTabs(); renderActivity(); $("wb-where").textContent = ""; $("wb-help").href = GTWB.helpHref(""); save(); syncTreeHere(); }
    } else {
      renderTabs();
      save();
    }
    say("Closed " + label + ".");
    if (byKey) { if (active) { focusTab(active); } else { var a = $("wb-activity").querySelector("a"); if (a) { a.focus(); } } }
  }

  // The close dialog (in the page, never window.confirm): Close and keep the session running / Close and stop the
  // session / Cancel. The focus starts on Cancel (owner, batch 3), always; Esc cancels; Tab stays inside it. When
  // another tab is attached to the session: Keep it running for the other tab / End the session / Cancel.
  function askClose(ask, done) {
    var dlg = $("wb-close-dlg"), keep = $("wb-close-keep"), stop = $("wb-close-stop"), cancel = $("wb-close-cancel");
    var back = document.activeElement;
    $("wb-close-h").textContent = ask.title;
    var ul = $("wb-close-lines");
    clear(ul);
    ask.lines.forEach(function (l) { ul.appendChild(el("li", "", l)); });
    keep.hidden = !ask.running;
    keep.textContent = ask.keep || "Close and keep the session running";
    stop.textContent = ask.stop || (ask.running ? "Close and stop the session" : "Close");
    dlg.hidden = false;
    function end(how) {
      dlg.hidden = true;
      dlg.removeEventListener("keydown", key);
      [keep, stop, cancel].forEach(function (b) { b.onclick = null; });
      if (how === "cancel" && back && back.focus) { try { back.focus(); } catch (e) { /* gone */ } }
      done(how);
    }
    function key(ev) {
      if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); end("cancel"); return; }
      if (ev.key === "Tab") {
        var order = [keep, stop, cancel].filter(function (b) { return !b.hidden; });
        var i = order.indexOf(document.activeElement);
        ev.preventDefault();
        order[(i + (ev.shiftKey ? -1 : 1) + order.length) % order.length].focus();
      }
    }
    dlg.addEventListener("keydown", key);
    keep.onclick = function () { end("keep"); };
    stop.onclick = function () { end("stop"); };
    cancel.onclick = function () { end("cancel"); };
    $("wb-close-cancel").focus();
  }
  // Ctrl+W, a reload or another address cannot be caught by a page: while any console has a live session, a turn
  // running or an unsent draft (GTWB.unloadNeeded), a "beforeunload" handler asks the browser for its own leave-page question;
  // with none it is removed, so a reload asks nothing (owner, batch 3). body[data-unload] says which, for tests.
  function onUnload(ev) { ev.preventDefault(); ev.returnValue = ""; return ""; }
  var unloadSet = false;
  function syncUnload() {
    var want = GTWB.unloadNeeded(sess);
    if (want && !unloadSet) { window.addEventListener("beforeunload", onUnload); }
    if (!want && unloadSet) { window.removeEventListener("beforeunload", onUnload); }
    unloadSet = want;
    document.body.setAttribute("data-unload", want ? "armed" : "off");
  }
