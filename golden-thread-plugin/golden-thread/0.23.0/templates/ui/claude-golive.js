// Included into claude.html's script by gt_ui.render_page (page scope: G, $, sess, sessionLive, sayStatus, poll).
// "Continue in terminal" (owner, 2026-11-21): a session started here or from a phone keeps its conversation, so at the
// Mac it can be carried on in a terminal. The button asks twice (it stops the headless session), then shows the command;
// POST /api/session/golive does the stopping. A small switch before the first message turns the keeping off.
  var GL = { armed: false, keepOff: false };
  try { GL.keepOff = window.localStorage.getItem("gt-keep-off") === "1"; } catch (e) { GL.keepOff = false; }
  function glBtn(id, text, title) {
    var b = document.createElement("button");
    b.type = "button"; b.className = "cl-modechip"; b.id = id; b.hidden = true; b.textContent = text; b.title = title;
    return b;
  }
  function glSetup() {
    var strip = $("cl-sess-status"), anchor = $("cl-phone");
    if (!strip || !anchor || $("cl-golive")) { return; }
    var go = glBtn("cl-golive", "Continue in terminal", "Stop this session here and carry it on in a terminal on this Mac (claude --resume)");
    var keep = glBtn("cl-keep", "", "Keep the conversation so it can be continued in a terminal");
    var box = document.createElement("div");
    box.id = "cl-golive-box"; box.className = "cl-msg"; box.hidden = true; box.setAttribute("role", "status");
    var code = document.createElement("code"); code.id = "cl-golive-cmd";
    var copy = glBtn("cl-golive-copy", "Copy", "Copy the command");
    copy.hidden = false;
    box.appendChild(document.createTextNode("Stopped here. In a terminal on this Mac run: "));
    box.appendChild(code); box.appendChild(copy);
    strip.insertBefore(keep, anchor); strip.insertBefore(go, anchor); strip.parentNode.insertBefore(box, strip);
    keep.addEventListener("click", function () {
      GL.keepOff = !GL.keepOff;
      try { window.localStorage.setItem("gt-keep-off", GL.keepOff ? "1" : "0"); } catch (e) { /* per-viewer convenience only */ }
      glPaint();
    });
    go.addEventListener("click", function () {
      if (!GL.armed) { GL.armed = true; go.textContent = "Stop it here and continue? Click again"; return; }
      GL.armed = false; go.disabled = true;
      G.send("/api/session/golive", { session_id: sess.id }).then(function (r) {
        var d = r.data || {};
        go.disabled = false;
        if (r.status !== 200) { sayStatus("Not handed over: " + (d.error || ("HTTP " + r.status))); glPaint(); return; }
        code.textContent = "cd " + d.dir + " && " + d.command;
        box.hidden = false;
        sayStatus("Stopped here. Run the command shown to continue this session in a terminal." +
          (d.needs_engine ? " It runs on a local or translator engine: that must be running first." : ""));
        poll();
      }).catch(function () { go.disabled = false; sayStatus("Not handed over: the page could not reach its server."); });
    });
    copy.addEventListener("click", function () {
      try { navigator.clipboard.writeText(code.textContent).then(function () { sayStatus("Copied."); }); }
      catch (e) { sayStatus("Select the command and copy it."); }
    });
  }
  function glPaint() {
    var go = $("cl-golive"), keep = $("cl-keep");
    if (!go || !keep) { return; }
    var live = !!(sess.id && sessionLive());
    keep.hidden = live || sess.starting === true;
    keep.textContent = GL.keepOff ? "Terminal-ready: off" : "Terminal-ready: on";
    keep.setAttribute("aria-pressed", GL.keepOff ? "false" : "true");
    go.hidden = !live;
    if (!live) { GL.armed = false; go.textContent = "Continue in terminal"; }
    if (live) { $("cl-golive-box").hidden = true; }
  }
  glSetup();
  setInterval(glPaint, 800);
  // The timed-mode banner is shown only when it needs you (owner, 2026-11-21: "do we need it at all?"): the "keep this on?" prompt
  // as the time runs out and the "ended" notice stay; the open state, which the mode chip under the prompt already shows (the mode and
  // its time left), is not drawn. Stop it from the chip or the Session menu.
  (function () {
    var plainBanner = GTCON.modeBanner;
    GTCON.modeBanner = function (ms, ended, folder, minutes, nowS) {
      var r = plainBanner(ms, ended, folder, minutes, nowS);
      return r && r.tone === "open" ? null : r;
    };
  }());
  // A send to a session the server no longer has (the console was restarted, or the session was stopped) used to leave the
  // page holding the dead session: each Enter added another "not sent" line and nothing said why. Now the page says it once,
  // forgets the dead session, and the next Enter starts a new one with the text (owner, 2026-11-21).
  (function () {
    var plainSend = G.send;
    G.send = function (path, body) {
      return plainSend(path, body).then(function (r) {
        var d = r && r.data;
        if (path === "/api/session/send" && r.status === 409 && d && /no live session/i.test(String(d.error || ""))) {
          sess.id = null; sess.state = "ended"; sess.sending = false;
          r.data = Object.assign({}, d, { error: "This session ended (the console was restarted or the session was stopped). Your message is back in the box: press Enter to start a new session with it." });
        }
        return r;
      });
    };
  }());
