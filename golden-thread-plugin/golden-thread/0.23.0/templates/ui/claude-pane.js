// Included into claude.html's script at its include marker by gt_ui.render_page (so it runs in the page's own scope:
// G, el, clear, $, sess, gp, gpBox, pe, paintPane, paneRun, sayStatus, onGate, load). It is the gt pane's two editors,
// [ Arrange ] and [ Update Actions ] (owner, 2026-11-16), kept out of claude.html so that page stays under MAX_TEMPLATE.
// The page rules (template_problems) apply to this file as to the page.
  // gt-pane-pure:begin
  var GTPANE = (function () {
  // The server holds the same rules and is the one that decides (gt_ui.py pane_check_list, pinned equal to gt-pane's);
  // these only keep the page from sending what is refused.
  var PANE_MAX = 12, PANE_LABEL_MAX = 22, PANE_PROMPT_MAX = 500;
  var PANE_BAD = /[\u0000-\u001f\u007f-\u009f\u2028\u2029\u202a-\u202e\u2066-\u2069]/;
  function paneCheck(list) {                      // -> "" when the list is one the pane accepts, else one plain sentence
    if (!Array.isArray(list) || !list.length) { return "The pane needs at least one button."; }
    if (list.length > PANE_MAX) { return "The pane holds at most " + PANE_MAX + " buttons."; }
    for (var i = 0; i < list.length; i++) {
      var b = list[i], n = "Button " + (i + 1) + ": ";
      if (!b || typeof b.label !== "string" || !b.label.trim()) { return n + "the label cannot be empty."; }
      if (typeof b.prompt !== "string" || !b.prompt.trim()) { return n + "the words it sends cannot be empty."; }
      if (PANE_BAD.test(b.label) || PANE_BAD.test(b.prompt)) { return n + "no line breaks or control characters (one line of plain words)."; }
      if (Array.from(b.label).length > PANE_LABEL_MAX) { return n + "the label is over " + PANE_LABEL_MAX + " characters."; }
      if (Array.from(b.prompt).length > PANE_PROMPT_MAX) { return n + "the words it sends are over " + PANE_PROMPT_MAX + " characters."; }
    }
    return "";
  }
  function paneCopy(list) { return (Array.isArray(list) ? list : []).map(function (b) { return { label: b.label, prompt: b.prompt }; }); }
  // The Update Actions draft is a list of ITEMS: a kept button of the saved list ({keep: its position, orig: the words the
  // page was shown, mask: which of its two texts the page was shown hidden}) with any edits, or a new button (keep null).
  // Only what was typed travels (panePayload): a kept button is sent as its position, so the server copies its words
  // from the file and text the page was shown hidden or cleaned is never written back.
  function paneItems(buttons, masked, fields) {
    return (Array.isArray(buttons) ? buttons : []).map(function (b, i) {
      var f = Array.isArray(fields) && Array.isArray(fields[i]) ? fields[i] : null;
      var all = Array.isArray(masked) && masked.indexOf(i) >= 0;
      return { label: b.label, prompt: b.prompt, keep: i, orig: { label: b.label, prompt: b.prompt },
               mask: { label: f ? !!f[0] : all, prompt: f ? !!f[1] : all } };
    });
  }
  function paneFromDefaults(list) {
    return paneCopy(list).map(function (b) { return { label: b.label, prompt: b.prompt, keep: null, orig: null, mask: { label: false, prompt: false } }; });
  }
  function paneEdit(items, i, field, value) {
    var out = items.map(function (x) { return Object.assign({}, x); });
    if (out[i] && (field === "label" || field === "prompt") && !(out[i].mask && out[i].mask[field])) { out[i][field] = String(value); }
    return out;
  }
  function paneAdd(items) {                       // a blank button at the end (it must be filled in to save); never a thirteenth
    var out = items.map(function (x) { return Object.assign({}, x); });
    if (out.length < PANE_MAX) { out.push({ label: "", prompt: "", keep: null, orig: null, mask: { label: false, prompt: false } }); }
    return out;
  }
  function paneRemove(items, i) {                 // never down to no button (the pane needs one)
    var out = items.map(function (x) { return Object.assign({}, x); });
    if (out.length > 1 && i >= 0 && i < out.length) { out.splice(i, 1); }
    return out;
  }
  function paneSent(it, field) { return it.keep === null || it.keep === undefined || it[field] !== it.orig[field]; }
  function paneCheckItems(items) {                // the checks on what will be SENT (a kept, unedited text is the file's own)
    if (!Array.isArray(items) || !items.length) { return "The pane needs at least one button."; }
    if (items.length > PANE_MAX) { return "The pane holds at most " + PANE_MAX + " buttons."; }
    return paneCheck(items.map(function (it) {
      return { label: paneSent(it, "label") ? it.label : "x", prompt: paneSent(it, "prompt") ? it.prompt : "x" };
    }));
  }
  function panePayload(base, items) {
    return { base: base, buttons: items.map(function (it) {
      if (it.keep === null || it.keep === undefined) { return { label: it.label, prompt: it.prompt }; }
      var o = { keep: it.keep };
      if (it.label !== it.orig.label) { o.label = it.label; }
      if (it.prompt !== it.orig.prompt) { o.prompt = it.prompt; }
      return o;
    }) };
  }
  function paneChanged(items, buttons) {          // does saving this draft change anything?
    var same = items.map(function (x, i) { return { keep: i }; });
    return JSON.stringify(panePayload("", items).buttons) !== JSON.stringify(same) || items.length !== (buttons || []).length;
  }
  // The list changed under an open editor (the terminal pane, another tab): carry the draft over. A kept button follows
  // its words to where the file now holds them (else the same position when one of its texts still matches), keeps the
  // user's own edits and takes the file's new words for what was not edited; a button the file no longer holds becomes
  // a new button when the user edited it (else it is dropped); new buttons stay; buttons new on disk are appended.
  function paneRebase(items, oldB, newB, fields) {
    var used = {}, match = items.map(function () { return -1; }), out = [], lost = [];
    function same(a, b) { return a.label === b.label && a.prompt === b.prompt; }
    items.forEach(function (it, k) {
      if (it.keep === null || it.keep === undefined) { return; }
      for (var j = 0; j < newB.length; j++) { if (!used[j] && same(it.orig, newB[j])) { used[j] = 1; match[k] = j; return; } }
    });
    items.forEach(function (it, k) {
      if (it.keep === null || it.keep === undefined || match[k] >= 0) { return; }
      var j = it.keep;
      if (j < newB.length && !used[j] && (newB[j].label === it.orig.label || newB[j].prompt === it.orig.prompt)) { used[j] = 1; match[k] = j; }
    });
    items.forEach(function (it, k) {
      if (it.keep === null || it.keep === undefined) { out.push(Object.assign({}, it)); return; }
      var j = match[k];
      if (j < 0) {
        if (it.label !== it.orig.label || it.prompt !== it.orig.prompt) {
          out.push({ label: it.label, prompt: it.prompt, keep: null, orig: null, mask: { label: false, prompt: false } });
        } else { lost.push(it.orig); }
        return;
      }
      var f = Array.isArray(fields) && Array.isArray(fields[j]) ? fields[j] : [false, false];
      out.push({ label: it.label === it.orig.label ? newB[j].label : it.label, prompt: it.prompt === it.orig.prompt ? newB[j].prompt : it.prompt,
                 keep: j, orig: { label: newB[j].label, prompt: newB[j].prompt }, mask: { label: !!f[0], prompt: !!f[1] } });
    });
    newB.forEach(function (b, j) {
      if (used[j]) { return; }
      for (var q = 0; q < oldB.length; q++) { if (same(oldB[q], b)) { return; } }   // the user removed it: it stays removed
      var f = Array.isArray(fields) && Array.isArray(fields[j]) ? fields[j] : [false, false];
      out.push({ label: b.label, prompt: b.prompt, keep: j, orig: { label: b.label, prompt: b.prompt }, mask: { label: !!f[0], prompt: !!f[1] } });
    });
    return { items: out, lost: lost };
  }
  // Arrange mode, the terminal pane's own reducer (pane_core.js arrangeReduce): pick a button, move it, Done saves.
  // Each item remembers where it started, so Done sends the order as positions of the saved list, never any text.
  function arrangeStart(list) {
    return { items: (Array.isArray(list) ? list : []).map(function (b, i) { return { label: b.label, prompt: b.prompt, from: i }; }),
             selected: null, dirty: false };
  }
  function arrangeReduce(state, a) {
    var items = state.items, sel = state.selected;
    function moved(to) {
      var out = items.slice(), one = out.splice(sel, 1)[0];
      out.splice(to, 0, one);
      return { items: out, selected: to, dirty: true };
    }
    switch (a && a.type) {
      case "select":
        if (!Number.isInteger(a.index) || a.index < 0 || a.index >= items.length) { return state; }
        return { items: items, selected: sel === a.index ? null : a.index, dirty: state.dirty };
      case "up": case "down": case "top": case "bottom": {
        if (sel === null) { return state; }
        var to = a.type === "up" ? sel - 1 : a.type === "down" ? sel + 1 : a.type === "top" ? 0 : items.length - 1;
        if (to < 0 || to >= items.length || to === sel) { return state; }
        return moved(to);
      }
      default: return state;
    }
  }
  function arrangeOrder(state) { return state.items.map(function (x) { return x.from; }); }
  return { MAX: PANE_MAX, paneCheck: paneCheck, paneCheckItems: paneCheckItems, paneEdit: paneEdit, paneAdd: paneAdd,
           paneRemove: paneRemove, paneCopy: paneCopy, paneItems: paneItems, paneFromDefaults: paneFromDefaults,
           panePayload: panePayload, paneChanged: paneChanged, paneRebase: paneRebase,
           arrangeStart: arrangeStart, arrangeReduce: arrangeReduce, arrangeOrder: arrangeOrder };
  })();
  // gt-pane-pure:end
  // The two pieces of markup, built here (text only): the arrange bar above the links, and the editor dialog.
  (function () {
    function btn(id, text, title, cls) {
      var b = el("button", cls || null, text);
      b.type = "button"; b.id = id; if (title) { b.title = title; }
      return b;
    }
    var bar = el("div", "cl-gp-arr");
    bar.id = "cl-gp-arrbar"; bar.hidden = true;
    bar.setAttribute("role", "group"); bar.setAttribute("aria-label", "Arrange the buttons");
    bar.appendChild(el("span", "cl-dim", "Pick a button, then move it (arrow keys, Home and End work too)."));
    [["cl-gp-up", "Up", "Move the picked button up (arrow up)"], ["cl-gp-down", "Down", "Move the picked button down (arrow down)"],
     ["cl-gp-top", "Top", "Move the picked button to the top (Home)"], ["cl-gp-bottom", "Bottom", "Move the picked button to the bottom (End)"]]
      .forEach(function (x) { bar.appendChild(btn(x[0], x[1], x[2])); });
    bar.appendChild(btn("cl-gp-done", "Done", "Save this order (no Touch ID: no words change)", "primary"));
    bar.appendChild(btn("cl-gp-cancel", "Cancel", "Leave the order as it was (Esc)"));
    $("cl-gp-arrange").parentNode.insertBefore(bar, $("cl-gp-arrange"));
    var dlg = el("div", "cl-help cl-pane-ed");
    dlg.id = "cl-pane-ed"; dlg.tabIndex = -1; dlg.hidden = true;
    dlg.setAttribute("role", "dialog"); dlg.setAttribute("aria-labelledby", "cl-pane-ed-h");
    var h = el("h2", null, "Update Actions");
    h.id = "cl-pane-ed-h";
    dlg.appendChild(h);
    dlg.appendChild(el("p", "cl-dim", "Each button has a label (22 characters at most) and the words it sends when pressed (500 at most, one line). Up to 12 buttons. What a button sends is typed into your session as if you wrote it, so saving a change asks for Touch ID. To only move buttons, use Arrange."));
    var rows = el("div", "cl-ped-rows");
    rows.id = "cl-pane-ed-rows"; rows.setAttribute("role", "group"); rows.setAttribute("aria-label", "Your buttons");
    dlg.appendChild(rows);
    var mid = el("div", "cl-row-btns");
    mid.appendChild(btn("cl-pane-ed-add", "Add a button"));
    var role = el("select");
    role.id = "cl-pane-ed-role"; role.setAttribute("aria-label", "Whose defaults to reset to");
    mid.appendChild(role);
    mid.appendChild(btn("cl-pane-ed-reset", "Reset to defaults", "Fill the list with that role's buttons; nothing is saved until you review and save"));
    dlg.appendChild(mid);
    var say = el("span", "gt-say");
    say.id = "cl-pane-ed-say"; say.setAttribute("role", "status"); say.setAttribute("aria-live", "polite");
    dlg.appendChild(say);
    var conf = el("div");
    conf.id = "cl-pane-ed-confirm";
    dlg.appendChild(conf);
    var foot = el("div", "cl-row-btns");
    foot.appendChild(btn("cl-pane-ed-save", "Review and save", null, "primary"));
    foot.appendChild(btn("cl-pane-ed-close", "Close"));
    foot.appendChild(btn("cl-pane-ed-ask", "Ask Claude instead", "Types a request into this console's session instead; nothing here is saved", "cl-gp-link"));
    dlg.appendChild(foot);
    $("cl-phone-box").parentNode.insertBefore(dlg, $("cl-phone-box"));
  })();
  // --- the pane editor (owner, 2026-11-16): [ Arrange ] and [ Update Actions ] change the same buttons.json the terminal
  // pane reads, through the server (gt_ui.py, "CONSOLE PANE EDITOR"); nothing here asks the session.
  //  Arrange: pick a button, move it (Up, Down, Top, Bottom or the arrow keys, Home, End; the digit keys pick), Done
  //  sends the NEW ORDER as positions of the saved list (no word travels; cosmetic, so no Touch ID), Cancel or Esc drops it.
  //  Update Actions: a dialog with a row per button (label, the words it sends, remove), Add and Reset to defaults;
  //  Review and save is the gated change (G.change: the exact before and after, then Touch ID bound to its hash).
  //  Every text is set with textContent or .value, never as markup.
  function paneEditor() { return sess.pane && sess.pane.editor ? sess.pane.editor : { state: "missing", base: "", buttons: [], why: "", defaults: {}, limits: {} }; }
  function paneFollow(d) {                          // the server's answer to a save: what the file holds now, as the page may see it
    if (!d.editor) { return; }
    sess.pane.editor = d.editor;
    sess.pane.buttons = GTCON.paneButtons(d.editor.buttons);
    sess.pane.missing = false;
  }
  function arrangeDo(action) {
    if (!pe.arr) { return; }
    pe.arr.state = GTPANE.arrangeReduce(pe.arr.state, action);
    paintPane();
    var sel = gpBox.querySelector(".cl-gp-btn.sel") || (action.type === "select" ? gpBox.querySelector(".cl-gp-btn") : null);
    if (sel && action.type !== "select") { sel.focus(); }
  }
  function arrangeEnd(note) {
    pe.arr = null;
    paintPane();
    if (note) { sayStatus(note); }
    $("cl-gp-arrange").focus();
  }
  function arrangeBegin() {
    var ed = paneEditor();
    if (ed.state !== "ok") {
      sayStatus(ed.state === "missing" ? "There are no buttons to arrange yet: choose Update Actions to set them up."
        : "Your button list cannot be arranged (" + (ed.why || "it is not usable") + "): choose Update Actions, then Reset to defaults.");
      return;
    }
    pe.arr = { state: GTPANE.arrangeStart(ed.buttons), base: ed.base, busy: false };
    paintPane();
    sayStatus("Arranging: pick a button, move it with Up and Down (or the arrow keys), then Done. Esc cancels.");
    var first = gpBox.querySelector(".cl-gp-btn");
    if (first) { first.focus(); }
  }
  function arrangeDone() {
    var a = pe.arr;
    if (!a || a.busy) { return; }
    if (!a.state.dirty) { arrangeEnd("The order is unchanged."); return; }
    a.busy = true;
    G.send("/api/pane/order", { base: a.base, order: GTPANE.arrangeOrder(a.state) }).then(function (r) {
      var d = r.data || {};
      a.busy = false;
      if (r.status === 423) { onGate(d.gate); return; }
      if (r.status === 200 && d.ok === true) {
        paneFollow(d);
        arrangeEnd(d.applied ? "The new order is saved. The terminal pane shows it the next time it is opened." : "The order is unchanged.");
        return;
      }
      if (r.status === 409) { arrangeEnd(d.error || "The button list changed; nothing was moved."); load(); return; }
      sayStatus("Not saved: " + (d.error || ("HTTP " + r.status)) + " Your order is still on screen: Done tries again.");
    }).catch(function () { a.busy = false; sayStatus("Not saved: the page could not reach its server. Your order is still on screen."); });
  }
  $("cl-gp-arrange").addEventListener("click", arrangeBegin);
  [["cl-gp-up", "up"], ["cl-gp-down", "down"], ["cl-gp-top", "top"], ["cl-gp-bottom", "bottom"]].forEach(function (p) {
    $(p[0]).addEventListener("click", function () { arrangeDo({ type: p[1] }); });
  });
  $("cl-gp-done").addEventListener("click", arrangeDone);
  $("cl-gp-cancel").addEventListener("click", function () { arrangeEnd("The order is as it was."); });
  document.addEventListener("keydown", function (ev) {
    if (!pe.arr || ev.defaultPrevented || ev.ctrlKey || ev.metaKey || ev.altKey) { return; }
    var t = document.activeElement;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName || ""))) { return; }
    var act = { ArrowUp: "up", ArrowDown: "down", Home: "top", End: "bottom" }[ev.key];
    if (act) { ev.preventDefault(); arrangeDo({ type: act }); return; }
    if (ev.key === "Escape") { ev.preventDefault(); arrangeEnd("The order is as it was."); return; }
    var i = GTCON.paneKey(ev.key);
    if (i >= 0 && i < pe.arr.state.items.length && !ev.repeat) { ev.preventDefault(); arrangeDo({ type: "select", index: i }); }
  });

  // the pane's number keys press a button only while no dialog has the focus: this marks a key meant for the Phone box
  // as handled, so the page's own pane-key handler (it returns on a handled key) leaves it alone
  document.addEventListener("keydown", function (ev) {
    var t = ev.target;
    if (t && t.closest && t.closest("#cl-phone-box") && !/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName || "") && GTCON.paneKey(ev.key) >= 0) { ev.preventDefault(); }
  });

  var edBox = $("cl-pane-ed"), edRows = $("cl-pane-ed-rows"), edSay = $("cl-pane-ed-say"), edConfirm = $("cl-pane-ed-confirm");
  function edSaySet(t, warn) { edSay.textContent = t || ""; edSay.className = "gt-say" + (warn ? " warn" : ""); }
  function edEditable() { var s = paneEditor().state; return s === "ok" || s === "missing" || s === "unusable"; }
  function edDirty() { return paneEditor().state === "ok" ? GTPANE.paneChanged(pe.draft, pe.orig) : pe.draft.length > 0; }
  function edCheck() {                              // live: the same rules the server applies; Save is on only for a good change
    var why = GTPANE.paneCheckItems(pe.draft), ed = paneEditor();
    $("cl-pane-ed-save").disabled = !!why || !edEditable() || !edDirty();
    $("cl-pane-ed-add").disabled = pe.draft.length >= GTPANE.MAX;
    if (!edEditable()) { edSaySet("This list cannot be changed from the page: " + (ed.why || "it could not be read") + ".", true); }
    else if (why) { edSaySet(why, true); }
    else { edSaySet(edDirty() ? "Ready: Review and save shows exactly what changes, then asks for Touch ID." : ""); }
  }
  function edTouched() { clear(edConfirm); edCheck(); }
  function edPaint() {
    clear(edRows);
    pe.draft.forEach(function (b, i) {
      var row = el("div", "cl-ped-row");
      row.appendChild(el("span", "n", String(i + 1)));
      var lab = el("input", "l");
      lab.type = "text"; lab.value = b.label; lab.autocomplete = "off"; lab.spellcheck = false;
      lab.setAttribute("aria-label", "Button " + (i + 1) + " label");
      lab.placeholder = "Label";
      var say = el("input", "p");
      say.type = "text"; say.value = b.prompt; say.autocomplete = "off"; say.spellcheck = false;
      say.setAttribute("aria-label", "Button " + (i + 1) + " sends");
      say.placeholder = "The words it sends";
      [[lab, "label"], [say, "prompt"]].forEach(function (p) {
        if (b.mask && b.mask[p[1]]) {               // the page was shown this text with a part hidden: it can move or go, not change
          p[0].readOnly = true;
          p[0].title = "This text holds a link's query, a user name or an invisible character, shown hidden here. To change it, remove the button and add a new one.";
        }
        p[0].addEventListener("input", function () { pe.draft = GTPANE.paneEdit(pe.draft, i, p[1], p[0].value); edTouched(); });
      });
      var del = el("button", null, "Remove");
      del.type = "button";
      del.disabled = pe.draft.length <= 1;
      del.setAttribute("aria-label", "Remove button " + (i + 1));
      del.addEventListener("click", function () { pe.draft = GTPANE.paneRemove(pe.draft, i); edPaint(); edTouched(); });
      row.appendChild(lab); row.appendChild(say); row.appendChild(del);
      edRows.appendChild(row);
    });
    edCheck();
  }
  function edLoad(ed) {                             // the draft from the file as the server now describes it
    pe.base = ed.base;
    pe.orig = ed.state === "ok" ? ed.buttons : [];
    pe.draft = ed.state === "ok" ? GTPANE.paneItems(ed.buttons, ed.masked, ed.masked_fields) : GTPANE.paneFromDefaults((ed.defaults || {}).mine || []);
  }
  function edSync(fresh) {                          // the list changed under the open editor: reopen it from the new state, draft kept
    var re = GTPANE.paneRebase(pe.draft, pe.orig, fresh.state === "ok" ? fresh.buttons : [], fresh.masked_fields);
    sess.pane.editor = fresh;
    pe.base = fresh.base;
    pe.orig = fresh.state === "ok" ? fresh.buttons : [];
    pe.draft = re.items;
    clear(edConfirm);
    edPaint();
    edSaySet("The button list changed since you opened this editor (the terminal pane or another tab). It is reloaded; your edits are kept" +
             (re.lost.length ? " (" + re.lost.length + " button" + (re.lost.length === 1 ? "" : "s") + " you had not edited no longer exist)" : "") +
             ". Review and save again.", true);
  }
  function openEditor() {
    var ed = paneEditor(), d = ed.defaults || {};
    pe.arr = null;
    pe.ed = true;
    edLoad(ed);
    var sel = $("cl-pane-ed-role");
    clear(sel);
    var mine = el("option", null, "my role's defaults");
    mine.value = "";
    sel.appendChild(mine);
    Object.keys(d.roles || {}).sort().forEach(function (n) { var o = el("option", null, n); o.value = n; sel.appendChild(o); });
    clear(edConfirm);
    edBox.hidden = false;
    edPaint();
    if (ed.state === "missing") { edSaySet("There are no buttons yet. These are your role's defaults: change what you like, then Review and save."); }
    else if (ed.state === "unusable") { edSaySet("Your button list could not be used (" + (ed.why || "damaged") + "), so it starts from the defaults. Saving keeps the old file beside the new one.", true); }
    paintPane();
    edBox.focus();
  }
  function closeEditor() { pe.ed = false; edBox.hidden = true; clear(edConfirm); $("cl-gp-update").focus(); }
  $("cl-gp-update").addEventListener("click", openEditor);
  $("cl-pane-ed-close").addEventListener("click", closeEditor);
  edBox.addEventListener("keydown", function (ev) { if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); closeEditor(); } });
  $("cl-pane-ed-add").addEventListener("click", function () {
    pe.draft = GTPANE.paneAdd(pe.draft);
    edPaint(); edTouched();
    var inputs = edRows.querySelectorAll("input.l");
    if (inputs.length) { inputs[inputs.length - 1].focus(); }
  });
  $("cl-pane-ed-reset").addEventListener("click", function () {
    var d = paneEditor().defaults || {}, role = $("cl-pane-ed-role").value;
    var got = role ? (d.roles || {})[role] : d.mine;
    if (!got || !got.length) { edSaySet("No defaults are installed here to reset to.", true); return; }
    pe.draft = GTPANE.paneFromDefaults(got);
    edPaint(); clear(edConfirm);
    edSaySet("Loaded " + (role || "your role") + "'s defaults. Nothing is saved until you Review and save.");
  });
  function edConfirmNow() {
    var payload = GTPANE.panePayload(pe.base, pe.draft);
    setTimeout(function () { edConfirm.scrollIntoView({ block: "nearest" }); }, 0);   // the confirmation is under the rows
    G.change(edConfirm, "pane-buttons", payload, {
      done: function (r) {
        r = r || {};
        if (r.locked) { onGate(r.gate); return; }
        if (r.applied === true && r.editor) {
          paneFollow(r);
          edLoad(r.editor);
          paintPane(); edPaint();
          edSaySet("Saved. The pane shows it now; the terminal pane shows it the next time it is opened.");
        }
      }
    });
  }
  $("cl-pane-ed-save").addEventListener("click", function () {
    if (GTPANE.paneCheckItems(pe.draft)) { edCheck(); return; }
    // read the list afresh first: a change made at the terminal since the editor opened is carried into the draft, and
    // nothing is sent for approval against a list that is gone (the server refuses it too)
    G.read("/api/page/claude").then(function (r) {
      var fresh = r.status === 200 && r.data && r.data.session ? r.data.session.pane_editor : null;
      if (fresh && fresh.base !== pe.base) { edSync(fresh); return; }
      edConfirmNow();
    }).catch(function () { edConfirmNow(); });
  });
  // a change at the terminal while the editor sits open is noticed within a poll (the page re-reads the list every few
  // seconds), and a refusal that says the list changed reloads the page's data at once
  setInterval(function () {
    if (!pe.ed || edBox.hidden) { return; }
    var ed = paneEditor();
    if (ed.base && pe.base && ed.base !== pe.base && edConfirm.textContent.indexOf("change sha256") < 0) { edSync(ed); return; }
    if (/changed since this page loaded it/.test(edConfirm.textContent) && !pe.reloading) { pe.reloading = true; load(); setTimeout(function () { pe.reloading = false; }, 6000); }
  }, 1500);
  $("cl-pane-ed-ask").addEventListener("click", function () { closeEditor(); paneRun("change my gt pane buttons"); });

