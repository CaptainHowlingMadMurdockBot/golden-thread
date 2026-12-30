  // ---- the approval dialog (see GTDLG above): one modal dialog of this page, one request at a time ---------------
  // ask(key, data, reply): the Console `key` (a frame's record, or this window) has this request waiting; it says so
  // again every second while it waits. drop(key): its request is gone (decided, withdrawn, expired, the session
  // ended, the Console closed or loaded again). reply({id, choice: "allow" | "deny" | "stop", answers, via, how})
  // goes back to that Console, which sends the decision. A request leaves the dialog when its Console drops it, when
  // Stop or Esc is pressed, when its time is over, and when its Console has not repeated it for STALE_MS (a Console
  // that is gone): the page is never left behind a dialog whose request is gone.
  var card = (function () {
    var dlg = null, line = [], cur = null, refs = {}, armAt = null, armT = 0, tickT = 0, mine = 0, shownAt = 0, lastKey = null, back = null;
    var SENT = "Sent: waiting for the reply.", READYING = "Getting ready…";
    var MARK = "\u25cf Approval needed \u2014 ", called = false;
    function can() { return typeof window.HTMLDialogElement === "function" && typeof window.HTMLDialogElement.prototype.showModal === "function"; }
    function shows() { return !!cur; }
    function make() {
      dlg = el("dialog", "gt-card");
      dlg.id = "cl-ap";
      dlg.setAttribute("translate", "no");
      dlg.setAttribute("dir", "ltr");
      dlg.setAttribute("aria-labelledby", "cl-ap-h");
      dlg.addEventListener("keydown", onKey, true);
      dlg.addEventListener("keyup", onKeyUp, true);
      dlg.addEventListener("close", onClose);
      dlg.addEventListener("focusin", function (ev) { refs.focus = ev.target; });
      // the keys stay in the dialog: a frame's own script can still take the focus into its frame
      dlg.addEventListener("focusout", function () { setTimeout(hold, 0); });
      document.body.appendChild(dlg);
    }
    function target() { return refs.allow || refs.deny; }
    function isPick(a) {
      return refs.picks && refs.picks.some(function (set) { return set.indexOf(a) >= 0; });
    }
    function textBox(a) {
      return a.tagName === "TEXTAREA" || a.isContentEditable === true ||
        (a.tagName === "INPUT" && !/^(checkbox|radio|button|submit|reset|range|color|file|image)$/.test(a.type));
    }
    function inView(a) { return !!a && a.getClientRects().length > 0; }
    // the message line of the session the person was in: the box they typed in, else the one of their page, else the
    // only one on screen. Another text box had the focus, or it is not clear which: none, and the key goes nowhere
    function messageLine() {
      var b = back && back.isConnected && back.ownerDocument.defaultView ? back : null, own, found = [];
      if (b && textBox(b)) { return b.id === "cl-input" && inView(b) ? b : null; }
      own = b && b.ownerDocument.getElementById("cl-input");
      if (inView(own)) { return own; }
      [document].concat(Array.from(document.querySelectorAll("iframe")).map(function (f) {
        try { return f.contentDocument; } catch (e) { return null; }
      })).forEach(function (d) { var a = d && d.getElementById("cl-input"); if (inView(a)) { found.push(a); } });
      return found.length === 1 ? found[0] : null;
    }
    // a key meant for the message goes on in the message line; the focus does not move. The line's own key code sees
    // it first (vim keys, paste chips). Never a plain Enter: that one is the dialog's
    function typeOn(ev) {
      var graph = !!ev.getModifierState && ev.getModifierState("AltGraph"), erase = ev.key === "Backspace", nl = ev.key === "Enter" && ev.shiftKey;
      if (ev.isComposing || textBox(ev.target) || ev.metaKey || (ev.ctrlKey && !graph)) { return false; }
      if (!erase && !nl && Array.from(ev.key).length !== 1) { return false; }
      if (ev.altKey && !graph && (erase || nl || /^[a-z0-9 ]$/i.test(ev.key))) { return false; }
      var a = messageLine(), win = a && a.ownerDocument.defaultView, at, end;
      if (!a || a.disabled || a.readOnly) { return false; }
      if (!a.dispatchEvent(new win.KeyboardEvent("keydown", { key: ev.key, code: ev.code, shiftKey: ev.shiftKey, bubbles: false, cancelable: true }))) { return true; }
      at = a.selectionStart;
      end = a.selectionEnd;
      if (erase && at === end) { at -= Array.from(a.value.slice(0, at)).slice(-1).join("").length; }
      if (erase && at === end) { return true; }
      a.setRangeText(erase ? "" : nl ? "\n" : ev.key, at, end, "end");
      a.dispatchEvent(new win.Event("input", { bubbles: true }));
      return true;
    }
    function hold() {
      var a = document.activeElement;
      if (cur && dlg.open && a !== target() && !(cur.r.kind === "question" && isPick(a))) { target().focus(); }
    }
    function node(tag, cls, text, id) { var n = el(tag, cls, text); n.id = id; return n; }
    // the findings of a request, cleaned: [{row, line, why}]. Words and a line number only, never a value
    function flagList(v) {
      var out = [];
      (Array.isArray(v) ? v : []).slice(0, 5).forEach(function (f) {
        if (!f || typeof f !== "object") { return; }
        out.push({ row: typeof f.row === "string" ? f.row.slice(0, 200) : "",
                   line: typeof f.line === "number" && f.line >= 0 && f.line <= 1000000 && f.line % 1 === 0 ? f.line : 0,
                   why: String(f.why == null ? "" : f.why).slice(0, 200) });
      });
      return out;
    }
    // "Line 12 of new_string: <why>"; line 0 is the request as a whole (or that it could not be checked): the why alone
    function flagWords(f) { return f.line > 0 ? "Line " + f.line + " of " + (f.row || "the request") + ": " + f.why : f.why; }
    // one value as its lines: a gutter of numbers (outside the text, never copied) and the flagged lines marked
    function valueNode(row, i, flags, lineAt) {
      var id = i ? "cl-ap-value-" + i : "cl-ap-action";
      var mine = flags.filter(function (f) { return f.row === row[0] && f.line > 0; });
      if (!mine.length) { return node("pre", "ltr", row[1], id); }
      var box = node("div", "ltr", null, id);
      box.style.whiteSpace = "pre-wrap";
      box.style.fontFamily = "ui-monospace, monospace";
      row[1].split("\n").forEach(function (text, k) {
        var no = k + 1, hit = mine.some(function (f) { return f.line === no; });
        var line = el("div", hit ? "gt-card-flagged" : null), g = el("span", null, (hit ? "\u25cf " : "  ") + no), t = el("span", null, text);
        g.setAttribute("aria-hidden", "true");
        g.style.userSelect = "none";
        g.style.webkitUserSelect = "none";
        g.style.flex = "none";
        g.style.marginRight = "0.6em";
        t.style.flex = "1 1 auto";
        t.style.minWidth = "0";
        t.style.overflowWrap = "anywhere";
        line.style.display = "flex";
        line.appendChild(g);
        line.appendChild(t);
        if (hit) { lineAt[row[0] + "\u0000" + no] = line; }
        box.appendChild(line);
      });
      return box;
    }
    function field(dl, k, v, id) { dl.appendChild(el("dt", null, k)); dl.appendChild(node("dd", "ltr", v, id)); }
    // every node of a request is new: a press that began on the request before cannot end on this one
    function render() {
      var r = cur.r, w = GTDLG.words(r.kind, r.ask), box = node("div", "gt-card-box", null, "cl-ap-box"), dl = el("dl"), btns = el("div", "gt-card-btns");
      clear(dlg);
      refs = { picks: [] };
      dlg.appendChild(node("h2", null, (r.name ? r.name + ": " : "") + w.head, "cl-ap-h"));
      box.tabIndex = 0;
      box.setAttribute("role", "group");
      box.setAttribute("aria-label", "The request");
      box.appendChild(node("p", null, r.why + "Nothing runs until you choose." + (r.many ? " More requests are waiting after this one." : ""), "cl-ap-what"));
      var flags = r.flags || [], lineAt = {};                            // the findings: words, and where they are
      if (flags.length) {
        var fl = node("div", null, null, "cl-ap-flags");
        fl.setAttribute("role", "group");
        fl.setAttribute("aria-label", "Why this may hold a credential");
        flags.forEach(function (f) {
          var p = node("p", "gt-card-notwhole", flagWords(f));
          if (f.line > 0) {
            p.style.cursor = "pointer";
            p.addEventListener("click", function () { var t = lineAt[f.row + "\u0000" + f.line]; if (t) { t.scrollIntoView({ block: "nearest" }); } });
          }
          fl.appendChild(p);
        });
        box.appendChild(fl);
      }
      if (!r.whole) {                                    // not exactly what runs: no Allow, and it says why
        box.appendChild(node("p", "gt-card-notwhole", "This request cannot be shown exactly here" + (r.reason ? ": " + r.reason : "") +
          ". It cannot be allowed from this dialog: deny it, or ask Claude to do it another way (in smaller steps, for example).", "cl-ap-notwhole"));
      }
      field(dl, r.rows ? r.rows[0][0] : "Tool", r.rows ? r.rows[0][1] : r.tool, "cl-ap-tool");
      if (r.folder || r.session_id) { field(dl, "Session", r.folder + " (" + r.session_id + ")", "cl-ap-session"); }
      if (r.agent) { field(dl, "Asked by", "a subagent (" + r.agent + ")", "cl-ap-agent"); }
      field(dl, "Blocked path", r.path || "none named", "cl-ap-path");
      field(dl, "Preset", r.preset, "cl-ap-preset");
      box.appendChild(dl);
      if (r.hidden) {
        box.appendChild(node("p", "gt-card-notwhole", "This looks like it holds a credential. Show it (Alt+S, or Option+S on a Mac), read it, then Allow once works.", "cl-ap-secret"));
        refs.show = node("button", null, "Show it", "cl-ap-show");
        refs.show.type = "button";
        refs.show.setAttribute("aria-keyshortcuts", "Alt+S");
        refs.show.addEventListener("click", function () {   // asks for the text; it decides nothing
          if (cur && !cur.locked && cur.r.hidden) { cur.reply({ id: cur.r.id, choice: "reveal" }); }
        });
        box.appendChild(refs.show);
      } else if (r.open_first) {
        box.appendChild(node("p", "gt-card-notwhole", "This looks like it holds a credential. Check the text before you allow it.", "cl-ap-secret"));
      }
      if (r.kind === "question") {
        var qs = node("div", null, null, "cl-ap-q");
        r.questions.forEach(function (q, i) {
          var set = el("fieldset");
          refs.picks.push([]);
          set.appendChild(el("legend", null, q.text));
          q.options.forEach(function (o) {
            var lab = el("label"), pick = el("input"), words = el("span");
            pick.type = q.multi ? "checkbox" : "radio";
            pick.name = "cl-q-" + i;
            refs.picks[i].push(pick);
            words.appendChild(el("span", null, o.text));
            if (o.more) { words.appendChild(el("span", "muted", " " + o.more)); }
            lab.appendChild(pick);
            lab.appendChild(words);
            set.appendChild(lab);
          });
          qs.appendChild(set);
        });
        box.appendChild(qs);
      }
      if (r.rows) {                                      // every row, in the order and the words the server wrote
        box.appendChild(el("h3", null, r.kind === "question" ? "All that is sent back with your answer" : r.kind === "plan" ? "The plan" : "Action"));
        r.rows.slice(1).forEach(function (row, i) {
          box.appendChild(node("p", "muted ltr", row[0], "cl-ap-name-" + i));
          box.appendChild(valueNode(row, i, flags, lineAt));
        });
        if (r.rows.length === 1) { box.appendChild(el("p", "muted", "No input.")); }
      } else if (r.kind === "plan" && !r.hidden) {
        box.appendChild(el("h3", null, "The plan"));
        box.appendChild(node("pre", null, r.plan, "cl-ap-plan-text"));
      } else if (r.kind === "tool" && !r.hidden) {
        box.appendChild(el("h3", null, "Action"));
        box.appendChild(node("pre", "ltr", r.action, "cl-ap-action"));
        r.fields.forEach(function (f) {
          box.appendChild(el("p", "muted ltr", f[0] + ":"));
          box.appendChild(el("pre", "ltr", f[1]));
        });
      }
      dlg.appendChild(box);
      refs.more = node("p", "gt-card-more", "", "cl-ap-more");   // says so when the request is taller than its box
      refs.more.hidden = true;
      dlg.appendChild(refs.more);
      box.addEventListener("scroll", more);
      var time = el("p", "gt-card-time", "Time left: ");
      refs.count = node("span", null, "", "cl-ap-count");
      time.appendChild(refs.count);
      dlg.appendChild(time);
      dlg.appendChild(node("p", "muted", w.rule + " What you type goes to your message." + (r.whole ? " Alt+Enter (Option+Enter on a Mac) or a click presses Allow; Enter alone presses nothing. Click Deny or Stop the session with the mouse." :
        " Enter presses nothing. Click Deny or Stop the session with the mouse."), "cl-ap-rule"));
      refs.deny = node("button", null, w.deny, "cl-ap-deny");
      refs.allow = r.whole ? node("button", null, w.allow, "cl-ap-allow") : null;   // not whole: no Allow is drawn
      refs.kill = node("button", null, "Stop the session", "cl-ap-kill");
      buttons().forEach(function (b) { b.type = "button"; btns.appendChild(b); });
      refs.deny.addEventListener("click", function (ev) { choose(false, ev); });
      if (refs.allow) { refs.allow.addEventListener("click", function (ev) { choose(true, ev); }); }
      // never held by the guard. It asks first, in the dialog: the first click only says so, a later one stops
      refs.kill.addEventListener("click", function (ev) {
        var now = performance.now();
        if (typeof refs.stopAt !== "number") {
          refs.stopAt = now;
          refs.kill.textContent = "Confirm stop";
          if (cur) { cur.msg = "Press Confirm stop to end the session."; }
          paint();
          return;
        }
        if (now - refs.stopAt >= 500 && !(ev && ev.detail > 1)) { stop("button"); }   // a double click never confirms
      });
      dlg.appendChild(btns);
      refs.say = node("p", "gt-card-say", "", "cl-ap-say");
      refs.say.setAttribute("role", "status");
      refs.say.setAttribute("aria-live", "polite");
      dlg.appendChild(refs.say);
      refs.box = box;
    }
    function buttons() { return [refs.deny, refs.allow, refs.kill].filter(function (b) { return !!b; }); }
    function left(e) { return typeof e.r.expires === "number" ? e.r.expires - Date.now() / 1000 : Infinity; }
    function ready() { return !!cur && !cur.locked && left(cur) > 0 && GTDLG.armed(armAt, performance.now(), document.visibilityState); }
    // the two decision buttons look "getting ready" (aria-disabled, so the focus stays) whenever a press would be refused
    // says what is out of view, never that all was seen (the server may have cut a list the page cannot tell was cut).
    // Once shown the line keeps its room, so no button moves while the box is scrolled
    function more() {
      var b = refs.box;
      if (!cur || !b || !refs.more) { return; }
      var cut = cur.r.cut;
      if (cut || b.scrollHeight > b.clientHeight + 1) { refs.more.hidden = false; }
      var words = cut ? "This is not exactly what would run (the top of the box says why). Scroll the box to read what is here." :
        "More of this request is below: scroll the box before you choose.";
      if (refs.more.textContent !== words) { refs.more.textContent = words; }
      refs.more.classList.toggle("off", !cut && b.scrollHeight - b.clientHeight - b.scrollTop <= 1);
    }
    function paint() {
      if (!cur) { return; }
      more();
      var ok = ready(), over = left(cur) <= 0;
      [refs.allow, refs.deny].filter(function (b) { return !!b; }).forEach(function (b) { if (ok && !(b === refs.allow && cur.r.hidden)) { b.removeAttribute("aria-disabled"); } else { b.setAttribute("aria-disabled", "true"); } });
      refs.count.textContent = typeof cur.r.expires !== "number" ? "no limit, it waits for your choice" : over ? "expired: denied" : GTDLG.mmss(left(cur)) + " (then it is denied)";
      var say = cur.locked ? SENT : over ? "" : !ok ? READYING : cur.msg || cur.r.note || "";
      if (refs.say.textContent !== say) { refs.say.textContent = say; }
    }
    // the guard starts: this request was shown, or shown again as one to choose, or the browser tab was seen again
    function arm() {
      clearTimeout(armT);
      armAt = cur && document.visibilityState === "visible" ? performance.now() : null;
      if (armAt !== null) { armT = setTimeout(paint, GTDLG.ARM_MS + 20); }
      paint();
    }
    document.addEventListener("visibilitychange", function () {
      var now = performance.now();
      line.forEach(function (e) { e.at = now; });       // a hidden tab's timers are slowed: nothing went stale meanwhile
      if (cur) { arm(); }
      attend();
    });
    function away() {
      return document.visibilityState !== "visible" || (typeof document.hasFocus === "function" && document.hasFocus() === false);
    }
    // a request raised while the window is away: the title says so, and on the return the decision button takes the
    // focus and the guard starts again (the press that brought the window back decides nothing)
    function attend() {
      var t = String(document.title || "");
      if (cur && away()) {
        called = true;
        if (t.indexOf(MARK) !== 0) { document.title = MARK + t; }
        return;
      }
      if (t.indexOf(MARK) === 0) { document.title = t.slice(MARK.length); }   // only the mark: the page may have changed the rest
      if (called) {
        called = false;
        if (cur && dlg && dlg.open) { hold(); arm(); }
      }
    }
    if (typeof window.addEventListener === "function") {
      window.addEventListener("focus", function () { attend(); });
      window.addEventListener("blur", function () { attend(); });
    }
    function deep() {                                    // what has the focus, in this page or in a frame of it
      var a = document.activeElement, d;
      try { while (a && a.tagName === "IFRAME" && (d = a.contentDocument) && d.activeElement) { a = d.activeElement; } } catch (e) { /* not ours to look into */ }
      return a;
    }
    // the line changed: show its first request with the focus on its decision button, or close the dialog when nothing waits
    function sync() {
      if (line[0] === cur) { return; }
      cur = line[0] || null;
      clearInterval(tickT);
      if (!cur) {
        clearTimeout(armT);
        if (dlg && dlg.open) { mine += 1; dlg.close(); }
        if (dlg) { clear(dlg); refs = { picks: [] }; }   // a closed dialog keeps nothing: no shown secret stays in the page
        // the browser gives the focus back to the element of THIS page that had it (a frame): the box inside the
        // frame that had it takes it again, so the person types on where they were
        try { if (back && back.isConnected) { back.focus(); } } catch (e) { /* gone */ }
        back = null;
        attend();
        return;
      }
      if (!dlg) { make(); }
      if (!dlg.open) { back = deep(); }
      render();
      if (!dlg.open) { dlg.showModal(); }
      [refs.allow, refs.deny].forEach(function (b) {      // gt-default: the ring that needs no focus
        if (b) { b.classList.toggle("gt-default", b === target()); }
      });
      target().focus();
      shownAt = performance.now();
      arm();
      attend();
      tickT = setInterval(tick, 500);
    }
    function tick() {
      var now = performance.now(), seen = document.visibilityState === "visible";
      line = line.filter(function (e) {
        var over = typeof e.r.expires === "number" && Date.now() / 1000 - e.r.expires > 2;
        return !over && !(seen && now - e.at > GTDLG.STALE_MS);
      });
      sync();
      paint();
      attend();
    }
    function ask(key, d, reply) {
      var r = GTDLG.request(d), now = performance.now(), e = null;
      if (!r || !can() || typeof reply !== "function") { return false; }
      r.flags = flagList(d && d.secret_why);
      line.forEach(function (x) { if (x.key === key) { e = x; } });
      if (e && e.r.id === r.id) {                        // the same request, said again: it is still there
        e.at = now;
        e.reply = reply;
        if (e.r.hidden && !r.hidden && r.rows) {          // the text arrived: drawn anew, and the guard starts again
          e.r = r;
          e.msg = "";
          if (e === cur) {
            render();
            [refs.allow, refs.deny].forEach(function (b) { if (b) { b.classList.toggle("gt-default", b === target()); } });
            target().focus();
            arm();
          }
        } else if (r.n !== e.r.n) {                             // its Console could not record the choice: it is chosen again
          e.r.n = r.n;
          e.r.note = r.note;
          e.locked = r.locked;
          e.msg = "";
          if (e === cur) { arm(); }
        } else if (r.locked && !e.locked) { e.locked = true; e.sentAt = now; paint(); }
        else if (!r.locked && e.locked && now - e.sentAt > GTDLG.STALE_MS) { e.locked = false; if (e === cur) { arm(); } }   // the choice never reached its Console: it is made again
        return true;
      }
      var dup = null;                                                // skip if another tab already queued this request id
      line.forEach(function (x) { if (!dup && x.key !== key && x.r.id === r.id) { dup = x; } });
      if (dup) { return false; }
      var fresh = { key: key, r: r, reply: reply, at: now, sentAt: now, locked: r.locked, msg: "" };
      if (e) { line[line.indexOf(e)] = fresh; } else { line.push(fresh); }   // a request that replaces its Console's last one takes its place
      sync();
      return true;
    }
    function drop(key) {
      line = line.filter(function (e) { return e.key !== key; });
      sync();
    }
    function choose(allow, ev) {
      var e = cur, picked = null;
      if (!e || e.locked || (allow && !e.r.whole)) { return; }   // not shown whole: never allowed from here
      if (!ready()) { paint(); return; }                 // THE guard: nothing is sent
      if (allow && e.r.hidden) { e.msg = "Show it first."; paint(); return; }
      if (allow && e.r.kind === "question") {
        picked = GTDLG.answers(e.r.questions, refs.picks.map(function (set) { return set.map(function (p) { return p.checked; }); }));
        if (!picked) { e.msg = "Pick an answer for each question first."; paint(); return; }
      }
      e.locked = true;                                   // one choice: until its Console says it could not be recorded
      e.sentAt = performance.now();
      e.msg = "";
      paint();
      var said = { id: e.r.id, choice: allow ? "allow" : "deny", answers: picked, via: via(ev, allow ? refs.allow : refs.deny) };
      function send() { e.reply(said); }
      if (!allow) { send(); return; }
      // an Allow says back what was received to be drawn; without it the server takes none
      GTDLG.seal(e.r.rows).then(function (h) { said.seen = h; send(); }, send);
    }
    // Stop, Esc, and a dialog that was closed by anything but this code: the request leaves the dialog at once
    function stop(how) {
      var e = cur;
      if (!e) { return; }
      line = line.filter(function (x) { return x !== e; });
      sync();
      e.reply({ id: e.r.id, choice: "stop", how: how });
    }
    function onClose() {
      if (mine > 0) { mine -= 1; return; }
      if (cur) { stop("Esc"); }
    }
    // the key that approves, by its name on this machine's keyboard
    function modKey() {
      var nav = typeof navigator === "object" && navigator ? navigator : {};
      var p = String((nav.userAgentData && nav.userAgentData.platform) || nav.platform || "");
      return /mac|iphone|ipad|ipod/i.test(p) ? "Option" : "Alt";
    }
    // an Enter that decided nothing says why in the dialog's status line (one line: a second Enter writes the same words).
    // The words are the entry's own: the next request starts without them
    function enterHint() {
      if (!cur || cur.locked) { return; }
      cur.msg = !refs.allow ? "Use the mouse to answer: click Deny or Stop the session." :
        cur.r.hidden ? "Show it first." : "To approve, press " + modKey() + "+Enter.";
      paint();
    }
    function onKey(ev) {
      ev.stopPropagation();                              // a modal dialog's keys are its own: no shortcut of the page behind it runs
      lastKey = { key: ev.key === " " ? "Space" : String(ev.key || ""), id: (ev.target && ev.target.id) || "", at: Date.now() };
      // Alt+S (Option+S on a Mac, where ev.key is another character) presses Show it; it decides nothing
      if (ev.code === "KeyS" && ev.altKey && !ev.ctrlKey && !ev.metaKey && !(ev.getModifierState && ev.getModifierState("AltGraph")) && refs.show) {
        ev.preventDefault();
        if (!ev.repeat) { refs.show.click(); }
        return;
      }
      if (ev.key === " " && (buttons().indexOf(ev.target) >= 0 || ev.target === refs.show)) { ev.preventDefault(); typeOn(ev); return; }
      if ((ev.key === "Enter" || ev.key === " ") && ev.repeat) { ev.preventDefault(); return; }   // a held key decides nothing
      if (ev.key === "Enter" && ev.shiftKey) { ev.preventDefault(); typeOn(ev); return; }   // a new line of the message, never a choice
      // a plain Enter decides nothing: the person may still be writing. Alt (Option) + Enter allows; a click does too
      if (ev.key === "Enter") {
        ev.preventDefault();
        var mod = ev.altKey && !ev.ctrlKey && !ev.metaKey && !(ev.getModifierState && ev.getModifierState("AltGraph"));
        if (mod && refs.allow) { choose(true, ev); }
        else if (mod || (!ev.altKey && !ev.ctrlKey && !ev.metaKey)) { enterHint(); }   // it was heard: the status line says what approves
        return;
      }
      if (ev.key === "Tab" && !(cur && cur.r.kind === "question" && isPick(ev.target))) { ev.preventDefault(); }
      if (ev.key !== "Enter" && ev.key !== " " && typeOn(ev)) { ev.preventDefault(); }
    }
    function onKeyUp(ev) {
      if (ev.key === " " && (buttons().indexOf(ev.target) >= 0 || ev.target === refs.show)) { ev.preventDefault(); }
    }
    // what pressed the button, for the record the server keeps with the decision (the Console writes the line)
    function via(ev, btn) {
      var x = typeof ev.clientX === "number" ? ev.clientX : 0, y = typeof ev.clientY === "number" ? ev.clientY : 0;
      var under = (x || y) ? document.elementFromPoint(x, y) : null, ae = document.activeElement;
      var lk = lastKey && Date.now() - lastKey.at < 1500 ? lastKey : null;
      return { id: btn.id, type: ev.type || "", key: lk ? lk.key + (lk.id && lk.id !== btn.id ? ":" + lk.id : "") : "",
               pointer: ev.pointerType || "", x: x, y: y, under: under ? (under.id || String(under.tagName || "").toLowerCase()) : "",
               detail: typeof ev.detail === "number" ? ev.detail : null, trusted: typeof ev.isTrusted === "boolean" ? ev.isTrusted : null,
               focus: ae ? (ae.id || String(ae.tagName || "").toLowerCase()) : "", since: performance.now() - shownAt };
    }
    return { ask: ask, drop: drop, can: can, shows: shows };
  })();
  // a file dropped where nothing takes it: the browser would open it in place of gt. A file field still takes one
  function strayFile(ev) {
    return Array.prototype.indexOf.call((ev.dataTransfer || {}).types || [], "Files") >= 0 && !(ev.target && ev.target.type === "file");
  }
  window.addEventListener("dragover", function (ev) { if (strayFile(ev)) { ev.preventDefault(); } });
  window.addEventListener("drop", function (ev) { if (strayFile(ev)) { ev.preventDefault(); } });
  if (!token) {
    notice("Open this page from the window gt_ui.py open (or the gt app) opens: its link carries the session token this page needs.", "warn");
  }
  return { el: el, clear: clear, notice: notice, link: link, api: api, propose: propose, post: post, page: page,
           hasToken: !!token, send: send, read: read, lockCard: lockCard, change: change, embed: embed,
           hotkey: hotkey, preview: preview, assertNoSecretFields: assertNoSecretFields, secretFieldWhy: secretFieldWhy, secretWordsIn: secretWordsIn,
           runBox: runBox, runnable: runnable, card: card };
})();
