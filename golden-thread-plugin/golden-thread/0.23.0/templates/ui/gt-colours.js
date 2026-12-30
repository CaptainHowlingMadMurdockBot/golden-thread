// gt-colours.js (0.23.0; owner, 2026-12-01): the person's own colours, for every gt-console page. Included into
// shell.html, which wraps every page, so it runs before any page code. The choices sit in the console's per-browser
// record (gt_ui_console_prefs, keys tint_<id>); a value is used only as #rrggbb and is set only through the CSSOM:
// --gt-c-<id> on the document, with the chosen names in data-tint. gt-colours.css hangs every rule on data-tint, so
// with nothing chosen nothing changes. The approval dialog keeps the theme's colours.
// gt-pure:colours-begin -- no DOM in here: tests/test_gt_ui_colours.py runs this block in node when it can.
var GTCOL = (function () {
  var KEY = "gt_ui_console_prefs", VERSION = 1, FLOOR = 4.5;
  var FOLD_OPACITY = 0.65;                        // the resting opacity of .cl-fold in claude.html: keep the two the same
  // kind "text": read against the background; "ground": text is read on it; "line": not read, never warned about
  var ITEMS = [["fg", "Text", "text"], ["bg", "Background", "ground"], ["dim", "Quiet text", "text"],
    ["link", "Links and headings", "text"], ["user", "Your messages", "text"], ["need", "“What I need from you” box", "text"],
    ["panel", "Panels", "ground", true], ["line", "Borders", "line", true], ["code", "Commands and code", "text", true],
    ["ts", "Timestamps", "text", true], ["add", "Added lines", "text", true], ["del", "Removed lines", "text", true],
    ["sel", "Selection", "ground", true], ["hit", "Search highlights", "ground", true], ["msg", "Your message background", "ground", true], ["ans", "Claude's answers", "text", true],
    ["think", "Thinking", "text", true], ["tool", "Tool steps", "text", true], ["sys", "System notes", "text", true],
    ["err", "Errors", "text", true], ["note", "Console notices", "text", true], ["done", "Finished lines", "text", true]]
    .map(function (i) { return { id: i[0], label: i[1], kind: i[2], more: !!i[3] }; });
  var SURFACES = [["console", "the console"], ["pages", "the other pages"]];
  function valid(v) { return typeof v === "string" && /^#[0-9a-f]{6}$/.test(v); }
  function known(id) { return ITEMS.some(function (i) { return i.id === id; }); }
  function chosen(rec) {                          // the record's good choices only: {id: "#rrggbb"}
    var out = {};
    ITEMS.forEach(function (i) { var v = rec ? rec["tint_" + i.id] : ""; if (valid(v)) { out[i.id] = v; } });
    return out;
  }
  function two(n) { return (n < 16 ? "0" : "") + n.toString(16); }
  function rgb(h) { return [1, 3, 5].map(function (at) { return parseInt(h.slice(at, at + 2), 16); }); }
  // a theme's CSS value as #rrggbb: #rgb, #rrggbb, rgb() or rgba() (laid over `over`); "" when it is none of these
  function hex(value, over) {
    var v = String(value || "").trim().toLowerCase(), m;
    if (valid(v)) { return v; }
    if (/^#[0-9a-f]{3}$/.test(v)) { return "#" + v.slice(1).replace(/./g, "$&$&"); }
    m = /^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*(\d*\.?\d+)\s*)?\)$/.exec(v);
    if (!m) { return ""; }
    var a = m[4] === undefined ? 1 : Math.min(1, Number(m[4])), under = valid(over) ? rgb(over) : [0, 0, 0];
    return "#" + [0, 1, 2].map(function (i) { return two(Math.min(255, Math.round(Number(m[i + 1]) * a + under[i] * (1 - a)))); }).join("");
  }
  // share (0 to 1) of a blended into b, as #rrggbb: the console's default message band is the text colour 8% into the background
  function mixHex(a, b, share) {
    var x = rgb(a), y = rgb(b);
    return "#" + [0, 1, 2].map(function (k) { return two(Math.round(x[k] * share + y[k] * (1 - share))); }).join("");
  }
  function lum(h) {
    var c = rgb(h).map(function (x) { var s = x / 255; return s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4); });
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
  }
  function ratio(a, b) {
    var x = lum(a), y = lum(b);
    return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
  }
  function said(r) { return (Math.floor(r * 10) / 10).toFixed(1) + " to 1"; }
  // own: chosen(); theme: {console: {id: hex}, pages: {id: hex}} (a page has no entry for what it does not draw).
  // -> {id: words} for what is hard to read. Only a pair with a chosen side is judged. It warns; nothing is refused.
  function warnings(own, theme) {
    var out = {}, hidden = { bg: [], panel: [] }, worst = {};
    function note(id, r, where, on) {
      if (r >= FLOOR) { return false; }
      var all = worst[id] || (worst[id] = []), w = null;   // one entry per surface: its own ratio, its own grounds
      all.forEach(function (e) { if (e.where === where) { w = e; } });
      if (!w) { w = { r: r, where: where, on: [] }; all.push(w); }
      if (r < w.r) { w.r = r; }                    // that surface's worst ratio is said; every ground it fails on is named
      if (on && w.on.indexOf(on) < 0) { w.on.push(on); }
      return true;
    }
    SURFACES.forEach(function (s) {
      var t = theme[s[0]] || {};
      function now(id) { return own[id] || t[id] || ""; }
      ITEMS.forEach(function (i) {
        if (i.kind === "text" && t[i.id]) {
          [["bg", "the background"], ["panel", "the panels"]].forEach(function (g) {
            var judged = own[i.id] || own[g[0]];
            if (!judged || !valid(now(i.id)) || !valid(now(g[0]))) { return; }
            if (note(i.id, ratio(now(i.id), now(g[0])), s[1], g[1]) && own[g[0]] && hidden[g[0]].indexOf(i.label) < 0) {
              hidden[g[0]].push(i.label);
            }
          });
        }
        // text drawn on a highlight ground: judged when either side is chosen; the key is the item the person chose
        if ((i.id === "sel" || i.id === "hit") && (own.fg || own[i.id]) && valid(now("fg")) && valid(now(i.id))) {
          if (own[i.id]) { note(i.id, ratio(now("fg"), now(i.id)), s[1], ""); }
          if (own.fg) { note("fg", ratio(now("fg"), now(i.id)), s[1], i.label); }
        }
        // diff lines sit on their own tinted ground (addbg, delbg: the console's only; the pages have none)
        if ((i.id === "add" || i.id === "del") && (own[i.id] || own.bg) && valid(now(i.id)) && valid(t[i.id + "bg"])) {
          if (note(i.id, ratio(now(i.id), t[i.id + "bg"]), s[1], i.id === "add" ? "added lines" : "removed lines") && !own[i.id] &&
              hidden.bg.indexOf(i.label) < 0) { hidden.bg.push(i.label); }
        }
      });
      // your message text sits on the message band: the chosen one, else the theme's (text 8% into the background).
      // The band moves with the text and background, so any of the four being chosen is judged. Console only.
      if (s[0] === "console" && (own.user || own.msg || own.fg || own.bg) && valid(now("user")) && valid(now("fg")) && valid(now("bg"))) {
        var band = own.msg || mixHex(now("fg"), now("bg"), 0.08), r = ratio(now("user"), band);
        if (own.user) { note("user", r, s[1], "your message background"); }
        if (own.msg) { note("msg", r, s[1], ""); }
        if (own.fg && !own.user && !own.msg) { note("fg", r, s[1], "Your message background"); }
        if (own.bg && !own.user && !own.msg && note("bg", r, s[1], "") && hidden.bg.indexOf("Your messages") < 0) {
          hidden.bg.push("Your messages");
        }
      }
      // the action-line fold button rests faded: the text colour blended over the background, read against it
      if (s[0] === "console" && (own.fg || own.bg) && valid(now("fg")) && valid(now("bg"))) {
        var f = rgb(now("fg")), g = rgb(now("bg")), faded = "#" + [0, 1, 2].map(function (k) {
          return two(Math.round(f[k] * FOLD_OPACITY + g[k] * (1 - FOLD_OPACITY)));
        }).join("");
        if (note("fg", ratio(faded, now("bg")), s[1], "Action lines") && own.bg && hidden.bg.indexOf("Action lines") < 0) {
          hidden.bg.push("Action lines");
        }
      }
    });
    var need = " (4.5 to 1 or more reads well).";
    Object.keys(worst).forEach(function (id) {
      out[id] = worst[id].map(function (w) {
        var on = w.on.length < 2 ? w.on.join("") : w.on.slice(0, -1).join(", ") + " and " + w.on[w.on.length - 1];
        return on ? "Hard to read on " + on + " in " + w.where + ": " + said(w.r) + need :
          "Text is hard to read on this colour in " + w.where + ": " + said(w.r) + need;
      }).join(" ");
    });
    Object.keys(hidden).forEach(function (g) {
      if (hidden[g].length) { out[g] = "Hard to read on this colour: " + hidden[g].join(", ") + need; }
    });
    return out;
  }
  return { KEY: KEY, VERSION: VERSION, FLOOR: FLOOR, FOLD_OPACITY: FOLD_OPACITY, ITEMS: ITEMS, valid: valid, known: known, chosen: chosen, hex: hex,
           ratio: ratio, warnings: warnings };
})();
// gt-pure:colours-end
(function () {
  function record() {
    var raw = null;
    try { raw = JSON.parse(localStorage.getItem(GTCOL.KEY) || "null"); } catch (e) { raw = null; }
    return raw && typeof raw === "object" && !Array.isArray(raw) && raw.v === GTCOL.VERSION ? raw : { v: GTCOL.VERSION };
  }
  function apply() {
    var own = GTCOL.chosen(record()), root = document.documentElement, on = [];
    GTCOL.ITEMS.forEach(function (i) {
      if (own[i.id]) { root.style.setProperty("--gt-c-" + i.id, own[i.id]); on.push(i.id); }
      else { root.style.removeProperty("--gt-c-" + i.id); }
    });
    if (on.length) { root.setAttribute("data-tint", on.join(" ")); } else { root.removeAttribute("data-tint"); }
  }
  function keep(r) {
    try { localStorage.setItem(GTCOL.KEY, JSON.stringify(r)); } catch (e) { return false; }
    apply();                                       // this document; every other one hears "storage"
    return true;
  }
  function tell(patch) {                          // the Mac's copy, for the phone (gt-look.js)
    if (window.GTLOOK) { window.GTLOOK.change(patch); }
    return true;
  }
  // value "" gives the item back to the theme
  function set(id, value) {
    if (!GTCOL.known(id) || (value !== "" && !GTCOL.valid(value))) { return false; }
    var r = record();
    if (value) { r["tint_" + id] = value; } else { delete r["tint_" + id]; }
    var one = {};
    one["tint_" + id] = value;
    return keep(r) && tell(one);
  }
  function reset() {
    var r = record(), gone = {};
    GTCOL.ITEMS.forEach(function (i) { if (r["tint_" + i.id]) { gone["tint_" + i.id] = ""; } delete r["tint_" + i.id]; });
    return keep(r) && tell(gone);
  }
  // the theme's own colours, never the person's: the console's from `probe` (a hidden .cl.gt-plain element, which no
  // colour rule reaches), the other pages' from the document root, which no colour rule changes
  function theme(probe) {
    var c = getComputedStyle(probe), p = getComputedStyle(document.documentElement);
    function from(st, names, over) {
      var out = {};
      Object.keys(names).forEach(function (id) { out[id] = GTCOL.hex(st.getPropertyValue(names[id]), over); });
      return out;
    }
    return { console: from(c, { fg: "--c-fg", bg: "--c-bg", dim: "--c-dim", link: "--c-acc", user: "--c-user", need: "--c-acc",
                               panel: "--c-panel", line: "--c-line", code: "--c-fg", ts: "--c-dim", add: "--c-add", del: "--c-del",
                               sel: "--c-sel", hit: "--c-hit", ans: "--c-fg", think: "--c-dim", tool: "--c-ok", sys: "--c-dim",
                               err: "--c-bad", note: "--c-fg", done: "--c-dim", addbg: "--c-add-bg", delbg: "--c-del-bg" }, GTCOL.hex(c.getPropertyValue("--c-bg"))),
             pages: from(p, { fg: "--fg", bg: "--bg", dim: "--muted", link: "--accent", panel: "--card", code: "--fg" }) };
  }
  GTCOL.record = record;
  GTCOL.apply = apply;
  GTCOL.set = set;
  GTCOL.reset = reset;
  GTCOL.theme = theme;
  apply();
  window.addEventListener("storage", function (ev) { if (ev.key === GTCOL.KEY || ev.key === null) { apply(); } });
})();
