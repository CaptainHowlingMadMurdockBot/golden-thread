  // --- the phone relay (gt-bridge): the chip, and pairing (the QR code only, behind Touch ID); never turns it on
  var phoneBtn = $("cl-phone"), phoneBox = $("cl-phone-box"), phoneT = null, phoneClose = null, phoneWatch = null;
  function phoneSay(t, warn) { var s = $("cl-phone-say"); s.textContent = t || ""; s.className = "gt-say" + (warn ? " warn" : ""); }
  function phoneChip() {
    G.read("/api/phone").then(function (r) {
      var d = r.data || {};
      phoneBtn.hidden = !d.bridge;
      phoneBtn.textContent = d.label || "Phone relay off";
      phoneBtn.classList.toggle("warn", !!d.on && !d.connected);
      $("cl-phone-now").textContent = (d.label || "") + (d.why && d.why !== "off" ? ": " + d.why : "") + ".";
      // A pairing box left open (the refusal with its Run button, the code row) closes itself once the phone is seen
      // (owner, 2026-11-19); while it waits, the chip is read again every 5 s.
      var cb = $("cl-phone-cmd");
      if (!phoneBox.hidden && d.connected && ((!cb.hidden && cb.dataset.kind === "pair") || !$("cl-phone-code-row").hidden)) {
        clear(cb); cb.hidden = true; $("cl-phone-code-row").hidden = true; phoneSay("Phone connected.");
        clearTimeout(phoneClose);
        phoneClose = setTimeout(function () { if (!phoneBox.hidden) { phoneOpen(false); } }, 2500);
      } else if (!phoneBox.hidden && !d.connected && !cb.hidden) {
        clearTimeout(phoneWatch);
        phoneWatch = setTimeout(phoneChip, 5000);
      }
    }).catch(function () {});
  }
  function phoneQr(svg) {
    var box = $("cl-phone-qr"), s = svg ? new DOMParser().parseFromString(svg, "image/svg+xml").documentElement : null;
    clear(box);
    if (s && s.nodeName === "svg") { s.setAttribute("width", "220"); s.setAttribute("height", "220"); box.appendChild(document.importNode(s, true)); }
  }
  function phoneOpen(open) {
    phoneBox.hidden = !open;
    phoneBtn.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) {
      var r = phoneBtn.getBoundingClientRect(), c = body.getBoundingClientRect();
      phoneBox.style.bottom = Math.max(4, c.bottom - r.top + 6) + "px";
      phoneChip();
      phoneBox.focus();
    } else { clearTimeout(phoneT); phoneQr(""); $("cl-phone-code-row").hidden = true; phoneSay(""); input.focus(); }
  }
  function phonePost(path, body, done) {
    return G.send(path, body || {}).then(function (r) {
      var d = r.data || {};
      if (r.status === 423) { phoneSay("The console is locked: open it again first.", true); return; }
      var cbox = $("cl-phone-cmd"); clear(cbox); cbox.hidden = true;
      if (r.status !== 200 || d.ok !== true) {
        phoneSay(d.error || d.message || ("Not done (HTTP " + r.status + ")."), true);
        if (d.command) { cbox.hidden = false; cbox.dataset.kind = "pair"; cbox.appendChild(copyRow(d.command, cbox, path === "/api/phone/setup" ? "Console: set up the phone" : "Console: pair a phone")); }   // Touch ID, then a Terminal runs the pairing
        return;
      }
      phoneSay(d.message || "Done.");
      if (done) { done(d); }
      phoneChip();
    }).catch(function () { phoneSay("The page could not reach its server.", true); });
  }
  function phoneWait(exp) {
    clearTimeout(phoneT);
    phoneT = setTimeout(function () {
      G.read("/api/phone/pair").then(function (r) {
        var st = (r.data || {}).state;
        if (st === "waiting" && Date.now() / 1000 < exp) { phoneWait(exp); return; }
        phoneQr("");
        if (st === "ready") { $("cl-phone-code-row").hidden = false; $("cl-phone-code").focus(); phoneSay("Type the six digits the phone shows."); }
        else { phoneSay("The pairing " + (st === "waiting" ? "expired" : st || "stopped") + ": start again.", true); }
      }).catch(function () { phoneWait(exp); });
    }, 5000);
  }
  $("cl-phone-pair").addEventListener("click", function () {
    phoneSay("Answer Touch ID on this Mac.");
    phonePost("/api/phone/pair", { rights: $("cl-phone-rights").value }, function (d) {
      phoneQr(d.svg);
      phoneSay("Scan it with your own phone only; it works for a few minutes.");
      phoneWait(d.expires_at || 0);
    });
  });
  $("cl-phone-setup").addEventListener("click", function () { phonePost("/api/phone/setup"); });
  $("cl-phone-ok").addEventListener("click", function () {
    phonePost("/api/phone/pair/confirm", { code: $("cl-phone-code").value.replace(/\s/g, "") }, function () { $("cl-phone-code-row").hidden = true; });
  });
  $("cl-phone-off").addEventListener("click", function () { phonePost("/api/phone/off"); });
  $("cl-phone-forget").addEventListener("click", function () { phonePost("/api/phone/unpair"); });
  $("cl-phone-close").addEventListener("click", function () { phoneOpen(false); });
  phoneBtn.addEventListener("click", function () { phoneOpen(phoneBox.hidden); });
  phoneBox.addEventListener("keydown", function (ev) { if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); phoneOpen(false); } });
  phoneChip();
  setInterval(function () { if (mode === "open" && !document.hidden) { phoneChip(); } }, 15000);
  function modeSay(sayBox, text, warn) {
    if (sayBox && !modeMenu.hidden) { sayBox.textContent = text; sayBox.className = "gt-say" + (warn ? " warn" : ""); }
    else if (warn) { say([el("span", null, text)], "warn"); }
    else { sayStatus(text); }
  }
  function setMode(m, sayBox) {
    if (!modeCanChange()) { sayStatus(sess.id ? "The session has ended: start a new one to change its mode." : "No session yet: the first message starts one in Ask."); return; }
    var cur = (sess.modeState || {}).mode || "ask", timed = GTCON.isTimed(m), name = GTCON.MODE_LABEL[m] || m, body = { session_id: sess.id, mode: m };
    if (cur === m) { modeSay(sayBox, "The session is in " + name + "."); if (!modeMenu.hidden) { paintModeMenu(); } return; }
    if (timed) { modeSay(sayBox, "Answer the Touch ID dialog on your screen to turn on " + name + ". Nothing changes until you do."); }
    G.send("/api/session/mode", body).then(function (r) {
      var d = r.data || {};
      if (r.status === 423) { onGate(d.gate); return; }
      if (r.status !== 200) { modeSay(sayBox, "Not changed: " + GTCON.plain(d.error || ("HTTP " + r.status)), true); return; }
      if (d.ok !== true) {                            // the presence check did not pass: still in the old mode
        modeSay(sayBox, "Not changed: " + (d.message || "the presence check did not pass") + " The session stays in " + GTCON.MODE_LABEL[cur] + ".", true);
        return;
      }
      sess.modeState = { mode: cur, pending: m, cli_mode: (sess.modeState || {}).cli_mode || null };
      sayStatus(timed ? "Turning on " + name + " for " + (d.minutes || (sess.window || {}).minutes || 30) + " minutes: " + modeLine(m) :
                m === "plan" ? "Switching to Plan: Claude plans and changes nothing." : "Switching to Ask: every call asks.");
      paintFooter();
      setTimeout(function () { readStats(true); }, 400);
      if (!modeMenu.hidden) { toggleModeMenu(false); }
    }).catch(function () { modeSay(sayBox, "Not changed: the page could not reach its server.", true); });
  }
  // Shift+Tab: Ask -> Accept edits -> Auto -> Plan -> Ask, as Claude Code cycles. Ask and Plan switch at once; a
  // timed mode opens the menu on its button (Enter turns it on, with Touch ID), and Shift+Tab again moves on.
  function cycle() {
    if (!sessionLive()) { sayStatus("No session yet: the first message starts one in Ask; Shift+Tab then cycles Ask, Accept edits, Auto and Plan."); return; }
    var from = (!modeMenu.hidden && sess.cycleAt) || modeNow().k;
    var next = GTCON.cycleMode(from, timedAvailable());
    if (GTCON.isTimed(next)) {
      if (modeMenu.hidden) { toggleModeMenu(true); }
      sess.cycleAt = next;
      var b = modeMenu.querySelector('[data-mode="' + next + '"]');
      if (b) { b.focus(); }
      $("cl-mode-say").className = "gt-say";
      $("cl-mode-say").textContent = GTCON.MODE_LABEL[next] + ": " + modeLine(next) + " Press Enter to turn it on (Touch ID), or Shift+Tab to go on.";
      return;
    }
    sess.cycleAt = null;
    if (!modeMenu.hidden) { toggleModeMenu(false); }
    setMode(next);
  }
