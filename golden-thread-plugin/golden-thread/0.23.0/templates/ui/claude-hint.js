// Included into claude.html's script by gt_ui.render_page (page scope: $). The title-bar hint (owner request: hints in the
// title bar): the server picks it (gt_console_hints through gt_ui_session.stats); this only shows it and lets the x hide it.
  // The title-bar hint: the server's pick (gt_console_hints) for this session. The x hides that hint until the pick changes
  // (another hint, or none), so a dismissed hint does not come back every poll but a new need still shows.
  var hintHidden = "";
  function hintBox() {                                 // built on first use, right after the model chip in the title bar
    var box = $("cl-titlehint");                     // not "cl-hint": that is the prompt box's own description
    if (box) { return box; }
    box = document.createElement("span");
    box.id = "cl-titlehint"; box.className = "cl-hint"; box.hidden = true;
    box.setAttribute("role", "status"); box.setAttribute("aria-live", "polite");
    var t = document.createElement("span"), x = document.createElement("button");
    t.id = "cl-hint-text"; x.type = "button"; x.id = "cl-hint-x"; x.textContent = "\u00d7";
    x.title = "Hide this hint until something else needs your attention"; x.setAttribute("aria-label", "Hide this hint");
    box.appendChild(t); box.appendChild(x);
    $("cl-model").insertAdjacentElement("afterend", box);
    return box;
  }
  // how the last turn ended, from the log: "error", "stopped" (an interrupt, or the session ended) or "" (it finished)
  function howItEnded(list) {
    var out = "";
    (list || []).forEach(function (e) {
      if (!e) { return; }
      if (e.kind === "user" && e.cat !== "system") { out = ""; }
      else if (e.kind === "error") { out = "error"; }
      else if (((e.kind === "system" && (e.data || {}).subtype === "interrupted") || e.kind === "end") && out !== "error") { out = "stopped"; }
    });
    return out;
  }
  // The status chip beside the title: one of four words with its icon (design 23 item 4), from the session's state and,
  // once no turn runs, from how the last one ended. A stopped turn is none of the four (never "done"): no chip.
  function paintStateChip() {
    var how = sess.state === "idle" || sess.state === "ended" ? howItEnded(sess.store.list) : "";
    var box = $("cl-state-chip"), x = sess.id ? GTCON.statusOf(sess.state) : null;
    if (x && how) { x = how === "error" ? GTCON.statusOf("error") : null; }
    if (!box) {
      box = document.createElement("span");
      box.id = "cl-state-chip"; box.className = "cl-state-chip"; box.setAttribute("role", "status"); box.setAttribute("aria-live", "polite");
      $("cl-model").insertAdjacentElement("afterend", box);
    }
    box.hidden = !x;
    if (!x) { return; }
    box.setAttribute("data-tone", x.tone);
    box.textContent = x.icon + " " + x.word;
    box.title = x.key === "waiting" ? "The session needs an answer from you" : x.key === "running" ? "The session is working" : x.key === "done" ? "The session finished its turn" : "The session hit an error";
  }
  function paintHint(st) {
    paintStateChip();
    var box = hintBox(), h = st && st.hint && typeof st.hint.text === "string" ? st.hint : null;
    if (!h || h.id === hintHidden) { if (!h) { hintHidden = ""; } box.hidden = true; return; }
    box.hidden = false;
    box.setAttribute("data-level", h.level === "warn" ? "warn" : "info");
    $("cl-hint-text").textContent = (h.level === "warn" ? "Needs you: " : "Tip: ") + h.text;
    $("cl-hint-x").onclick = function () { hintHidden = h.id; box.hidden = true; };
  }
