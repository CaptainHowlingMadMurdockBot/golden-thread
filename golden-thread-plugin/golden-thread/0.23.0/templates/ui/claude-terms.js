// Included into claude.html's script by gt_ui.render_page (page scope: G, $, el, clear, log, input, sess, sayStatus, say, grow).
// Owner request 2026-11-21: (1) `@` picks a file, (2) a per-project word list feeds autocomplete, (3) the same list gives
// hover meanings in answers. The server holds the lists (gt_ui_terms.py); this page asks, shows names as plain text and puts
// the chosen one in the prompt box. No model decides anything here. The rules are three pure functions with tests.
  // gt-terms-pure:begin
  var GTTERMS = (function () {
    // the word being typed at the caret: the run of non-space characters around it -> {start, end, token}
    function tokenAt(text, caret) {
      var s = caret, e = caret;
      while (s > 0 && !/\s/.test(text.charAt(s - 1))) { s--; }
      while (e < text.length && !/\s/.test(text.charAt(e))) { e++; }
      return { start: s, end: e, token: text.slice(s, caret) };
    }
    // the words to offer for a typed token: prefix matches first, then word-start matches, then the rest; at most `max`
    function rank(terms, q, max) {
      var ql = String(q || "").toLowerCase();
      if (ql.length < 2 || /^\d+$/.test(ql)) { return []; }
      var a = [], b = [], c = [];
      (terms || []).forEach(function (t) {
        var w = String(t.t).toLowerCase();
        if (w === ql) { return; }
        if (w.indexOf(ql) === 0) { a.push(t); } else if (new RegExp("[\\s._/-]" + ql.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).test(w)) { b.push(t); } else if (w.indexOf(ql) > 0) { c.push(t); }
      });
      return a.concat(b, c).slice(0, max || 8);
    }
    // a typed line that opens a project -> its Projects/ folder name, or "" : the folder name itself, a unique prefix, or
    // unique initials (ats = automated-trading-system) among `projects`; with no list, a plain folder-shaped word is taken as given
    function projectFrom(line, projects) {
      var m = /^\s*\/(?:gt:)?gt-open\s+([A-Za-z0-9][A-Za-z0-9-]{0,60})\s*$/.exec(line) || /^\s*\/project\s+([A-Za-z0-9][A-Za-z0-9-]{0,60})\s*$/.exec(line);
      if (!m) { return ""; }
      var w = m[1].toLowerCase(), list = projects || [];
      if (!list.length) { return w; }
      if (list.indexOf(w) >= 0) { return w; }
      var pre = list.filter(function (p) { return p.indexOf(w) === 0; });
      if (pre.length === 1) { return pre[0]; }
      var ini = list.filter(function (p) { return p.split("-").map(function (x) { return x.charAt(0); }).join("") === w; });
      return ini.length === 1 ? ini[0] : "";
    }
    return { tokenAt: tokenAt, rank: rank, projectFrom: projectFrom };
  })();
  // gt-terms-pure:end
  var TERMS = { project: null, rows: [], byWord: {}, re: null, seq: 0 };
  function termsLoad(project) {
    var seq = ++TERMS.seq;
    G.read("/api/console/terms" + (project ? "?project=" + encodeURIComponent(project) : "")).then(function (r) {
      if (seq !== TERMS.seq || r.status !== 200 || !r.data || !Array.isArray(r.data.terms)) { return; }
      TERMS.project = project || null;
      TERMS.rows = r.data.terms.filter(function (t) { return t && typeof t.t === "string"; });
      TERMS.byWord = {};
      var hover = [];
      TERMS.rows.forEach(function (t) { if (typeof t.def === "string" && t.def) { TERMS.byWord[t.t.toLowerCase()] = t; hover.push(t.t); } });
      hover.sort(function (a, b) { return b.length - a.length; });
      TERMS.re = hover.length ? new RegExp(hover.map(function (w) { return w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); }).join("|"), "gi") : null;
      sess.project = project || null;
      termsMark();
    }).catch(function () { /* no list: no completions and no hovers */ });
  }
  // a typed /gt:gt-open X or /project X sets the project (before the line is sent; the line itself still goes on)
  input.addEventListener("keydown", function (ev) {
    if (ev.key !== "Enter" || ev.shiftKey || ev.isComposing) { return; }
    var p = GTTERMS.projectFrom(input.value, sess.projects);
    if (!p) { return; }
    if (/^\s*\/project\b/.test(input.value)) {
      ev.preventDefault(); ev.stopImmediatePropagation(); input.value = ""; grow();
      termsLoad(p); sayStatus("Project words and file links now follow " + p + ".", true);
      return;
    }
    termsLoad(p);
  }, true);
  // hover meanings: the first mention of a term with a meaning, in each answer paragraph, gets a tooltip
  var termTimer = 0, termBusy = false;
  function termsMark() {
    termTimer = 0;
    if (termBusy || !TERMS.re || !log) { return; }
    termBusy = true;
    try {
      var w = document.createTreeWalker(log, NodeFilter.SHOW_TEXT, null), n, nodes = [];
      while ((n = w.nextNode()) && nodes.length < 3000) {
        if (!n.nodeValue || n.nodeValue.length < 3 || n.nodeValue.length > 20000) { continue; }
        var ok = true;
        for (var p = n.parentNode; p && p !== log; p = p.parentNode) {
          if (p.nodeType === 1 && (/^(A|BUTTON|TEXTAREA|INPUT|SCRIPT|STYLE|CODE|PRE)$/.test(p.tagName) || (p.classList && (p.classList.contains("cl-term") || p.classList.contains("cl-user") || p.classList.contains("k-user"))))) { ok = false; break; }
        }
        if (ok && n.parentNode && n.parentNode.closest && n.parentNode.closest(".cl-md")) { nodes.push(n); }
      }
      var seenIn = new Map();
      nodes.forEach(function (node) {
        var text = node.nodeValue, last = 0, frag = null, m, block = node.parentNode.closest("p, li, td, th, .cl-fv") || node.parentNode;
        var seen = seenIn.get(block) || {};
        seenIn.set(block, seen);
        TERMS.re.lastIndex = 0;
        while ((m = TERMS.re.exec(text))) {
          var at = m.index, end = at + m[0].length, before = at ? text.charAt(at - 1) : "", after = end < text.length ? text.charAt(end) : "";
          if (/[\w-]/.test(before) || /[\w-]/.test(after)) { continue; }
          var key = m[0].toLowerCase(), t = TERMS.byWord[key];
          if (!t || seen[key]) { continue; }
          seen[key] = true;
          if (!frag) { frag = document.createDocumentFragment(); }
          if (at > last) { frag.appendChild(document.createTextNode(text.slice(last, at))); }
          var sp = el("span", "cl-term", m[0]);
          sp.title = t.def;
          sp.setAttribute("data-term", t.t);
          frag.appendChild(sp);
          last = end;
        }
        if (frag) {
          if (last < text.length) { frag.appendChild(document.createTextNode(text.slice(last))); }
          node.parentNode.replaceChild(frag, node);
        }
      });
    } finally { termBusy = false; }
  }
  if (typeof MutationObserver === "function" && log) {
    new MutationObserver(function () { if (!termBusy && !termTimer && TERMS.re) { termTimer = setTimeout(termsMark, 300); } }).observe(log, { childList: true, subtree: true });
  }
  // autocomplete: `@` files and project words, in a list like the slash list
  var ac = { ul: null, items: [], at: -1, tok: null, seq: 0, timer: 0, moved: false };
  function acClose() { if (ac.ul) { ac.ul.hidden = true; clear(ac.ul); } ac.items = []; ac.at = -1; ac.moved = false; }
  function acPaint() {
    clear(ac.ul);
    ac.items.forEach(function (it, i) {
      var li = el("li", "cl-opt");
      li.setAttribute("role", "option");
      li.setAttribute("aria-selected", i === ac.at ? "true" : "false");
      li.appendChild(el("span", "c", it.label));
      if (it.note) { li.appendChild(el("span", "d", it.note)); }
      li.addEventListener("mousedown", function (ev) { ev.preventDefault(); ac.at = i; acAccept(); });
      ac.ul.appendChild(li);
    });
    ac.ul.hidden = !ac.items.length;
  }
  function acAccept() {
    var it = ac.items[ac.at];
    if (!it || !ac.tok) { acClose(); return; }
    var v = input.value, ins = it.insert + (it.dir ? "" : " ");
    input.value = v.slice(0, ac.tok.start) + ins + v.slice(ac.tok.end).replace(/^[^\S\n]/, "");
    var c = ac.tok.start + ins.length;
    input.setSelectionRange(c, c);
    acClose();
    grow();
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }
  function acUpdate() {
    if (!ac.ul) {
      var anchor = $("cl-list");
      if (!anchor) { return; }
      ac.ul = el("ul", "cl-list");
      ac.ul.id = "cl-ac"; ac.ul.setAttribute("role", "listbox"); ac.ul.setAttribute("aria-label", "Suggestions"); ac.ul.hidden = true;
      anchor.parentNode.insertBefore(ac.ul, anchor.nextSibling);
    }
    var tk = GTTERMS.tokenAt(input.value, input.selectionStart || 0), seq = ++ac.seq;
    if (!tk.token || tk.token.charAt(0) === "/" || input.selectionStart !== input.selectionEnd) { acClose(); return; }
    ac.tok = tk;
    if (tk.token.charAt(0) === "@") {
      var q = tk.token.slice(1);
      G.read("/api/console/files?q=" + encodeURIComponent(q) + (sess.id ? "&session_id=" + encodeURIComponent(sess.id) : "") +
             (TERMS.project ? "&project=" + encodeURIComponent(TERMS.project) : "")).then(function (r) {
        if (seq !== ac.seq || r.status !== 200 || !r.data || !Array.isArray(r.data.files)) { return; }
        ac.items = r.data.files.slice(0, 10).map(function (f) { return { label: f.p, insert: "@" + f.p, dir: !!f.d, note: f.d ? "folder" : "" }; });
        ac.at = ac.items.length ? 0 : -1; ac.moved = false; acPaint();
      }).catch(function () { acClose(); });
      return;
    }
    var hits = GTTERMS.rank(TERMS.rows, tk.token, 8);
    ac.items = hits.map(function (t) { return { label: t.t, insert: t.t, dir: false, note: t.def || (t.src === "file" ? "file" : "") }; });
    ac.at = ac.items.length ? 0 : -1; ac.moved = false; acPaint();
  }
  input.addEventListener("input", function () { clearTimeout(ac.timer); ac.timer = setTimeout(acUpdate, 120); });
  input.addEventListener("keydown", function (ev) {
    if (!ac.ul || ac.ul.hidden || !ac.items.length || ev.ctrlKey || ev.metaKey || ev.altKey || ev.isComposing) { return; }
    var k = ev.key;
    if (k === "ArrowDown" || k === "ArrowUp") { ev.preventDefault(); ev.stopImmediatePropagation(); ac.moved = true; ac.at = (ac.at + (k === "ArrowDown" ? 1 : ac.items.length - 1)) % ac.items.length; acPaint(); }
    // Enter picks a file whenever the @ list is open (the line is half typed); a suggested WORD only after an arrow key
    else if (k === "Tab" || (k === "Enter" && !ev.shiftKey && (ac.moved || (ac.tok.token.charAt(0) === "@" && ac.items[ac.at].insert !== ac.tok.token)))) { ev.preventDefault(); ev.stopImmediatePropagation(); acAccept(); }
    else if (k === "Escape") { ev.preventDefault(); ev.stopImmediatePropagation(); acClose(); }
  }, true);
  input.addEventListener("blur", function () { setTimeout(acClose, 150); });
  termsLoad(null);                                  // the vault's vocabulary pack, until a project is named
