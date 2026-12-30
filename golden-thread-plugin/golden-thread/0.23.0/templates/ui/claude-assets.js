// Included into claude.html's script at its include marker by gt_ui.render_page (so it runs in the page's own
// scope: log, el, clear, G, input, sayStatus, paintChips, onGate, images). The page rules (template_problems) apply
// to this file as to the page.
  // --- pasted images and asset links (gt_ui_assets.py) ---------------------------------------------------------
  // A pasted or dropped image is uploaded (the server checks its first bytes), shown as a chip with a thumbnail,
  // and sent with the message as a real image. A file named in the transcript becomes a link that opens in a new
  // window; hovering or focusing it shows a preview. The server decides what may be linked; this only asks.
  // A command the page shows to copy names gt's scripts as "<gt scripts>"; pasted into a shell that is a redirect and
  // fails ("no such file or directory: gt"). The server puts the real folder here (render_page), and every command
  // shown by copyRow gets it: python3 "/real/folder"/gt_settings.py ...
  // (in quotes, so a server older than this page, which does not fill the placeholder in, still gets a valid script)
  var GT_SCRIPTS = "{{SCRIPTS_JSON}}";
  function realCmd(c) { return GT_SCRIPTS && GT_SCRIPTS.charAt(0) === "/" || /^[A-Za-z]:/.test(GT_SCRIPTS) ? String(c).split("<gt scripts>").join('"' + GT_SCRIPTS + '"') : String(c); }
  // /rename NAME renames this console's tab (the workbench owns the tab and keeps the name); /rename alone puts the
  // default name back. Handled here, before the line is sent: it is a console command, not a message to Claude.
  input.addEventListener("keydown", function (ev) {
    if (ev.key !== "Enter" || ev.shiftKey || ev.isComposing) { return; }
    var m = /^\/rename(?:\s+(.*))?$/.exec(input.value.trim());
    if (!m) { return; }
    ev.preventDefault();
    ev.stopImmediatePropagation();
    var name = (m[1] || "").replace(/\s+/g, " ").trim().slice(0, 40);
    input.value = "";
    grow();
    if (G.up) { G.up({ gt: "rename", q: name }); }
    if (G.up) { G.up({ gt: "label", q: name }); }
    sayStatus(name ? "Renamed to " + name : "Name reset");
  }, true);
  // A plain click anywhere in the console puts the cursor in the prompt; a drag (or a double-click) that selected text leaves
  // the selection alone, and a click on a link, button or field does what it always did.
  function clickFocus(ev) {
    if (ev.button !== 0 || ev.defaultPrevented) { return; }
    var sel = window.getSelection && window.getSelection();
    if (sel && String(sel).length) { return; }
    if (ev.target && ev.target.closest && ev.target.closest("a, button, input, textarea, select, summary, label, [role=button], [contenteditable], [role=dialog], [role=alertdialog], [role=tooltip], [role=listbox], [hidden]")) { return; }
    input.focus({ preventScroll: true });
  }
  document.addEventListener("click", clickFocus);                       // anywhere in the console page: transcript, side pane, strip, blank space
  var IMG_MAX = 5, IMG_BYTES = 5 * 1024 * 1024;
  // what submit, toSession and sendToSession ask of the image state (kept here so claude.html stays small)
  function noteImages(full) {
    if (!images.length) { return full; }
    if (!full.trim()) { full = images.length > 1 ? "Please look at the attached images." : "Please look at the attached image."; }
    imageFor[full] = images.map(function (i) { return i.id; });
    return full;
  }
  function attachBody(text) {                       // an attached terminal: the server turns the ids into file paths
    var body = { id: att.id, text: text };
    if (imageFor[text] && imageFor[text].length) { body.images = imageFor[text]; }
    return body;
  }
  var attQueue = [];                    // lines sent to an attached terminal that its transcript has not shown yet
  var attCmdQueue = [];                 // commands sent to the attached terminal that its transcript has not shown yet
  function attSent(text) {
    imagesSent({ images: imageFor[text] }, text);
    var to = att.id, row;
    if (/^\s*\//.test(text)) {           // a command waits too: the terminal shows it when it runs it
      row = say([el("span", "cl-echo", "> " + GTCON.mask(text, sess.shapes)),
        el("div", "cl-dim", "Waiting: sent to " + att.name + "; the command runs when its terminal takes it.")]);
      row.pinTo = function () { return att.on && att.id === to; };
      attCmdQueue.push(row);
      paintOut(true);
      return;
    }
    row = say([el("span", "cl-echo", "> " + GTCON.mask(text, sess.shapes)),
      el("div", "cl-dim", "Waiting: sent to " + att.name + ", it has not taken it yet.")]);
    row.pinTo = function () { return att.on && att.id === to; };   // another session attached: back to time order
    attQueue.push(row);
    paintOut(true);
  }
  function pinLast(want) {              // a waiting line sits last, by the input box, however much arrives after it
    want.slice().forEach(function (n) { if (n.pinTo && n.pinTo()) { want.push(want.splice(want.indexOf(n), 1)[0]); } });
  }
  function footStats() { return att.on ? { context_pct: att.ctx, context_tokens: att.tokens, context_points: att.points } : sess.id && sess.stats ? sess.stats : null; }
  function paintBg(bg) {               // one line per background process, stacked below the prompt
    var box = document.getElementById("cl-bg"), r = GTCON.bgLines(bg, Date.now());
    if (!box) { return; }
    box.textContent = "";
    r.lines.forEach(function (l) {
      var row = document.createElement("div"), dot = document.createElement("span"), nm = document.createElement("span");
      row.className = "cl-bg-line";
      dot.className = "cl-bg-dot"; dot.textContent = "●";
      nm.className = "cl-bg-name"; nm.textContent = l.name; nm.title = l.title;
      row.appendChild(dot); row.appendChild(nm);
      if (l.badge) { var bd = document.createElement("span"); bd.className = "cl-bg-badge"; bd.textContent = l.badge; row.appendChild(bd); }
      var tm = document.createElement("span"); tm.className = "cl-bg-time"; tm.textContent = l.time; row.appendChild(tm);
      // a line with a job badge opens that job on the Active page (the workbench activates the tab and names the job)
      var jm = l.badge ? /\(([A-Z0-9]+(?:-[A-Z0-9]+)+)\)\s*$/.exec(String(l.title || "")) : null;
      if (jm) {
        var job = jm[1].toLowerCase();
        var openJob = function () {     // the target is looked up at click time: GTUI may arrive after the paint
          var to = window.GTUI || G;
          if (to && to.up) { to.up({ gt: "open", page: "active", job: job }); } else { location.href = G.link("active"); }
        };
        row.className = "cl-bg-line cl-bg-job";
        row.setAttribute("role", "button");
        row.tabIndex = 0;
        row.style.cursor = "pointer";
        row.addEventListener("click", openJob);
        row.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openJob(); }
        });
      }
      box.appendChild(row);
    });
    if (r.more > 0) { var mr = document.createElement("div"); mr.className = "cl-bg-line"; mr.textContent = "+" + r.more + " more"; box.appendChild(mr); }
    box.hidden = !r.lines.length;
  }
  function attActivity() {             // the working line for an attached terminal, from its registry state
    if (!att.on) { paintBg([]); return false; }
    var bg = att.bg || [], busy = att.state === "busy" || (att.state === "shell" && !bg.length);
    att.since = busy ? att.since || Date.now() : 0;
    actBox.hidden = !busy;
    actOpen.hidden = true;
    actBox.classList.remove("still");
    var words = busy ? ["Working in its terminal… (" + GTCON.secsWords(Math.round((Date.now() - att.since) / 1000)) + ")"] : [];
    actText.textContent = words.join(" · ");
    paintBg(bg);
    return true;
  }
  function dropGone() {                 // the "ended" line goes: the session is back, or this console left it
    var line = att && att.gone;
    if (!line) { return; }
    att.gone = null;
    if (line.parentNode) { line.parentNode.removeChild(line); }
    local = local.filter(function (x) { return x.node !== line; });
  }
  function attGone(ended) {             // no terminal holds the followed session (/exit, a closed window, a crash)
    if (!ended) {
      if (att.gone) { dropGone(); sayStatus(att.name + " is back: following it again."); refreshAttachRow(); }
      return;
    }
    att.state = "ended";
    if (att.gone) { return; }
    var to = att.id, go = el("button", "primary", "New session");
    go.type = "button";
    go.addEventListener("click", function () {
      detach();
      if (!sessionLive() && !sess.starting) { startSession(""); }
      input.focus();
    });
    newSessBtns.push(go);
    paintCap();
    att.gone = say([el("span", null, att.name + " ended in its terminal."),
      el("div", "cl-dim", "New session starts one inside this console. To get this one back, run in a terminal: claude --resume " + to), go]);
    att.gone.pinTo = function () { return att.on && att.id === to; };
    paintOut(true);
  }
  function attWords() {                 // the strip's first chip: attaching starts no console session of its own
    if (att.gone) { return "ended in its terminal"; }
    return "attached";                  // context shows once, as the bar in its own slot
  }
  function attArrived(d) {              // a follow reply: the context figure, and console lines now in the transcript
    if ("earlier" in d) { att.earlier = d.earlier; paintEarlier(); }
    if (att.ctx !== d.context_pct || att.tokens !== d.context_tokens || String(att.points) !== String(d.context_points)) {
      att.ctx = d.context_pct; att.tokens = d.context_tokens; att.points = d.context_points; paintFooter();
    }
    if (d.bind && d.bind !== att.bind) { att.bind = d.bind; refreshAttachRow(); }
    att.bg = d.ended === true ? [] : d.background || [];
    attGone(d.ended === true);
    paintActivity();
    paintStatus();
    if (d.moved_to && !att.moving) { reattach(d.moved_to, d.pickup); }
    (d.events || []).forEach(function (e) {
      if (e.kind === "user" && (e.data || {}).command === true && attCmdQueue.length) {
        var cmd = attCmdQueue.shift();
        if (cmd.parentNode) { cmd.parentNode.removeChild(cmd); }
        local = local.filter(function (x) { return x.node !== cmd; });
        return;
      }
      var line = e.kind === "user" && (e.data || {}).console_marker && attQueue.shift();
      if (!line) { return; }
      if (line.parentNode) { line.parentNode.removeChild(line); }
      local = local.filter(function (x) { return x.node !== line; });
    });
  }
  // "Load earlier" (owner, 2026-12-04): attaching shows the last 200 entries; this reads the 200 before the earliest shown
  function attWithEarlier(store, older) {       // the older rows and the shown ones, in seq order
    var next = GTCON.Store();
    GTCON.merge(next, (older || []).concat(store.list));
    return next;
  }
  function paintEarlier() {
    var b = $("cl-att-earlier");
    if (!b) {
      b = el("button", null, "Load earlier");
      b.type = "button";
      b.id = "cl-att-earlier";
      b.title = "Show the 200 entries before the earliest one shown here";
      b.addEventListener("click", attEarlier);
      $("cl-att-detach").parentNode.insertBefore(b, $("cl-att-detach"));
    }
    b.hidden = !(att.on && typeof att.earlier === "number");
    b.disabled = !!att.loadingEarlier;
  }
  function attEarlier() {
    if (!att.on || att.loadingEarlier || typeof att.earlier !== "number") { return; }
    var gen = att.gen;
    att.loadingEarlier = true;
    paintEarlier();
    G.read("/api/attach/follow?id=" + encodeURIComponent(att.id) + "&before=" + att.earlier).then(function (r) {
      if (gen !== att.gen) { return; }
      att.loadingEarlier = false;
      var d = r.data || {};
      if (r.status === 423) { paintEarlier(); onGate(d.gate); return; }
      if (r.status !== 200) { paintEarlier(); sayStatus("Earlier output could not be read: " + (d.error || r.status)); return; }
      att.store = attWithEarlier(att.store, GTCON.attachEvents(d.events));
      att.earlier = typeof d.earlier === "number" ? d.earlier : null;
      paintEarlier();
      paintOut(false);
      scroller.scrollTop = 0;
    }).catch(function () { if (gen === att.gen) { att.loadingEarlier = false; paintEarlier(); sayStatus("Earlier output could not be read: the page could not reach its server."); } });
  }
  // the terminal was cleared (same process, new session id): follow the new session from its start, so sending works
  // again, and put the handoff's pickup line in the prompt box, above any draft. It is never sent by the page.
  // what was on screen before a /clear stays above the new session's lines
  function keepAbove(kept) {
    local = kept.map(function (node) { return { at: 0, n: ++localSeq, node: node }; })
      .concat(local.filter(function (x) { return kept.indexOf(x.node) < 0; })).slice(-LOG_MAX);
    paintOut(true);
  }
  // The handoff's pickup line goes in the prompt box. A draft already typed is kept whole, below the line (P1: the line
  // was dropped whenever the box held text).
  function putPickup(pickup) {
    if (typeof pickup !== "string" || !pickup) { return; }
    var draft = input.value;
    if (!draft.trim()) { input.value = pickup; }
    else if (draft.split("\n")[0] === pickup) { return; }
    else { input.value = pickup + "\n" + draft; }
    grow();
  }
  function reattach(id, pickup) {
    att.moving = true;
    var gen = att.gen;
    function again() { if (gen === att.gen) { att.moving = false; } }
    G.read("/api/attach/sessions").then(function (r) {
      if (!att.on || gen !== att.gen) { return; }
      var row = r.status === 200 && GTCON.attachRows(r.data.sessions).filter(function (x) { return x.id === id; })[0];
      if (!row) { again(); return; }
      attQueue.length = 0;
      attCmdQueue.forEach(function (row) {   // a /clear moves the terminal to a new session: the command ran
        if (row.parentNode) { row.parentNode.removeChild(row); }
        local = local.filter(function (x) { return x.node !== row; });
      });
      attCmdQueue.length = 0;
      var kept = [].slice.call(log.childNodes);
      attachTo(row);
      keepAbove(kept);
      att.gen += 1;                                 // drops the read attachTo started at the transcript's end
      att.busy = false;
      att.offset = 0;
      attPoll();
      say([el("span", "cl-dim", row.name + " was cleared in its terminal: attached to its new session.")]);
      putPickup(pickup);
    }).catch(again);
  }
  function imageBody(text) {
    var body = { session_id: sess.id, text: text };
    if (imageFor[text] && imageFor[text].length) { body.images = imageFor[text]; }
    return body;
  }
  function imagesSent(body, text) {   // only what went leaves the line: a picture pasted since stays
    if (body.images) { delete imageFor[text]; images = images.filter(function (i) { return body.images.indexOf(i.id) < 0; }); paintChips(); }
  }
  function pastedThumb(path) {         // the server decides whether the file may be shown; hover shows it larger
    var chip = el("span", "cl-imgchip", "[Image]");
    chip.title = path;
    G.send("/api/asset/resolve", { tokens: [path] }).then(function (r) {
      var it = r.status === 200 && ((r.data || {}).items || {})[path];
      if (!it || !it.href) { chip.textContent = "[Image: not available]"; return; }
      var im = el("img", "cl-thumb");
      im.src = it.href;
      im.alt = "pasted image";
      im.tabIndex = 0;
      im.title = "Open the picture full size";
      im.addEventListener("click", function (ev) { ev.stopPropagation(); openPicture(it.href, im); });
      im.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); ev.stopPropagation(); openPicture(it.href, im); }
      });
      chip.textContent = "";
      chip.appendChild(im);
    }).catch(function () {});
    return chip;
  }
  // the picture over the page at full size; a click, Close or Escape takes it away (the source is this server's /asset/)
  function openPicture(src, back) {
    ipHide();
    var box = el("div", "cl-imgview"), im = el("img"), close = el("button", null, "Close");
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-modal", "true");
    box.setAttribute("aria-label", "Attached picture");
    im.src = src;
    im.alt = "attached picture, full size";
    close.type = "button";
    function shut() { if (box.parentNode) { box.parentNode.removeChild(box); } if (back && back.focus) { back.focus(); } }
    box.addEventListener("click", function (ev) { ev.stopPropagation(); shut(); });
    box.addEventListener("keydown", function (ev) { if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); shut(); } });
    box.appendChild(im);
    box.appendChild(close);
    popRoot.appendChild(box);
    close.focus();
  }
  // ten highlight word lists, each with its colour. A box shows the list in use; a built-in list is kept as "", so it
  // can improve later, and "" for a colour means the standard one.
  var STD_COLOURS = { bad: "--c-bad", warn: "--c-warn", good: "--c-ok", "4": "#a371f7", "5": "#2fb8c4", "6": "#db61a2",
                      "7": "#e3934b", "8": "#6c9eff", "9": "#8fbc5a", "10": "#b08968" };
  function listVar(id) { return "--c-h" + id; }
  GTCON.LIST_IDS.forEach(function (id, n) {
    var lab = el("label", null, "List " + (n + 1)), cell = el("span", "cl-inline"), box = el("textarea"), pick = el("input");
    lab.htmlFor = box.id = "cl-p-words_" + id;
    box.rows = 2;
    box.maxLength = 600;
    pick.type = "color";
    pick.id = "cl-p-color_" + id;
    pick.setAttribute("aria-label", "Colour of list " + (n + 1));
    cell.appendChild(box);
    cell.appendChild(pick);
    $("cl-p-lists").appendChild(lab);
    $("cl-p-lists").appendChild(cell);
    box.addEventListener("change", function () {
      var v = box.value.replace(/\u2019/g, "'").replace(/\s+/g, " ").trim(), std = HOT_WORDS[id] || "";
      setPref("words_" + id, v === std ? "" : v);
      box.value = prefs["words_" + id] || std;
      if (v && v !== std && prefs["words_" + id] !== v) { sayStatus("Not kept: use only letters, digits, spaces, apostrophes, hyphens and commas."); }
    });
    pick.addEventListener("input", function () { setPref("color_" + id, pick.value); });
  });
  function paintWordBoxes() {
    GTCON.LIST_IDS.forEach(function (id) {
      var box = $("cl-p-words_" + id);
      if (box !== document.activeElement) { box.value = prefs["words_" + id] || HOT_WORDS[id] || ""; }
    });
  }
  function applyWordColors() {
    GTCON.LIST_IDS.forEach(function (id) {
      var own = prefs["color_" + id], std = STD_COLOURS[id];
      if (own) { body.style.setProperty(listVar(id), own); } else { body.style.removeProperty(listVar(id)); }
      var now = own || (std.charAt(0) === "#" ? std : getComputedStyle(body).getPropertyValue(std).trim());
      if (/^#[0-9a-f]{6}$/i.test(now)) { $("cl-p-color_" + id).value = now.toLowerCase(); }
    });
  }
  function paintImageChips() {
    images.forEach(function (im, i) {
      var chip = el("span", "cl-chip cl-imgchip");
      var thumb = el("img", "cl-thumb");
      thumb.src = im.href;
      thumb.alt = "";
      chip.appendChild(thumb);
      chip.appendChild(el("span", null, "[Image #" + (i + 1) + "]"));
      var x = el("button", null, "×");
      x.type = "button";
      x.setAttribute("aria-label", "Remove image " + (i + 1));
      x.addEventListener("click", function () { images.splice(i, 1); paintChips(); input.focus(); });
      chip.appendChild(x);
      chipBox.appendChild(chip);
    });
  }
  function takeImages(ev, data) {
    var files = data && data.files ? Array.prototype.slice.call(data.files).filter(function (f) {
      return /^image\/(png|jpeg|gif|webp)$/.test(f.type);
    }) : [];
    if (!files.length) { return false; }
    ev.preventDefault();
    files.forEach(attachImage);
    return true;
  }
  function attachImage(file) {
    if (!att.on && !sessOn()) {                     // with no session yet, the first message starts one and takes it
      sayStatus("Not attached: console sessions are off (ui_session_mode)."); return;
    }
    if (images.length >= IMG_MAX) { sayStatus("At most " + IMG_MAX + " images go with one message."); return; }
    if (file.size > IMG_BYTES) { sayStatus("That image is over 5 MB; shrink it and paste it again."); return; }
    sayStatus("Attaching the image…");
    var fr = new FileReader();
    fr.onerror = function () { sayStatus("The image could not be read."); };
    fr.onload = function () {
      var bytes = new Uint8Array(fr.result), bin = "", i;
      for (i = 0; i < bytes.length; i += 8192) { bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192)); }
      var b64 = btoa(bin);
      G.send("/api/asset/upload", { data: b64 }).then(function (r) {
        var d = r.data || {};
        if (r.status === 423) { onGate(d.gate); return; }
        if (r.status !== 200 || !d.id) { sayStatus("Not attached: " + (d.error || ("HTTP " + r.status))); return; }
        if (images.length < IMG_MAX) { images.push({ id: d.id, name: d.name, href: d.href }); }
        paintChips();
        sayStatus("");
        input.focus();
      }).catch(function (e) { sayStatus("Not attached: " + e.message); });
    };
    fr.readAsArrayBuffer(file);
  }

  var ASSET_RE = new RegExp("(https?:\\/\\/[^\\s<>\"')\\]]+)|((?:~\\/|\\/)?[\\w.@+%-]+(?:\\/[\\w.@+%-]+)*\\.(?:png|jpe?g|gif|webp|svg|pdf|md|txt|log|jsonl?|csv|tsv|ya?ml|toml|ini|cfg|py|js|ts|tsx|sh|zsh|html?|css|xml|sql|swift|go|rs|c|h|java|rb|cmd|bat|ps1|diff|patch)(?::\\d+(?::\\d+)?)?)(?![\\w\\/-])", "g");
  var assetCache = {}, assetBusy = false, assetTimer = 0, ASSET_NODES = 3000, ASSET_TEXT_MAX = 20000;
  function assetSkip(n) {
    for (var p = n.parentNode; p && p !== log; p = p.parentNode) {
      if (p.nodeType === 1 && /^(A|BUTTON|TEXTAREA|INPUT|SCRIPT|STYLE)$/.test(p.tagName)) { return true; }
    }
    return false;
  }
  function assetTextNodes() {
    var out = [], w = document.createTreeWalker(log, NodeFilter.SHOW_TEXT, null), n;
    while ((n = w.nextNode()) && out.length < ASSET_NODES) {
      if (n.nodeValue && n.nodeValue.length <= ASSET_TEXT_MAX && n.nodeValue.length > 3 && !assetSkip(n)) { out.push(n); }
    }
    return out;
  }
  function assetTokens(text) {
    var out = [], m;
    ASSET_RE.lastIndex = 0;
    while ((m = ASSET_RE.exec(text))) { if (m[2]) { out.push(m[2]); } }
    return out;
  }
  function linkAssets() {
    assetTimer = 0;
    if (assetBusy || !log) { return; }
    var nodes = assetTextNodes(), want = [];
    nodes.forEach(function (n) {
      assetTokens(n.nodeValue).forEach(function (t) { if (!(t in assetCache) && want.indexOf(t) < 0) { want.push(t); } });
    });
    if (!want.length) { applyLinks(nodes); return; }
    var batch = want.slice(0, 40);
    batch.forEach(function (t) { assetCache[t] = null; });             // asked once; a miss is remembered
    assetBusy = true;
    G.send("/api/asset/resolve", sess.project ? { tokens: batch, project: sess.project } : { tokens: batch }).then(function (r) {
      assetBusy = false;
      var items = (r.status === 200 && r.data && r.data.items) || {};
      Object.keys(items).forEach(function (t) { assetCache[t] = items[t]; });
      applyLinks(assetTextNodes());
      if (want.length > batch.length) { scheduleLinks(); }
    }).catch(function () { assetBusy = false; });
  }
  function applyLinks(nodes) {
    assetBusy = true;
    try {
      nodes.forEach(function (n) {
        var text = n.nodeValue, last = 0, frag = null, m;
        ASSET_RE.lastIndex = 0;
        while ((m = ASSET_RE.exec(text))) {
          var tok = m[0], it = m[2] ? assetCache[m[2]] : null, href = "";
          if (m[1]) { href = m[1]; } else if (it && it.href) { href = it.href; } else { continue; }
          if (!frag) { frag = document.createDocumentFragment(); }
          if (m.index > last) { frag.appendChild(document.createTextNode(text.slice(last, m.index))); }
          var a = el("a", "cl-asset", tok);
          a.href = href;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          if (it) { a.dataset.assetId = it.id; a.title = it.rel || it.name; } else { a.title = "Opens in a new window"; }
          frag.appendChild(a);
          last = m.index + tok.length;
        }
        if (frag) {
          if (last < text.length) { frag.appendChild(document.createTextNode(text.slice(last))); }
          n.parentNode.replaceChild(frag, n);
        }
      });
    } finally { assetBusy = false; }
  }
  function scheduleLinks() { if (!assetTimer) { assetTimer = setTimeout(linkAssets, 250); } }
  if (typeof MutationObserver === "function" && log) {
    new MutationObserver(function () { if (!assetBusy) { scheduleLinks(); } }).observe(log, { childList: true, subtree: true, characterData: true });
  }

  // the preview: one popover, shown after a short hover or on focus, hidden when the pointer leaves
  var pop = el("div", "cl-asset-pop");
  pop.hidden = true;
  pop.setAttribute("role", "tooltip");
  // inside #claude-body, where the --c-* colours are defined; on document.body the background is see-through
  var popRoot = document.getElementById("claude-body") || document.body;
  popRoot.appendChild(pop);
  var popTimer = 0, popFor = null, popSeq = 0;
  function popHide() { clearTimeout(popTimer); popFor = null; pop.hidden = true; clear(pop); }
  function popPlace(a) {
    var r = a.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight;
    var x = Math.max(8, Math.min(window.innerWidth - w - 8, r.left));
    var y = r.bottom + 6 + h > window.innerHeight - 8 ? Math.max(8, r.top - h - 6) : r.bottom + 6;
    pop.style.left = x + "px";
    pop.style.top = y + "px";
  }
  function sizeWords(n) { return n < 1024 ? n + " B" : n < 1048576 ? Math.round(n / 1024) + " KB" : (n / 1048576).toFixed(1) + " MB"; }
  function popShow(a) {
    var id = a.dataset.assetId;
    if (!id) { return; }
    popFor = a;
    var seq = ++popSeq;
    G.read("/api/asset/preview?id=" + encodeURIComponent(id)).then(function (r) {
      if (seq !== popSeq || popFor !== a || r.status !== 200 || !r.data) { return; }
      var d = r.data;
      clear(pop);
      pop.appendChild(el("div", "cl-asset-head", d.name + " · " + sizeWords(d.size || 0)));
      if (d.kind === "image") {
        var im = el("img", "cl-asset-img");
        im.alt = d.name;
        im.src = d.href;
        im.addEventListener("load", function () { popPlace(a); });
        pop.appendChild(im);
      } else if (d.kind === "text") {
        pop.appendChild(el("pre", "cl-asset-text", (d.text || "") + (d.truncated ? "\n…" : "")));
      } else {
        pop.appendChild(el("div", "cl-dim", "A PDF: click to open it in a new window."));
      }
      pop.hidden = false;
      popPlace(a);
    }).catch(function () {});
  }
  function overAsset(ev) { return ev.target && ev.target.closest ? ev.target.closest("a.cl-asset[data-asset-id]") : null; }
  log.addEventListener("mouseover", function (ev) {
    var a = overAsset(ev);
    if (!a || a === popFor) { return; }
    clearTimeout(popTimer);
    popTimer = setTimeout(function () { popShow(a); }, 250);
  });
  log.addEventListener("mouseout", function (ev) {
    var a = overAsset(ev);
    if (!a) { return; }
    clearTimeout(popTimer);
    popTimer = setTimeout(popHide, 120);
  });
  log.addEventListener("focusin", function (ev) { var a = overAsset(ev); if (a) { popShow(a); } });
  log.addEventListener("focusout", popHide);
  pop.addEventListener("mouseenter", function () { clearTimeout(popTimer); });
  pop.addEventListener("mouseleave", popHide);
  document.addEventListener("keydown", function (ev) { if (ev.key === "Escape" && !pop.hidden) { popHide(); } }, true);
  log.addEventListener("scroll", popHide, true);

  // image hover (v1): a pasted image's chip thumbnail is 1.6rem tall; hovering it, or focusing the chip's remove button,
  // shows the same image larger. Nothing new is fetched from anywhere else: the larger picture is the thumbnail's own
  // /asset/<id> address on this server (the page's img-src 'self' already allows it), asked for only when the preview
  // opens. A source that is not a plain /asset/ path is ignored. Escape, leaving, scrolling and repainting hide it.
  var ipop = el("div", "cl-img-pop");
  ipop.hidden = true;
  ipop.setAttribute("role", "tooltip");
  popRoot.appendChild(ipop);
  var ipTimer = 0, ipFor = null;
  function ipHide() { clearTimeout(ipTimer); ipFor = null; ipop.hidden = true; clear(ipop); }
  function ipSrc(t) {
    var s = t && t.getAttribute ? t.getAttribute("src") : "";
    return /^\/asset\/[A-Za-z0-9_-]+(\?[A-Za-z0-9=&_-]*)?$/.test(s || "") ? s : "";
  }
  function ipPlace(t) {
    var r = t.getBoundingClientRect(), w = ipop.offsetWidth, h = ipop.offsetHeight;
    var x = Math.max(8, Math.min(window.innerWidth - w - 8, r.left));
    var y = r.top - h - 6 >= 8 ? r.top - h - 6 : Math.min(window.innerHeight - h - 8, r.bottom + 6);
    ipop.style.left = x + "px";
    ipop.style.top = Math.max(8, y) + "px";
  }
  function ipShow(t) {
    var src = ipSrc(t);
    if (!src) { return; }
    if (ipFor === t && !ipop.hidden) { return; }
    clear(ipop);
    ipFor = t;
    var im = el("img", "cl-img-pop-img");
    im.alt = "";
    im.addEventListener("load", function () { if (ipFor === t) { ipPlace(t); } });
    im.addEventListener("error", function () { if (ipFor === t) { ipHide(); } });
    im.src = src;
    ipop.appendChild(im);
    ipop.hidden = false;
    ipPlace(t);
  }
  function ipThumb(ev) {
    var n = ev.target && ev.target.closest ? ev.target.closest("img.cl-thumb, .cl-imgchip") : null;
    return n ? (n.matches("img.cl-thumb") ? n : n.querySelector("img.cl-thumb")) : null;
  }
  document.addEventListener("mouseover", function (ev) {
    var t = ipThumb(ev);
    if (!t) { return; }
    clearTimeout(ipTimer);
    if (t === ipFor) { return; }
    ipTimer = setTimeout(function () { ipShow(t); }, 250);
  });
  document.addEventListener("mouseout", function (ev) {
    if (!ipThumb(ev)) { return; }
    clearTimeout(ipTimer);
    ipTimer = setTimeout(ipHide, 120);
  });
  document.addEventListener("focusin", function (ev) { var t = ipThumb(ev); if (t) { ipShow(t); } else if (!ipop.hidden) { ipHide(); } });
  document.addEventListener("focusout", ipHide);
  document.addEventListener("keydown", function (ev) { if (ev.key === "Escape" && !ipop.hidden) { ipHide(); } }, true);
  document.addEventListener("scroll", ipHide, true);
  window.addEventListener("resize", ipHide);
  new MutationObserver(function () { if (ipFor && !document.body.contains(ipFor)) { ipHide(); } })
    .observe(chipBox, { childList: true, subtree: true });

  // Phone: let the phone allow protected requests (owner, 2026-11-19): the Run-in-a-terminal box for the setting; the risk
  // sentence is typed in that terminal (gt_risk_ack), never here
  $("cl-phone-prot").addEventListener("click", function () {
    var cbox = $("cl-phone-cmd");
    clear(cbox); cbox.hidden = false; cbox.dataset.kind = "protected";
    cbox.appendChild(el("p", "cl-dim", "Anyone holding your unlocked paired phone could then approve requests that touch credentials and settings. You accept that by typing a sentence in a terminal you open yourself: copy this command into it."));
    cbox.appendChild(copyRow("python3 <gt scripts>/gt_settings.py set phone_protected on", cbox, "Console: let the phone allow protected requests"));
  });
  // /continue: the newest handoff file the expiry guard left, as the line a person would type; it only fills (Enter sends)
  function continueFromHandoff(arg) {
    G.read("/api/session/handoffs").then(function (r) {
      var rows = (r.data || {}).handoffs || [], n = parseInt(arg, 10) >= 1 ? parseInt(arg, 10) : 1;
      if (r.status !== 200 || !rows.length) { sayStatus("No handoff file found.", true); return; }
      var h = rows[Math.min(n, rows.length) - 1];
      input.value = "Read the handoff at " + h.path + " and pick up where we left off.";
      input.focus();
      sayStatus("/continue put the handoff from " + h.when + " on the line (" + rows.length + " found). Press Enter to send it.", true);
    }).catch(function () { sayStatus("No handoff list: the page could not reach its server.", true); });
  }
  // --- the model dialog (ui_session_model = ask): each model with its list price; a Start link for a stopped local model ---
  // One list of every model a session can start on (owner, 2026-11-29): Claude (direct), the launcher's local models, then
  // the other providers (claude-provider.js pvAskRows). `pick` is a model name (Claude, or local:<alias>) or {p, m} for
  // another provider's model, which starts exactly as the "Other model" wizard's choice does.
  function priceWords(name) {
    var p = ((sess.models || {}).prices || {})[name];
    if (!p) { return ""; }
    function usd(n) { return "$" + (n < 1 ? n.toFixed(2) : String(Math.round(n * 100) / 100)); }
    return usd(p.in) + " in / " + usd(p.out) + (p.out_estimated ? " (est.)" : "") + " out per million tokens";
  }
  function askModel(text, opt) {
    clear(preview);
    preview.hidden = false;
    preview.appendChild(el("h3", null, "Which model for this session?"));
    var m = sess.models || { claude: ["haiku", "sonnet", "opus", "fable"], local: [], prices: {} }, pick = null, goBtn;
    // a model that is offered per session only (m.no_default) and another provider's model cannot be the saved default
    function canDefault() { return typeof pick === "string" && (m.no_default || []).indexOf(pick) < 0; }
    var list = el("div"), rows = [];
    // Start link: the Run-in-a-terminal box for `llm start MODEL`; then watch the list and unlock the radio when loaded
    function watchLoaded(alias, r, say, tries) {
      if (tries <= 0 || !document.body.contains(list)) { return; }
      setTimeout(function () {
        G.read("/api/session/models").then(function (res) {
          var hit = res.status === 200 && ((res.data || {}).local || []).filter(function (x) { return x.alias === alias && x.running; })[0];
          if (hit) { r.disabled = false; say.textContent = "(loaded: pick it)"; sess.models = res.data; return; }
          watchLoaded(alias, r, say, tries - 1);
        }).catch(function () { watchLoaded(alias, r, say, tries - 1); });
      }, 3000);
    }
    function addRow(value, name, detail, ok, startAlias, canStop) {
      var lab = el("label", "cl-row-btns"), r = el("input");
      r.type = "radio"; r.name = "cl-ask-model"; r.value = value; r.disabled = !ok;
      r.addEventListener("change", function () { pick = value; goBtn.disabled = false; defBtn.disabled = !canDefault(); });
      lab.appendChild(r);
      lab.appendChild(el("span", null, " " + name + " "));
      var say = el("span", "cl-dim", detail);
      lab.appendChild(say);
      list.appendChild(lab); rows.push(r);
      if (startAlias) {
        var go = el("button", null, "Start"), host = el("div");
        go.type = "button";
        go.title = "Load " + startAlias + " on this Mac: opens the Run this in a terminal box (Touch ID)";
        go.addEventListener("click", function (ev) {
          ev.preventDefault();
          clear(host);
          host.hidden = false;
          host.appendChild(copyRow("llm start " + startAlias, host));
          say.textContent = "(starting: this can take a minute)";
          watchLoaded(startAlias, r, say, 100);
        });
        lab.appendChild(go);
        list.appendChild(host);
      }
      if (canStop) {
        var stop = el("button", null, "Stop"), shost = el("div");
        stop.type = "button";
        stop.title = "Unload the model on this Mac: opens the Run this in a terminal box (Touch ID)";
        stop.addEventListener("click", function (ev) {
          ev.preventDefault();
          clear(shost);
          shost.hidden = false;
          shost.appendChild(copyRow("llm stop", shost));
          say.textContent = "(stopping)";
        });
        lab.appendChild(stop);
        list.appendChild(shost);
      }
    }
    (m.claude || []).forEach(function (n) { addRow(n, n, priceWords(n) ? "list price " + priceWords(n) : "price not recorded", true); });
    var ram = m.ram, loadedGb = 0;
    (m.local || []).forEach(function (x) { if (x.running) { loadedGb = x.size_gb || 0; } });
    (m.local || []).forEach(function (x) {
      // memory note (owner, 2026-11-19): what a start needs against what this Mac has free once the loaded model is stopped
      var fit = "";
      if (!x.running && ram && typeof x.size_gb === "number" && x.size_gb > ram.free_gb + loadedGb) {
        fit = "; may not fit: needs about " + x.size_gb + " GB, about " + Math.round(ram.free_gb + loadedGb) + " GB available";
      }
      addRow("local:" + x.alias, "local · " + x.alias, "no cost, " + x.size_gb + " GB, runs on this Mac (" + (x.running ? "loaded" : "not loaded") + fit + ")", !!x.running, x.running ? "" : x.alias, x.running);
    });
    var others = el("div");
    list.appendChild(others);
    pvAskRows(others, function (pv) { pick = pv; goBtn.disabled = !pv; defBtn.disabled = true; });
    preview.appendChild(list);
    preview.appendChild(el("span", "cl-dim", "List prices, not your own spend. Output price is an estimate at five times input."));
    var btns = el("div", "cl-row-btns");
    goBtn = el("button", null, "Start on this model"); goBtn.type = "button"; goBtn.disabled = true;
    var defBtn = el("button", null, "Make it my default"); defBtn.type = "button"; defBtn.disabled = true;
    var cancel = el("button", null, "Cancel"); cancel.type = "button";
    goBtn.addEventListener("click", function () {
      if (!pick) { return; }
      if (pick.p) { GL.prov = PV.prov = { p: pick.p, m: pick.m }; sess.modelPick = ""; }      // another provider's model
      else { GL.prov = PV.prov = null; sess.modelPick = pick; }
      clear(preview); preview.hidden = true;
      startSession(text, Object.assign({}, opt, { modelChosen: true }));
    });
    defBtn.addEventListener("click", function () { if (canDefault()) { toggleMenu(true, "cl-m-session"); changeModelDefault(pick); } });
    cancel.addEventListener("click", function () { clear(preview); preview.hidden = true; });
    btns.appendChild(goBtn); btns.appendChild(defBtn); btns.appendChild(cancel);
    preview.appendChild(btns);
  }
