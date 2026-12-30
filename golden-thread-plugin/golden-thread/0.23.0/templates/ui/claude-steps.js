// Included into claude.html's script by gt_ui.render_page (page scope: el, GTCON, rows, folds, paintOut, isOpen, toggleFold).
// Owner request 2026-11-21 (design 23, item 2): a burst of tool calls is ONE line ("Read 4 files, ran 2 commands"), expandable.
// A failed call folds with its burst and the line says "1 failed" in red, as the terminal does (owner, 2026-12-01).
// Approvals never fold: any other event ends a burst.
// A burst still running (the last one, while the session works) stays open so the person sees it happen. The rule is two pure
// functions with tests (gt-steps-pure); the rest draws. Also holds the tool-call row drawing moved out of claude.html (size cap).
  // gt-steps-pure:begin
  var GTSTEPS = (function () {
    var MIN = 1;                                   // every run folds, one call included (owner, 2026-12-01)
    var VERB = { Read: ["read", "file"], Edit: ["edited", "file"], MultiEdit: ["edited", "file"], Write: ["wrote", "file"],
                 NotebookEdit: ["edited", "notebook"], Bash: ["ran", "command"], Grep: ["searched", "time"], Glob: ["searched", "time"],
                 WebFetch: ["looked up", "page"], WebSearch: ["looked up", "page"], Task: ["started", "agent"], Agent: ["started", "agent"] };
    function isStep(e) { return !!e && (e.kind === "tool_use" || e.kind === "tool_result"); }
    function isFailed(e) { return e.kind === "tool_result" && !!(e.data || {}).is_error; }
    // tool names -> "Read 4 files, ran 2 commands" (first appearance order; an unknown tool says its own name)
    function summarize(names) {
      var order = [], count = {};
      (names || []).forEach(function (n) {
        var v = VERB[n] || ["used " + String(n || "a tool"), "time"], k = v[0] + "|" + v[1];
        if (!(k in count)) { count[k] = 0; order.push(v); }
        count[k] += 1;
      });
      var parts = order.map(function (v) { var n = count[v[0] + "|" + v[1]]; return v[0] + " " + n + " " + v[1] + (n === 1 ? "" : "s"); });
      var s = parts.join(", ");
      return s.charAt(0).toUpperCase() + s.slice(1);
    }
    // events -> items: each event as is, or one {grp} summary for a burst of MIN or more tool calls (followed by its events when open)
    function plan(evs, running, open) {
      var out = [], run = [];
      function flush(tail) {
        var uses = run.filter(function (e) { return e.kind === "tool_use"; });
        var ids = uses.map(function (e) { return (e.data || {}).tool_use_id; });
        // a failure whose call is not in this burst shows on its own: never counted on another burst's line
        var lost = run.filter(function (e) { return isFailed(e) && ids.indexOf((e.data || {}).tool_use_id) < 0; });
        run = run.filter(function (e) { return lost.indexOf(e) < 0; });
        if (uses.length >= MIN && !(tail && running)) {
          var key = "grp" + (run[0].seq || 0), isOpen = !!(open || {})[key];
          var bad = run.filter(isFailed).length;
          out.push({ grp: true, key: key, first: run[0], n: uses.length, failed: bad, open: isOpen,
                     names: uses.map(function (e) { return (e.data || {}).name || "tool"; }),
                     len: run.length, sig: key + ":" + uses.length + ":" + run.length + ":" + bad + ":" + isOpen });
          if (isOpen) { run.forEach(function (e) { out.push(e); }); }
        } else { run.forEach(function (e) { out.push(e); }); }
        lost.forEach(function (e) { out.push(e); });
        run = [];
      }
      (evs || []).forEach(function (e) { if (isStep(e)) { run.push(e); } else { flush(false); out.push(e); } });
      flush(true);
      return out;
    }
    // the fold button text: "1 action", "N actions"
    function actionsLabel(n) { return n + (n === 1 ? " action" : " actions"); }
    // the fold button's accessible name, so a screen reader hears the failed count too: "3 actions, 1 failed"
    function buttonName(n, failed) { return actionsLabel(n) + (failed > 0 ? ", " + failed + " failed" : ""); }
    return { summarize: summarize, plan: plan, actionsLabel: actionsLabel, buttonName: buttonName, MIN: MIN };
  })();
  // gt-steps-pure:end
  var grpOpen = {};                                // burst key -> true when the person opened it
  var unfolded = false;                            // Find has words to look for: every fold is drawn open
  // Find searches what is drawn, so folded text is drawn while there are words to find, and folded again after
  function unfold(on) { if (on !== unfolded) { unfolded = on; rows = {}; paintOut(false); } }
  // agreed formats the Console adds beside its rows: the notes a plain level leaves out, as one pencil fold per turn,
  // and a question once it is answered ("You were asked"). Neither changes which events a level shows.
  function answerOf(e) {
    var id = (e.data || {}).tool_use_id;
    return (shownStore().list.filter(function (r) { return r.kind === "tool_result" && (r.data || {}).tool_use_id === id; })[0] || {}).data;
  }
  function extras(shown, planned) {
    var have = {}, add = [], notes = null, narr = view.show.narration ? {} : GTCON.narration(shown), done = {};
    // a question the terminal has answered folds to one line saying what was chosen (owner, 2026-12-01)
    shown.forEach(function (e) {
      var d = e.data || {};
      if (!d.question || firstSeq[keyOf(e)] <= cleared.seq || !(answerOf(e) || {}).answers) { return; }   // cancelled: not answered
      done[d.tool_use_id] = e.seq;
      add.push({ grp: true, answered: answerOf(e), key: "ans" + e.seq, first: e, at: e.seq, sig: "ans" + e.seq });
    });
    planned = planned.filter(function (e) { return e.grp || !(e.data || {}).question || !done[e.data.tool_use_id]; });
    planned.forEach(function (e) { if (!e.grp) { have[e.seq] = true; } });
    shown.forEach(function (e) {
      var d = e.data || {};
      if (firstSeq[keyOf(e)] <= cleared.seq || (d.question && done[d.tool_use_id])) { return; }
      if (e.kind === "user" && e.cat !== "system") { notes = null; }
      else if (e.kind === "assistant_text" && narr[e.seq] && !have[e.seq] && !d.partial) {
        if (!notes) { notes = { grp: true, notes: [], key: "nts" + e.seq, first: e, at: e.seq }; add.push(notes); }
        notes.notes.push(e);
        notes.sig = notes.key + ":" + notes.notes.length;
      } else if (e.kind === "tool_use" && d.name === "AskUserQuestion" && (d.input || {}).questions && !have[e.seq] && !done[d.tool_use_id] && answerOf(e)) {
        add.push({ grp: true, asked: true, key: "ask" + e.seq, first: e, at: e.seq, sig: "ask" + e.seq });
      }
    });
    var out = planned.slice();
    add.forEach(function (a) {
      var i = 0;
      while (i < out.length && ((out[i].grp ? out[i].first.seq : out[i].seq) || 0) < a.at) { i += 1; }
      out.splice(i, 0, a);
    });
    return out;
  }
  function plainRow(kind, glyph) {
    var box = el("div", "cl-row k-" + kind), gl = el("span", "cl-gl"), b = el("div", "cl-body");
    gl.setAttribute("data-g", glyph);
    box.appendChild(el("span", "cl-ts", ""));
    box.appendChild(gl);
    box.appendChild(b);
    return { box: box, body: b };
  }
  function foldNode(key, label, fill) {
    var r = plainRow("system", ""), d = el("details", "cl-det");
    d.appendChild(el("summary", null, label));
    fill(d);
    d.open = grpOpen[key] === true;
    d.addEventListener("toggle", function () { grpOpen[key] = d.open; });
    r.body.appendChild(d);
    addCopy(r.box, r.body);
    return r.box;
  }
  function notesNode(g) {
    var n = g.notes.length;
    return foldNode(g.key, sym("notes", "\u270e") + " " + n + " progress note" + (n === 1 ? "" : "s"), function (d) {
      g.notes.forEach(function (e) { var one = el("div", "cl-note"); one.appendChild(mdNode((e.data || {}).text)); d.appendChild(one); });
    });
  }
  function askedNode(g) {
    var r = plainRow("approval", "?"), said = answerOf(g.first) || {}, got = String(said.content || said.summary || "");
    r.body.appendChild(el("div", "cl-askh", "You were asked"));
    ((g.first.data.input || {}).questions || []).forEach(function (q) {
      var row = el("div", "cl-opts");
      r.body.appendChild(el("div", "cl-text", String(q.question || "")));
      (q.options || []).forEach(function (o) {
        var on = got.indexOf('="' + o.label) >= 0;
        row.appendChild(el("span", "cl-opt" + (on ? " on" : ""), (on ? "\u2713 " : "") + o.label));
      });
      r.body.appendChild(row);
    });
    addCopy(r.box, r.body);
    return r.box;
  }
  function answeredNode(g) {
    var got = (g.answered.answers || []).join(", ");
    return foldNode(g.key, "\u2713 You answered" + (got ? ": " + got : " in the terminal"), function (d) {
      var one = el("div", "cl-note");
      one.appendChild(mdNode(String((g.first.data || {}).text || "").split("**Waiting on your answer in the terminal:**").join("**Asked:**")));
      d.appendChild(one);
    });
  }
  // a message that is not from the person (another session, a plugin): grey and folded
  // what a terminal command printed, with its colours; each box or block symbol takes exactly one cell, as in the
  // terminal (the web font draws them wider, which pushed the columns apart)
  function terminalNode(e) {
    var row = el("div", "cl-row k-" + (KIND_CLASS[e.kind] || "system")), t = tsOf(e), gl = el("span", "cl-gl");
    var body = el("div", "cl-body"), pre = el("pre", "cl-ansi");
    row.appendChild(el("span", "cl-ts", t ? clockOf(t) : ""));
    gl.setAttribute("data-g", "\u2022");
    row.appendChild(gl);
    e.data.runs.forEach(function (r) {
      String(r[0]).split(/([\u2300-\u2bff])/).forEach(function (part, i) {
        if (!part) { return; }
        var s = el("span", i % 2 ? "cl-cell" : null, part);
        if (/^#[0-9a-f]{6}$/.test(r[1])) { s.style.color = r[1]; }
        if (String(r[2]).indexOf("b") >= 0) { s.style.fontWeight = "700"; }
        if (String(r[2]).indexOf("d") >= 0) { s.style.opacity = "0.65"; }
        pre.appendChild(s);
      });
    });
    body.appendChild(pre);
    row.appendChild(body);
    addCopy(row, body);
    return row;
  }
  function fromNode(e) {
    var d = e.data || {};
    if (e.kind === "assistant_text" && d.command_output && Array.isArray(d.runs)) { return terminalNode(e); }
    if (e.kind !== "user" || !d.origin || d.origin === "human" || d.console_marker) { return null; }
    var t = String(d.text || ""), name = /from-name="([^"]{1,40})"/.exec(t);
    var inner = /<cross-session-message[^>]*>([\s\S]*?)(?:<\/cross-session-message>|$)/.exec(t);
    return foldNode("from" + (e.seq || 0), "\u21b3 message from " + (name ? name[1] : d.origin), function (box) { box.appendChild(el("div", "cl-note cl-text", inner ? inner[1].trim() : t)); });
  }
  // the grey line at the end of a turn: when, how long, and what it wrote
  function endWords(w, t) {
    if (w.tone !== "done") { return w.text; }
    var cost = (sess.store.list.filter(function (e) { return e.kind === "cost" && (e.seq || 0) > (t.userSeq || t.after || 0); }).pop() || {}).data || {};
    var n = cost.tokens_out, now = new Date(), two = function (v) { return (v < 10 ? "0" : "") + v; };
    return two(now.getHours()) + ":" + two(now.getMinutes()) + " \u00b7 " + w.text.replace("Done in", "took") +
      (n ? " \u00b7 " + (n >= 1000 ? Math.round(n / 1000) + "k" : n) + " tokens written" : "");
  }
  function stepsNode(g) {
    if (g.notes) { return notesNode(g); }
    if (g.asked) { return askedNode(g); }
    if (g.answered) { return answeredNode(g); }
    var box = el("div", "cl-row k-step cl-grp");
    box.appendChild(el("span", "cl-ts", ""));
    var gl = el("span", "cl-gl");
    gl.setAttribute("data-g", "●");
    box.appendChild(gl);
    var b = el("div", "cl-body");
    b.appendChild(el("span", "sr-only", "Steps: "));
    var btn = el("button", "cl-fold", (g.open ? "▾" : "▸") + " " + sym("actions", "\u26a1") + " " + GTSTEPS.actionsLabel(g.n));
    btn.type = "button";
    btn.setAttribute("aria-expanded", g.open ? "true" : "false");
    btn.setAttribute("aria-label", GTSTEPS.buttonName(g.n, g.failed));
    btn.title = GTSTEPS.summarize(g.names) + (g.open ? ". Fold into one line" : ". Show every step, errors included (approvals are always shown)");
    btn.addEventListener("click", function () { grpOpen[g.key] = !g.open; delete rows[g.key]; paintOut(false); });
    b.appendChild(btn);
    // the failed count sits beside the button, not in it, so the button's fade never touches a failure
    if (g.failed) { b.appendChild(el("span", "k-error", " \u00b7 " + g.failed + " failed")); }
    box.appendChild(b);
    addCopy(box, b);
    return box;
  }
  // the rows of an opened burst sit indented under its heading
  var underLeft = 0;
  function under(node, e) {
    if (e.grp) { underLeft = e.open ? e.len : 0; node.classList.remove("cl-under"); return; }
    var on = underLeft > 0;
    if (on) { underLeft -= 1; }
    node.classList.toggle("cl-under", on);
  }
  function block(rowsOf) {
    var pre = el("pre", "cl-block");
    rowsOf.forEach(function (r) { pre.appendChild(el("span", "d-" + r.t, r.v)); });
    return pre;
  }
  function rendered(text) {
    var kind = GTCON.resultKind(text);
    if (kind === "json") { return el("pre", "cl-block", GTCON.pretty(text)); }
    if (kind === "diff") { return block(GTCON.diffRows(text)); }
    if (kind === "table") {
      var t = el("table", "cl-table");
      GTCON.tableRows(text).forEach(function (r, i) {
        var tr = el("tr");
        r.forEach(function (c) { tr.appendChild(el(i ? "td" : "th", null, c)); });
        t.appendChild(tr);
      });
      return t;
    }
    return el("pre", "cl-block", text);
  }
  function foldButton(id, open, n, what) {
    var b = el("button", "cl-fold", (open ? "▾ " : "▸ ") + n + " lines" + (what ? " " + what : ""));
    b.type = "button";
    b.setAttribute("aria-expanded", open ? "true" : "false");
    b.title = open ? "Fold (hide the output)" : "Unfold (show the output)";
    b.addEventListener("click", function () { toggleFold(id, !open); });
    return b;
  }
  function toolUse(b, d) {
    var name = d.name || "tool", sum = String(d.input_summary || "");
    if (sum.indexOf(name + ": ") === 0) { sum = sum.slice(name.length + 2); }
    var head = el("div", "cl-text");
    head.appendChild(el("span", "cl-tool", name));
    var full = !!view.show.results;           // without Tool results an action is ONE short line (owner: less than a terminal)
    if (!full) { var one = sum.split("\n")[0]; sum = one.length > 100 ? one.slice(0, 99) + "\u2026" : one + (one === sum ? "" : " \u2026"); }
    head.appendChild(document.createTextNode("(" + sum + ")"));
    b.appendChild(head);
    var diff = GTCON.editDiff(name, d.input);
    if (diff && diff.length > 1) {
      var id = d.tool_use_id || "";
      var long = !full || diff.length > GTCON.FOLD_LINES, open = isOpen(id, long);
      if (long) { b.appendChild(foldButton(id, open, diff.length - 1, "of changes")); }
      if (open) { b.appendChild(block(diff)); }
    }
  }
  function toolResult(b, d) {
    var text = String(d.content || d.summary || ""), id = d.tool_use_id || "";
    var res = el("div", "cl-res" + (d.is_error ? " err" : ""));
    if (!text.trim()) { res.appendChild(el("span", "cl-dim", d.is_error ? "error (no output)" : "(no output)")); b.appendChild(res); return; }
    var long = GTCON.foldDefault(text), open = isOpen(id, long);
    if (long || folds[id] === false) { res.appendChild(foldButton(id, open, GTCON.lineCount(text), d.is_error ? "of error output" : "")); }
    if (open) { res.appendChild(rendered((d.is_error ? "error: " : "") + text)); }
    b.appendChild(res);
  }
