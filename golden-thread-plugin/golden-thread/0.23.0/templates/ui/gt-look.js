// gt-look.js (0.23.0; design phone-look-sync, 2026-12-05): the one place a gt page tells the Mac the look changed,
// and takes the Mac's look back. Included into shell.html, which wraps every page. The Mac keeps the shared keys
// (gt_ui_look.py, look.json); this browser's record (gt_ui_console_prefs) stays what the pages draw from.
//   GTLOOK.change({key: value})  after a control changed the record: only the keys that changed are sent
//   GTLOOK.pull()                read the Mac's copy and merge it, drawing only: a merge is never sent back
//   GTLOOK.seen({cap,gen,rev})   what the workbench poll says; pulls when it moved
// One coordinator: a page in a workbench frame hands every call to the workbench's GTLOOK, so there is one list of
// changes on their way and no other document's merge can undo a change this one has not sent yet.
// gt-pure:look-begin -- no DOM in here: tests/test_gt_ui_look_page.py runs this block in node when it can.
var GTLOOKPURE = (function () {
  var KEYS = ["theme", "hl", "ts", "lh", "wrap",
    "tint_fg", "tint_bg", "tint_dim", "tint_link", "tint_user", "tint_need", "tint_panel", "tint_line", "tint_code",
    "tint_ts", "tint_add", "tint_del", "tint_sel", "tint_hit", "tint_msg",
    "tint_ans", "tint_think", "tint_tool", "tint_sys", "tint_err", "tint_note", "tint_done",
    "words_bad", "words_warn", "words_good", "words_4", "words_5", "words_6", "words_7", "words_8", "words_9", "words_10",
    "color_bad", "color_warn", "color_good", "color_4", "color_5", "color_6", "color_7", "color_8", "color_9", "color_10"];
  var DEFAULTS = { theme: "auto", hl: true, ts: false, lh: 1.35, wrap: true };
  function fallback(k) { return DEFAULTS.hasOwnProperty(k) ? DEFAULTS[k] : ""; }
  function words(text) {                          // the renderer's grammar (claude-md.js hotGroup); gt_ui_look's too
    var list = String(text).split(",").map(function (w) { return w.trim().replace(/\s+/g, " "); })
      .filter(function (w) { return /^[A-Za-z0-9]([A-Za-z0-9' -]{0,38}[A-Za-z0-9])?$/.test(w); }).slice(0, 100);
    while (list.join(", ").length > 600) { list.pop(); }
    return list.join(", ");
  }
  // the value as the Mac takes it, or undefined: not a shared key, or not a value of it
  function value(k, v) {
    if (KEYS.indexOf(k) < 0) { return undefined; }
    if (k === "theme") { return ["auto", "dark", "light", "soft", "contrast"].indexOf(v) >= 0 ? v : undefined; }
    if (k === "hl" || k === "ts" || k === "wrap") { return typeof v === "boolean" ? v : undefined; }
    if (k === "lh") { return [1.2, 1.35, 1.5, 1.7].indexOf(v) >= 0 ? v : undefined; }
    if (typeof v !== "string") { return undefined; }
    if (k.indexOf("words_") === 0) { return words(v); }
    return v === "" || (/^#[0-9a-f]{6}$/.test(v) && v.length === 7) ? v : undefined;
  }
  function of(record, k) {                        // what this browser's record says for a shared key
    var v = record ? value(k, record[k]) : undefined;
    return v === undefined ? fallback(k) : v;
  }
  // -> {record, changed}: the record with the Mac's values for every shared key but those still on their way to it
  function merge(record, shared, skip) {
    var out = {}, changed = [];
    Object.keys(record || {}).forEach(function (k) { out[k] = record[k]; });
    out.v = 1;
    KEYS.forEach(function (k) {
      var mac = value(k, shared ? shared[k] : undefined);
      if (mac === undefined || (skip && skip.hasOwnProperty(k)) || of(record, k) === mac) { return; }
      if (mac === "") { delete out[k]; } else { out[k] = mac; }
      changed.push(k);
    });
    return { record: out, changed: changed };
  }
  function older(snap, mark) { return !!mark && snap.gen === mark.gen && snap.rev < mark.rev; }
  return { KEYS: KEYS, words: words, value: value, of: of, merge: merge, older: older };
})();
// gt-pure:look-end
var GTLOOK = (function () {
  var P = GTLOOKPURE, RECORD = "gt_ui_console_prefs", MARK = "gt_ui_look", WAIT = 250;
  var pend = {}, count = 0, busy = false, timer = null, floor = null;
  function boss() {                               // the workbench's coordinator, when this page is in its frame
    try {
      var p = typeof window !== "undefined" ? window.parent : null;
      return p && p !== window && p.GTLOOK ? p.GTLOOK : null;
    } catch (e) { return null; }
  }
  function stored(key) {
    try {
      var r = JSON.parse(localStorage.getItem(key) || "null");
      return r && typeof r === "object" && !Array.isArray(r) ? r : null;
    } catch (e) { return null; }
  }
  function mark() {
    var m = stored(MARK);
    return m && typeof m.gen === "string" && typeof m.rev === "number" ? m : null;
  }
  function ready() { return !!(window.GTUI && window.GTUI.send && window.GTUI.hasToken); }
  function later(ms) { if (timer === null) { timer = setTimeout(flush, ms); } }
  function change(patch) {
    if (boss()) { boss().change(patch); return; }
    var m = mark();
    Object.keys(patch || {}).forEach(function (k) {
      var v = P.value(k, patch[k]);
      if (v === undefined) { return; }
      count += 1;
      pend[k] = { v: v, gen: m ? m.gen : null, base: m ? m.rev : 0, n: count };   // the revision the person saw
    });
    if (Object.keys(pend).length) { later(WAIT); }
  }
  function take(snap) {                           // draw the Mac's copy here; every other document hears "storage"
    if (!snap || snap.cap !== 1 || typeof snap.gen !== "string" || typeof snap.rev !== "number" || P.older(snap, mark()) ||
        P.older(snap, floor)) { return; }          // floor: a copy read before our own write landed
    var got = P.merge(stored(RECORD), snap.shared, pend);
    try {
      if (got.changed.length) { localStorage.setItem(RECORD, JSON.stringify(got.record)); }
      var m = mark();
      if (!m || m.gen !== snap.gen || m.rev !== snap.rev) { localStorage.setItem(MARK, JSON.stringify({ gen: snap.gen, rev: snap.rev })); }
    } catch (e) { return; }
    if (got.changed.length) {
      if (window.GTCOL) { window.GTCOL.apply(); }
      window.dispatchEvent(new CustomEvent("gtlook:merged", { detail: { keys: got.changed } }));
    }
  }
  function pull() {
    if (boss()) { return boss().pull(); }
    if (!ready()) { return Promise.resolve(); }
    return window.GTUI.read("/api/look").then(function (r) { if (r.status === 200) { take(r.data); } return r.data; })
      .catch(function () {});
  }
  function flush() {
    timer = null;
    var keys = Object.keys(pend);
    if (busy || !keys.length) { return; }
    if (!ready()) { later(500); return; }
    var first = pend[keys[0]];
    if (first.gen === null) {                     // changed before this browser ever read the Mac's copy: read it now
      busy = true;
      window.GTUI.read("/api/look").then(function (r) {
        busy = false;
        var d = r.status === 200 ? r.data : null;
        Object.keys(pend).forEach(function (k) {
          if (pend[k].gen !== null) { return; }
          if (d && d.cap === 1) { pend[k].gen = d.gen; pend[k].base = d.rev; } else { delete pend[k]; }
        });
        flush();
      }).catch(function () { busy = false; pend = {}; });
      return;
    }
    var set = {}, sent = {};
    keys.forEach(function (k) {                   // one change in flight: the keys seen at the same revision
      if (pend[k].gen === first.gen && pend[k].base === first.base) { set[k] = pend[k].v; sent[k] = pend[k].n; }
    });
    busy = true;
    function done(answer) {
      busy = false;
      var ours = answer ? answer.applied.concat(answer.unchanged) : [];
      if (answer) { floor = { gen: answer.gen, rev: answer.rev }; }
      Object.keys(pend).forEach(function (k) {
        if (sent[k] === pend[k].n) { delete pend[k]; return; }   // sent; an unknown outcome is never sent again
        // changed again while ours was on its way: our own write is not somebody else's
        if (answer && sent[k] !== undefined && ours.indexOf(k) >= 0) { pend[k].base = answer.rev; }
      });
      pull().then(function () { if (Object.keys(pend).length) { later(0); } });
    }
    window.GTUI.send("/api/look", { gen: first.gen, base: first.base, set: set }).then(function (r) {
      done(r.status === 200 && r.data && r.data.applied ? r.data : null);
    }).catch(function () { done(null); });
  }
  function seen(look) {
    if (boss()) { boss().seen(look); return; }
    var m = mark();
    if (look && look.cap === 1 && (!m || m.gen !== look.gen || m.rev !== look.rev)) { pull(); }
  }
  // on load the Mac's shared keys replace this browser's (GTUI is defined by the script after this one)
  function start(tries) {
    if (boss()) { return; }                      // the workbench reads it for its frames
    if (ready()) { pull(); return; }
    if (tries < 20) { setTimeout(function () { start(tries + 1); }, 100); }
  }
  if (typeof window !== "undefined") { setTimeout(function () { start(0); }, 0); }
  return { change: change, pull: pull, seen: seen };
})();
