  // --- live feedback (owner, 2026-11-12): the echo and its tick, the activity line, "Done in", "Still working" ---
  // One turn at a time (a message typed while one runs is queued). sess.turn: {at, after, userSeq, key, state,
  // lastEv, echo, tickEl}. The echo is this page's own row until the session's "user" event for it arrives.
  var actBox = $("cl-activity"), actText = $("cl-act-text"), actOpen = $("cl-act-open");
  actOpen.addEventListener("click", function () {           // a waiting request whose card is not on screen
    checkApprovals();
    if (sess.card) { cardTell(); } else { refetchLog(); }
    paintActivity();
  });
  function beginTurn(text, starting) {
    if (sess.turn) { endTurn(true); }
    var row = el("div", "cl-row k-user cl-echo-row");
    row.appendChild(el("span", "cl-ts", clockOf(Date.now())));
    var gl = el("span", "cl-gl");
    gl.setAttribute("data-g", ">");
    row.appendChild(gl);
    var b = el("div", "cl-body");
    b.appendChild(el("span", "sr-only", "You: "));
    GTCON.segments(GTCON.mask(text, sess.shapes), pastes.texts().concat(sentPastes)).forEach(function (p) {
      b.appendChild(p.t === "chip" ? chipToggle(p.v, p.lines) : el("span", "cl-text", p.v));
    });
    var tick = el("span", "cl-tick", "");
    b.appendChild(tick);
    row.appendChild(b);
    localSeq += 1;
    var echo = { at: Date.now(), n: localSeq, node: row };
    local.push(echo);
    sess.turn = { at: Date.now(), after: starting ? 0 : sess.last, userSeq: 0, key: "", state: starting ? "starting" : "sending",
                  lastEv: Date.now(), echo: echo, tickEl: tick, starting: !!starting, text: GTCON.mask(text, sess.shapes) };
    tickTurn(sess.turn.state);
    paintOut(true);
    paintActivity();
  }
  function tickTurn(state) {
    var t = sess.turn;
    if (!t) { return; }
    if (state === "delivered" && t.state === "answering") { return; }          // never backwards
    if (state === "delivered" && t.starting && !t.userSeq) { state = "starting"; }   // the session is still coming up
    t.state = state;
    if (t.tickEl) { t.tickEl.textContent = GTCON.TICKS[state] || ""; }
  }
  function failTurn(why) {
    var t = sess.turn;
    if (!t) { return; }
    tickTurn("failed");
    if (!why && t.echo) { local = local.filter(function (x) { return x !== t.echo; }); paintOut(false); }
    sess.turn = null;
    paintActivity();
  }
  function seeTurn(evs) {
    var t = sess.turn;
    if (!t) { return; }
    t.lastEv = Date.now();
    evs.forEach(function (e) {
      if (!t.userSeq && e.kind === "user" && (e.seq || 0) > t.after) {
        t.userSeq = e.seq;
        t.key = keyOf(e);
        t.starting = false;
        if (t.echo) { local = local.filter(function (x) { return x !== t.echo; }); t.echo = null; }   // the real row takes over
        t.tickEl = null;
        if (t.state === "sending" || t.state === "starting") { t.state = "delivered"; }
      } else if (t.userSeq && (e.seq || 0) > t.userSeq && /^(assistant_text|thinking|tool_use)$/.test(e.kind)) {
        t.state = "answering";
      }
    });
    if (t.tickEl) { t.tickEl.textContent = GTCON.TICKS[t.state] || ""; }
  }
  // after each poll: a turn the session runs that this page did not send is followed too; an idle (or ended)
  // session after its "user" event ends the turn
  function turnState() {
    var t = sess.turn;
    var users = sess.store.list.filter(function (e) { return e.kind === "user"; }), u = users[users.length - 1];
    if (!t && sess.state === "running" && u) {
      var at = u ? tsOf(u) : null;
      sess.turn = { at: at || Date.now(), after: 0, userSeq: u ? u.seq : 0, key: u ? keyOf(u) : "", state: "answering",
                    lastEv: Date.now(), echo: null, tickEl: null, starting: false, text: String((u.data || {}).text || "") };
      paintActivity();
      return;
    }
    if (t && (sess.state === "ended" || (t.userSeq && sess.state === "idle"))) { endTurn(false); }
  }
  function endTurn(quiet) {
    var t = sess.turn;
    sess.turn = null;
    if (!t) { return; }
    var el0 = t.tickEl;
    if (el0) { el0.textContent = ""; }
    var key = t.key;
    if (key && rows[key] && rows[key].node) {
      Array.prototype.forEach.call(rows[key].node.querySelectorAll(".cl-tick"), function (n) { n.textContent = ""; });
    }
    if (!quiet) {
      var w = GTCON.turnEnd(sess.store.list, t.userSeq ? t.userSeq - 1 : t.after, (Date.now() - t.at) / 1000);
      var row = say([el("span", null, endWords(w, t))], w.tone === "warn" ? "warn" : null);
      if (w.tone === "done") { row.className += " k-done"; row.querySelector(".cl-gl").setAttribute("data-g", "✓"); }
    }
    paintSlashWait();
    paintActivity();
  }
  function paintActivity() {
    if (attActivity()) return;
    var t = sess.turn;
    actBox.hidden = !t;
    if (!t) { return; }
    var now = Date.now(), verb, ap = openNow();
    if (!view.show.progress) {                        // one plain line, named after what was sent: no tool, path or result
      verb = ap.length ? ((ap[0].data || {}).kind === "question" ? "Waiting for your answer" : "Waiting for your approval") :
        GTCON.simpleActivity(t.text, sess.projects, "Opening");
    } else if (!t.userSeq) { verb = t.starting || sess.starting ? "Starting the session" : "Sending"; }
    else { verb = GTCON.activityOf(sess.store.list, { approvals: ap.map(function (e) { return e.data; }) }); }
    var quiet = view.show.progress ? (now - t.lastEv) / 1000 : 0;
    var waiting = /^Waiting for your/.test(verb);
    if (waiting && !sess.card) { checkApprovals(); }             // the store has the request: the card, now
    var missing = waiting && !sess.card;
    actText.textContent = missing ? verb + ":" : GTCON.activityLine(verb, (now - t.at) / 1000, quiet);
    actOpen.hidden = !missing;
    actBox.classList.toggle("still", quiet >= GTCON.STILL_AFTER_S && !waiting);
  }
  setInterval(paintActivity, 1000);

  // --- the footer: stats chips in the strip, the usage line, the mode line, the running items ---------------
  var STATS_GAP = 1500, runningOpen = true;
  function paintAuto(until) {
    var n = $("cl-auto");
    if (!n) { return; }
    if (typeof until === "number" && isFinite(until) && until * 1000 > Date.now()) {
      var t = new Date(until * 1000);
      n.textContent = "gt-auto on until " + ("0" + t.getHours()).slice(-2) + ":" + ("0" + t.getMinutes()).slice(-2) +
                      ", continues by itself";
      n.hidden = false;
      return;
    }
    n.hidden = true;
    n.textContent = "";
  }
  function readStats(force) {
    readPhoneQueue();                                 // rides this poll, with its own longer gap (no timer of its own)
    if (!sess.id || (!force && Date.now() - sess.statsAt < STATS_GAP)) { return; }
    sess.statsAt = Date.now();
    var sid = sess.id;
    G.read("/api/session/stats?session_id=" + encodeURIComponent(sid)).then(function (r) {
      if (r.status !== 200 || sid !== sess.id) { return; }
      sess.stats = r.data;
      paintAuto(r.data.auto_until);
      paintModel(r.data.model);
      if (r.data.mode) { sess.modeState = r.data.mode; }
      if (r.data.usage) { sess.usage = r.data.usage; sess.usageAt = Date.now(); }
      paintFooter();
      setTimeout(report, 0);
    }).catch(function () {});
  }
  // The model this console's session runs on, beside the title ("local · ..." when it is a model on this Mac:
  // the console says so from its own configuration, never from what the model says about itself).
  function paintModel(m) {
    var n = $("cl-model"), w = typeof m === "string" && m ? GTCON.modelWord(m) : "";
    if (!n) { return; }
    n.hidden = !w;
    n.textContent = w;
    n.className = "cl-sp" + (/^local ·/.test(w) ? " warn" : "");
  }
  function modeNow() {
    if (att && att.on) { return GTCON.attachModeChip(att.mode); }   // the mode of the attached terminal session, read only
    return GTCON.modeChip(sess.modeState || { mode: "ask" }, Date.now() / 1000);
  }
  function paintFooter() {
    var st = footStats();
    paintHint(st);
    var chips = GTCON.statChips(st || {}), byK = {}, inPane = paneShown();
    chips.forEach(function (c) { if (!(inPane && c.k === "cache")) { byK[c.k] = c; } });
    var bar = byK.context && GTCON.contextBar(st.context_pct, (st || {}).context_tokens, (st || {}).context_points);
    if (byK.context && bar) { byK.context.t = bar.t; byK.context.tone = bar.tone; }   // the bar's own text and tone
    if (!inPane) { delete byK.context; }   // the usage line shows the bar; the chip stays only when the gt pane hides that line
    $("cl-usage").hidden = inPane;                    // weekly, context and cache are in the gt pane's foot then
    var wk = sess.usage || {};                        // and weekly stays in the strip, pane or not
    var wkStale = wk.stale === true;                  // the weekly window has reset: last known figure, no alert
    var alerts = wkStale ? [] : GTCON.usageAlerts(wk), wt = (alerts.filter(function (a) { return a.k === "weekly"; })[0] || {}).t;
    var wkNote = wkStale ? " (reset since" + (typeof wk.age_s === "number" ? ", " + Math.floor(wk.age_s / 3600) + " h old" : "") + ")" : "";
    if (inPane && wk.available && typeof wk.weekly_pct === "number") { byK.weekly = { t: wt || "weekly " + wk.weekly_pct + "%" + wkNote, tone: wkStale ? "" : GTCON.meterTone(wk.weekly_pct, wk.weekly_points) }; }
    paintPaneStats();
    var pts = (st || {}).context_points;
    Array.prototype.forEach.call(sessStatus.querySelectorAll("[data-slot]"), function (n) {
      var c = byK[n.getAttribute("data-slot")];
      n.hidden = !c;
      n.textContent = c ? c.t : "";
      n.className = "cl-sp" + (c && c.tone ? " t-" + c.tone : "");
      if (c && c.k === "context") { n.title = "How full the session's context is (warn from " + (pts ? pts[0] : 21) + "%, alert from " +
        (pts ? pts[1] : 25) + "%, from gt settings)"; }
      if (c && c.k === "cache") { n.title = "Share of the last turn read from the prompt cache"; }
    });
    var u = $("cl-usage-text");
    u.textContent = GTCON.usageLine(sess.usage, st);   // with the context bar: the chip is dropped while this line shows
    u.classList.toggle("t-warn", alerts.length > 0 || !!bar && bar.tone === "alert");   // while any alert holds; the words say it too
    u.parentNode.title = "weekly: your Claude plan's weekly allowance used, from gt-usage's last reading (the status line's); context and cache: this console's session";
    var line = $("cl-modeline"), chip = modeNow();
    line.hidden = !sessOn();
    var mc = $("cl-mode-chip");
    mc.textContent = "▸▸ " + chip.t;
    mc.className = "cl-modechip" + (chip.tone ? " " + chip.tone : "");
    mc.setAttribute("data-k", chip.k);
    var mchip = $("cl-model-chip"), mshown = st && st.model ? GTCON.modelWord(st.model) :
      (sess.modelPick || sess.modelDefault ? "next: " + modelLabel(sess.modelPick || sess.modelDefault)
        : sess.modelAsk ? "next: model asked first" : "next: Claude Code's default");   // always shown: it opens the picker
    mchip.hidden = !mshown;
    if (mchip.textContent !== mshown) { mchip.textContent = mshown; }
    paintBuild(st);
    paintRunning(st);
    paintSlashWait();
    if (!modeMenu.hidden) { paintModeMenu(); }
  }
  // the Build view: one line, only what is being built now (item, step, engine); hidden when nothing is
  function paintBuild(st) {
    var n = $("cl-build"), list = st && Array.isArray(st.building) && sess.state !== "ended" ? st.building : [];
    var t = list.map(function (b) { return [b.item, b.step, b.engine].filter(Boolean).join(" \u00b7 "); }).join(" | ");
    n.hidden = !t;
    n.textContent = n.title = t ? "Building: " + t : "";
  }
  function paintRunning(st) {
    var shown = ((st || {}).building || []).map(function (b) { return b.item; });   // those are in the Build view's line
    // this area lists this project's builds only: agents, shells and monitors are in the DART helpers pop-up
    var here = String((sess && sess.project) || (st || {}).project || "");
    var jobs = ((st || {}).dart_jobs || []).filter(function (j) {
      return !(j && j.state === "running" && shown.indexOf(j.title) >= 0) && !(j && here && j.project && String(j.project) !== here);
    });
    var box = $("cl-running"), list0 = GTCON.runningRows(Object.assign({}, st, { dart_jobs: jobs, agents: [], shells: 0 }));
    clear(box);
    box.hidden = !list0.length;
    if (!list0.length) { return; }
    list0.forEach(function (r) {
      if (r.main) {
        var m = el("button", "cl-run-main", (runningOpen ? "● " : "▸ ● ") + "main");
        m.type = "button";
        m.setAttribute("aria-expanded", runningOpen ? "true" : "false");
        m.title = runningOpen ? "Fold the running items" : "Show the running items";
        m.addEventListener("click", function () { runningOpen = !runningOpen; paintRunning(sess.stats); });
        box.appendChild(m);
        return;
      }
      if (!runningOpen) { return; }
      var row = el("div", "cl-run-row");
      row.appendChild(el("span", null, "○ " + r.kind));
      row.appendChild(el("span", "lbl", r.t));
      if (r.time) { row.appendChild(el("span", "tm", r.time)); }
      // a DART job's row opens that job on the Build page, as a background line with a job badge does
      if ((r.kind === "dart running" || r.kind === "dart queued") && /^[A-Za-z0-9._-]{1,80}$/.test(String(r.t || ""))) {
        var job = r.t;
        var openJob = function () {     // G.up is looked up at click time: it may arrive after the paint
          if (G && typeof G.up === "function") { G.up({ gt: "open", page: "active", job: job }); }
          else { location.href = G.link("active"); }
        };
        row.className = "cl-run-row cl-run-job";
        row.setAttribute("role", "button");
        row.tabIndex = 0;
        row.title = "Open this job on the Build page";
        row.style.cursor = "pointer";
        row.addEventListener("click", openJob);
        row.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openJob(); }
        });
      }
      box.appendChild(row);
    });
  }
  // the commands that wait for this turn: one line each above the message box, the command, its waiting words and a
  // remove button; a line goes when the next state no longer lists it, and an empty list draws nothing and takes no space
  // (Interrupt, Stop or a context cut that empties the list: the session's own words say so, no second message here)
  function paintSlashWait() {
    var UNQUEUE = "/api/session/unqueue", st = sess.stats || {};
    var list = Array.isArray(st.slash_queue) && sess.turn && sess.state !== "ended" ? st.slash_queue : [];
    list = list.filter(function (q) { return q && q.id && typeof q.command === "string" && q.command; });
    var said = paintSlashWait.said || (paintSlashWait.said = {});
    var box = paintSlashWait.box || $("cl-dslashwait");
    if (!box) {
      if (!list.length) { return; }
      box = el("div", "cl-dslashwait");
      box.id = "cl-dslashwait";
      box.setAttribute("aria-live", "polite");
      input.parentNode.insertBefore(box, input);
    }
    paintSlashWait.box = box;
    var sig = list.map(function (q) { return String(q.id) + "\n" + q.command + "\n" + (said[q.id] || ""); }).join("\n\n");
    if (box.getAttribute("data-sig") === sig) { return; }   // the same list: nothing redrawn, the focus stays where it is
    box.setAttribute("data-sig", sig);
    var keep = {};
    list.forEach(function (q) { keep[q.id] = true; });
    Object.keys(said).forEach(function (k) { if (!keep[k]) { delete said[k]; } });
    var hadFocus = box.contains(document.activeElement);
    clear(box);
    box.hidden = !list.length;
    list.forEach(function (q) {
      var cmd = q.command, row = el("div", "cl-dslashwait-row");
      if (said[q.id]) { row.textContent = said[q.id]; box.appendChild(row); return; }
      row.appendChild(el("span", "cl-dslashwait-cmd", cmd));
      row.appendChild(el("span", "cl-dim", " waits for this turn "));
      var b = el("button", "cl-dslashwait-remove", "Remove");
      b.type = "button";
      b.setAttribute("aria-label", "Remove " + cmd + " from the waiting list");
      b.title = "Take " + cmd + " off the waiting list";
      b.addEventListener("click", function () {
        if (b.disabled) { return; }
        b.disabled = true;
        G.post(UNQUEUE, { session_id: sess.id, id: q.id }).then(function (r) {
          var d = (r && r.data) || {};
          if (d.removed === false) {
            said[q.id] = "It already ran";
            row.textContent = said[q.id];
          } else if (d.removed !== true) { b.disabled = false; }   // the line goes when the next state no longer lists it
        }).catch(function () { b.disabled = false; });
      });
      row.appendChild(b);
      box.appendChild(row);
    });
    if (hadFocus && !box.contains(document.activeElement)) { input.focus(); }
  }

  // --- what the phone queued for this Mac (design-parity J17): one card per item, kept by id ------------------
  // The text was copied from a session's reply on the phone (a model wrote it), so the card never says the owner
  // asked for it. It runs only through G.runBox (the server's tiers and Touch ID). A card is built ONCE per id and
  // kept while the item is listed, so a run that is confirming, waiting on Touch ID, running or showing a refusal
  // keeps its box; only its age is updated. An item gone from the list (run or dismissed) loses its card.
  var PHONEQ_GAP = 15000, phoneQAt = 0, phoneQBusy = false, phoneCards = {};
  function readPhoneQueue() {
    if (phoneQBusy || Date.now() - phoneQAt < PHONEQ_GAP) { return; }
    phoneQAt = Date.now();
    phoneQBusy = true;
    G.read("/api/phone/queued").then(function (r) {
      phoneQBusy = false;
      if (!r || r.status !== 200 || !r.data) { return; }
      paintPhoneQueue(Array.isArray(r.data.items) ? r.data.items : []);
    }).catch(function () { phoneQBusy = false; });
  }
  function phoneQueueBox() {
    var n = $("cl-phoneq");
    if (n) { return n; }
    var r = $("cl-running");
    if (!r || !r.parentNode) { return null; }
    n = el("div", "cl-phoneq");
    n.id = "cl-phoneq";
    n.hidden = true;
    r.parentNode.insertBefore(n, r);
    return n;
  }
  function phoneAge(s) {
    if (typeof s !== "number" || !isFinite(s) || s < 0) { return ""; }
    if (s < 60) { return "just now"; }
    if (s < 3600) { return Math.floor(s / 60) + " min ago"; }
    if (s < 86400) { return Math.floor(s / 3600) + " h ago"; }
    return Math.floor(s / 86400) + " d ago";
  }
  function forgetPhoneCard(id) {
    var c = phoneCards[id];
    if (c && c.node && c.node.parentNode) { c.node.parentNode.removeChild(c.node); }
    delete phoneCards[id];
    var box = phoneQueueBox();
    if (box && !Object.keys(phoneCards).length) { box.hidden = true; }
  }
  function dropPhoneItem(id, btn) {
    if (typeof id !== "string" || !id) { return; }
    if (btn) { btn.disabled = true; }
    G.post("/api/phone/queued/drop", { id: id }).then(function (r) {
      if (btn) { btn.disabled = false; }
      if (r && r.status === 200) { forgetPhoneCard(id); }
    }).catch(function () { if (btn) { btn.disabled = false; } });
  }
  function phoneCard(it) {
    if (!it || typeof it.id !== "string" || typeof it.text !== "string") { return null; }
    var card = el("div", "cl-phoneq-card");
    var head = el("p", "cl-dim");
    head.appendChild(el("span", null, "Queued on your phone" + (it.phone ? " (" + it.phone + ")" : "") +
                                      ", copied from a session's reply. Read it before you run it."));
    var age = el("span", "cl-phoneq-age", "");
    head.appendChild(age);
    card.appendChild(head);
    card.appendChild(G.runBox(it.text, {
      title: "Queued on your phone, copied from a session's reply",
      session: typeof it.session === "string" ? it.session : "",
      onDone: function (res) {                        // dropped only after a run that succeeded; a refusal stays listed
        if (res === true || (res && res.ok === true)) { dropPhoneItem(it.id); }
      }
    }));
    var b = el("button", "cl-phoneq-dismiss", "Dismiss");
    b.type = "button";
    b.title = "Remove this from the phone's queue without running it";
    b.addEventListener("click", function () { dropPhoneItem(it.id, b); });
    card.appendChild(b);
    return { node: card, text: it.text, age: age };
  }
  function paintPhoneQueue(items) {
    if (!Array.isArray(items)) { return; }
    var box = phoneQueueBox();
    if (!box) { return; }
    var seen = {};
    items.forEach(function (it) {
      if (!it || typeof it.id !== "string" || !it.id || typeof it.text !== "string" || !it.text) { return; }
      seen[it.id] = true;
      var c = phoneCards[it.id];
      if (c && c.text !== it.text) { forgetPhoneCard(it.id); c = null; }   // never run old words under a new text
      if (!c) {
        c = phoneCard(it);
        if (!c) { return; }
        phoneCards[it.id] = c;
        box.appendChild(c.node);
      }
      var a = phoneAge(it.age_s), t = a ? " · " + a : "";
      if (c.age.textContent !== t) { c.age.textContent = t; }
    });
    Object.keys(phoneCards).forEach(function (id) { if (!seen[id]) { forgetPhoneCard(id); } });
    box.hidden = !Object.keys(phoneCards).length;
  }

  // --- the mode chip: Ask, Accept edits, Auto, Plan (POST /api/session/mode; the timed two ask for Touch ID) -----
  var modeMenu = $("cl-mode-menu"), modeChipBtn = $("cl-mode-chip");
  function timedAvailable() { return !!((sess.window || {}).available && sessionLive()); }
  function modeLine(m) {
    var got = ((sess.window || {}).modes || []).filter(function (x) { return x && x.id === m; })[0];
    return got && typeof got.line === "string" ? got.line : GTCON.MODE_LINE[m] || "";
  }
  function paintModeLines() {
    Array.prototype.forEach.call(modeMenu.querySelectorAll("[data-line]"), function (n) {
      n.textContent = modeLine(n.getAttribute("data-line"));
    });
    var w = sess.window || {};
    $("cl-mode-timed").textContent = "Accept edits and Auto are switched on with one click and stay on until you switch " +
      "back to Ask, the console locks or the session ends.";
    if (typeof w.always === "string" && w.always) {
      $("cl-mode-always").textContent = w.always + " Bypass permissions is never offered. Shift+Tab cycles Ask, Accept edits, Auto and Plan.";
    }
  }
  function toggleModeMenu(open) {
    if (open) {
      toggleMenu(false);
      if (!help.hidden) { toggleHelp(false); }
      modeMenu.hidden = false;
      var r = modeChipBtn.getBoundingClientRect(), c = body.getBoundingClientRect();
      modeMenu.style.bottom = Math.max(4, c.bottom - r.top + 6) + "px";
      modeChipBtn.setAttribute("aria-expanded", "true");
      $("cl-mode-say").textContent = "";
      paintModeMenu();
      modeMenu.focus();
    } else if (!modeMenu.hidden) {
      modeMenu.hidden = true;
      sess.cycleAt = null;
      modeChipBtn.setAttribute("aria-expanded", "false");
      input.focus();
    }
  }
  // what stands between the person and each mode, in plain words: the first thing missing (null when nothing is)
  function modeNeed(m) {
    var timed = GTCON.isTimed(m);
    if (!sess.id) { return "A mode applies to a running session. Send your first message to start one (it starts in Ask), then pick " + GTCON.MODE_LABEL[m] + "."; }
    if (sess.state === "ended") { return "This session has ended. Send a message to start a new one, then pick " + GTCON.MODE_LABEL[m] + "."; }
    if (timed && !timedAvailable()) {
      var w = sess.window || {};
      return (w.why || "Accept edits and Auto are not available here.") + (w.command ? " Run the command shown below once, then try again." : "");
    }
    return null;
  }
  // a click on a mode that cannot change yet: scroll the requirement into view and flash it
  function explainMode(m) {
    var box = $("cl-mode-need"), why = modeNeed(m);
    if (!why) { return; }
    box.textContent = why;
    box.hidden = false;
    box.classList.remove("cl-flash");
    void box.offsetWidth;                              // restart the highlight
    box.classList.add("cl-flash");
    try { box.scrollIntoView({ block: "center", behavior: "smooth" }); } catch (e) { box.scrollIntoView(); }
    box.focus({ preventScroll: true });
    var fix = $("cl-mode-fix");
    if (!fix.hidden) { setTimeout(function () { try { fix.scrollIntoView({ block: "nearest", behavior: "smooth" }); } catch (e) { /* the box stays where it is */ } }, 350); }
    setTimeout(function () { box.classList.remove("cl-flash"); }, 1700);
  }
  function paintModeMenu() {
    var chip = modeNow(), avail = timedAvailable(), why = (sess.window || {}).why;
    $("cl-mode-now").textContent = sess.id ? "Now: " + chip.t + "." : "No session yet: the first message starts one in Ask.";
    paintModeLines();
    Array.prototype.forEach.call(modeMenu.querySelectorAll("[data-mode]"), function (b) {
      var m = b.getAttribute("data-mode"), timed = GTCON.isTimed(m);
      b.setAttribute("aria-pressed", chip.k === m ? "true" : "false");
      var dis = !modeCanChange() || (timed && !avail);
      b.classList.toggle("cl-off", dis);
      b.setAttribute("aria-disabled", dis ? "true" : "false");
      var label = GTCON.MODE_LABEL[m] + (timed && chip.k !== m ? "\u2026" : "");
      var tip = timed ? (avail ? "Turn on " + GTCON.MODE_LABEL[m] + ": your Mac asks for Touch ID first" : (why || "not available here")) :
        "Switch to " + GTCON.MODE_LABEL[m] + " (no Touch ID)";
      // written only when it changed: a repaint on every status poll under the pointer flickers the button and its tooltip
      if (b.textContent !== label) { b.textContent = label; }
      if (b.title !== tip) { b.title = tip; }
    });
    var off = !avail && !!sess.window && sess.window.available === false;
    var nowin = $("cl-mode-nowin");
    nowin.hidden = avail || !why;
    nowin.textContent = why || "";
    // why they are greyed out, and the one step that turns them on: a terminal command in the shell's fix box
    var fix = $("cl-mode-fix"), cmd = (sess.window || {}).command;
    if (off && typeof cmd === "string" && cmd) {
      if (fix.getAttribute("data-cmd") !== cmd) {
        clear(fix);
        fix.appendChild(el("p", "cl-dim", "To switch Accept edits and Auto on, run this once at the Mac (it asks for Touch ID):"));
        fix.appendChild(G.runBox(cmd, { title: "Console: turn on Accept edits and Auto" }));
        fix.setAttribute("data-cmd", cmd);
      }
      fix.hidden = false;
    } else { fix.hidden = true; }
    // the standing requirement, written in the menu whenever some mode cannot change yet (a click on that mode flashes it)
    var needBox = $("cl-mode-need"), standing = modeNeed("acceptEdits") || modeNeed("ask");
    if (standing) { if (needBox.textContent !== standing) { needBox.textContent = standing; } needBox.hidden = false; }
    else { needBox.hidden = true; needBox.textContent = ""; }
  }
  modeChipBtn.addEventListener("click", function () { toggleModeMenu(modeMenu.hidden); });
  $("cl-model-chip").addEventListener("click", function () { toggleMenu(true, "cl-m-session"); });
  $("cl-m-mode").addEventListener("click", function () { toggleMenu(false); toggleModeMenu(true); });
  $("cl-mode-close").addEventListener("click", function () { toggleModeMenu(false); });
  modeMenu.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); toggleModeMenu(false); return; }
    if (ev.key === "Tab" && ev.shiftKey) { ev.preventDefault(); ev.stopPropagation(); cycle(); }
  });
  Array.prototype.forEach.call(modeMenu.querySelectorAll("[data-mode]"), function (b) {
    b.addEventListener("click", function () {
      if (b.getAttribute("aria-disabled") === "true") { explainMode(b.getAttribute("data-mode")); return; }
      setMode(b.getAttribute("data-mode"), $("cl-mode-say"));
    });
  });
  document.addEventListener("pointerdown", function (ev) {
    if (!modeMenu.hidden && !modeMenu.contains(ev.target) && !modeChipBtn.contains(ev.target)) { toggleModeMenu(false); }
  });
