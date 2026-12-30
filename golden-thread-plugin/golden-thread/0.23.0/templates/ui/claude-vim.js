// Included into claude.html's script by gt_ui.render_page (page scope: input, prefs, el, $, grow, setPref). Vim keys for the
// prompt (owner, 2026-11-21: "we can make it behave like vim if the user wants"), off by default, on with /vim or the
// preference. Normal mode: h l 0 ^ $ w b e, x X D, dd, cc, i a I A o O, u, p, Enter sends as always; every other plain key
// does nothing, so a stray letter never types. The rules are one pure function; the page glue below only applies its answer.
  // gt-vim-pure:begin
  var GTVIM = (function () {
    function isWord(c) { return /[A-Za-z0-9_]/.test(c); }
    function lineStart(t, c) { return t.lastIndexOf("\n", c - 1) + 1; }
    function lineEnd(t, c) { var e = t.indexOf("\n", c); return e < 0 ? t.length : e; }
    function wordFwd(t, c) {
      var n = t.length;
      if (c < n && isWord(t.charAt(c))) { while (c < n && isWord(t.charAt(c))) { c++; } } else { while (c < n && !isWord(t.charAt(c)) && !/\s/.test(t.charAt(c))) { c++; } }
      while (c < n && /\s/.test(t.charAt(c))) { c++; }
      return c;
    }
    function wordBack(t, c) {
      while (c > 0 && /\s/.test(t.charAt(c - 1))) { c--; }
      if (c > 0 && isWord(t.charAt(c - 1))) { while (c > 0 && isWord(t.charAt(c - 1))) { c--; } } else { while (c > 0 && !isWord(t.charAt(c - 1)) && !/\s/.test(t.charAt(c - 1))) { c--; } }
      return c;
    }
    function wordEnd(t, c) {
      var n = t.length;
      c = Math.min(c + 1, n);
      while (c < n && /\s/.test(t.charAt(c))) { c++; }
      if (c < n && isWord(t.charAt(c))) { while (c + 1 < n && isWord(t.charAt(c + 1))) { c++; } } else { while (c + 1 < n && !isWord(t.charAt(c + 1)) && !/\s/.test(t.charAt(c + 1))) { c++; } }
      return Math.min(c, Math.max(0, n - 1));
    }
    // state: {mode: "insert" | "normal", op: "" | "d" | "c", reg: string}; -> {mode, op, reg, text, caret, handled, edit}
    function step(st, key, text, caret) {
      var r = { mode: st.mode, op: "", reg: st.reg || "", text: text, caret: caret, handled: true, edit: false };
      var t = text, c = caret, ls, le;
      if (st.mode === "insert") {
        if (key === "Escape") { r.mode = "normal"; r.caret = Math.max(lineStart(t, c), c - 1); return r; }
        r.handled = false; return r;
      }
      if (key === "Enter" || key.length > 1 && key !== "Escape") { r.handled = false; return r; }       // arrows, Enter, Tab...: as usual
      if (key === "Escape") { return r; }
      ls = lineStart(t, c); le = lineEnd(t, c);
      if (st.op) {
        if (key === st.op) {                                      // dd / cc: the whole line
          r.reg = t.slice(ls, le); var from = ls, to = le < t.length ? le + 1 : le;
          if (st.op === "d" && to === le && ls > 0) { from = ls - 1; }
          r.text = t.slice(0, from) + t.slice(to); r.caret = Math.min(from, r.text.length); r.edit = true;
          if (st.op === "c") { r.text = t.slice(0, ls) + t.slice(le); r.caret = ls; r.mode = "insert"; }
          return r;
        }
        return r;                                                  // an operator then anything else: cancelled
      }
      switch (key) {
        case "h": r.caret = Math.max(ls, c - 1); return r;
        case "l": r.caret = Math.min(Math.max(ls, le - 1), c + 1); return r;
        case "0": r.caret = ls; return r;
        case "^": var m = /\S/.exec(t.slice(ls, le)); r.caret = m ? ls + m.index : ls; return r;
        case "$": r.caret = Math.max(ls, le - 1); return r;
        case "w": r.caret = Math.min(wordFwd(t, c), Math.max(0, t.length - 1)); return r;
        case "b": r.caret = wordBack(t, c); return r;
        case "e": r.caret = wordEnd(t, c); return r;
        case "j": var nl = t.indexOf("\n", c); if (nl < 0) { r.handled = false; return r; } r.caret = Math.min(nl + 1 + (c - ls), lineEnd(t, nl + 1)); return r;
        case "k": if (ls === 0) { r.handled = false; return r; } var pe = ls - 1, ps = lineStart(t, pe); r.caret = Math.min(ps + (c - ls), pe); return r;
        case "i": r.mode = "insert"; return r;
        case "a": r.mode = "insert"; r.caret = Math.min(c + 1, le); return r;
        case "I": r.mode = "insert"; r.caret = ls; return r;
        case "A": r.mode = "insert"; r.caret = le; return r;
        case "o": r.mode = "insert"; r.text = t.slice(0, le) + "\n" + t.slice(le); r.caret = le + 1; r.edit = true; return r;
        case "O": r.mode = "insert"; r.text = t.slice(0, ls) + "\n" + t.slice(ls); r.caret = ls; r.edit = true; return r;
        case "x": if (c < le) { r.reg = t.charAt(c); r.text = t.slice(0, c) + t.slice(c + 1); r.edit = true; r.caret = Math.min(c, Math.max(ls, lineEnd(r.text, ls) - 1)); } return r;
        case "X": if (c > ls) { r.reg = t.charAt(c - 1); r.text = t.slice(0, c - 1) + t.slice(c); r.caret = c - 1; r.edit = true; } return r;
        case "D": if (c < le) { r.reg = t.slice(c, le); r.text = t.slice(0, c) + t.slice(le); r.edit = true; r.caret = Math.max(ls, c - 1); } return r;
        case "p": if (st.reg) { r.text = t.slice(0, c + 1) + st.reg + t.slice(c + 1); r.caret = c + st.reg.length; r.edit = true; } return r;
        case "d": case "c": r.op = key; return r;
        default: return r;                                         // any other plain key does nothing in normal mode
      }
    }
    return { step: step };
  })();
  // gt-vim-pure:end
  var vimSt = { mode: "insert", op: "", reg: "" }, vimUndo = [], vimTag = null;
  function vimPaint() {
    if (!vimTag) {
      var strip = $("cl-sess-status"), anchor = $("cl-golive") || $("cl-phone");
      if (!strip || !anchor) { return; }
      vimTag = document.createElement("span"); vimTag.id = "cl-vim"; vimTag.className = "cl-msg"; vimTag.setAttribute("aria-live", "polite");
      strip.insertBefore(vimTag, anchor);
    }
    vimTag.hidden = !prefs.vim;
    vimTag.textContent = prefs.vim ? (vimSt.mode === "normal" ? "-- NORMAL --" : "-- INSERT --") : "";
    input.style.caretShape = prefs.vim && vimSt.mode === "normal" ? "block" : "";
  }
  input.addEventListener("keydown", function (ev) {
    if (!prefs.vim) { return; }
    if (ev.ctrlKey || ev.metaKey || ev.altKey || ev.isComposing) { return; }
    var k = ev.key, val = input.value, at = input.selectionStart || 0;
    if (vimSt.mode === "insert" && k !== "Escape") { return; }
    if (vimSt.mode === "insert" && k === "Escape" && document.querySelector(".cl-list:not([hidden])")) { return; }   // Escape closes an open list first
    var r = GTVIM.step(vimSt, k, val, at);
    if (!r.handled) { return; }
    ev.preventDefault();
    if (r.edit) { vimUndo.push([val, at]); if (vimUndo.length > 50) { vimUndo.shift(); } }
    if (k === "u" && vimSt.mode === "normal" && !vimSt.op) { var u = vimUndo.pop(); if (u) { input.value = u[0]; input.setSelectionRange(u[1], u[1]); grow(); } vimPaint(); return; }
    if (r.text !== val) { input.value = r.text; grow(); }
    input.setSelectionRange(r.caret, r.caret);
    vimSt = { mode: r.mode, op: r.op, reg: r.reg };
    vimPaint();
  }, true);
  setInterval(vimPaint, 800);
