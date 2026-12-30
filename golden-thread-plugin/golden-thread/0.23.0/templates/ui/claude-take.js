// claude-take.js (0.23.0; owner, 2026-12-05): included into claude.html. /gt:gt-console records a terminal session to
// move here; the server says whether it still runs, and this starts a console session that carries it on.
  // say that it waits, then carry it on once it has ended
  var takeSaid = "";
  function takeLine2(words, more) {
    var stop = el("button", null, "Cancel the move");
    stop.type = "button";
    stop.addEventListener("click", function () {
      stop.disabled = true;
      G.send("/api/session/take", { cancel: true }).then(function () { sayStatus("The move was cancelled."); });
    });
    var parts = [el("span", null, words)];
    if (more) { parts.push(more); }
    parts.push(stop);
    say(parts);
  }
  // A busy tab opens a new console tab by itself, once per move; that tab's own pollTake finds the move and starts it.
  // The mark "a tab was opened for this move" is shared by every console tab (localStorage) and is read from there on
  // every poll: this tab keeps no copy of its own while storage works, so a tab that was hidden while the move
  // finished can never hold a stale one. takeMem stands in only when storage itself cannot be used.
  var TAKE_MARK = "gt_ui_take_opened", takeMem = "", takeTried = "";
  function takeMarkRead() {
    try { var v = localStorage.getItem(TAKE_MARK); return v === null ? "" : String(v); } catch (e) { return takeMem; }
  }
  function takeMarkWrite(id) {
    try { localStorage.setItem(TAKE_MARK, id); takeMem = ""; } catch (e) { takeMem = id; }
  }
  // only: clear it only when it is the mark of that move; without it, any mark goes
  function takeMarkClear(only) {
    if (only && takeMarkRead() !== only) { return; }
    takeMem = "";
    try { localStorage.removeItem(TAKE_MARK); } catch (e) { /* storage is off: the memory copy is cleared above */ }
  }
  // The "Open it in a new tab" button of a busy tab. A click writes the shared mark first, so a second busy tab that shows
  // the same button cannot open another tab for this move. The mark is given back, and the button works again, when the
  // workbench refuses (G.up throws, answers false or rejects) or when no tab has taken the move within 15 s (a tab or
  // session cap blocked it). It sends no session id: the new tab's own pollTake finds the move and starts it.
  function takeOpenButton(id) {
    var b = el("button", null, "Open it in a new tab");
    b.type = "button";
    function fail() {
      takeMarkClear(id);
      b.disabled = false;
      sayStatus("The new console tab could not be opened. You can try again.");
    }
    b.addEventListener("click", function () {
      if (b.disabled) { return; }
      b.disabled = true;
      if (takeMarkRead() === id) { sayStatus("Another tab is already opening a console for this move."); return; }
      takeMarkWrite(id);
      var r;
      try { r = G.up({ gt: "newconsole" }); } catch (e) { fail(); return; }
      if (r === false) { fail(); return; }
      if (r && typeof r.then === "function") { r.then(function (v) { if (v === false) { fail(); } }, function () { fail(); }); }
      var h = setTimeout(function () {
        if (takeMarkRead() === id) {
          takeMarkClear(id);
          b.disabled = false;
          sayStatus("No new console tab took the move. You can try again.");
        }
      }, 15000);
      if (h && typeof h.unref === "function") { h.unref(); }
    });
    return b;
  }
  function pollTake() {
    // the move this tab started to carry on now runs here: it is finished, so the same session can be moved again
    if (takeTried && sessionLive()) { takeMarkClear(takeTried); takeTried = ""; }
    if (G.hasToken === false || document.visibilityState !== "visible" || !sessOn() || sess.starting) { return; }
    G.read("/api/session/take").then(function (r) {
      if (r.status !== 200 || !r.data) { return; }
      var t = r.data.take || null;
      if (!t) {                                                   // no move waits: the next one, of any session, starts fresh
        if (takeMarkRead()) { takeMarkClear(); }
        takeSaid = "";
        return;
      }
      var short = t.id.slice(0, 8), busy = sessionLive() || !!sess.viewing;
      var now = t.id + (t.error ? "e" : t.live ? "w" : busy ? "b" : "go");
      if (sess.starting) { return; }
      // not ready (an error, or the terminal still runs): no tab opened earlier can be carrying this move on
      if (t.error || t.live) { takeMarkClear(t.id); }
      if (now === takeSaid) { return; }                           // said or tried once for this state
      takeSaid = now;
      if (t.error) { takeLine2("Terminal session " + short + " cannot move here: " + GTCON.plain(t.error)); return; }
      if (t.live) { takeLine2("Moving terminal session " + short + " here: " + GTCON.plain(t.live) + ". Type /exit there; it carries on here by itself."); return; }
      if (busy) {
        if (takeMarkRead() === t.id) { return; }                  // another tab is opening the new console for this move
        if (typeof G.up === "function") {
          takeLine2("Terminal session " + short + " is ready to move here. This tab is busy with its own session.", takeOpenButton(t.id));
        } else {
          takeLine2("Terminal session " + short + " is ready to move here. Open a new console tab to carry it on.");
        }
        return;
      }
      takeTried = t.id;
      startSession("", { resume: t.id });
    }).catch(function () {});
  }
  setInterval(pollTake, 3000);
