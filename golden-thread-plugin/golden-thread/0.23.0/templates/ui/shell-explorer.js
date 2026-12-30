  // ---- the icon bar: icons and labels, or icons only (Ctrl/Cmd+B) ------------------------------------------------
  function setCollapsed(c, store) {
    document.body.classList.toggle("wb-collapsed", c);
    var b = $("wb-side-toggle");
    clear(b);
    b.appendChild(icon(c ? "expand" : "collapse"));
    b.appendChild(el("span", "wb-tool-label", c ? "Expand" : "Collapse"));
    b.setAttribute("aria-pressed", c ? "true" : "false");
    b.setAttribute("aria-label", c ? "Expand the icon bar" : "Collapse the icon bar");
    b.title = (c ? "Expand" : "Collapse") + " the icon bar (Ctrl/Cmd+B)";
    if (store) { lsSet(SIDE_KEY, c ? "on" : "off"); }
    setTimeout(placeConsole, 200);
  }
  $("wb-side-toggle").addEventListener("click", function () { setCollapsed(!document.body.classList.contains("wb-collapsed"), true); });

  // ---- the Explorer: a tree column with sections (Vault now; others register here later) -------------------------
  // A section is {label, render(body)}; registerSection is the one place a later tree (Workflows, Sessions) joins.
  var SECTIONS = {}, ORDER = [];
  function registerSection(id, label, render) { if (!SECTIONS[id]) { ORDER.push(id); } SECTIONS[id] = { label: label, render: render }; }
  function saveTree() { lsSet(TREE_KEY, JSON.stringify({ open: tree.open, w: tree.w, section: tree.section, dirs: GTWB.dirList(tree.openDirs) })); }
  // 'you are here' follows the active tab: a note tab marks its row, opens the folders above it and shows the path
  function syncTreeHere() {
    var m = active ? extra[active] : null, p = m && m.kind === "note" ? m.path : null;
    if (p === tree.here) { return; }
    tree.here = p;
    if (p) { tree.sel = p; GTWB.treeAncestors(p).forEach(function (a) { tree.openDirs[a] = true; }); }
    if (tree.repaint) { tree.repaint(); }
  }
  function setTree(open, store) {
    tree.open = open;
    $("wb-tree").hidden = !open;
    $("wb-tree-sash").hidden = !open || window.innerWidth < 600;
    $("wb-tree-toggle").setAttribute("aria-pressed", open ? "true" : "false");
    $("wb-tree").style.width = tree.w + "px";
    if (open) { menu(false); paintTree(); }
    if (store !== false) { saveTree(); }
    setTimeout(placeConsole, 50);
  }
  function paintTree() {
    var sel = $("wb-tree-section");
    clear(sel);
    ORDER.forEach(function (id) { var o = el("option", null, SECTIONS[id].label); o.value = id; sel.appendChild(o); });
    if (!SECTIONS[tree.section]) { tree.section = ORDER[0]; }
    sel.value = tree.section;
    sel.hidden = ORDER.length < 2;                    // a switcher appears once there is more than one tree
    var body = $("wb-tree-body");
    clear(body);
    tree.repaint = null;                               // a section that shows 'you are here' sets it again
    SECTIONS[tree.section].render(body);
  }
  $("wb-tree-section").addEventListener("change", function () { tree.section = $("wb-tree-section").value; saveTree(); paintTree(); });
  $("wb-tree-toggle").appendChild(icon("explorer"));
  $("wb-tree-toggle").appendChild(el("span", "wb-tool-label", "Explorer"));
  $("wb-tree-toggle").addEventListener("click", function () { setTree(!tree.open); });
  $("wb-tree-close").appendChild(icon("close"));
  $("wb-tree-close").addEventListener("click", function () { setTree(false); $("wb-tree-toggle").focus(); });
  // A drag that never got its pointerup (the pointer left the window, a dialog took focus, a frame swallowed the
  // release) must not leave wb-drag on: it turns every frame's pointer events off. It heals on lostpointercapture,
  // on window blur and on any pointerdown that is not on a sash.
  var dragStops = [];
  function endDrags() {
    dragStops.forEach(function (f) { try { f(); } catch (e) { /* that drag was over */ } });
    document.body.classList.remove("wb-drag");
  }
  window.addEventListener("blur", endDrags);
  document.addEventListener("pointerdown", function (ev) {
    var t = ev.target;
    if (!(t && t.closest && t.closest("#wb-sash, #wb-tree-sash"))) { endDrags(); }
  }, true);
  (function () {
    var sash = $("wb-tree-sash"), drag = false;
    function width(w) { tree.w = GTWB.treeWidth(w); $("wb-tree").style.width = tree.w + "px"; sash.setAttribute("aria-valuenow", String(tree.w)); placeConsole(); }
    sash.addEventListener("keydown", function (ev) {
      if (ev.key === "ArrowLeft") { width(tree.w - STEP); } else if (ev.key === "ArrowRight") { width(tree.w + STEP); } else { return; }
      ev.preventDefault();
      saveTree();
    });
    sash.addEventListener("pointerdown", function (ev) { drag = true; sash.setPointerCapture(ev.pointerId); document.body.classList.add("wb-drag"); ev.preventDefault(); });
    sash.addEventListener("pointermove", function (ev) { if (drag) { width(ev.clientX - $("wb-tree").getBoundingClientRect().left); } });
    function stop(ev) { if (!drag) { return; } drag = false; try { sash.releasePointerCapture(ev.pointerId); } catch (e) { /* released */ } document.body.classList.remove("wb-drag"); saveTree(); }
    sash.addEventListener("pointerup", stop);
    sash.addEventListener("pointercancel", stop);
    sash.addEventListener("lostpointercapture", stop);
    dragStops.push(stop);
  })();
  // the Vault section: read-only, from GET /api/vault/tree (only while ui_vault_view is on). Owner, 2026-11-12
  // ("the tree needs help ... just a list of white text"): folder and note icons in their own colours, a chevron
  // and a count badge per folder, 'you are here' (the open note's row, the folders above it marked, its path in a
  // line above the tree), a filter on names (Esc clears it) and a tree's keys (one row in the tab order).
  var TREE_ICONS = {
    chev: [["M9 6l6 6-6 6"]],
    dir: [["M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2.5h8.5A1.5 1.5 0 0 1 21 9v9.5a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5z", "f"]],
    "dir-open": [["M3 18V6.5A1.5 1.5 0 0 1 4.5 5H9l2 2.5h7A1.5 1.5 0 0 1 19.5 9v1.5"],
                 ["M3 18.5l2.4-6.9A1.5 1.5 0 0 1 6.8 10.5h13.4a1 1 0 0 1 .95 1.3l-2.1 6.9A1.8 1.8 0 0 1 17.3 20H4.5A1.5 1.5 0 0 1 3 18.5z", "f"]],
    note: [["M6.5 3h8l4 4v12.5a1.5 1.5 0 0 1-1.5 1.5H6.5A1.5 1.5 0 0 1 5 19.5v-15A1.5 1.5 0 0 1 6.5 3z", "f"], ["M14.5 3v4h4"],
           ["M8.5 12h7 M8.5 15.5h5"]]
  };
  var treeIcons = {};
  function treeIcon(kind) {                            // built once per kind, then cloned for each row
    if (!treeIcons[kind]) {
      var svg = document.createElementNS(SVG_NS, "svg");
      svg.setAttribute("viewBox", "0 0 24 24");
      svg.setAttribute("aria-hidden", "true");
      svg.setAttribute("focusable", "false");
      if (kind !== "chev") { svg.setAttribute("class", "wb-vt-ic ic-" + kind); }
      TREE_ICONS[kind].forEach(function (p) {
        var path = document.createElementNS(SVG_NS, "path");
        path.setAttribute("d", p[0]);
        if (p[1]) { path.setAttribute("class", p[1]); }
        svg.appendChild(path);
      });
      treeIcons[kind] = svg;
    }
    return treeIcons[kind].cloneNode(true);
  }
  registerSection("vault", "Vault", function (body) {
    if (!prefs.vault_view) {
      body.appendChild(el("p", null, "The vault view is off. Turn on ui_vault_view in Settings: it lets this local page read your vault (read-only; credential-shaped lines are hidden)."));
      var go = el("button", null, "Open Settings");
      go.type = "button";
      go.addEventListener("click", function () { openSetting("ui_vault_view"); });
      body.appendChild(go);
      return;
    }
    var tools = el("div", "wb-tree-tools");
    var q = el("input");
    q.type = "search";
    q.placeholder = "Filter by name";
    q.setAttribute("aria-label", "Filter notes and folders by name");
    q.value = tree.q;
    tools.appendChild(q);
    function tool(label, ic) {                         // an icon button; its name is in the tooltip and for readers
      var b = el("button");
      b.type = "button";
      b.title = label;
      b.appendChild(icon(ic));
      b.appendChild(el("span", "sr-only", label));
      tools.appendChild(b);
      return b;
    }
    var all = tool("Expand all", "expandall"), none = tool("Collapse all", "collapseall"), again = tool("Refresh", "refresh");
    body.appendChild(tools);
    var crumbs = el("nav", "wb-crumbs");
    crumbs.setAttribute("aria-label", "You are here");
    body.appendChild(crumbs);
    var note = el("p", "muted wb-tree-note");
    note.setAttribute("role", "status");
    body.appendChild(note);
    var list = el("ul", "wb-vt");
    list.setAttribute("role", "tree");
    list.setAttribute("aria-label", "Vault notes");
    body.appendChild(list);
    var shown = [], lis = [];
    function paintCrumbs() {
      clear(crumbs);
      var root = el("button", null, (tree.data && tree.data.root) || "Vault");
      root.type = "button";
      root.title = "Show the top of the vault";
      root.addEventListener("click", function () { reveal(null); });
      crumbs.appendChild(root);
      if (!tree.here) { crumbs.appendChild(el("span", "wb-crumb-none", "no note open")); return; }
      var parts = tree.here.split("/");
      parts.forEach(function (name, i) {
        var sep = el("span", "wb-crumb-sep", "/");
        sep.setAttribute("aria-hidden", "true");
        crumbs.appendChild(sep);
        var path = parts.slice(0, i + 1).join("/");
        if (i === parts.length - 1) {
          var cur = el("span", "wb-crumb-here", name.replace(/\.md$/i, ""));
          cur.setAttribute("aria-current", "location");
          crumbs.appendChild(cur);
          return;
        }
        var b = el("button", null, name);
        b.type = "button";
        b.title = "Show " + path;
        b.addEventListener("click", function () { reveal(path); });
        crumbs.appendChild(b);
      });
    }
    function rows() {
      var had = list.contains(document.activeElement);   // a fold or a key: the row keeps the focus
      clear(list);
      lit = [];
      litKey = null;
      shown = [];
      lis = [];
      paintCrumbs();
      var d = tree.data;
      if (!d) { return; }
      var fq = String(tree.q || "").trim(), anc = {}, hits = 0, at = -1;
      if (tree.here) { GTWB.treeAncestors(tree.here).forEach(function (a) { anc[a] = true; }); }
      shown = GTWB.visibleRows(d.entries || [], tree.openDirs, tree.q).slice(0, 5000);
      shown.forEach(function (e, i) { if (e.path === tree.sel) { at = i; } });
      if (at < 0 && shown.length) { at = 0; tree.sel = shown[0].path; }
      shown.forEach(function (e, i) {
        var dir = e.t === "d", on = dir && (!!tree.openDirs[e.path] || !!fq), here = e.path === tree.here;
        var li = el("li", (e.depth > 0 ? "g " : "") + (dir ? "dir" : "note") + (here ? " here" : "") + (anc[e.path] ? " anc" : ""));
        li.setAttribute("role", "treeitem");
        li.setAttribute("aria-level", String(e.depth + 1));
        li.setAttribute("aria-selected", here ? "true" : "false");
        if (dir) { li.setAttribute("aria-expanded", on ? "true" : "false"); }
        li.tabIndex = i === at ? 0 : -1;
        li.title = e.path;
        if (e.depth > 0) { li.style.setProperty("--d", String(e.depth)); }
        li.gtPath = e.path;
        li.gtDepth = e.depth;
        li.gtDir = dir;
        var row = el("div", "wb-vt-row");
        row.style.paddingLeft = (0.35 + e.depth * 0.9) + "rem";
        var chev = el("span", "wb-vt-chev");
        if (dir) { chev.appendChild(treeIcon("chev")); }
        row.appendChild(chev);
        row.appendChild(treeIcon(dir ? (on ? "dir-open" : "dir") : "note"));
        var name = el("span", "wb-vt-name"), parts = fq ? GTWB.nameParts(e.name, fq) : null;
        if (parts) {
          hits++;
          name.appendChild(document.createTextNode(parts[0]));
          name.appendChild(el("mark", null, parts[1]));
          name.appendChild(document.createTextNode(parts[2]));
        } else {
          name.textContent = e.name;
        }
        row.appendChild(name);
        if (dir) {
          var n = el("span", "wb-vt-n", String(e.count));
          n.setAttribute("aria-hidden", "true");
          row.appendChild(n);
          row.appendChild(el("span", "sr-only", ", " + e.count + (e.count === 1 ? " note" : " notes")));
        }
        li.appendChild(row);
        list.appendChild(li);
        lis.push(li);
      });
      note.textContent = (fq ? hits + (hits === 1 ? " name matches" : " names match") : d.notes + " notes") +
        (d.truncated ? ". The list stopped at " + d.cap + " entries." : "");
      if (had && at >= 0) { lis[at].focus({ preventScroll: true }); }
    }
    function focusRow(i) {
      if (!lis[i]) { return; }
      lis.forEach(function (x) { x.tabIndex = -1; });
      lis[i].tabIndex = 0;
      tree.sel = shown[i].path;
      lis[i].focus({ preventScroll: true });
      lis[i].scrollIntoView({ block: "nearest" });
    }
    function showHere() {
      if (!tree.open) { return; }
      lis.forEach(function (x, i) { if (shown[i].path === tree.here) { x.scrollIntoView({ block: "center" }); } });
    }
    function fold(path, want) { tree.openDirs[path] = want; tree.sel = path; saveTree(); rows(); }
    // a folder in the breadcrumb (or the vault's name): show that row, clearing a filter that hides it
    function reveal(path) {
      if (path && tree.q && !shown.some(function (e) { return e.path === path; })) { tree.q = ""; q.value = ""; }
      if (path) { GTWB.treeAncestors(path).forEach(function (a) { tree.openDirs[a] = true; }); tree.sel = path; }
      else { tree.sel = shown.length ? shown[0].path : null; }
      rows();
      var i = -1;
      shown.forEach(function (e, k) { if (e.path === tree.sel) { i = k; } });
      focusRow(i);
    }
    function load() {
      note.textContent = "Reading the vault…";
      G.read("/api/vault/tree").then(function (r) {
        if (r.status !== 200) { note.textContent = "The vault could not be read: " + ((r.data || {}).error || ("HTTP " + r.status)); return; }
        tree.data = r.data;
        rows();
        showHere();
      }).catch(function () { note.textContent = "The page could not reach its server."; });
    }
    list.addEventListener("click", function (ev) {
      var li = ev.target && ev.target.closest ? ev.target.closest("li") : null, i = lis.indexOf(li), e = shown[i];
      if (!e) { return; }
      if (e.t !== "d") { tree.sel = e.path; openNote(e.path, e.name); return; }
      if (String(tree.q || "").trim()) { focusRow(i); return; }  // under a filter every folder is open
      fold(e.path, !tree.openDirs[e.path]);
    });
    list.addEventListener("keydown", function (ev) {
      if (ev.altKey || ev.ctrlKey || ev.metaKey) { return; }
      var i = lis.indexOf(ev.target), r = i < 0 ? null : GTWB.treeStep(shown, i, ev.key, tree.openDirs, tree.q);
      if (!r) { return; }
      ev.preventDefault();
      if (typeof r.at === "number") { focusRow(r.at); }
      else if (r.expand) { fold(r.expand, true); }
      else if (r.collapse) { fold(r.collapse, false); }
      else if (r.open) { tree.sel = r.open; openNote(r.open, shown[i].name); }
    });
    // the hovered folder's guide: the rows under it get --hd (its level) and .ghl; the last marked rows are cleared
    var lit = [], litKey = null;
    list.addEventListener("pointerover", function (ev) {
      var li = ev.target && ev.target.closest ? ev.target.closest("li") : null;
      if (!li || !list.contains(li)) { return; }
      var p = li.gtPath || "", folder = li.gtDir ? p : p.split("/").slice(0, -1).join("/");
      if (folder === litKey) { return; }
      lit.forEach(function (x) { x.classList.remove("ghl"); x.style.removeProperty("--hd"); });
      lit = [];
      litKey = folder;
      if (!folder) { return; }
      var fd = folder.split("/").length - 1, pre = folder + "/";
      Array.prototype.forEach.call(list.children, function (x) {
        if (x.gtDepth > fd && typeof x.gtPath === "string" && x.gtPath.indexOf(pre) === 0) {
          x.style.setProperty("--hd", String(fd));
          x.classList.add("ghl");
          lit.push(x);
        }
      });
    });
    list.addEventListener("pointerleave", function () {
      lit.forEach(function (x) { x.classList.remove("ghl"); x.style.removeProperty("--hd"); });
      lit = [];
      litKey = null;
    });
    q.addEventListener("input", function () { tree.q = q.value; rows(); });
    q.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && q.value) { ev.preventDefault(); ev.stopPropagation(); q.value = ""; tree.q = ""; rows(); showHere(); }
      else if (ev.key === "ArrowDown" && lis.length) { ev.preventDefault(); focusRow(0); }
    });
    all.addEventListener("click", function () {
      (tree.data ? tree.data.entries : []).forEach(function (e) { if (e.t === "d") { tree.openDirs[e.path] = true; } });
      saveTree();
      rows();
    });
    none.addEventListener("click", function () { tree.openDirs = {}; saveTree(); rows(); });
    again.addEventListener("click", load);
    tree.repaint = function () { rows(); showHere(); };
    if (tree.data) { rows(); showHere(); } else { load(); }
  });
  (function () {
    var sash = $("wb-sash"), drag = false, grab = 0;
    sash.addEventListener("keydown", function (ev) {
      var b = bounds(), h = panel.h;
      if (ev.key === "ArrowUp") { h += STEP; }
      else if (ev.key === "ArrowDown") { h -= STEP; }
      else if (ev.key === "PageUp") { h += BIG; }
      else if (ev.key === "PageDown") { h -= BIG; }
      else if (ev.key === "Home") { h = b.max; }
      else if (ev.key === "End") { h = b.min; }
      else { return; }
      ev.preventDefault();
      sizePanel(h);
      save();
    });
    sash.addEventListener("pointerdown", function (ev) {
      drag = true;
      grab = panel.h - ($("wb-work").getBoundingClientRect().bottom - ev.clientY);   // where on the bar it was held
      sash.setPointerCapture(ev.pointerId);
      document.body.classList.add("wb-drag");
      ev.preventDefault();
    });
    sash.addEventListener("pointermove", function (ev) {
      if (!drag) { return; }
      sizePanel($("wb-work").getBoundingClientRect().bottom - ev.clientY + grab);
    });
    function stop(ev) {
      if (!drag) { return; }
      drag = false;
      try { sash.releasePointerCapture(ev.pointerId); } catch (e) { /* already released */ }
      document.body.classList.remove("wb-drag");
      save();
    }
    sash.addEventListener("pointerup", stop);
    sash.addEventListener("pointercancel", stop);
    sash.addEventListener("lostpointercapture", stop);
    dragStops.push(stop);
    window.addEventListener("resize", function () { if (panel.open) { sizePanel(panel.h); } });
  })();
