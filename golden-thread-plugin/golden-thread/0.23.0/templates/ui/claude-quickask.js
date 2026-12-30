  // Included beside the title-bar hints. One panel per page, independent of the current console session.
  var qaButton = $("cl-quickask-btn"), qaDialog = $("cl-quickask"), qaEngine = $("cl-quickask-engine");
  var qaText = $("cl-quickask-text"), qaAsk = $("cl-quickask-ask"), qaStatus = $("cl-quickask-status");
  var qaResults = $("cl-quickask-results"), qaEngines = [], qaExchanges = [];
  var qaLoading = false, qaBusy = false;
  // The tools a Quick Ask may use: id -> [name, what it does and what leaves this Mac]. An id not listed here is never offered.
  var QA_TOOLS = {
    time: ["Current time", "Nothing leaves this Mac: the date and time are added to your question."],
    vault: ["Search my vault", "The best-matching pages of your notes vault (read only, up to 3, credential lines removed) are added to your question. With a Claude engine they go to Claude."],
    url: ["Read web pages I name", "The web addresses in your question are fetched after your approval and the pages are added to your question. With a Claude engine they go to Claude."],
    web: ["Web search", "Claude may send search queries drawn from your question to a search service."]
  };
  var qaTool = el("select"), qaToolNote = el("p", "cl-dim");
  qaTool.hidden = true;
  qaToolNote.hidden = true;
  qaEngine.insertAdjacentElement("afterend", qaTool);
  qaTool.insertAdjacentElement("afterend", qaToolNote);
  // A held hosted question's claim, kept in this page's memory only (the server keeps no copy). Each hold is its own
  // request with its own id; the claim is that id's secret half, so only this panel can send what the owner approves
  // under the id this panel shows. Keyed by engine and exact text; dropped only once it is answered: a refusal or
  // a lost connection before the take keeps it, so an approval the owner already gave is not orphaned.
  var qaClaims = {};

  function quickAskClose() { if (qaDialog.open) { qaDialog.close(); } }
  function quickAskSetting(on) {
    qaButton.hidden = !on || typeof qaDialog.showModal !== "function";
    if (qaButton.hidden) { quickAskClose(); }
  }
  // The engine the user chose, kept with the page's other remembered choices (a gt_ui_* storage key, which the shell
  // copies to the Mac). It only says where the list starts: every ask names its engine and meets every check.
  var QA_SAVED = "gt_ui_quickask_engine";
  var QA_OFF_NETWORK = "Hosted: your question is sent off this computer and off your network to this engine.";
  function qaSaved() { try { return localStorage.getItem(QA_SAVED) || ""; } catch (e) { return ""; } }
  function qaById(id) { return qaEngines.find(function (e) { return e.id === id; }); }
  function qaCanAsk(e) { return !!e && e.available !== false; }
  function qaSelected() { return qaById(qaEngine.value); }
  // One option per tool the chosen engine offers; a tool the new engine does not offer is dropped.
  function qaToolList() {
    var engine = qaSelected(), keep = qaTool.value;
    var ids = engine && Array.isArray(engine.tools) ? engine.tools.filter(function (t) { return typeof t === "string" && Object.prototype.hasOwnProperty.call(QA_TOOLS, t); }) : [];
    clear(qaTool);
    var none = el("option", null, "No tool");
    none.value = "";
    qaTool.appendChild(none);
    ids.forEach(function (t) {
      var o = el("option", null, QA_TOOLS[t][0]);
      o.value = t;
      qaTool.appendChild(o);
    });
    qaTool.value = ids.indexOf(keep) >= 0 ? keep : "";
    qaTool.hidden = !ids.length;
    qaTool.disabled = qaLoading || qaBusy;
    qaToolNote.hidden = !qaTool.value;
    qaToolNote.textContent = qaTool.value ? QA_TOOLS[qaTool.value][1] : "";
  }
  function qaControls() {
    var engine = qaSelected();
    qaToolList();
    qaEngine.disabled = qaLoading || qaBusy || !qaEngines.length;
    qaAsk.disabled = qaEngine.disabled || !qaCanAsk(engine) || !qaText.value.trim();
    qaText.readOnly = qaBusy;
    var cost = engine && typeof engine.cost_note === "string" ? engine.cost_note : "";
    $("cl-quickask-cost").textContent = engine && engine.kind === "hosted" ? (cost ? cost + " " : "") + QA_OFF_NETWORK : cost;
  }
  // One option per engine under its provider: name, price, "default" on the default, and why it is greyed.
  function qaList() {
    var groups = Object.create(null);
    clear(qaEngine);
    qaEngines.forEach(function (e) {
      var name = typeof e.provider === "string" && e.provider ? e.provider : "Other";
      var words = [e.label];
      if (typeof e.price === "string" && e.price) { words.push(e.price); }
      if (!qaCanAsk(e)) { words.push(typeof e.reason === "string" && e.reason ? e.reason : "not available now"); }
      else if (e.default === true) { words.push("default"); }
      if (!groups[name]) { groups[name] = el("optgroup"); groups[name].label = name; qaEngine.appendChild(groups[name]); }
      var option = el("option", null, words.join(" · "));
      option.value = e.id;
      option.disabled = !qaCanAsk(e);
      groups[name].appendChild(option);
    });
  }
  // The user's saved engine wins. With none saved, or while the saved one cannot be asked, the list starts on the
  // default the server marked (mid tier). -> what to say about it. A fallback is said and never saved.
  function qaChoose() {
    var saved = qaSaved(), mine = qaById(saved);
    var base = qaEngines.find(function (e) { return e.default === true && qaCanAsk(e); }) || qaEngines.find(qaCanAsk);
    var pick = qaCanAsk(mine) ? mine : base;
    qaEngine.value = pick ? pick.id : "";
    if (!pick) { return ""; }
    var named = base.label + (typeof base.default_why === "string" && base.default_why ? " (" + base.default_why + ")" : "");
    if (pick === mine) { return mine === base ? "Your engine: " + mine.label + ", which is also the default." : "Your engine: " + mine.label + ". The default is " + named + "."; }
    if (!saved) { return "Default engine: " + named + ". Choose another to make it yours."; }
    return "Your saved engine (" + (mine ? mine.label : saved.replace(/^[a-z]+:/, "")) + ") cannot be asked now: " +
      (mine ? (typeof mine.reason === "string" && mine.reason ? mine.reason : "not available now") : "it is not in the list") +
      ". Using the default, " + named + ".";
  }
  function qaSay(text, warn) {
    qaStatus.textContent = text;
    qaStatus.className = "gt-say" + (warn ? " warn" : "");
  }
  function qaReadEngines() {
    qaLoading = true;
    qaControls();
    if (!qaBusy) { qaSay("Loading models…"); }
    G.read("/api/quickask/engines").then(function (r) {
      var d = r.data || {};
      qaLoading = false;
      qaEngines = r.status === 200 && Array.isArray(d.engines) ? d.engines.filter(function (e) {
        return e && typeof e.id === "string" && e.id && typeof e.label === "string";
      }) : [];
      qaList();
      var chosen = qaChoose();
      qaControls();
      if (r.status === 423) { onGate(d.gate); return; }
      if (!qaBusy) {
        if (r.status !== 200) { qaSay(d.error || "Could not load Quick Ask models.", true); }
        else { qaSay(qaSelected() ? chosen : "No Quick Ask engine can be asked now.", !qaSelected()); }
      }
    }).catch(function () {
      qaLoading = false;
      qaEngines = [];
      clear(qaEngine);
      qaControls();
      if (!qaBusy) { qaSay("Could not reach the Console server. Close and reopen Quick Ask to try again.", true); }
    });
  }
  function qaPaste(answer) {
    if (mode !== "open") { return; }
    // Append so an existing draft (including any selected text) is not overwritten. A model answer must not
    // turn into a slash command or a ! line just because it starts with a slash or a bang and the user later submits the draft.
    var a = input.selectionStart, b = input.selectionEnd, before = input.value;
    var prefix = before ? "\n\n" : "";
    var text = !before.trim() && /^\s*[\/!]/.test(answer) ? "Quick Ask answer:\n" + answer : answer;
    input.setSelectionRange(before.length, before.length);
    var pasted = insertChip(text, prefix);
    if (!pasted.ok) { input.setSelectionRange(a, b); qaSay(pasted.error, true); return; }
    input.dispatchEvent(new Event("input", { bubbles: true }));
    quickAskClose();
    input.focus();
    sayStatus("Pasted into the session composer. Nothing was sent.", true);
  }
  function qaShowExchanges() {
    clear(qaResults);
    qaResults.hidden = !qaExchanges.length;
    qaExchanges.forEach(function (x) {
      var row = el("article", "cl-quickask-exchange"), actions = el("div", "cl-row-btns");
      row.appendChild(el("p", "cl-quickask-words", "Question: " + x.text));
      row.appendChild(el("p", "cl-dim", "Answered by " + x.engine));
      row.appendChild(el("p", "cl-quickask-words", x.answer));
      var paste = el("button", null, "Paste into session");
      paste.type = "button";
      paste.addEventListener("click", function () { qaPaste(x.answer); });
      actions.appendChild(paste);
      row.appendChild(actions);
      qaResults.appendChild(row);
    });
  }
  qaButton.addEventListener("click", function () {
    if (qaButton.hidden || qaDialog.open || mode !== "open") { return; }
    qaDialog.showModal();
    if (!qaLoading) { qaReadEngines(); }
  });
  $("cl-quickask-close").addEventListener("click", quickAskClose);
  // Keep the Console's own hotkeys off this dialog. Escape's default action closes the dialog, not the session.
  qaDialog.addEventListener("keydown", function (ev) { ev.stopPropagation(); });
  qaEngine.addEventListener("change", function () {
    var engine = qaSelected();
    if (qaCanAsk(engine)) {
      try { localStorage.setItem(QA_SAVED, engine.id); } catch (e) { /* storage is off: this page only */ }
    }
    qaControls();
  });
  qaText.addEventListener("input", qaControls);
  qaTool.addEventListener("change", qaControls);
  $("cl-quickask-form").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var text = qaText.value.trim(), engine = qaSelected();
    if (qaBusy || qaLoading || !qaDialog.open || qaButton.hidden || mode !== "open" || !text || !qaCanAsk(engine)) { return; }
    qaBusy = true;
    qaControls();
    qaSay("Waiting for " + engine.label + "…");
    // Only the current question is sent. Neither the last three exchanges nor any session data goes to the engine.
    var claimKey = engine.id + "\n" + text, body = { engine: engine.id, text: text };
    if (qaClaims[claimKey]) { body.claim = qaClaims[claimKey]; }
    if (qaTool.value) { body.tools = [qaTool.value]; }
    G.send("/api/quickask", body).then(function (r) {
      var d = r.data || {};
      qaBusy = false;
      if (r.status === 403 && typeof d.claim === "string" && /^[0-9a-f]{32}$/.test(d.claim)) { qaClaims[claimKey] = d.claim; }
      else if (r.status === 200) { delete qaClaims[claimKey]; }
      if (r.status === 423) { qaControls(); onGate(d.gate); return; }
      if (r.status !== 200 || typeof d.answer !== "string" || !d.answer.trim()) {
        qaSay(d.error || "Quick Ask did not return an answer.", true);
      } else {
        var actual = d.engine || {};
        var label = actual.label || actual.id || engine.label;
        if (typeof actual.model === "string" && actual.model && actual.model !== label) { label += " (" + actual.model + ")"; }
        qaExchanges.unshift({ text: text, engine: label, answer: d.answer });
        qaExchanges.length = Math.min(3, qaExchanges.length);
        qaShowExchanges();
        qaText.value = "";
        qaSay("Answer ready. Answered by " + label + ".");
      }
      qaControls();
    }).catch(function () {
      qaBusy = false;
      qaControls();
      qaSay("Could not reach the Console server.", true);
    });
  });
