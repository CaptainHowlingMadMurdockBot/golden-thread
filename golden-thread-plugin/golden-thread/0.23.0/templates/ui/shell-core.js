"use strict";
// A page in a frame (a tab, or the console panel): the workbench above it is the only window it talks to.
(function () {
  var G = window.GTUI;
  if (G.embed === "" || window.parent === window) { return; }
  var up = window.parent;
  // down from the workbench: dock (where the Console is), stop (its tab is closing), name (the tab's name)
  // do: a console action by name (the palette's "Console: ..." entries and the gear in the tab strip)
  // owners: which console tab shows which session (the attach picker's "Console sessions" and "viewing ..." line)
  // cap: how many console sessions are live and the cap (ui_session_max), for the New session buttons
  // card: what was chosen in the workbench's approval dialog for this console's request (GTUI.card)
  var KINDS = { reselect: true, gate: true, find: true, fill: true, run: true, focus: true, dock: true, stop: true, name: true, do: true, job: true,
                owners: true, cap: true, card: true, item: true };
  // an item name carried by a link (&a=NAME): 1 to 80 characters, none of them a control character; else ""
  function itemName(v) {
    if (typeof v !== "string" || v.length < 1 || v.length > 80) { return ""; }
    for (var i = 0; i < v.length; i += 1) { var c = v.charCodeAt(i); if (c < 32 || c === 127) { return ""; } }
    return v;
  }
  function tell(msg) { try { up.postMessage(msg, location.origin); } catch (e) { /* the workbench is gone */ } }
  // up to the workbench: a page reports (dock asked, cards waiting, its session, a note to open, a line to ask)
  G.up = tell;
  window.addEventListener("message", function (ev) {
    if (ev.origin !== location.origin || ev.source !== up) { return; }
    var d = ev.data;
    if (!d || typeof d !== "object" || !KINDS[d.gt]) { return; }
    var q = typeof d.q === "string" ? d.q.slice(0, 500) : "";
    var detail = { q: q };
    if (d.gt === "owners") { detail.list = Array.isArray(d.list) ? d.list.slice(0, 12) : []; }
    if (d.gt === "cap") { detail.n = typeof d.n === "number" ? Math.max(0, Math.min(999, d.n)) : 0; detail.max = typeof d.max === "number" ? Math.max(0, Math.min(30, d.max)) : 0; }   // 0: no limit (owner, 2026-11-17)
    if (d.gt === "card") { detail.c = d.c; }
    if (d.gt === "job") { detail.name = typeof d.name === "string" && /^[A-Za-z0-9._-]{1,80}$/.test(d.name) ? d.name : ""; }
    if (d.gt === "item") { detail.name = itemName(d.name); }
    window.dispatchEvent(new CustomEvent("gtui:" + d.gt, { detail: detail }));
  });
  // window, bubbling: after the page's own handlers, so a key the page used is never taken
  window.addEventListener("keydown", function (ev) {
    var k = G.hotkey(ev);
    if (k) { ev.preventDefault(); tell({ gt: "key", key: k }); }
    else if (ev.key === "Escape" && G.embed === "panel" && !ev.defaultPrevented) { tell({ gt: "key", key: "panel-escape" }); }
  });
  // a link to another gt page opens it as a tab of the workbench instead of inside this frame
  window.addEventListener("click", function (ev) {
    if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) { return; }
    var a = ev.target && ev.target.closest ? ev.target.closest("a[href]") : null;
    var m = a ? /^\/p\/([a-z][a-z0-9-]{0,31})(?:[?#]|$)/.exec(a.getAttribute("href") || "") : null;
    if (!m) { return; }
    ev.preventDefault();
    var href = a.getAttribute("href") || "", hash = href.indexOf("#"), item = hash >= 0 ? itemName(new URLSearchParams(href.slice(hash + 1)).get("a")) : "";
    tell(item ? { gt: "open", page: m[1], item: item } : { gt: "open", page: m[1] });
  });
  // the workbench asks this page to show one item: the element marked data-gt-item with that name. The page may
  // still be loading its data, so look again every 250 ms, at most 40 times; a newer name replaces a waiting one.
  var itemTimer = null;
  window.addEventListener("gtui:item", function (ev) {
    var name = ev.detail && ev.detail.name;
    if (itemTimer) { clearTimeout(itemTimer); itemTimer = null; }
    if (!name) { return; }
    var tries = 0;
    function look() {
      var all = document.querySelectorAll("[data-gt-item]"), el = null;
      for (var i = 0; i < all.length; i += 1) { if (all[i].getAttribute("data-gt-item") === name) { el = all[i]; break; } }
      if (el) {
        for (var p = el.parentElement; p; p = p.parentElement) { if (p.tagName === "DETAILS" && !p.open) { p.open = true; } }
        if (!el.hasAttribute("tabindex")) { el.setAttribute("tabindex", "-1"); }
        el.scrollIntoView({ block: "center" });
        el.focus({ preventScroll: true });
        return;
      }
      tries += 1;
      if (tries < 40) { itemTimer = setTimeout(look, 250); }
    }
    look();
  });
})();

// gt-pure:begin -- no DOM in here: tests/test_gt_ui_workbench2.py runs this block in node when it can.
var GTWB = (function () {
  var DOCKS = ["tab", "bottom", "side"];
  // where the (first) Console is: a phone-width screen always uses a tab; else this browser's choice, else the
  // ui_console_dock default, else a tab
  function dockFor(width, stored, def) {
    if (width < 600) { return "tab"; }
    if (DOCKS.indexOf(stored) >= 0) { return stored; }
    return DOCKS.indexOf(def) >= 0 ? def : "tab";
  }
  // the icon bar: this browser's choice ("on"/"off"), else collapsed at phone width, else ui_sidebar_collapsed
  function collapsedFor(width, stored, def) {
    if (stored === "on") { return true; }
    if (stored === "off") { return false; }
    return width < 600 ? true : !!def;
  }
  function treeOpenFor(stored, def) { return stored && typeof stored.open === "boolean" ? stored.open : !!def; }
  function treeWidth(w) { w = Number(w); return isFinite(w) && w > 0 ? Math.max(180, Math.min(640, Math.round(w))) : 288; }
  function isConsole(id) { return id === "claude" || /^console:[0-9]{1,3}$/.test(String(id)); }
  function isNote(id) { return /^note:/.test(String(id)); }
  function nextConsole(ids) {
    var n = 1;
    (ids || []).forEach(function (id) { var m = /^console:([0-9]{1,3})$/.exec(String(id)); if (m) { n = Math.max(n, Number(m[1])); } });
    return n + 1;
  }
  // the folders above a vault path, outermost first: "A/B/x.md" -> ["A", "A/B"]
  function treeAncestors(path) {
    var parts = String(path || "").split("/"), out = [];
    for (var i = 1; i < parts.length; i++) { out.push(parts.slice(0, i).join("/")); }
    return out;
  }
  // the Explorer's rows: a folder shows when every folder above it is open; with a filter, every note or folder
  // whose name matches, the folders above it (all open) and, for a folder, what is in it
  function visibleRows(entries, open, q) {
    q = String(q || "").trim().toLowerCase();
    var out = [];
    if (q) {
      var keep = {}, hit = {};
      entries.forEach(function (e) {
        if (String(e.name).toLowerCase().indexOf(q) < 0) { return; }
        keep[e.path] = true;
        if (e.t === "d") { hit[e.path] = true; }
        treeAncestors(e.path).forEach(function (a) { keep[a] = true; });
      });
      entries.forEach(function (e) {
        if (keep[e.path] || treeAncestors(e.path).some(function (a) { return hit[a]; })) { out.push(e); }
      });
      return out;
    }
    entries.forEach(function (e) {
      var parts = e.path.split("/");
      for (var i = 1; i < parts.length; i++) { if (!open[parts.slice(0, i).join("/")]) { return; } }
      out.push(e);
    });
    return out;
  }
  // a name split around the filter's first match, to mark it: ["Alpha ", "Pla", "n"]; null when it does not match
  function nameParts(name, q) {
    name = String(name);
    q = String(q || "").trim().toLowerCase();
    var i = q ? name.toLowerCase().indexOf(q) : -1;
    return i < 0 ? null : [name.slice(0, i), name.slice(i, i + q.length), name.slice(i + q.length)];
  }
  // a key on the tree (WAI-ARIA tree pattern) -> {at: row} to move, {expand|collapse: folder}, {open: note} or null.
  // rows: the visible rows; under a filter every folder shows open and none folds.
  function treeStep(rows, at, key, open, q) {
    var e = rows[at], n = rows.length;
    if (!e) { return null; }
    var filt = !!String(q || "").trim(), dir = e.t === "d", isOpen = dir && (filt || !!open[e.path]);
    if (key === "ArrowDown") { return at + 1 < n ? { at: at + 1 } : null; }
    if (key === "ArrowUp") { return at > 0 ? { at: at - 1 } : null; }
    if (key === "Home") { return { at: 0 }; }
    if (key === "End") { return { at: n - 1 }; }
    if (key === "ArrowRight") {
      if (!dir) { return null; }
      if (!isOpen) { return { expand: e.path }; }
      return rows[at + 1] && rows[at + 1].path.indexOf(e.path + "/") === 0 ? { at: at + 1 } : null;
    }
    if (key === "ArrowLeft") {
      if (isOpen && !filt) { return { collapse: e.path }; }
      var up = treeAncestors(e.path).pop();
      for (var i = at - 1; up && i >= 0; i--) { if (rows[i].path === up) { return { at: i }; } }
      return null;
    }
    if (key === "Enter" || key === " ") {
      if (!dir) { return { open: e.path }; }
      return filt ? null : (open[e.path] ? { collapse: e.path } : { expand: e.path });
    }
    return null;
  }
  // the open folders, remembered per browser (gt_ui_tree .dirs): strings of a sane length, at most 500
  var TREE_DIRS_MAX = 500;
  function treeDirs(list) {
    var out = {}, n = 0;
    (Array.isArray(list) ? list : []).forEach(function (p) {
      if (typeof p === "string" && p.length > 0 && p.length <= 1024 && !out[p] && n < TREE_DIRS_MAX) { out[p] = true; n++; }
    });
    return out;
  }
  function dirList(open) {
    return Object.keys(open || {}).filter(function (k) { return open[k] === true; }).sort().slice(0, TREE_DIRS_MAX);
  }
  // the status bar's total: a session shown in two tabs (one viewing the other's) counts its cards once.
  // map: tab id -> cards waiting; by (optional): tab id -> {sid}
  function cardsTotal(map, by) {
    var seen = Object.create(null), n = 0;
    Object.keys(map || {}).forEach(function (k) {
      var c = Number(map[k]) || 0, sid = by && by[k] && typeof by[k].sid === "string" ? by[k].sid : "";
      if (!sid) { n += c; return; }
      if (!(sid in seen)) { seen[sid] = c; n += c; } else if (c > seen[sid]) { n += c - seen[sid]; seen[sid] = c; }
    });
    return n;
  }
  // Closing a console (every console tab, the first one too): what the dialog says, or null when there is nothing
  // to lose: no live session (none started, or it ended) and no draft (owner, batch 3: it confirms whenever the
  // console has a live session or a turn running). o: {label, started, state, draft, window, cards, viewing, others}. others: the labels of
  // the OTHER tabs that show the same live session. A tab viewing a session another tab still shows closes at
  // once (the session runs on for that tab); the tab that started a session another tab views asks Keep it
  // running for the other tab (the default) or End the session.
  function closeAsk(o) {
    o = o || {};
    var running = !!o.started && !!o.state && o.state !== "ended", lines = [];
    if (!running && !o.draft) { return null; }
    var others = (Array.isArray(o.others) ? o.others : []).filter(function (x) { return typeof x === "string" && x; }).slice(0, 11);
    var shared = running && others.length > 0;
    if (shared && o.viewing) {
      if (!o.draft) { return null; }
      return { title: "Close " + (o.label || "this console") + "?", running: false, shared: false,
               lines: ["The session it views keeps running in " + others.join(", ") + ".",
                       "Its prompt holds a draft that was not sent; it is lost when the tab closes."] };
    }
    if (running) {
      lines.push("A Claude session is running in it.");
      var runningItems = [];
      if (Array.isArray(o.running)) {
        o.running.forEach(function (x) {
          if (runningItems.length >= 10 || typeof x !== "string") { return; }
          x = x.trim();
          if (x) { runningItems.push(x.slice(0, 80)); }
        });
      }
      runningItems.forEach(function (x) { lines.push("Still running in it: " + x); });
      if (runningItems.length) {
        lines.push("Stopping the session stops these; keeping it running leaves them running.");
      }
    } else if (o.started) { lines.push("Its Claude session has ended; closing loses nothing it was doing."); }
    var jobs = (Array.isArray(o.jobs) ? o.jobs : []).filter(function (x) {
      return typeof x === "string" && x.length > 0;
    }).map(function (x) { return x.slice(0, 60); });
    if (jobs.length) {
      jobs.slice(0, 5).forEach(function (x) { lines.push("DART job running: " + x); });
      if (jobs.length > 5) { lines.push("+" + (jobs.length - 5) + " more DART jobs running."); }
      lines.push("DART jobs are not part of this session: they keep running either way.");
    }
    if (shared) {
      lines.push((others.length === 1 ? others[0] + " is" : others.join(", ") + " are") + " attached to this session too: " +
                 "keep it running for " + (others.length === 1 ? "that tab" : "those tabs") + ", or end it for every tab.");
    }
    if (running && o.window) { lines.push("Accept edits or Auto is on: stopping the session returns it to Ask."); }
    var n = Number(o.cards) || 0;
    if (running && n) { lines.push(n === 1 ? "1 request is waiting for your answer; stopping denies it." :
                                   n + " requests are waiting for your answer; stopping denies them."); }
    if (o.draft) { lines.push("Its prompt holds a draft that was not sent; it is lost when the tab closes."); }
    var out = { title: "Close " + (o.label || "this console") + "?", lines: lines, running: running, shared: shared };
    if (shared) { out.keep = others.length === 1 ? "Keep it running for the other tab" : "Keep it running for the other tabs"; out.stop = "End the session"; }
    return out;
  }
  // the live console sessions the tabs show (each session once): the console cap and the leave-page question count them
  function liveSids(sess) {
    var seen = Object.create(null), out = [];
    Object.keys(sess || {}).forEach(function (id) {
      var x = sess[id] || {};
      if (!isConsole(id) || typeof x.sid !== "string" || !SID_RE.test(x.sid) || !x.state || x.state === "ended") { return; }
      if (!(x.sid in seen)) { seen[x.sid] = true; out.push(x.sid); }
    });
    return out;
  }
  // leaving the page (closing the browser tab, a reload, another address) asks the browser's own question while
  // any console has a live session or a turn running, or a draft not sent (2026-11-12); with none, no handler is set
  function unloadNeeded(sess) {
    return liveSids(sess).length > 0 || Object.keys(sess || {}).some(function (id) { return isConsole(id) && (sess[id] || {}).draft === true; });
  }
  // the console cap (ui_session_max): live sessions only, the larger of what the tabs show and the server counts
  function capOf(tabsLive, serverLive, max) {
    var n = Math.max(Number(tabsLive) || 0, Number(serverLive) || 0);
    max = Number(max) >= 1 ? Math.round(Number(max)) : 0;          // 0: no limit on consoles
    return { n: n, max: max, full: max > 0 && n >= max, words: max > 0 ? n + " of " + max + " consoles open" : n + " consoles open" };
  }
  // which console tab shows which session, for the console frames (the picker and the "viewing" line).
  // sess: tab id -> {sid, state, viewing}; labels: tab id -> label. -> [{sid, label, tab, viewing}]
  function ownersOf(sess, labels) {
    var out = [];
    Object.keys(sess || {}).forEach(function (id) {
      var x = sess[id] || {};
      if (!isConsole(id) || typeof x.sid !== "string" || !SID_RE.test(x.sid) || x.state === "ended") { return; }
      out.push({ sid: x.sid, label: plainLabel((labels || {})[id], 40) || (id === "claude" ? "Console" : id), tab: id, viewing: x.viewing === true });
    });
    return out.slice(0, 12);
  }
  // the labels of the OTHER console tabs that show the session tab `id` shows (for the close dialog)
  function sharedWith(sess, labels, id) {
    var me = (sess || {})[id] || {};
    if (typeof me.sid !== "string" || !me.sid) { return []; }
    return ownersOf(sess, labels).filter(function (o) { return o.tab !== id && o.sid === me.sid; }).map(function (o) { return o.label; });
  }
