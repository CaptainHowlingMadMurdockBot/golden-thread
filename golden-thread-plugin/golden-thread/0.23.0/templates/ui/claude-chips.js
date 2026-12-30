  // --- paste chips, and the messages queued while a turn runs --------------------------------------------------
  function insertChip(text, prefix) {
    var r = pastes.add(text);
    if (!r.ok) { sayStatus(r.error); return r; }
    var a = input.selectionStart, b = input.selectionEnd, label = (prefix || "") + r.label;
    input.value = input.value.slice(0, a) + label + input.value.slice(b);
    input.setSelectionRange(a + label.length, a + label.length);
    paintChips();
    grow();
    return r;
  }
  function takeText(ev, data) {
    var text = data ? data.getData("text/plain") : "";
    if (!text || !GTCON.shouldCollapse(text)) { return; }   // a short paste goes in as typed
    ev.preventDefault();
    insertChip(text);
  }
  input.addEventListener("paste", function (ev) { if (!takeImages(ev, ev.clipboardData)) { takeText(ev, ev.clipboardData); } });
  input.addEventListener("drop", function (ev) { input.focus(); if (!takeImages(ev, ev.dataTransfer)) { takeText(ev, ev.dataTransfer); } });
  // a file dropped anywhere on the console that nothing above took: the browser would open it and leave the page
  function hasFiles(ev) { return Array.prototype.indexOf.call((ev.dataTransfer || {}).types || [], "Files") >= 0; }
  document.addEventListener("dragover", function (ev) { if (hasFiles(ev)) { ev.preventDefault(); } });
  document.addEventListener("drop", function (ev) {
    if (ev.defaultPrevented || !hasFiles(ev)) { return; }
    ev.preventDefault();
    sayStatus("Only pictures can be dropped here, on the prompt box (PNG, JPEG, GIF or WebP).");
  });
  // a queue entry: the text, and the pastes in it (they are cleared from the prompt box right after). Its pictures
  // leave the line with it, so a later message does not take them again.
  function queued(text) {
    // The pasted texts that are in this message (it arrives with its chips already expanded), each one once.
    var all = typeof pastes.texts === "function" ? pastes.texts()
      : pastes.list().map(function (c) { return pastes.text(c.id); });
    var pasted = [];
    all.forEach(function (t) {
      if (typeof t === "string" && t && text.indexOf(t) >= 0 && pasted.indexOf(t) < 0) { pasted.push(t); }
    });
    var q = { n: sess.qn, text: text, pasted: pasted };
    var ids = typeof imageFor === "object" && imageFor[text];
    if (ids) {
      q.pics = images.filter(function (i) { return ids.indexOf(i.id) >= 0; });
      images = images.filter(function (i) { return ids.indexOf(i.id) < 0; });
      delete imageFor[text];
    }
    return q;
  }
  // Put a chip label back where a recorded paste is. A paste that is not in the text, or a chip that cannot be made,
  // leaves the words as they are. Longest paste first, and a label already put in is never searched again.
  function rechip(text, pasted) {
    if (!pasted || !pasted.length) { return text; }
    var parts = [{ text: text }];
    pasted.slice().sort(function (a, b) { return String(b).length - String(a).length; }).forEach(function (p) {
      if (typeof p !== "string" || !p) { return; }
      var label = null, failed = false, next = [];
      parts.forEach(function (part) {
        if (part.chip) { next.push(part); return; }
        var bits = part.text.split(p);
        if (bits.length > 1 && label === null && !failed) {
          var r = pastes.add(p);
          if (r && r.ok && r.label) { label = r.label; } else { failed = true; }
        }
        if (bits.length < 2 || label === null) { next.push(part); return; }
        bits.forEach(function (b, i) {
          if (i) { next.push({ chip: label }); }
          if (b) { next.push({ text: b }); }
        });
      });
      parts = next;
    });
    return parts.map(function (part) { return part.chip || part.text; }).join("");
  }
  // Esc (owner, 2026-11-25): what was queued behind the turn it stops is not sent. It goes back into the prompt box,
  // after anything typed there. Typed text stays plain; only recorded pastes return as chips. -> how many came back
  function unqueue() {
    var waiting = sess.queue.splice(0);
    waiting.forEach(function (q) {
      if (input.value) { input.value += "\n"; }
      input.setSelectionRange(input.value.length, input.value.length);       // a chip goes in at the end, over nothing
      // typed text stays as it is; only a message with recorded pastes has them put back as chips
      var text = q.pasted && q.pasted.length ? rechip(q.text, q.pasted) : q.text;
      if (!input.value && bangLine(text)) { text = " " + text; }   // never given back as a live ! line
      input.value += text;
      if (q.pics) { images = images.concat(q.pics); }
    });
    if (waiting.length) { paintChips(); grow(); setTimeout(report, 0); }
    return waiting.length;
  }
  // What goes next (owner, 2026-12-13): every plain message queued, as ONE message, so the session reads them all at
  // the break instead of one turn each. A / or ! line only works at the start of a message, so it goes alone.
  function takeQueued() {
    var pics = (sess.queue[0] || {}).pics || [];
    var alone = /^\s*[\/!]/, take = [sess.queue.shift().text];
    if (!alone.test(take[0])) {
      // a message takes at most five pictures (the server's cap): the rest of the queue waits for the next one
      while (sess.queue.length && !alone.test(sess.queue[0].text) && pics.length + (sess.queue[0].pics || []).length <= 5) {
        var q = sess.queue.shift();
        take.push(q.text);
        pics = pics.concat(q.pics || []);
      }
    }
    var out = take.join("\n\n");
    if (pics.length) { imageFor[out] = pics.map(function (i) { return i.id; }); }
    return out;
  }
  function paintChips() {
    clear(chipBox);
    var all = pastes.list();
    chipBox.hidden = !all.length && !sess.queue.length && !images.length;
    sess.queue.forEach(function (q) {
      var chip = el("span", "cl-chip");
      var words = GTCON.mask(q.text, sess.shapes).replace(/\s+/g, " ").trim();
      chip.appendChild(el("span", null, "Queued: " + (words.length > 40 ? words.slice(0, 40) + "…" : words)));
      var x = el("button", null, "×");
      x.type = "button";
      x.title = "Cancel this queued message";
      x.setAttribute("aria-label", "Cancel the queued message");
      x.addEventListener("click", function () {
        sess.queue = sess.queue.filter(function (o) { return o.n !== q.n; });
        paintChips();
        sayStatus("The queued message was cancelled.");
        input.focus();
      });
      chip.appendChild(x);
      chipBox.appendChild(chip);
    });
    all.forEach(function (c) {
      var chip = el("span", "cl-chip");
      chip.appendChild(el("span", null, c.label));
      var see = el("button", null, "view");
      see.type = "button";
      see.setAttribute("aria-label", "View " + c.label);
      see.addEventListener("click", function () { showPop(pastes.text(c.id), c.label); });
      var x = el("button", null, "×");
      x.type = "button";
      x.setAttribute("aria-label", "Remove " + c.label);
      x.addEventListener("click", function () { input.value = pastes.remove(input.value, c.id); paintChips(); input.focus(); });
      chip.appendChild(see);
      chip.appendChild(x);
      chipBox.appendChild(chip);
    });
    paintImageChips();
  }
