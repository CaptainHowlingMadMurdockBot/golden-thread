  // --- the workers panel, drawing part: one table of every worker (design-workers 5.4, job P4) ---
  // Pure drawing: no reads, no timer, no page wiring here. GTWORKERS.draw(rows, opts) returns a node the page places.
  // A row is {key, name, kind, status, model, waits_on, since, open: {how, id}}; opts = {now, onOpen(row)}.
  // gt-workers-pure:begin
  var GTWORKERS = (function () {
  var HEADINGS = ["Name", "Kind", "Status", "Model", "Waits on", "Since", "Open"];
  var FINISHED = { done: true, failed: true, lost: true };
  var OPENABLE = { tab: true, follow: true, jobs: true };
  function finite(v) { return typeof v === "number" && isFinite(v); }
  // live: waiting, then running, then the rest, oldest first inside each; finished (done, failed, lost): newest first
  function order(rows) {
    var live = [], finished = [];
    (Array.isArray(rows) ? rows : []).forEach(function (row, i) {
      if (!row || typeof row !== "object" || typeof row.key !== "string") { return; }
      var item = { row: row, i: i };
      if (FINISHED[row.status] === true) { finished.push(item); } else { live.push(item); }
    });
    var rank = function (r) { return r.status === "waiting" ? 0 : r.status === "running" ? 1 : 2; };
    var cmp = function (a, b) { return a < b ? -1 : a > b ? 1 : 0; };
    live.sort(function (a, b) {
      var sa = finite(a.row.since) ? a.row.since : Infinity, sb = finite(b.row.since) ? b.row.since : Infinity;
      return rank(a.row) - rank(b.row) || cmp(sa, sb) || a.i - b.i;
    });
    finished.sort(function (a, b) {
      var sa = finite(a.row.since) ? a.row.since : -Infinity, sb = finite(b.row.since) ? b.row.since : -Infinity;
      return cmp(sb, sa) || a.i - b.i;
    });
    var plain = function (x) { return x.row; };
    return { live: live.map(plain), finished: finished.map(plain) };
  }
  // "4 min", "3 h", "2 days" from two epoch seconds; "?" for anything that is not a finite number
  function ago(since, now) {
    if (!finite(since) || !finite(now)) { return "?"; }
    var d = Math.max(0, now - since);
    if (d < 3600) { return Math.floor(d / 60) + " min"; }
    if (d < 86400) { return Math.floor(d / 3600) + " h"; }
    var days = Math.floor(d / 86400);
    return days + (days === 1 ? " day" : " days");
  }
  function shown(v) {
    if (v == null) { return "-"; }
    var s = String(v);
    return s === "" ? "-" : s;
  }
  function node(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) { n.className = cls; }
    if (text != null) { n.textContent = text; }
    return n;
  }
  function cell(tag, text) {
    var c = node(tag, null, text);
    c.style.whiteSpace = "nowrap";
    return c;
  }
  function canOpen(row) {
    var o = row.open;
    return !!o && typeof o === "object" && OPENABLE[o.how] === true && Object.prototype.hasOwnProperty.call(OPENABLE, o.how) &&
           typeof o.id === "string";
  }
  function tableOf(list, now, onOpen) {
    var box = node("div", "cl-wk-scroll");
    box.style.overflowX = "auto";
    var table = node("table", "cl-wk-table");
    table.style.minWidth = "720px";
    var head = node("thead"), hr = node("tr");
    HEADINGS.forEach(function (h) {
      var th = cell("th", h);
      th.setAttribute("scope", "col");
      hr.appendChild(th);
    });
    head.appendChild(hr);
    table.appendChild(head);
    var bodyNode = node("tbody");
    list.forEach(function (row) {
      var tr = node("tr", "cl-wk-row");
      [shown(row.name), shown(row.kind), shown(row.status), shown(row.model), shown(row.waits_on), ago(row.since, now)]
        .forEach(function (t) { tr.appendChild(cell("td", t)); });
      var last = cell("td");
      if (canOpen(row)) {
        var b = node("button", "cl-wk-open", "Open");
        b.type = "button";
        b.addEventListener("click", function (ev) {
          if (!ev || ev.isTrusted !== true) { return; }      // only a real click opens anything
          if (typeof onOpen === "function") { onOpen(row); }
        });
        last.appendChild(b);
      } else {
        last.textContent = "-";
      }
      tr.appendChild(last);
      bodyNode.appendChild(tr);
    });
    table.appendChild(bodyNode);
    box.appendChild(table);
    return box;
  }
  function draw(rows, opts) {
    var o = opts && typeof opts === "object" ? opts : {};
    var now = finite(o.now) ? o.now : Math.floor(Date.now() / 1000);
    var parts = order(rows);
    var root = node("div", "cl-wk");
    if (parts.live.length) {
      root.appendChild(tableOf(parts.live, now, o.onOpen));
    } else {
      root.appendChild(node("p", "cl-wk-none", "No worker is running."));
    }
    if (parts.finished.length) {
      var d = node("details", "cl-wk-finished");
      d.appendChild(node("summary", null, "Finished, last 7 days (" + parts.finished.length + ")"));
      d.appendChild(tableOf(parts.finished, now, o.onOpen));
      root.appendChild(d);
    }
    return root;
  }
  return { order: order, ago: ago, draw: draw };
  })();
  // gt-workers-pure:end
