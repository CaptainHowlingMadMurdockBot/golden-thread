  // --- the approval card (0.23.0; owner, 2026-11-17: the browser's own modal dialog, in the top page) -----------------
  // A request that waits is not drawn in this page. It is SENT, as data, to the approval dialog of the top page
  // (GTUI.card, shell.html): the workbench's when this Console is in one of its frames (over the frame bridge), this
  // page's own when it is no frame. The dialog is the browser's own modal dialog: it is drawn above everything else
  // and nothing of the page behind it takes a key or a click. Its one guard (0.7 s visible, no held key) lives there.
  // This page keeps the request (sess.card), says it again every second while it waits (the dialog lets go of a
  // request that is no longer said), takes back what was chosen (cardChoice) and sends the decision: the decide
  // function is still the only way a decision leaves the page. Stop goes to the kill switch and Esc interrupts the turn
  // (the server denies what waits), both unguarded.
  var CARD_NO_DIALOG = "This browser cannot show the approval dialog (it has no modal dialog). Use a current browser; the request waits, and is denied when its time is over.";
  // the request as the dialog is sent it: data only, never a node of this page
  function cardData(d) {
    var pr = presetOf(sess.preset), simple = GTCON.plainLevel(view.level);
    // whole (the server's word): `rows` are exactly what runs; else there is no Allow and `input` (the log's copy) shows
    return { id: d.request_id, kind: d.cardKind, summary: d.summary, input: (d.input || {}).questions || !d.questions ? d.input : { questions: d.questions },
             rows: d.rows, whole: d.whole === true, open_first: d.open_first === true, reason: d.not_exact, agent: d.agent_id, expires: d.expires_at, name: CNAME,
             folder: typeof d.folder === "string" ? Array.from(d.folder).slice(0, 80).join("") : "",
             session_id: typeof d.session_id === "string" ? Array.from(d.session_id).slice(0, 8).join("") : "",
             tool: d.tool || (d.cardKind === "question" ? "AskUserQuestion" : d.cardKind === "plan" ? "ExitPlanMode" : "?"),
             path: d.blocked_path || (d.input || {}).blocked_path || "",
             ask: simple && d.cardKind === "tool" ? GTCON.plainAsk(d) : "",
             why: !simple && d.window_why ? "Still asks in " + GTCON.MODE_LABEL[(sess.modeState || {}).mode || "ask"] + ": " + d.window_why + ". " : "",
             preset: (pr.label || sess.preset || "?") + (pr.guards === false ? " (no gt guards)" : ""),
             many: openNow().length > 1, def: GTCON.cardStart(prefs.card, sess.cardDefault),   // the card default takes the focus
             locked: !!sess.cardLock, n: d.tries, note: d.note };
  }
  // say what waits (or that nothing does) to the dialog of the top page
  function cardTell() {
    // while the lock card (or "requests are off") or the idle question is up, the modal dialog is off the screen: it
    // would cover their buttons. Nothing is sent and the request is kept; the next second after they go shows it again
    var covers = typeof lockHost !== "undefined" && (!lockHost.hidden || !idleBack.hidden);
    var data = sess.card && !covers ? cardData(sess.card) : null;
    if (data && !G.card.can()) { sayStatus(CARD_NO_DIALOG, true); return; }
    if (G.up) { G.up({ gt: "card", card: data }); }
    else if (data) { G.card.ask(window, data, cardChoice); }
    else { G.card.drop(window); }
  }
  function showCard(d) {
    sess.card = d;
    d.cardKind = d.kind === "question" || d.kind === "plan" ? d.kind : "tool";
    d.tries = 0;                                    // how often a choice could not be recorded: the dialog then takes it again
    // shown again after a lock that lost the answer (sess.unrecorded): said, so it is not taken for a new request
    d.note = sess.unrecorded && sess.unrecorded === d.request_id ? "The console was locked, so your answer was not recorded. Answer again." : "";
    sess.cardLock = null;                           // a new card takes one choice again
    sess.cardAt = Date.now();
    clearInterval(sess.tick);
    sess.tick = setInterval(function () {
      var left = typeof d.expires_at === "number" ? d.expires_at - Date.now() / 1000 : Infinity;
      if (left <= 0) { clearInterval(sess.tick); setTimeout(function () { if (sess.card === d) { hideCard(); poll(); } }, 1500); }
      cardTell();                                   // still waiting: said again, so the dialog keeps it
    }, 1000);
    cardTell();
  }
  function hideCard() {
    clearInterval(sess.tick);
    var had = !!sess.card;
    sess.card = null;
    sess.cardLock = null;
    if (had) { cardTell(); }
  }
  // the reply did not record it: the dialog takes a choice again, after its guard, and says why
  function unlockCard(d, note) {
    if (sess.card !== d) { return; }
    sess.cardLock = null;
    d.tries += 1;
    d.note = note;
    cardTell();
  }
  // Esc (owner, 2026-11-25): interrupts a turn that runs, keeping the session and what it had written; else nothing
  function escTurn() { if (sessionLive() && sess.state !== "idle") { stopTurn("Esc"); } }
  // c: what the dialog was told ({id, choice, answers, via, how}); only for the request this page holds
  function cardChoice(c) {
    var d = sess.card;
    if (!c || typeof c !== "object" || !d || c.id !== d.request_id) { return; }
    if (c.choice === "stop") {
      if (c.how === "Esc") { hideCard(); stopTurn("Esc"); } else { killSwitch("button"); }
      return;
    }
    if (c.choice === "allow" || c.choice === "deny") { decide(c.choice === "allow", c); }
  if (c.choice === "reveal") { reveal(d); }
  }
  // the person asked to read a suspected credential: the real rows of this one request, held here and drawn, never logged
  function reveal(d) {
    function failed(why) {
      if (sess.card !== d) { return; }
      d.tries += 1;
      d.note = "Could not show it: " + why;
      cardTell();
    }
    G.send("/api/session/reveal", { session_id: sess.id, request_id: d.request_id }).then(function (r) {
      var out = r.data || {};
      if (r.status === 423) { sess.unrecorded = d.request_id; hideCard(); onGate(out.gate); return; }
      if (r.status !== 200 || !out.rows) { failed(out.error || ("HTTP " + r.status)); return; }
      if (sess.card === d) { d.rows = out.rows; cardTell(); }
    }).catch(function () { failed("The page could not reach its server."); });
  }
  window.addEventListener("gtui:card", function (ev) { cardChoice((ev.detail || {}).c); });
  function decide(allow, c) {
    var d = sess.card;
    if (!d || sess.cardLock) { return; }           // locked: one decision per card
    var body = GTCON.cardDecision(d, sess.cardAt, allow, Date.now());
    if (!body) { return; }
    body.session_id = sess.id;
    body.via = GTCON.decideVia(c.via);             // what pressed it: kept with the decision, shown in Everything
    if (allow && c.seen) { body.seen = c.seen; }   // the checksum of what the dialog received to draw
    if (allow && d.cardKind === "question") {
      if (!c.answers || typeof c.answers !== "object") { return; }
      body.answers = c.answers;
    }
    sess.cardLock = d.request_id;                  // locked until the reply: no second choice
    cardTell();
    G.send("/api/session/decide", body).then(function (r) {
      var out = r.data || {};
      // locked: nothing is approved and nothing is replayed; the request is remembered so its next showing says so
      if (r.status === 423) { sess.unrecorded = d.request_id; hideCard(); onGate(out.gate); return; }
      if (r.status === 409 && GTCON.decidedElsewhere(out.error)) {   // the same session in another tab answered first
        if (sess.unrecorded === d.request_id) { sess.unrecorded = null; }
        sess.cancelled = sess.cancelled || {};
        sess.cancelled[d.request_id] = true;
        if (sess.card === d) { hideCard(); }
        say([el("span", "cl-dim", GTCON.DECIDED_ELSEWHERE)]);
        sayStatus(GTCON.DECIDED_ELSEWHERE);
        poll();
        return;
      }
      if (r.status !== 200) { unlockCard(d, "Not recorded: " + (out.error || ("HTTP " + r.status))); return; }
      if (sess.unrecorded === d.request_id) { sess.unrecorded = null; }   // recorded: the lost answer is made good
      sess.cancelled = sess.cancelled || {};
      sess.cancelled[d.request_id] = true;         // decided here: never shown again while its record is on the way
      if (sess.card === d) { hideCard(); }         // (the next request may already be up: a late reply does not take it down)
      poll();
    }).catch(function () { unlockCard(d, "The page could not reach its server."); });
  }
