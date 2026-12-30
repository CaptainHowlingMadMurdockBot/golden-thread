  // ---- the layout record (owner request, 0.23.0): this browser's open tabs, restored on a reload ---------------
  // localStorage gt_ui_layout (read and written inside try by the workbench): page ids, console tabs with their
  // session ids (and whether they VIEW another tab's session), note paths, the active tab, the panel and the side.
  // Never a token or a setting. Validated on load: an unknown page, a bad id, a bad path, a duplicate or anything
  // past MAX_TABS is dropped; a record from another server start (instance) keeps its tabs but drops their sessions.
  var SID_RE = /^[A-Za-z0-9_-]{1,64}$/, MAX_TABS = 12, LAYOUT_MAX = 64 * 1024;
  function plainLabel(v, n) {
    return typeof v === "string" ? v.replace(/[\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim().slice(0, n) : "";
  }
  function notePath(p) {
    if (typeof p !== "string" || !p || p.length > 1024 || !/\.md$/i.test(p) || p.charAt(0) === "/" || p.indexOf("\\") >= 0) { return null; }
    return p.split("/").some(function (x) { return !x || x === "." || x === ".."; }) ? null : p;
  }
  function own(o, k) { return !!o && Object.prototype.hasOwnProperty.call(o, k); }
  // a workflow tab: "workflows:NAME" is its editor, "flow:NAME" its flow picture (owner, 2026-11-22: a tab, not a window)
  var WF_NAME_RE = /^[A-Za-z0-9._-]{1,64}$/;
  function wfTab(id) {
    var m = /^(workflows|flow):(.+)$/.exec(typeof id === "string" ? id : "");
    return m && WF_NAME_RE.test(m[2]) ? { kind: m[1] === "flow" ? "flow" : "wf", name: m[2] } : null;
  }
  // raw: the stored text; o: {pages: [known page ids], consoles: bool, notes: bool, instance: this server's}
  function layoutLoad(raw, o) {
    o = o || {};
    var out = { tabs: [], active: null, panel: false, side: false, h: 0, extra: {}, main: null, dropped: 0, sidsDropped: false };
    if (typeof raw !== "string" || !raw || raw.length > LAYOUT_MAX) { return out; }
    var d;
    try { d = JSON.parse(raw); } catch (e) { return out; }
    if (!d || typeof d !== "object" || Array.isArray(d) || d.v !== 1) { return out; }
    var pages = Object.create(null);
    (Array.isArray(o.pages) ? o.pages : []).forEach(function (p) { if (typeof p === "string") { pages[p] = true; } });
    var same = typeof o.instance === "string" && o.instance !== "" && d.instance === o.instance;
    var ex = d.extra && typeof d.extra === "object" && !Array.isArray(d.extra) ? d.extra : {};
    function sidOf(m) {
      if (!m || typeof m !== "object" || typeof m.sid !== "string" || !SID_RE.test(m.sid)) { return null; }
      if (!same) { out.sidsDropped = true; return null; }
      return m.sid;
    }
    (Array.isArray(d.tabs) ? d.tabs : []).forEach(function (id) {
      if (typeof id !== "string" || id.length > 1100 || out.tabs.indexOf(id) >= 0) { out.dropped += 1; return; }
      if (out.tabs.length >= MAX_TABS) { out.dropped += 1; return; }
      var m = own(ex, id) && ex[id] && typeof ex[id] === "object" ? ex[id] : null;
      var c = /^console:([0-9]{1,3})$/.exec(id);
      if (c) {
        var n = Number(c[1]);
        if (!o.consoles || n < 2) { out.dropped += 1; return; }
        var had = !!(m && typeof m.sid === "string" && SID_RE.test(m.sid)), sid = sidOf(m);
        out.extra[id] = { kind: "console", n: n, label: plainLabel(m && m.label, 40) || "Console " + n, sid: sid,
                          viewing: !!sid && m.viewing === true, gone: had && !sid };
      } else if (id.indexOf("note:") === 0) {
        var path = notePath(id.slice(5));
        if (!o.notes || !path) { out.dropped += 1; return; }
        out.extra[id] = { kind: "note", path: path, label: plainLabel(m && m.label, 80) || path.split("/").pop().replace(/\.md$/i, "") };
      } else if (wfTab(id)) {                    // a workflow tab comes back while the Workflows page is on; a workflow that is gone shows its page's own "not found"
        var w = wfTab(id);
        if (!pages.workflows) { out.dropped += 1; return; }
        out.extra[id] = { kind: w.kind, name: w.name, label: plainLabel(m && m.label, 80) || (w.kind === "flow" ? "Flow: " + w.name : w.name) };
      } else if (!pages[id]) { out.dropped += 1; return; }
      out.tabs.push(id);
    });
    var mm = own(ex, "claude") ? ex.claude : null;
    if (o.consoles && mm && typeof mm === "object") {
      var had0 = typeof mm.sid === "string" && SID_RE.test(mm.sid), s0 = sidOf(mm);
      if (s0 || had0) { out.main = { sid: s0, viewing: !!s0 && mm.viewing === true, gone: had0 && !s0 }; }
    }
    if (typeof d.active === "string" && (out.tabs.indexOf(d.active) >= 0 || pages[d.active])) { out.active = d.active; }
    out.panel = d.panel === true;
    out.side = d.side === true;
    out.h = typeof d.h === "number" && isFinite(d.h) && d.h > 0 && d.h < 10000 ? Math.round(d.h) : 0;
    return out;
  }
  // H13: the Help link of the tab in front: the page's own help id (from /api/workbench), else by the kind of tab
  var HELP_RE = /^[a-z][a-z0-9-]{0,39}$/;
  function helpFor(id, entry) {
    if (entry && typeof entry === "object" && typeof entry.help === "string" && HELP_RE.test(entry.help)) { return entry.help; }
    if (isNote(id)) { return "vault"; }
    if (isConsole(id)) { return "console"; }
    var wf = wfTab(id);
    if (wf) { return wf.kind === "flow" ? "workflow-view" : "workflows-builder"; }
    return "";
  }
  function helpHref(help) {
    return "/help/help.html#console" + (typeof help === "string" && HELP_RE.test(help) ? ":" + help : "");
  }
  // -> the object to store: the same fields, nothing else (a meta's other keys are never copied)
  function layoutSave(st) {
    st = st || {};
    var tabs = (Array.isArray(st.tabs) ? st.tabs : []).filter(function (id) { return typeof id === "string" && id.length <= 1100; }).slice(0, MAX_TABS);
    var extra = {}, ex = st.extra || {};
    tabs.forEach(function (id) {
      var m = own(ex, id) ? ex[id] : null;
      if (!m) { return; }
      if (m.kind === "console") {
        extra[id] = { label: plainLabel(m.label, 40), sid: typeof m.sid === "string" && SID_RE.test(m.sid) ? m.sid : null, viewing: m.viewing === true };
      } else if (m.kind === "note" && notePath(m.path)) {
        extra[id] = { label: plainLabel(m.label, 80) };
      } else if ((m.kind === "wf" || m.kind === "flow") && wfTab(id)) {
        extra[id] = { label: plainLabel(m.label, 80) };
      }
    });
    var mm = st.main;
    if (mm && typeof mm.sid === "string" && SID_RE.test(mm.sid)) { extra.claude = { sid: mm.sid, viewing: mm.viewing === true }; }
    return { v: 1, instance: typeof st.instance === "string" ? st.instance.slice(0, 64) : "", tabs: tabs,
             active: typeof st.active === "string" && st.active.length <= 1100 ? st.active : null, panel: st.panel === true,
             h: typeof st.h === "number" && isFinite(st.h) ? Math.max(0, Math.round(st.h)) : 0, side: st.side === true, extra: extra };
  }
  // -> the session id a rename belongs to: the attached terminal session, else the tab's session, else the saved one
  function nameTarget(x, savedSid) {
    var c = [x && x.att, x && x.sid, savedSid], i;
    for (i = 0; i < c.length; i++) {
      if (typeof c[i] === "string" && SID_RE.test(c[i])) { return c[i]; }
    }
    return null;
  }
  // -> the name a session that just appeared in a tab takes (the tab's own label), or null
  function freshName(was, d, label) {
    if (!d || typeof d.sid !== "string" || d.sid === was || d.viewing === true || d.att) { return null; }
    if (typeof label !== "string" || !label || /^Console(?: \d+)?$/.test(label)) { return null; }
    return label;
  }
  // -> the name a session already had, from a fresh label save's reply data, when the tab should take it; else null
  function keptName(label, reply) {
    var n = reply && typeof reply === "object" ? reply.name : null;
    if (typeof n !== "string" || !n || n === label || /^Console(?: \d+)?$/.test(n)) { return null; }
    return n;
  }
  return { DOCKS: DOCKS, closeAsk: closeAsk, dockFor: dockFor, collapsedFor: collapsedFor, treeOpenFor: treeOpenFor, treeWidth: treeWidth,
           isConsole: isConsole, isNote: isNote, wfTab: wfTab, nextConsole: nextConsole, visibleRows: visibleRows, cardsTotal: cardsTotal,
           treeAncestors: treeAncestors, nameParts: nameParts, treeStep: treeStep, treeDirs: treeDirs, dirList: dirList,
           ownersOf: ownersOf, sharedWith: sharedWith, layoutLoad: layoutLoad, layoutSave: layoutSave, MAX_TABS: MAX_TABS,
           nameTarget: nameTarget, freshName: freshName, keptName: keptName,
           liveSids: liveSids, unloadNeeded: unloadNeeded, capOf: capOf, helpFor: helpFor, helpHref: helpHref };
})();
// -> v when it is exactly "owner", "active" or "waiting", else "" (never throws)
GTWB.actOf = function (v) { return v === "owner" || v === "active" || v === "waiting" ? v : ""; };
// -> the mark a console tab shows for its row: null, or {act, icon, words} (never throws)
GTWB.markOf = function (row) {
  var a = GTWB.actOf((row || {}).act);
  if (a === "active") { return { act: a, icon: "bolt", words: "working" }; }
  if (a === "waiting") { return { act: a, icon: "clock", words: "waiting for your next message" }; }
  if (a === "owner") { return { act: a, icon: "needsyou", words: "waiting on you" }; }
  return null;
};
// -> the status a console tab shows beside its X: null, or {shape, tone, words} (never throws). The shape says the
// state (first match wins: stale, ended, question, approval, spin, dot); the tone says how full the context is.
GTWB.statusOf = function (row) {
  var r = row && typeof row === "object" ? row : {};
  var a = GTWB.actOf(r.act);
  var tone = r.ctx === "calm" || r.ctx === "warn" || r.ctx === "alert" ? r.ctx : "calm";
  var shape = r.stale === true ? "stale"
            : r.state === "ended" ? "ended"
            : a === "owner" ? (r.question === true ? "question" : "approval")
            : a === "active" ? "spin"
            : a === "waiting" ? "dot" : "";
  if (!shape) { return null; }
  var words = { stale: "not updating", ended: "session ended", question: "has a question for you",
                approval: "waiting on your approval", spin: "working", dot: "waiting for your next message" }[shape];
  if (tone === "warn") { words += ", context filling up"; }
  if (tone === "alert") { words += ", context nearly full"; }
  return { shape: shape, tone: tone, words: words };
};
// gt-pure:end

// The workbench: activity bar, tabs (one frame per page, so each keeps its own state), the console panel,
// the command palette and the status bar. It runs nothing: every action is still a page's own, in its frame.
// gt-toasts:begin -- notifications (owner ruling 2026-11-21). What gt_notify recorded and the Notifications settings let
// bubble arrives with the workbench poll; each is a dialog in the upper right corner that stays until its Dismiss is
// pressed (the dismissal is recorded on the Mac with its time). Text nodes only: a message is data, never markup.
var GTTOAST = (function () {
  var G = window.GTUI, el = G.el, clear = G.clear;
  var ICON = { informational: "\u2139", warning: "\u26a0", action_required: "\u270b", critical: "\u26d4" };
  var gone = {};                                   // dismissed here: never drawn again, whatever a late poll says
  var shown = "";
  var dlg = el("dialog", "gt-alert"), dialogSerial = 0;
  dlg.setAttribute("aria-label", "Notification alert");
  document.body.appendChild(dlg);
  function closeDialog() {
    dialogSerial += 1;
    dlg.close();
  }
  dlg.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") {
      ev.preventDefault();
      ev.stopPropagation();
      closeDialog();
    }
  });
  function when(sec) {
    var t = new Date(sec * 1000), p = function (n) { return (n < 10 ? "0" : "") + n; };
    return p(t.getHours()) + ":" + p(t.getMinutes());
  }
  function detailLine(label, value) {
    return el("p", "", label + String(value));
  }
  function drawReport(host, ticket, text) {
    if (!dlg.open || ticket !== dialogSerial) { return; }
    var report = el("pre", "");
    report.textContent = text;
    host.appendChild(report);
  }
  function openAlert(n) {
    var job = typeof n.ref === "string" ?
      n.ref.match(/(?:^| )dart job=([A-Za-z0-9._-]{1,80})(?= |$)/) : null;
    if (job && typeof G.openJob === "function" && G.openJob(job[1]) === true) { return; }
    var ticket = ++dialogSerial;
    var sec = typeof n.last_at === "number" ? n.last_at : n.at;
    var stamp = new Date(sec * 1000);
    var found = typeof n.ref === "string" ?
      n.ref.match(/(?:^| )report=([a-z0-9][a-z0-9-]{0,63})(?= |$)/) : null;
    var reportHost = found ? el("div", "gt-alert-report") : null;

    clear(dlg);
    dlg.appendChild(detailLine("Level: ", n.level_label));
    dlg.appendChild(detailLine("Type: ", n.type_label));
    dlg.appendChild(detailLine("Message: ", n.message));
    if (n.ref) { dlg.appendChild(detailLine("Ref: ", n.ref)); }
    dlg.appendChild(detailLine("Date: ", stamp.toLocaleDateString(undefined, {
      year: "numeric", month: "2-digit", day: "2-digit"
    })));
    dlg.appendChild(detailLine("Time: ", stamp.toLocaleTimeString(undefined, {
      hour: "2-digit", minute: "2-digit"
    })));
    dlg.appendChild(detailLine("Count: ", n.count));
    if (reportHost) { dlg.appendChild(reportHost); }
    dlg.appendChild(el("p", "muted", "To turn this kind of notification off: Settings, Notifications."));

    var close = el("button", "", "Close");
    close.type = "button";
    close.addEventListener("click", closeDialog);
    dlg.appendChild(close);

    if (!dlg.open) { dlg.showModal(); }
    close.focus();

    if (found) {
      G.read("/api/notify/report?name=" + found[1]).then(function (r) {
        if (r.status === 200) {
          drawReport(reportHost, ticket, String(r.data && r.data.text != null ? r.data.text : ""));
        } else {
          drawReport(reportHost, ticket, "The report could not be read.");
        }
      }).catch(function () {
        drawReport(reportHost, ticket, "The report could not be read.");
      });
    }
  }
  function toast(n) {
    var lv = Object.prototype.hasOwnProperty.call(ICON, n.level) ? n.level : "informational";
    var t = el("div", "gt-toast lv-" + lv);
    t.setAttribute("role", "alertdialog");
    t.setAttribute("aria-label", String(n.level_label || lv) + ": " + String(n.type_label || "Notification"));
    var head = el("div", "gt-toast-head"), ic = el("span", "gt-toast-ic", ICON[lv]);
    ic.setAttribute("aria-hidden", "true");
    head.appendChild(ic);
    head.appendChild(el("span", "gt-toast-lv", String(n.level_label || lv)));
    head.appendChild(el("span", "gt-toast-type", String(n.type_label || "")));
    t.appendChild(head);
    t.appendChild(el("p", "gt-toast-msg", n.locked ? "Unlock the page to read this notification." : String(n.message || "")));
    var foot = el("div", "gt-toast-foot"), bits = [];
    if (n.ref) { bits.push(String(n.ref)); }
    if (typeof n.at === "number") { bits.push(when(typeof n.last_at === "number" ? n.last_at : n.at)); }
    if (n.count > 1) { bits.push(n.count + " times"); }
    foot.appendChild(el("span", "gt-toast-ref", bits.join(" \u00b7 ")));
    var x = el("button", "gt-toast-x", "Dismiss");
    x.type = "button";
    x.disabled = !!n.locked;
    x.addEventListener("click", function () {
      x.disabled = true;
      G.send("/api/notify/dismiss", { id: n.id }).then(function (r) {
        if (r.status !== 200) { x.disabled = false; x.textContent = "Dismiss (try again)"; return; }
        gone[n.id] = true;
        shown = "";
        var box = document.getElementById("gt-toasts");
        if (t.parentNode) { t.parentNode.removeChild(t); }
        box.hidden = !box.querySelector(".gt-toast");
      }).catch(function () { x.disabled = false; x.textContent = "Dismiss (try again)"; });
    });
    foot.appendChild(x);
    var open = el("button", "gt-toast-open", "Open");
    open.type = "button";
    open.disabled = !!n.locked;
    open.addEventListener("click", function () { openAlert(n); });
    foot.appendChild(open);
    t.appendChild(foot);
    return t;
  }
  function paint(list, more) {
    var box = document.getElementById("gt-toasts");
    if (!box) { return; }
    list = (Array.isArray(list) ? list : []).filter(function (n) { return n && typeof n.id === "number" && !gone[n.id]; });
    more = typeof more === "number" && more > 0 ? more : 0;
    var sig = JSON.stringify([list, more]);
    if (sig === shown) { return; }                 // nothing changed: focus and scroll stay where they are
    shown = sig;
    clear(box);
    list.slice().reverse().forEach(function (n) { box.appendChild(toast(n)); });   // the newest on top
    if (more && list.length) {
      box.appendChild(el("p", "gt-toast-more", more + (more === 1 ? " older notification waits" : " older notifications wait") + " behind these."));
    }
    box.hidden = !list.length;
  }
  return { paint: paint };
})();
// gt-toasts:end
(function () {
  var G = window.GTUI, el = G.el, clear = G.clear;
  if (G.embed !== "") { return; }
  var $ = function (id) { return document.getElementById(id); };
  var token = new URLSearchParams(location.hash.slice(1)).get("t") || "";
  var SVG_NS = "http:" + "//www.w3.org/2000/svg";
  var ICONS = {
    overview: "M4 4h7v7H4z M13 4h7v7h-7z M4 13h7v7H4z M13 13h7v7h-7z",
    status: "M3 12h4l3-8 4 16 3-8h4",
    console: "M4 5h16v14H4z M7 9l3 3-3 3 M12 15h5",
    settings: "M4 6h9 M17 6h3 M15 4v4 M4 12h3 M11 12h9 M9 10v4 M4 18h11 M19 18h1 M17 16v4",
    farm: "M12 21v-9 M12 12c0-4 3-7 7-7 0 4-3 7-7 7z M12 15c0-3-2-5-6-5 0 3 2 5 6 5z",
    lotr: "M3 12a9 9 0 1 0 18 0a9 9 0 1 0 -18 0 M8 12a4 4 0 1 0 8 0a4 4 0 1 0 -8 0",
    workflows: "M3 6a3 3 0 1 0 6 0a3 3 0 1 0 -6 0 M15 6a3 3 0 1 0 6 0a3 3 0 1 0 -6 0 M9 18a3 3 0 1 0 6 0a3 3 0 1 0 -6 0 M9 6h6 M7.5 8.5l3 6.5 M16.5 8.5l-3 6.5",
    bolt: "M13 3L5 14h6l-1 7 8-11h-6l1-7z",
    clock: "M3 12a9 9 0 1 0 18 0a9 9 0 1 0 -18 0 M12 7v5l3 2",
    needsyou: "M3 12a9 9 0 1 0 18 0a9 9 0 1 0 -18 0 M12 7v6 M12 16v1",
    "workflow-view": "M8 3h8v5H8z M12 8v4 M12 12l4 3-4 3-4-3z M16 15h3V5.5h-3 M17.5 4l-1.5 1.5 1.5 1.5",
    active: "M3 4h18v16H3z M9 4v16 M15 4v16 M5 7h2 M5 10h2 M11 7h2 M17 7h2 M17 10h2",
    work: "M3 8h18v12H3z M9 8V5h6v3 M3 13h18",
    visualizations: "M2 12s4-7 10-7 10 7 10 7-4 7-10 7-10-7-10-7z M9 12a3 3 0 1 0 6 0a3 3 0 1 0 -6 0",
    page: "M6 3h9l3 3v15H6z M14 3v4h4",
    menu: "M4 7h16 M4 12h16 M4 17h16",
    explorer: "M3 6h7l2 2h9v11H3z",
    collapse: "M15 6l-6 6 6 6",
    expand: "M9 6l6 6-6 6",
    close: "M6 6l12 12 M18 6L6 18",
    expandall: "M7 5l5 5 5-5 M7 13l5 5 5-5",
    collapseall: "M7 11l5-5 5 5 M7 19l5-5 5 5",
    refresh: "M20 12a8 8 0 1 1-2.3-5.7 M20 4v5h-5",
    panel: "M4 4h16v16H4z M4 14h16"
  };
  // per-browser conveniences, never settings (each inside try; the page works without them)
  var DOCK_KEY = "gt_ui_console_dock", SIDE_KEY = "gt_ui_sidebar", TREE_KEY = "gt_ui_tree";
  var NAME1_KEY = "gt_ui_console_name";                            // the first Console's own name (this browser; plain text, never a token)
  var LAYOUT_KEY = "gt_ui_layout";                                 // the open tabs (GTWB.layoutLoad / layoutSave)
  var STEP = 24, BIG = 96, MIN_PANEL = 120;
  var nav = [], byId = {}, tabs = [], active = null, frames = {};
  var panel = { open: false, h: 0, rec: null, console: null };
  var wb = null, wbAt = 0, lastUnlocked = null, pollT = null, repoll = false;
  var pal = { items: [], at: -1, opener: null, data: null, seq: 0 };
  // gt-openjob:begin
  G.openJob = function (name) {
    if (!byId.active) { return false; }
    var rec = activate("active");
    tell(rec, { gt: "job", name: name });
    focusTab("active");
    return true;
  };
  // gt-openjob:end
  // a widget that fails to attach is reported in the notice line; the workbench still loads
  function bootProblem(what, e) {
    try { G.notice("Part of the workbench did not start (" + what + ": " + ((e && e.message) || e) + "). The rest works; reload to try again.", "warn"); }
    catch (x) { /* nothing more to do */ }
  }
  var con = { rec: null, dock: "tab", applied: false };            // the ONE first Console, wherever it is docked
  var side = { open: false };
  var extra = {};                                                  // note and extra-console tabs: id -> meta
  var cards = {}, sess = {};                                       // per console tab: cards waiting, its session
  var prefs = {}, tree = { open: false, w: 288, section: "vault", data: null, openDirs: {}, q: "",
                           here: null, sel: null, repaint: null };      // here: the open note; sel: the keyboard's row
  function lsGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* storage blocked: memory only */ } }
  // The console's font size (gt_ui_console_prefs.size, 10 to 24 px, 14 by default) scales this whole window, not only the
  // console page: the window's text is in rem, so the root size carries it. Live: the console page changing it fires "storage".
  // The same record gives GT Live its text (--gt-size, --gt-font, --gt-lh). Only what differs from the shipped value is
  // set, so an untouched record changes nothing.
  var LOOK_FONTS = { system: 'ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace',
                 sf: '"SF Mono", SFMono-Regular, ui-monospace, monospace',
                 menlo: 'Menlo, ui-monospace, monospace',
                 monaco: 'Monaco, ui-monospace, monospace',
                 consolas: 'Consolas, ui-monospace, monospace',
                 jetbrains: '"JetBrains Mono", ui-monospace, monospace',
                 fira: '"Fira Code", ui-monospace, monospace',
                 cascadia: '"Cascadia Code", ui-monospace, monospace' };
  function lookRecord() {
    try {
      var p = JSON.parse(lsGet("gt_ui_console_prefs") || "null");
      return p && typeof p === "object" && p.v === 1 ? p : { v: 1 };
    } catch (e) { return { v: 1 }; }
  }
  function applyFontScale() {
    var p = lookRecord(), root = document.documentElement.style, px = 14;
    if (typeof p.size === "number" && p.size % 1 === 0 && p.size >= 10 && p.size <= 24) { px = p.size; }
    root.fontSize = px === 14 ? "" : (px / 14 * 100).toFixed(1) + "%";
    [["--gt-size", px === 14 ? "" : px + "px"], ["--gt-lh", [1.2, 1.5, 1.7].indexOf(p.lh) >= 0 ? String(p.lh) : ""],
     ["--gt-font", p.font !== "system" && LOOK_FONTS.hasOwnProperty(p.font) ? LOOK_FONTS[p.font] : ""]].forEach(function (v) {
      if (v[1]) { root.setProperty(v[0], v[1]); } else if (root.removeProperty) { root.removeProperty(v[0]); }
    });
  }
  // the Aa panel in the window's top bar: size, font and line height from any tab
  function lookShow() {
    var p = lookRecord();
    $("wb-look-size").value = p.size || 14;
    $("wb-look-size-v").textContent = (p.size || 14) + " px";
    $("wb-look-font").value = p.font || "system";
    $("wb-look-lh").value = String(p.lh || 1.35);
  }
  function lookSet(k, v) {
    var p = lookRecord();
    if (k === null) { delete p.size; delete p.font; delete p.lh; } else { p[k] = v; }
    lsSet("gt_ui_console_prefs", JSON.stringify(p));
    applyFontScale();                       // this window; every frame hears "storage"
    lookShow();
    // line height is shared with the phone; size and font stay this device's
    if (window.GTLOOK && (k === "lh" || k === null)) { window.GTLOOK.change({ lh: k === null ? 1.35 : v }); }
  }
  if ($("wb-look")) {
    $("wb-look").addEventListener("toggle", lookShow);
    $("wb-look-size").addEventListener("input", function () { lookSet("size", Number($("wb-look-size").value)); });
    $("wb-look-font").addEventListener("change", function () { lookSet("font", $("wb-look-font").value); });
    $("wb-look-lh").addEventListener("change", function () { lookSet("lh", Number($("wb-look-lh").value)); });
    $("wb-look-reset").addEventListener("click", function () { lookSet(null); });
  }
  applyFontScale();
  window.addEventListener("storage", function (ev) { if (ev.key === "gt_ui_console_prefs" || ev.key === null) { applyFontScale(); } });
  window.addEventListener("gtlook:merged", function () { applyFontScale(); });

  function icon(name) {
    var svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    var path = document.createElementNS(SVG_NS, "path");
    path.setAttribute("d", ICONS[name] || ICONS.page);
    svg.appendChild(path);
    return svg;
  }
  function say(text) { $("wb-live").textContent = ""; setTimeout(function () { $("wb-live").textContent = text; }, 30); }
  function mmss(s) {
    s = Math.max(0, Math.round(s));
    return Math.floor(s / 60) + ":" + (s % 60 < 10 ? "0" : "") + (s % 60);
  }
  // The open tabs live in this browser's layout record (localStorage gt_ui_layout, through lsGet/lsSet, which
  // wrap it in try): page ids, console tabs and their session ids, note paths, the active tab, the panel and the
  // side; never a token. GTWB.layoutLoad validates it on a reload; storage blocked: nothing is remembered.
  function restore() {
    return GTWB.layoutLoad(lsGet(LAYOUT_KEY), { pages: Object.keys(byId), consoles: !!byId.claude, notes: !!prefs.vault_view,
                                                instance: wb && wb.instance });
  }
  function save() {
    var main = sess.claude && sess.claude.sid && sess.claude.state !== "ended" ? { sid: sess.claude.sid, viewing: sess.claude.viewing === true } : null;
    lsSet(LAYOUT_KEY, JSON.stringify(GTWB.layoutSave({ tabs: tabs, active: active, panel: panel.open, h: panel.h, side: side.open,
                                                       extra: extra, main: main, instance: wb && wb.instance })));
    sendOwners();
  }
  // every console frame is told which tab shows which session (its picker, its "viewing ..." line)
  function sendOwners() {
    var labels = {};
    Object.keys(sess).forEach(function (id) { labels[id] = byId[id] ? byId[id].label : ""; });
    var list = GTWB.ownersOf(sess, labels), sig = JSON.stringify(list);
    if (sendOwners.last === sig) { return; }
    sendOwners.last = sig;
    var recs = [];
    if (con.rec) { recs.push(con.rec); }
    Object.keys(frames).forEach(function (k) { if (GTWB.isConsole(k) && recs.indexOf(frames[k]) < 0) { recs.push(frames[k]); } });
    recs.forEach(function (r) { tell(r, { gt: "owners", list: list }); });
  }
  function frameSrc(id, view) {
    return "/p/" + encodeURIComponent(id) + "?frame=" + view + "#t=" + encodeURIComponent(token);
  }
  // a note opens the vault viewer; an extra console is the Claude page again, told which console it is (c) and
  // which session it had (s), both in the fragment, which never reaches the server
  function noteSrc(path) { return frameSrc("vault", "1") + "&n=" + encodeURIComponent(path); }
  // the workflow viewer as a tab of its own (owner, 2026-11-19): the Workflows page asks for it by name; the tab is the
  // viewer page told which workflow (b) in the fragment, which never reaches the server
  var FLOW_RE = /^[A-Za-z0-9._-]{1,64}$/;
  function flowSrc(name) { return frameSrc("workflow-view", "1") + "&b=" + encodeURIComponent(name); }
  function openFlow(name) {
    if (typeof name !== "string" || !FLOW_RE.test(name)) { return; }
    var id = "flow:" + name;
    if (!extra[id]) {
      extra[id] = { kind: "flow", name: name, label: ("Flow: " + name).slice(0, 80) };
      byId[id] = { id: id, label: extra[id].label, title: "Workflow flow: " + name, icon: "workflow-view" };
    }
    activate(id);
  }
  // the workflow editor as a tab (owner, 2026-11-22): key "workflows:NAME", titled with the name; an open one is
  // activated, never duplicated. The step (s) and section (sec) the viewer came from ride in the fragment, like b.
  function wfEditSrc(m) { return frameSrc("workflows", "1") + "&b=" + encodeURIComponent(m.name) + (m.at || ""); }
  function openEdit(name, step, sec) {
    if (typeof name !== "string" || !FLOW_RE.test(name) || !byId.workflows) { return; }
    var id = "workflows:" + name;
    if (!extra[id]) {
      if (tabs.length >= GTWB.MAX_TABS) { say("Twelve tabs are open: close one first."); return; }
      var at = (typeof step === "string" && /^[A-Za-z][A-Za-z0-9_]{0,39}$/.test(step) ? "&s=" + encodeURIComponent(step) : "") +
               (sec === "about" || sec === "inputs" ? "&sec=" + sec : "");
      extra[id] = { kind: "wf", name: name, label: name.slice(0, 80), at: at };
      byId[id] = { id: id, label: extra[id].label, title: "Edit workflow: " + name, icon: "workflows" };
    }
    activate(id);
    focusTab(id);
  }
  // Pop out: the tab's page in a window of its own, then the tab closes (a console keeps its own right-click: rename)
  function popOutAddress(id) {
    if (extra[id] && extra[id].kind === "flow") { return flowSrc(extra[id].name); }
    if (extra[id] && extra[id].kind === "wf") { return wfEditSrc(extra[id]); }
    if (GTWB.isNote(id)) { return noteSrc(extra[id].path); }
    if (byId[id] && !extra[id] && id !== "claude") { return frameSrc(id, "1"); }
    return null;
  }
  function popOut(id) {
    var url = popOutAddress(id);
    if (!url) { return; }
    // noopener hands nothing back, so a blocked popup cannot be told from an opened one: the tab always closes, and
    // opening it again from its page is one click
    try { window.open(url, "gt-pop-" + id.replace(/[^A-Za-z0-9_-]/g, "_"), "popup,noopener,width=1100,height=900"); } catch (e) { /* none */ }
    closeTab(id, false, true);
  }
  var ctxMenu = null;
  function ctxClose() { if (ctxMenu && ctxMenu.parentNode) { ctxMenu.parentNode.removeChild(ctxMenu); } ctxMenu = null; }
  function ctxOpen(ev, id) {
    ctxClose();
    var m = el("div", "wb-ctx");
    m.setAttribute("role", "menu");
    var items = [];
    if (popOutAddress(id)) { items.push(["Pop out", function () { popOut(id); }]); }
    items.push(["Close tab", function () { closeTab(id, false); }]);
    items.forEach(function (it) {
      var b = el("button", null, it[0]);
      b.type = "button";
      b.setAttribute("role", "menuitem");
      b.addEventListener("click", function () { ctxClose(); it[1](); });
      m.appendChild(b);
    });
    m.style.left = Math.min(ev.clientX, window.innerWidth - 160) + "px";
    m.style.top = Math.min(ev.clientY, window.innerHeight - 90) + "px";
    document.body.appendChild(m);
    ctxMenu = m;
    m.firstChild.focus();
  }
  document.addEventListener("click", ctxClose);
  document.addEventListener("keydown", function (ev) { if (ev.key === "Escape") { ctxClose(); } });
  window.addEventListener("blur", ctxClose);
  function consoleSrc(meta) {
    return frameSrc("claude", "1") + "&c=" + encodeURIComponent(String(meta.n)) + (meta.sid ? "&s=" + encodeURIComponent(meta.sid) : "") +
      (meta.sid && meta.viewing ? "&v=1" : "") + (meta.gone ? "&e=1" : "");
  }
