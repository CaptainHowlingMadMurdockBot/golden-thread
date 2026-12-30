  // --- the sessions strip: one chip per running Claude session, full width across the top (owner, 2026-11-24) ---
  // Same mechanism as the gt pane: a per-browser pref (prefs.strip off|on, default off), a header button, a close x, a
  // settings switch and /gt-strip on|off|toggle. The rows are the attach picker's (/api/attach/sessions); a click attaches
  // through attachTo: read-only unless "type into it" is ticked, and never typing into a background (drone) session.
  // gt-strip-pure:begin
  var GTSTRIP = (function () {
  // "/gt-strip on|off|toggle" (alone: toggle) is answered by the page: the sessions strip across the top (this browser)
  function stripCommand(line) {
    var t = String(line || "");
    if (/^\s*\/gt-strip\s*$/i.test(t)) { return "toggle"; }
    var m = /^\s*\/gt-strip\s+(on|off|toggle)\s*$/i.exec(t);
    return m ? m[1].toLowerCase() : null;
  }
  // the strip's chips: waiting on you first, then running, then idle (stable by name); at most `max` shown, the rest counted
  function stripChips(rows, max) {
    var rank = function (r) { return r.waiting ? 0 : (r.state === "busy" || r.state === "running" ? 1 : 2); };
    var list = (Array.isArray(rows) ? rows : []).slice().sort(function (a, b) {
      return rank(a) - rank(b) || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
    });
    var n = max > 0 ? max : 8;
    return { shown: list.slice(0, n), more: Math.max(0, list.length - n), waiting: list.filter(function (r) { return r.waiting; }).length,
             running: list.filter(function (r) { return rank(r) < 2; }).length, total: list.length };
  }
  return { stripCommand: stripCommand, stripChips: stripChips };
  })();
  // gt-strip-pure:end
  // the strip's own markup is built here (not in claude.html) so that page stays under MAX_TEMPLATE
  var ss = { rows: [], seq: 0, timer: null }, ssBox = el("div", "cl-sessstrip"), ssList = el("div", "cl-ss-list");
  ssBox.id = "cl-sessstrip";
  ssBox.setAttribute("aria-label", "Running sessions");
  ssBox.hidden = true;
  ssList.id = "cl-ss-list";
  ssList.setAttribute("role", "list");
  var ssRw = el("label", "cl-ss-rw"), ssCk = el("input"), ssX = el("button", "ic");
  ssRw.title = "Off: follow only. On: what you type goes to it.";
  ssCk.type = "checkbox";
  ssCk.id = "cl-ss-rw";
  ssRw.appendChild(ssCk);
  ssRw.appendChild(document.createTextNode(" type into it"));
  ssX.type = "button";
  ssX.id = "cl-sessstrip-close";
  ssX.setAttribute("data-g", "\u00d7");
  ssX.title = "Close (/gt-strip off)";
  ssX.setAttribute("aria-label", "Close the sessions strip");
  [ssList, ssRw, ssX].forEach(function (n) { ssBox.appendChild(n); });
  var ssCols = document.querySelector(".cl-cols");
  ssCols.parentNode.insertBefore(ssBox, ssCols);
  function stripOn() { return prefs.strip === "on"; }
  function setStripOn(on) {
    setPref("strip", on ? "on" : "off");
    paintStrip();
    sayStatus(on ? "The sessions strip is on (/gt-strip off hides it)." : "The sessions strip is off (/gt-strip on shows it).");
  }
  function stripRoute(line) {                     // "/gt-strip ...": answered here, never sent to the model
    var c = GTSTRIP.stripCommand(line);
    if (!c) { return false; }
    input.value = "";
    grow();
    setStripOn(c === "toggle" ? !stripOn() : c === "on");
    return true;
  }
  function stripRead() {
    clearTimeout(ss.timer);
    ss.timer = null;
    if (!stripOn()) { return; }
    var mine = ++ss.seq;
    G.read("/api/attach/sessions").then(function (r) {
      if (mine !== ss.seq || !stripOn()) { return; }
      if (r.status === 200 && r.data) { ss.rows = GTCON.attachRows(r.data.sessions); }
      paintStrip();
    }).catch(function () {}).then(function () { if (mine === ss.seq && stripOn()) { ss.timer = setTimeout(stripRead, 5000); } });
  }
  function stripAttach(row) {
    var rw = ssCk.checked && row.kind !== "background" && row.sendable;
    var copy = {};
    Object.keys(row).forEach(function (k) { copy[k] = row[k]; });
    if (!rw) { copy.sendable = false; copy.why = row.kind === "background" ? "a background session is followed only" : "attached read-only from the strip: tick \"type into it\" to send"; }
    attachTo(copy);
  }
  function paintStrip() {
    var on = stripOn(), c = GTSTRIP.stripChips(ss.rows, 8);
    ssBox.hidden = !on;
    body.classList.toggle("ss-open", on);
    var btn = $("cl-strip-btn");
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    btn.classList.toggle("warn", c.waiting > 0);
    btn.title = "The sessions strip: " + c.running + " running" + (c.waiting ? ", " + c.waiting + " waiting on you" : "") + " (/gt-strip)";
    $("cl-strip-toggle").setAttribute("aria-pressed", on ? "true" : "false");
    $("cl-strip-toggle").textContent = on ? "Hide sessions strip" : "Show sessions strip";
    if (!on) { clear(ssList); return; }
    clear(ssList);
    if (!c.total) { ssList.appendChild(el("span", "cl-dim", "No running Claude sessions.")); }
    c.shown.forEach(function (row) {
      var b = el("button", "cl-ss-chip" + (row.waiting ? " waiting" : ""));
      b.type = "button";
      b.setAttribute("role", "listitem");
      b.setAttribute("aria-pressed", att.on && att.id === row.id ? "true" : "false");
      b.appendChild(el("span", "cl-ss-dot", row.waiting ? "●" : row.state === "busy" || row.state === "running" ? "▶" : "○"));
      b.appendChild(el("span", "cl-ss-name", row.name));
      b.appendChild(el("span", "cl-ss-note", row.stateWord + (row.folder ? " · " + row.folder : "")));
      b.title = (row.cwd ? row.cwd + "\n" : "") + "Follow it here" + (row.kind === "background" ? " (background: follow only)" : "");
      b.addEventListener("click", function () { stripAttach(row); });
      ssList.appendChild(b);
    });
    if (c.more) {
      // The page owns this opener; without it, keep the control as the active-page link.
      var more;
      if (typeof window.openWorkersPanel === "function") {
        more = el("button", "cl-ss-chip", "+" + c.more + " more");
        more.type = "button";
        more.title = "Open the workers panel";
        more.addEventListener("click", function () { window.openWorkersPanel(); });
      } else {
        more = el("a", "cl-ss-chip", "+" + c.more + " more");
        more.href = "/p/active";
        more.title = "The GT Live page lists every session";
      }
      ssList.appendChild(more);
    }
  }
  $("cl-strip-btn").addEventListener("click", function () { setStripOn(!stripOn()); });
  $("cl-strip-toggle").addEventListener("click", function () { toggleMenu(false); setStripOn(!stripOn()); });
  ssX.addEventListener("click", function () { setStripOn(false); input.focus(); });
  var ssWas = null;
  setInterval(function () { if (ssWas !== stripOn()) { ssWas = stripOn(); paintStrip(); if (ssWas) { stripRead(); } } }, 500);   // also follows a pref changed in another tab
