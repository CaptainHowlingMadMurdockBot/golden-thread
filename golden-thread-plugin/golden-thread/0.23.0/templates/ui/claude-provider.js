// Included into claude.html's script by gt_ui.render_page (page scope: G, $, sess, sayStatus, startSession, sessionLive).
// "Run on another model" (owner option A, 2026-11-21): a small wizard before a session starts. Provider (GET
// /api/session/providers), then that provider's live model list (GET /api/session/provider-models; the checked translator
// reads the key from the key store, this page never sees it), then a start with {provider, provider_model}. Every line shown
// is fixed text or a name the server cut to a plain word; no model decides what prints.
  var PV = { prov: null, open: false };
  function pvEl(tag, text, attrs) {
    var e = document.createElement(tag);
    if (text) { e.textContent = text; }
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    return e;
  }
  function pvSetup() {
    var strip = $("cl-sess-status"), anchor = $("cl-keep");
    if (!strip || !anchor || $("cl-other")) { return; }
    var btn = pvEl("button", "Other model…", { type: "button", id: "cl-other", class: "cl-modechip", "aria-haspopup": "dialog",
      "aria-expanded": "false", "aria-controls": "cl-other-box", title: "Start the next session on another provider's model (OpenAI, Gemini)" });
    var box = pvEl("div", "", { id: "cl-other-box", role: "group", "aria-label": "Run on another model", class: "cl-msg" });
    box.hidden = true;
    var pl = pvEl("label", "Provider ", { for: "cl-other-prov" }), ps = pvEl("select", "", { id: "cl-other-prov" });
    pl.appendChild(ps);
    var ml = pvEl("label", " Model ", { for: "cl-other-model" }), ms = pvEl("select", "", { id: "cl-other-model" });
    ml.appendChild(ms);
    var tl = pvEl("label", " Or type a model name ", { for: "cl-other-typed" }), ti = pvEl("input", "", { id: "cl-other-typed", type: "text", maxlength: "128", autocomplete: "off", spellcheck: "false" });
    tl.appendChild(ti); tl.hidden = true;
    var note = pvEl("div", "", { id: "cl-other-note", role: "status", "aria-live": "polite" });
    var how = pvEl("code", "", { id: "cl-other-how" }); how.hidden = true;
    var go = pvEl("button", "Use this model", { type: "button", id: "cl-other-go" }); go.disabled = true;
    var again = pvEl("button", "Check again", { type: "button", id: "cl-other-again" });
    var off = pvEl("button", "Back to Claude", { type: "button", id: "cl-other-off" });
    [pl, ml, tl, note, how, go, again, off].forEach(function (n) { box.appendChild(n); });
    strip.insertBefore(btn, anchor); strip.parentNode.insertBefore(box, strip);

    function say(t, code) { note.textContent = t; how.textContent = code || ""; how.hidden = !code; }
    function pickers(on) { pl.hidden = ml.hidden = go.hidden = !on; if (!on) { tl.hidden = true; } }   // none to pick: none shown
    function fillModels(provider) {
      clearOptions(ms); go.disabled = true; tl.hidden = true; ti.value = ""; say("Loading the models this key can use…");
      G.read("/api/session/provider-models?provider=" + encodeURIComponent(provider)).then(function (r) {
        // one rule (GTPM.group) for what the answer offers: the live list, else common names and a typed one, else the reason
        // and the command that fixes it; a route that takes a typed name (OpenRouter) shows the box beside its own list
        var g = GTPM.group({ available: true }, r.status === 200 ? (r.data || {}) : null, /Win/.test(navigator.platform || ""));
        g.models.forEach(function (m) { var o = pvEl("option", typeof g.labels[m] === "string" ? g.labels[m].slice(0, 160) : GTPM.label(m, g.marks), { value: m }); if (m === g.default) { o.selected = true; } ms.appendChild(o); });
        tl.hidden = !g.typed; go.disabled = !(g.models.length || g.typed);
        var how = g.how ? realCmd(g.how) + g.tail : (g.needHow ? realCmd(g.needHow) : "");
        say((g.note || (g.models.length + " model" + (g.models.length === 1 ? "" : "s") + " offered.")) + (g.need ? " " + g.need : "") +
          (how ? " To store the key, run this in a terminal (it never prints the key):" : ""), how);
      }).catch(function () { say("The page could not reach its server."); });
    }
    function clearOptions(sel) { while (sel.firstChild) { sel.removeChild(sel.firstChild); } }
    function fillProviders() {
      clearOptions(ps); clearOptions(ms); go.disabled = true; pickers(false); say("Looking for providers…");
      G.read("/api/session/providers").then(function (r) {
        var rows = ((r.data || {}).providers) || [], any = false;
        rows.forEach(function (p) {
          var o = pvEl("option", p.label || p.name, { value: p.name });
          if (!p.available) { o.disabled = true; o.textContent += " (" + (p.reason || "the gt-ai-translator module is not installed or is off") + ")"; } else { any = true; }
          ps.appendChild(o);
        });
        if (!any) { say("No other provider is set up here. Install the gt-ai-translator module (gt setup), then check again."); return; }
        pickers(true);
        ps.value = rows.filter(function (p) { return p.available; })[0].name;
        fillModels(ps.value);
      }).catch(function () { say("The page could not reach its server."); });
    }
    btn.addEventListener("click", function () {
      PV.open = !PV.open; box.hidden = !PV.open; btn.setAttribute("aria-expanded", PV.open ? "true" : "false");
      if (PV.open) { fillProviders(); }
    });
    ps.addEventListener("change", function () { fillModels(ps.value); });
    again.addEventListener("click", function () { if (ps.value && !pl.hidden) { fillModels(ps.value); } else { fillProviders(); } });
    go.addEventListener("click", function () {
      var typed = ti.value.trim(), pick = typed || ms.value;
      if (!ps.value || !pick) { return; }
      if (!GTPM.parse(GTPM.value(ps.value, pick))) { say("That is not a model name this provider accepts (one word, no Claude models)."); return; }
      PV.prov = { p: ps.value, m: pick }; GL.prov = PV.prov;
      PV.open = false; box.hidden = true; btn.setAttribute("aria-expanded", "false");
      sayStatus("The next session starts on " + PV.prov.m + " (" + PV.prov.p + ").");
      pvPaint();
    });
    off.addEventListener("click", function () { PV.prov = null; GL.prov = null; PV.open = false; box.hidden = true; pvPaint(); sayStatus("The next session starts on Claude."); });
  }
  function pvPaint() {
    var btn = $("cl-other");
    if (!btn) { return; }
    var live = !!(sess.id && sessionLive());
    if (live && PV.prov) { PV.prov = null; GL.prov = null; }          // the chosen model was used; the next one is asked again
    btn.hidden = live || sess.starting === true;
    btn.textContent = PV.prov ? "On " + PV.prov.m : "Other model…";
    if (live) { $("cl-other-box").hidden = true; PV.open = false; }
  }
  pvSetup();
  setInterval(pvPaint, 800);
  // --- the same models in the Session menu's Model select (owner, 2026-11-21: "those models show in gt-console as well") ---
  // One group per provider that can run here (OpenAI, Gemini through the translator): its live model list when the key is
  // stored, else the common names, else a line saying what is missing. Choosing one sets the next session's provider and model
  // (the same start the wizard makes); it cannot be saved as the default model yet.
  // gt-pm-pure:begin
  var GTPM = (function () {
    var PFX = "prov::";
    function value(provider, model) { return PFX + provider + "::" + model; }
    function parse(v) {                       // "prov::translator-openai::MODEL" -> {p, m}, else null
      var m = /^prov::(translator-[a-z0-9]{1,24})::([\x21-\x7e]{1,128})$/.exec(String(v || ""));
      return m && !/claude|anthropic/i.test(m[2]) ? { p: m[1], m: m[2] } : null;
    }
    // the option text for a model: a check mark when gt's shipped calibration passed it on every class, a note naming what a partial one
    // misses, plain otherwise (the calibration is counts and verdicts only, measured by script on the date shipped)
    function label(m, marks) {
      var k = marks && marks[m];
      if (!k) { return m; }
      if (k.v === "all") { return "\u2713 " + m; }
      if (k.v === "partial") { return m + " (misses: " + (k.misses || []).join(", ") + ")"; }
      return m + " (weak in calibration)";
    }
    // what one provider's answer shows: {models: [...], note}
    function shape(d) {
      if (d && d.ok === true && Array.isArray(d.models) && d.models.length) { return { models: d.models.slice(0, 60), note: "", marks: d.marks || {} }; }
      if (d && Array.isArray(d.fallback) && d.fallback.length) { return { models: d.fallback.slice(0, 20), note: "common names, not checked against your key", marks: d.marks || {} }; }
      if (d && d.how) { return { models: [], note: "no key stored (use Other model… to see the command)" }; }
      return { models: [], note: (d && d.error) ? String(d.error).slice(0, 80) : "no model list" };
    }
    // a name the page may offer or send: one plain word, never a Claude model (those run direct, as their own rows)
    function plain(m) { return typeof m === "string" && /^[\x21-\x7e]{1,128}$/.test(m) && !/claude|anthropic/i.test(m); }
    // what fixes a provider whose list could not be read: {cmd, tail}. cmd is a command (its "<gt scripts>" is filled in by
    // the page's realCmd) for a missing key or a plan that is not signed in, else the provider's own words; win: Windows,
    // where those two helpers are not offered. tail: the words after the command.
    function fix(d, win) {
      var e = String((d && d.error) || ""), km = /([A-Z][A-Z0-9_]*_KEY) is in no key store/.exec(e);
      if (!win && /not signed in/.test(e)) { return { cmd: "python3 <gt scripts>/gt_chatgpt_login.py login", tail: "     (a browser sign-in with your ChatGPT account; no API key)" }; }
      if (!win && km) { return { cmd: "python3 <gt scripts>/gt_key_put.py " + km[1], tail: "     (add --from-file PATH to use a key file you already have)" }; }
      return { cmd: (d && typeof d.how === "string") ? d.how : "", tail: "" };
    }
    // what the model dialog shows for one provider: `row` from GET /api/session/providers and `d`, that provider's answer
    // from GET /api/session/provider-models (null when it could not be read). -> the models to offer (with their option
    // texts and calibration marks), whether a name may be typed, and for what cannot be used now the reason (note) and the
    // fix (how, tail); `off`: single entries that cannot be used, each with its own reason and fix.
    function group(row, d, win) {
      var out = { models: [], labels: {}, marks: {}, typed: false, note: "", how: "", tail: "", off: [], default: null, need: "", needHow: "" };
      if (!row || row.available !== true) { out.note = (row && row.reason) || "This provider cannot run here."; out.how = (row && row.how) || ""; return out; }
      if (!d) { out.note = "The model list could not be read."; return out; }
      out.off = (Array.isArray(d.off) ? d.off : []).filter(function (x) { return x && typeof x.name === "string" && typeof x.reason === "string"; })
        .slice(0, 60).map(function (x) { return { name: x.name.slice(0, 80), reason: x.reason.slice(0, 300), how: typeof x.how === "string" ? x.how.slice(0, 400) : "" }; });
      out.typed = d.typed === true;
      // what must be in place before a session on it can start (a key in the key store), and the command that does it
      out.need = typeof d.need === "string" ? d.need.slice(0, 300) : ""; out.needHow = typeof d.need_how === "string" ? d.need_how.slice(0, 300) : "";
      var said = typeof d.note === "string" ? d.note.slice(0, 300) : "";
      var live = d.ok === true && Array.isArray(d.models) ? d.models.filter(plain) : [], common = Array.isArray(d.fallback) ? d.fallback.filter(plain) : [];
      if (live.length) {
        out.models = live.slice(0, 200); out.marks = d.marks || {}; out.labels = d.labels || {};
        out.default = plain(d.default) ? d.default : null; out.note = said;
        return out;
      }
      if (common.length) {
        out.models = common.slice(0, 20); out.marks = d.marks || {}; out.typed = true;
        out.note = (d.error || "The live list is not available.") + " These are common names, not checked against your key; or type one.";
        return out;
      }
      var f = fix(d, win);
      out.note = d.error ? String(d.error).slice(0, 300) : (said || (d.ok === true ? "No model is offered here." : "The model list could not be read."));
      out.how = f.cmd; out.tail = f.tail;
      return out;
    }
    return { value: value, parse: parse, shape: shape, label: label, plain: plain, fix: fix, group: group };
  })();
  // gt-pm-pure:end
  // --- the model dialog's rows for the other providers (owner, 2026-11-29: one list of every model a session can start on) ---
  // host: a block inside the dialog (claude-assets.js askModel). onPick({p, m}) when a provider's row is chosen with a usable
  // model name, onPick(null) when the chosen row has none. Each provider is one row: a radio, its name, a select of its models
  // and, where the provider takes one, a box for a typed name. A provider (or one entry of it) that cannot be used now is
  // still listed, greyed, with the reason and what fixes it. Every text is fixed or a name the server cut to plain characters.
  function pvAskRows(host, onPick) {
    var win = /Win/.test(navigator.platform || "");
    function empty(n) { while (n.firstChild) { n.removeChild(n.firstChild); } }
    function say(t) { empty(host); host.appendChild(pvEl("div", t, { class: "cl-dim", role: "status" })); }
    function fixLine(box, how, tail, lead) {
      if (!how) { return; }
      var line = pvEl("div", "", { class: "cl-dim" });
      line.appendChild(pvEl("span", lead || "To fix: "));
      line.appendChild(pvEl("code", realCmd(how)));
      if (tail) { line.appendChild(pvEl("span", " " + tail.replace(/^\s+/, ""))); }
      box.appendChild(line);
    }
    function draw(row, g, box) {
      empty(box);
      var title = row.label || row.name, lab = pvEl("label", "", { class: "cl-row-btns" });
      var r = pvEl("input", "", { type: "radio", name: "cl-ask-model", value: "prov::" + row.name });
      var sel = pvEl("select", "", { "aria-label": "Model on " + title });
      var typed = pvEl("input", "", { type: "text", maxlength: "128", autocomplete: "off", spellcheck: "false", placeholder: "or type a model name", "aria-label": "A model name typed by hand, on " + title });
      function tell() { if (r.checked) { onPick(GTPM.parse(GTPM.value(row.name, typed.value.trim() || sel.value))); } }
      if (!g.models.length && !g.typed) { r.disabled = true; }           // nothing to start on: greyed, not hidden
      g.models.forEach(function (m) {
        var o = pvEl("option", typeof g.labels[m] === "string" ? g.labels[m].slice(0, 160) : GTPM.label(m, g.marks), { value: m });
        if (m === g.default) { o.selected = true; }
        sel.appendChild(o);
      });
      lab.appendChild(r); lab.appendChild(pvEl("span", " " + title + " "));
      if (g.models.length) { lab.appendChild(sel); }
      if (g.typed) { lab.appendChild(typed); }
      if (g.note) { lab.appendChild(pvEl("span", " " + g.note, { class: "cl-dim" })); }
      box.appendChild(lab);
      fixLine(box, g.how, g.tail);
      if (g.need) { box.appendChild(pvEl("div", g.need, { class: "cl-dim" })); fixLine(box, g.needHow, "", "To store it, run this in a terminal (it never prints the key): "); }
      g.off.forEach(function (x) {
        var l = pvEl("label", "", { class: "cl-row-btns" }), dr = pvEl("input", "", { type: "radio", name: "cl-ask-model" });
        dr.disabled = true;
        l.appendChild(dr); l.appendChild(pvEl("span", " " + title + " \u00b7 " + x.name + " ")); l.appendChild(pvEl("span", x.reason, { class: "cl-dim" }));
        box.appendChild(l);
        fixLine(box, x.how, "");
      });
      r.addEventListener("change", tell);
      sel.addEventListener("change", function () { r.checked = true; tell(); });
      typed.addEventListener("input", function () { r.checked = true; tell(); });
    }
    say("Other providers: looking\u2026");
    G.read("/api/session/providers").then(function (res) {
      var rows = ((res.data || {}).providers) || [];
      if (res.status !== 200 || !rows.length) { say("Other providers: the list could not be read."); return; }
      empty(host);
      rows.forEach(function (row) {
        var box = pvEl("div", "");
        host.appendChild(box);
        if (!row.available) { draw(row, GTPM.group(row, null, win), box); return; }
        draw(row, { models: [], labels: {}, marks: {}, typed: false, note: "(reading its models\u2026)", how: "", tail: "", off: [], default: null, need: "", needHow: "" }, box);
        G.read("/api/session/provider-models?provider=" + encodeURIComponent(row.name)).then(function (x) {
          if (document.body.contains(box)) { draw(row, GTPM.group(row, x.data || null, win), box); }
        }).catch(function () { if (document.body.contains(box)) { draw(row, GTPM.group(row, null, win), box); } });
      });
    }).catch(function () { say("Other providers: the page could not reach its server."); });
  }
  // pvAskRows:end
  var PM = { groups: [], at: 0, busy: false };
  function pmLoad() {
    if (PM.busy || Date.now() - PM.at < 60000) { pmPaint(); return; }
    PM.busy = true;
    G.read("/api/session/providers").then(function (r) {
      var rows = ((r.data || {}).providers || []).filter(function (p) { return p.available; });
      return Promise.all(rows.map(function (p) {
        return G.read("/api/session/provider-models?provider=" + encodeURIComponent(p.name)).then(function (x) {
          return { name: p.name, label: p.label || p.name, shown: GTPM.shape(x.data || {}) };
        }).catch(function () { return { name: p.name, label: p.label || p.name, shown: GTPM.shape(null) }; });
      }));
    }).then(function (groups) { PM.groups = groups; PM.at = Date.now(); PM.busy = false; pmPaint(); })
      .catch(function () { PM.busy = false; });
  }
  function pmPaint() {
    var sel = $("cl-m-model");
    if (!sel) { return; }
    Array.prototype.slice.call(sel.querySelectorAll("optgroup[data-pm]")).forEach(function (g) { sel.removeChild(g); });
    PM.groups.forEach(function (g) {
      var og = document.createElement("optgroup");
      og.label = g.label + (g.shown.note ? " — " + g.shown.note : "");
      og.setAttribute("data-pm", "1");
      g.shown.models.forEach(function (m) { var o = document.createElement("option"); o.value = GTPM.value(g.name, m); o.textContent = GTPM.label(m, g.shown.marks); og.appendChild(o); });
      if (g.shown.models.length) { sel.appendChild(og); }
    });
    if (GL.prov) { sel.value = GTPM.value(GL.prov.p, GL.prov.m); }
    else if (GTPM.parse(sel.value)) { sel.value = sess.modelPick || sess.modelDefault || ""; }
  }
  (function () {
    var plainPaint = paintModelPick;
    paintModelPick = function () {
      plainPaint(); pmPaint();
      if (GL.prov) { $("cl-m-model-set").disabled = true; $("cl-m-model-note").textContent = "Another provider's model: chosen for the next session only; it cannot be saved as the default yet."; }
      else if (((sess.models || {}).no_default || []).indexOf($("cl-m-model").value) >= 0) { $("cl-m-model-set").disabled = true; $("cl-m-model-note").textContent = "Chosen for one session at a time: this model cannot be saved as the default."; }
    };
  }());
  $("cl-m-model").addEventListener("change", function () {       // runs after the page's own handler, which took the value as a Claude or local model
    var pv = GTPM.parse($("cl-m-model").value);
    if (pv) { GL.prov = PV.prov = pv; sess.modelPick = ""; sayStatus("The next session in this console starts on " + pv.m + " (" + pv.p + ")."); }
    else { GL.prov = PV.prov = null; }
    paintModelPick();
    pvPaint();
  });
  $("cl-m-session").addEventListener("toggle", function () { if ($("cl-m-session").open) { pmLoad(); } });
