// claude-md.js (0.23.0): the console's answer text: markdown drawn as elements, and the Minimal lead. Included into
// claude.html when the page is served, so that page stays under MAX_TEMPLATE. Plain rules only: no model.
  // Markdown in answers (owner, 2026-11-20: raw ** marks and | tables were unreadable). mdBlocks and mdInline only
  // split the text; the page builds elements with textContent, so no HTML is ever made from text.
  function mdInline(text) {
    var out = [], t = String(text == null ? "" : text), last = 0, m;
    var re = /(`[^`\n]+`)|\*\*((?:`[^`\n]*`|[^`\n])+?)\*\*|\*([^*\s`][^*`\n]*?)\*|\[([^\[\]\n]{1,200})\]\((https?:\/\/[^\s()<>]{1,2000})\)/g;
    while ((m = re.exec(t))) {
      if (m.index > last) { out.push({ t: "text", v: t.slice(last, m.index) }); }
      if (m[1]) { out.push({ t: "code", v: m[1].slice(1, -1) }); }
      else if (m[2]) { out.push({ t: "b", v: m[2] }); }
      else if (m[3]) { out.push({ t: "i", v: m[3] }); }
      else { out.push({ t: "a", v: m[4], href: m[5] }); }     // a web address only: nothing else is ever a link
      last = m.index + m[0].length;
    }
    if (last < t.length) { out.push({ t: "text", v: t.slice(last) }); }
    return out;
  }
  function mdCells(line) {
    var x = line.trim();
    if (x.charAt(0) === "|") { x = x.slice(1); }
    if (x.charAt(x.length - 1) === "|") { x = x.slice(0, -1); }
    return x.split("|").map(function (c) { return c.trim(); });
  }
  function mdBlocks(text) {
    var lines = String(text == null ? "" : text).replace(/\r\n/g, "\n").split("\n"), out = [], i = 0, para = [], m;
    var UL = /^\s*[-*+]\s+/, OL = /^\s*\d+[.)]\s+/;
    function flush() { if (para.length) { out.push({ t: "p", text: para.join("\n") }); para = []; } }
    while (i < lines.length) {
      var l = lines[i];
      if (/^\s*(```|~~~)/.test(l)) {
        flush();
        var code = [], lang = (/^\s*(?:`{3,}|~{3,})[ \t]*([A-Za-z0-9_+-]*)/.exec(l) || ["", ""])[1].toLowerCase();   // the word after the fence
        i += 1;
        while (i < lines.length && !/^\s*(```|~~~)/.test(lines[i])) { code.push(lines[i]); i += 1; }
        i += 1;
        out.push({ t: "code", text: code.join("\n"), lang: lang });
        continue;
      }
      if (!l.trim()) { flush(); i += 1; continue; }
      if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(l)) { flush(); out.push({ t: "hr", text: "" }); i += 1; continue; }
      if (/^\s{0,3}>/.test(l)) {
        flush();
        var said = [];
        while (i < lines.length && /^\s{0,3}>/.test(lines[i])) { said.push(lines[i].replace(/^(\s*>)+[ \t]*/, "")); i += 1; }   // every mark goes: no quote inside a quote
        out.push({ t: "quote", text: said.join("\n") });
        continue;
      }
      if ((m = /^\s*(#{1,6})\s+(.*)$/.exec(l))) { flush(); out.push({ t: "h", n: m[1].length, text: m[2] }); i += 1; continue; }
      if (/^\s*\|/.test(l) && i + 1 < lines.length && /-/.test(lines[i + 1]) && /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(lines[i + 1])) {
        flush();
        var head = mdCells(l), rows = [];
        i += 2;
        while (i < lines.length && /^\s*\|/.test(lines[i])) { rows.push(mdCells(lines[i])); i += 1; }
        out.push({ t: "table", head: head, rows: rows });
        continue;
      }
      if (UL.test(l) || OL.test(l)) {
        flush();
        var ord = OL.test(l), re = ord ? OL : UL, items = [], subs = {}, base = l.search(/\S/);
        while (i < lines.length) {
          var x = lines[i], mark = UL.test(x) ? UL : OL.test(x) ? OL : null;
          if (items.length && mark && x.search(/\S/) >= base + 2) {   // a sub-list stays inside its item: the numbering goes on
            var s = subs[items.length - 1] || (subs[items.length - 1] = { t: mark === OL ? "ol" : "ul", items: [] });
            s.items.push(x.replace(mark, "")); i += 1;
          }
          else if (re.test(x)) { items.push(x.replace(re, "")); i += 1; }
          else if (items.length && /^\s{2,}\S/.test(x) && !mark) {
            var into = subs[items.length - 1] ? subs[items.length - 1].items : items;
            into[into.length - 1] += " " + x.trim(); i += 1;
          }
          else { break; }
        }
        out.push({ t: ord ? "ol" : "ul", items: items, subs: subs, start: ord ? parseInt(l, 10) : null });
        continue;
      }
      para.push(l);
      i += 1;
    }
    flush();
    return out;
  }
  // The answer is the text before its trailing sections (Needs from you, Suggestions, Verification); Minimal always
  // shows it, plus the closing question when that sits in a trailing section. Nothing here asks a model.
  var TAIL_RE = /^\s*(?:#{1,6}\s*)?(?:\*\*|__)?\s*(?:(?:what\s+i\s+|i\s+)?need(?:s|ed)?\s+from\s+you|what\s+i\s+need|your\s+call|suggestions?|verification|next\s+steps?)\b/i;
  // What the reader is expected to give ("What I need from you", "Needs from you", ...) is never folded away.
  var NEED_RE = /^\s*(?:#{1,6}\s*)?(?:\*\*|__)?\s*(?:(?:what\s+i\s+|i\s+)?need(?:s|ed)?\s+from\s+you|what\s+i\s+need|your\s+call)\b/i;
  // The section ends at the next section or heading, and at a plain paragraph that follows what was asked: after a blank
  // line only a list, a numbered item, a table row or an indented line still belongs to it.
  var MORE_RE = /^(\s*([-*+]|\d+[.)])\s|\s*\||\s{2,}\S|\s*(```|~~~))/;
  function needPart(text) { return sectionPart(text, NEED_RE); }
  var SUG_RE = /^\s*(?:#{1,6}\s*)?(?:\*\*|__)?\s*suggestions?\s*(?=:|\*\*|__|$)/i;
  function sectionPart(text, start) {              // -> the section that begins with `start`, as written, or ""
    var lines = String(text == null ? "" : text).replace(/\r\n/g, "\n").split("\n"), fence = false, got = [], filled = false, gap = false;
    for (var i = 0; i < lines.length; i++) {
      var l = lines[i];
      if (/^\s*(```|~~~)/.test(l)) { fence = !fence; }
      else if (!fence) {
        if (start.test(l)) {
          got.push(l);
          filled = filled || l.replace(start, "").replace(/[\s:*_?.#-]/g, "") !== "";
          gap = false;
          continue;
        }
        if (got.length && (TAIL_RE.test(l) || /^\s*#{1,6}\s/.test(l) || /^\s*(\*\*|__)[^*_\n]+(\*\*|__)/.test(l))) { break; }
        if (got.length && !l.trim()) { gap = filled; }
        else if (got.length) {
          if (gap && !MORE_RE.test(l)) { break; }
          gap = false;
          filled = true;
        }
      }
      if (got.length) { got.push(l); }
    }
    return got.join("\n").trim();
  }
  var MIN_ANSWER_MAX = 1200;
  function splitAnswer(text) {
    var t = String(text == null ? "" : text).replace(/\r\n/g, "\n").trim(), lines = t.split("\n"), fence = false;
    for (var i = 0; i < lines.length; i++) {
      if (/^\s*(```|~~~)/.test(lines[i])) { fence = !fence; continue; }
      if (!fence && TAIL_RE.test(lines[i])) { return { answer: lines.slice(0, i).join("\n").trim(), rest: lines.slice(i).join("\n").trim() }; }
    }
    return { answer: t, rest: "" };
  }
  // The key facts of an answer: its "Label: value" bullets whose value holds a number (counts, versions, sizes).
  var FACT_MAX = 6, FACT_VALUE_MAX = 400;       // long values wrap in the box; they are cut only far past a screenful
  function mdFact(item) {
    var m = /^(?:\*\*|__)([^*_\n]{1,40}?):?(?:\*\*|__):?\s+(.+)$/.exec(item) || /^([A-Za-z][A-Za-z0-9 \/'-]{0,38}):\s+(.+)$/.exec(item);
    if (!m || !/\d/.test(m[2])) { return null; }
    var v = m[2].trim();
    if (v.length > FACT_VALUE_MAX) { v = v.slice(0, FACT_VALUE_MAX - 1).replace(/\s+\S*$/, "") + "…"; }
    return { label: m[1].trim(), value: v };
  }
  function nonEmptyLines(t) { return String(t).split("\n").filter(function (l) { return l.trim(); }).length; }
  // What Minimal shows of an answer: its opening paragraph(s), its first table, its key facts and its closing
  // question; the rest is "Show the rest". {blocks, facts, tail, hidden, whole}
  function minimalLead(text) {
    var t = String(text == null ? "" : text).trim(), sp = splitAnswer(t), body = sp.answer || t, blocks = mdBlocks(body);
    var q = GTCON.minimalAnswer(t), lead = [], i = 0, table = null, facts = [], paras = 0;
    while (i < blocks.length) {                    // up to two opening paragraphs, with the heading(s) they sit under
      var head = blocks[i].t === "h" || blocks[i].t === "hr" || (blocks[i].t === "p" && /^\s*(\*\*|__)[^*_\n]+(\*\*|__):?\s*$/.test(blocks[i].text));   // a bold label line is a heading
      if (head ? paras > 0 : (blocks[i].t !== "p" && blocks[i].t !== "quote") || paras === 2) { break; }
      if (!head) { paras += 1; }
      lead.push(blocks[i]);
      i += 1;
    }
    if (!paras) { lead = []; }                     // a heading with no text under it is no opening
    blocks.forEach(function (b) {
      if (b.t === "table" && !table) { table = b; }
      if (b.t === "ul" || b.t === "ol") {
        b.items.forEach(function (it, n) {
          [it].concat((b.subs[n] || { items: [] }).items).forEach(function (x) { var f = facts.length < FACT_MAX ? mdFact(x) : null; if (f) { facts.push(f); } });
        });
      }
    });
    if (!sp.rest && t.length <= MIN_ANSWER_MAX && blocks.every(function (b) { return b.t === "p" || b.t === "quote" || b.t === "hr"; })) {
      return { blocks: blocks, facts: [], tail: [], hidden: 0, whole: true };
    }
    var shown = lead.slice();
    if (table) { shown.push(table); }
    // the closing question is always in sight: added after the lead unless the lead already holds it (it was once looked
    // for in the whole answer, so an answer with no closing section hid its question behind "Show the rest")
    var asked = lead.some(function (b) { return b.text.indexOf(q.text) >= 0; });
    var need = needPart(t), inLead = need && lead.some(function (b) { return need.indexOf(b.text) >= 0; });
    if (inLead) { need = ""; }
    var ask = q.kind === "question" && !asked && need.indexOf(q.text) < 0 ? q.text : "";
    var tail = (need ? [{ t: "need", blocks: mdBlocks(need) }] : []).concat(ask ? mdBlocks(ask) : []);
    if (!shown.length && !facts.length) {
      var f2 = mdBlocks(q.text), also = need && need.indexOf(q.text) < 0 ? [{ t: "need", blocks: mdBlocks(need) }] : [];
      return { blocks: f2, facts: [], tail: also, hidden: Math.max(0, nonEmptyLines(t) - nonEmptyLines(q.text) - (also.length ? nonEmptyLines(need) : 0)), whole: !!q.whole || q.kind === "empty" };
    }
    var used = 0;
    lead.forEach(function (b) { used += nonEmptyLines(b.text); });
    if (table) { used += 2 + table.rows.length; }
    used += facts.length + (need ? nonEmptyLines(need) : 0) + (ask ? nonEmptyLines(ask) : 0);
    var hidden = Math.max(0, nonEmptyLines(t) - used);
    return { blocks: shown, facts: facts, tail: tail, hidden: hidden, whole: hidden === 0 };
  }
  // The highlight standard (one table, so every answer is marked the same way): a FIGURE (a date, a time, a version, an
  // amount, a size, a plain number) is blue and bold; a FAILURE word is red, a CAUTION word amber, a GOOD word green. Digits glued to a name (MSTP3, c4, v2-beta) are part
  // of the name and are never marked. Code spans are never marked. Pure rules: no model decides what is marked.
  // Three word lists (owner, 2026-12-01), each its own colour; a person's own list replaces a built-in one.
  var HOT_IDS = ["bad", "warn", "good", "4", "5", "6", "7", "8", "9", "10"];       // the first list with a word wins
  var HOT_WORDS = { bad: "failed, failure, failures, error, errors, blocked, refused, cannot, can't",
                    warn: "not yet, not, never, no longer, missing, overdue, unverified, undecided",
                    good: "passed, passes, fixed, done, committed, installed" };
  var HOT_FIGURES = [
    "(\\d{4}-\\d{2}-\\d{2}(?:[T ]\\d{2}:\\d{2}(?::\\d{2})?)?)",                    // 1 a date, with a time when given
    "(\\d{1,2}:\\d{2}(?::\\d{2})?(?: ?(?:AM|PM|CT|CST|UTC))?)",                         // 2 a time
    "(v?\\d+(?:\\.\\d+){1,3})",                                                         // 3 a version or a decimal
    "([$\\u20ac\\u00a3]\\s?\\d(?:[\\d,]*\\d)?(?:\\.\\d+)?[kKmMbB]?)",                                       // 4 an amount
    "(\\d(?:[\\d,]*\\d)?(?: ?(?:%|ms|KB|MB|GB|MiB|GiB|k))?)"                                      // 5 a number, with a unit that belongs to it
  ];
  function hotGroup(list) {                       // "a, not yet" -> one group, longest first; no words: never matches
    var words = String(list).split(",").map(function (w) { return w.trim().replace(/\s+/g, " "); })
      .filter(function (w) { return /^[A-Za-z0-9]([A-Za-z0-9' -]{0,38}[A-Za-z0-9])?$/.test(w); }).slice(0, 100);
    words.sort(function (x, y) { return y.length - x.length; });
    return words.length ? "(\\b(?:" + words.join("|") + ")\\b)" : "((?!))";
  }
  function hotBuild(own) {                        // own[i] = the person's list for HOT_IDS[i]; "" = the built-in one
    return new RegExp(HOT_FIGURES.concat(HOT_IDS.map(function (id, i) { return hotGroup(own[i] || HOT_WORDS[id] || ""); })).join("|"), "gi");
  }
  var HOT_RE = hotBuild([]);
  function mdWordLists(own) {                     // -> true when what is marked changed
    var next = hotBuild(own || []);
    var changed = next.source !== HOT_RE.source;
    HOT_RE = next;
    return changed;
  }
  function mdHot(text) {                          // -> [{k: "fig" | a HOT_IDS id | "", v}] covering the whole text, in order
    var t = String(text == null ? "" : text), out = [], last = 0, m;
    HOT_RE.lastIndex = 0;
    while ((m = HOT_RE.exec(t))) {
      var li = 0, at = m.index, end = at + m[0].length;
      while (li < HOT_IDS.length && !m[6 + li]) { li += 1; }
      var kind = HOT_IDS[li] || "fig";
      if (kind === "good" && /\b(?:not|never|no|not yet)\s+$/i.test(t.slice(0, at))) { continue; }   // "not installed" is no good news
      if (kind === "fig") {
        var before = at > 0 ? t.charAt(at - 1) : "", after = end < t.length ? t.charAt(end) : "";
        if (/[A-Za-z0-9_.\/-]/.test(before) || /[A-Za-z_]/.test(after) || (m[5] && /[-]/.test(after))) { continue; }   // part of a name
      }
      if (at > last) { out.push({ k: "", v: t.slice(last, at) }); }
      out.push({ k: kind, v: m[0] });
      last = end;
    }
    if (last < t.length) { out.push({ k: "", v: t.slice(last) }); }
    return out;
  }
  // characters that draw nothing or change the order others are drawn in: never part of a link's words
  var UNSEEN = /[\u0000-\u001f\u007f-\u009f\u00ad\u061c\u115f\u1160\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f\u3164\ufeff\uffa0\ufff9-\ufffb]|\udb40[\udc00-\udfff]/g;
  var MD_HOT = true;                              // Settings: "Highlight figures and cautions" (the page sets it)
  function sym(name, dflt) {                      // a symbol the layout template chose (gt_layout.py), else ours
    try { return getComputedStyle(document.documentElement).getPropertyValue("--gt-sym-" + name).trim() || dflt; } catch (e) { return dflt; }
  }
  var VER_RE = /\b(independently verified|self-verified|unverified)\b/;
  function mdWords(parent, text) {                // verification words are chips; the rest takes the highlight rules
    String(text).split(VER_RE).forEach(function (v, i) {
      if (i % 2) { parent.appendChild(el("span", "cl-ver" + (v === "unverified" ? " no" : ""), v)); return; }
      if (!v) { return; }
      if (!MD_HOT) { parent.appendChild(document.createTextNode(v)); return; }
      mdHot(v).forEach(function (x) { parent.appendChild(x.k ? el("span", x.k === "fig" ? "cl-num" : x.k === "warn" ? "cl-warn" : "cl-h" + x.k, x.v) : document.createTextNode(x.v)); });
    });
  }
  function mdRuns(parent, text, nums) {
    mdInline(text).forEach(function (r) {
      if (r.t === "text") {
        mdWords(parent, r.v);
      } else if (r.t === "a") {
        var a = el("a"), host;
        a.href = r.href;                           // read as the browser reads it: user@, "\" and non-ASCII names included
        host = a.hostname;
        if (!host) { parent.appendChild(document.createTextNode("[" + r.v + "](" + r.href + ")")); return; }
        a.textContent = r.v.replace(UNSEEN, "").trim() || host;
        a.target = "_blank"; a.rel = "noopener noreferrer"; a.title = a.href;
        parent.appendChild(a);
        parent.appendChild(el("span", "cl-dim cl-host", " (" + host + ")"));   // the words never hide where it goes
      } else {
        var n = el(r.t === "code" ? "code" : r.t === "b" ? "strong" : "em");
        if (r.t === "code") { n.textContent = r.v; } else { mdRuns(n, r.v, nums); }
        parent.appendChild(n);
      }
    });
  }
  function factsNode(facts) {
    var g = el("div", "cl-facts");
    facts.forEach(function (f) {
      g.appendChild(el("span", "cl-fl", f.label));
      var v = el("span", "cl-fv");
      mdRuns(v, f.value, true);
      g.appendChild(v);
    });
    return g;
  }
  // a code block with its own Copy (masked like the row's Copy), and a Run link when the page says the command may run
  function codeBox(text, opts, lang) {            // lang: the fence's word; Run only for none or a shell
    var o = opts || {}, box = el("div", "cl-codebox"), c = el("button", "ic cl-codecopy");
    c.type = "button";
    c.setAttribute("data-g", "\u29c9");
    c.title = "Copy this code";
    c.setAttribute("aria-label", "Copy this code");
    c.addEventListener("click", function () { copyText(GTCON.scrubFigures(GTCON.mask(text, sess.shapes))); });
    box.appendChild(el("pre", "cl-block", text));
    box.appendChild(c);
    var ui = (typeof window !== "undefined" && window.GTUI) || (typeof GTUI !== "undefined" ? GTUI : null);   // the page's own: it decides what may run
    var mac = typeof navigator !== "undefined" && /Mac/i.test(navigator.platform || navigator.userAgent || "");
    var shellLang = lang == null || lang === "" || /^(?:bash|sh|zsh|shell|console)$/.test(lang);
    if (o.run && shellLang && ui && ui.runnable(text, mac)) {
      var r = el("button", "cl-coderun"), ran = false;
      r.type = "button";
      r.textContent = "Run...";
      r.title = "Open the run box for this command";
      r.addEventListener("click", function (ev) {
        if (!ev.isTrusted) { return; }          // only a real click opens the box
        if (ran) { return; }                    // one box per code block
        ran = true;
        var u = (typeof window !== "undefined" && window.GTUI) || ui;
        box.appendChild(u.runBox(text, { title: "a session reply" }));
      });
      box.appendChild(r);
    }
    return box;
  }
  function mdDraw(blocks, depth, opts) {
    var root = el("div", "cl-md");
    blocks.forEach(function (b) {
      var n;
      if (b.t === "p") { n = el("p"); mdRuns(n, b.text); }
      else if (b.t === "h") { n = el("p", "cl-md-h"); mdRuns(n, b.text); }
      else if (b.t === "code") { n = codeBox(b.text, opts, b.lang); }
      else if (b.t === "hr") { n = el("hr"); }
      else if (b.t === "quote" && !depth) { n = el("blockquote"); n.appendChild(mdDraw(mdBlocks(b.text), 1, opts)); }
      else if (b.t === "quote") { n = el("p"); mdRuns(n, b.text); }
      else if (b.t === "need" || b.t === "sug") { n = el("div", "cl-" + b.t); n.appendChild(mdDraw(b.blocks, 1, opts)); }
      else if (b.t === "ul" || b.t === "ol") {
        n = el(b.t);
        if (b.start > 1) { n.start = b.start; }
        b.items.forEach(function (it, k) {
          var li = el("li"), s = b.subs[k];
          mdRuns(li, it);
          if (s) {
            var inner = el(s.t);
            s.items.forEach(function (x) { var one = el("li"); mdRuns(one, x); inner.appendChild(one); });
            li.appendChild(inner);
          }
          n.appendChild(li);
        });
      } else {
        var tb = el("table", "cl-md-t"), hd = el("tr"), body = el("tbody"), thead = el("thead");
        b.head.forEach(function (c) { var th = el("th"); mdRuns(th, c); hd.appendChild(th); });
        thead.appendChild(hd);
        tb.appendChild(thead);
        b.rows.forEach(function (r) {
          var tr = el("tr");
          r.forEach(function (c) { var td = el("td"); mdRuns(td, c, true); tr.appendChild(td); });
          body.appendChild(tr);
        });
        tb.appendChild(body);
        n = el("div", "cl-md-tw");
        n.appendChild(tb);
      }
      root.appendChild(n);
    });
    return root;
  }
  function mdNode(text, opts) {
    // what the reader is asked for, and a suggestion, are each drawn apart
    var t = String(text == null ? "" : text).replace(/\r\n/g, "\n"), blocks = [], pos = 0;
    [["need", needPart(t)], ["sug", sectionPart(t, SUG_RE)]].map(function (p) { return { t: p[0], part: p[1], at: p[1] ? t.indexOf(p[1]) : -1 }; })
      .filter(function (p) { return p.at >= 0; }).sort(function (a, b) { return a.at - b.at; }).forEach(function (p) {
        if (p.at < pos) { return; }
        blocks = blocks.concat(mdBlocks(t.slice(pos, p.at)), [{ t: p.t, blocks: mdBlocks(p.part) }]);
        pos = p.at + p.part.length;
      });
    return mdDraw(pos ? blocks.concat(mdBlocks(t.slice(pos))) : mdBlocks(text), 0, opts);
  }
  // answer-rules:begin -- long answers (console readability standard, rule 7). An answer reads as SECTIONS: the text
  // before the first heading is the lead (title ""); a heading line (# to ######) or a line that is only **Bold** starts a
  // section; a fenced block is never split. `tail` marks the closing sections that ask something of the reader: they
  // start open. No DOM, no model. The phone page carries this block verbatim (tests/test_gt_ui_long_answer.py checks).
  var LONG_ANSWER_LINES = 40;
  var ANSWER_TAIL_RE = /^(?:(?:what\s+i\s+|i\s+)?need(?:s|ed)?\s+from\s+you|what\s+i\s+need|your\s+call|suggestions?|verification|next\s+steps?)\b/i;
  function answerSections(text) {
    var lines = String(text == null ? "" : text).replace(/\r\n?/g, "\n").split("\n"), out = [], title = "", body = [], fence = false;
    function push() {
      var t = body.join("\n").replace(/^\n+/, "").replace(/\s+$/, "");
      if (title || t) {
        out.push({ title: title, text: t, lines: t ? t.split("\n").filter(function (l) { return l.trim(); }).length : 0, tail: ANSWER_TAIL_RE.test(title) });
      }
    }
    for (var i = 0; i < lines.length; i++) {
      var l = lines[i], m = null;
      if (/^\s*(```|~~~)/.test(l)) { fence = !fence; body.push(l); continue; }
      if (!fence && l.length <= 200) {
        m = /^ ? ? ?(#+)\s+(.*)$/.exec(l);
        if (m) { m = m[1].length <= 6 ? m[2].replace(/\s+#+\s*$/, "").trim() : null; }
        else { m = /^\s*(?:\*\*|__)([^*_]+)(?:\*\*|__):?\s*$/.exec(l); m = m ? m[1].replace(/:\s*$/, "").trim() : null; }
      }
      if (m) { push(); title = m.slice(0, 120); body = []; continue; }
      body.push(l);
    }
    push();
    return out;
  }
  function longAnswer(text) {
    var n = 0, titled = 0;
    answerSections(text).forEach(function (s) { n += s.lines; if (s.title) { n += 1; titled += 1; } });
    return n > LONG_ANSWER_LINES && titled >= 2;
  }
  // answer-rules:end
  // A long answer as sections: the lead as it is, then each headed section behind a toggle (a real button with
  // aria-expanded). `state` maps a section's index to open or closed and is the caller's to keep; a section the reader has
  // not touched starts closed, except the closing ones that ask something (Needs from you, Suggestions, Verification).
  // `repaint` redraws the row after a toggle. Expand all opens every section.
  function mdSections(text, state, repaint, opts) {
    if (!longAnswer(text)) { return mdNode(text, opts); }
    var secs = answerSections(text), root = el("div", "cl-secs"), bar = el("div", "cl-sec-bar"), barIn = false;
    bar.appendChild(el("span", null, secs.filter(function (s) { return s.title; }).length + " sections"));
    [["Expand all", true], ["Collapse all", false]].forEach(function (p) {
      var all = el("button", "cl-sec-all", p[0]);
      all.type = "button";
      all.addEventListener("click", function () { secs.forEach(function (s, i) { if (s.title) { state[i] = p[1]; } }); repaint(); });
      bar.appendChild(all);
    });
    secs.forEach(function (s, i) {
      if (!s.title) { root.appendChild(mdNode(s.text, opts)); return; }
      if (!barIn) { root.appendChild(bar); barIn = true; }
      var open = state[i] === undefined ? !!s.tail : !!state[i];
      var sec = el("div", "cl-sec" + (open ? " open" : "") + (NEED_RE.test(s.title) ? " cl-need" : (/^suggestions?\b/i.test(s.title) ? " cl-sug" : ""))), h = el("button", "cl-sec-h"), tw = el("span", "cl-sec-tw", open ? "\u25be" : "\u25b8"), tt = el("span", "cl-sec-t");
      h.type = "button";
      h.setAttribute("aria-expanded", open ? "true" : "false");
      tw.setAttribute("aria-hidden", "true");
      h.appendChild(tw);
      mdRuns(tt, s.title);
      h.appendChild(tt);
      h.appendChild(el("span", "cl-sec-n", s.lines + (s.lines === 1 ? " line" : " lines")));
      h.addEventListener("click", function () { state[i] = !open; repaint(); });
      sec.appendChild(h);
      if (open && s.text) { sec.appendChild(mdNode(s.text, opts)); }
      root.appendChild(sec);
    });
    return root;
  }
  // How the page draws an answer row: plainly while it streams or when it is short, else as sections. Which sections
  // are open is this page's memory per message (secOpen), never saved. b.gtFull is the whole answer, so the row's Copy
  // takes it all, folded parts included. `rows` and `paintOut` are the page's own (this file is included into it).
  var secOpen = {};
  function answerNode(b, text, key, partial) {
    if (partial || !longAnswer(text)) { return mdNode(text, {run: true}); }
    if (unfolded) { return mdNode(text, {run: true}); }          // Find looks in every section
    b.gtFull = text;
    var st = secOpen[key] || (secOpen[key] = {});
    return mdSections(text, st, function () { delete rows[key]; paintOut(false); }, {run: true});
  }
