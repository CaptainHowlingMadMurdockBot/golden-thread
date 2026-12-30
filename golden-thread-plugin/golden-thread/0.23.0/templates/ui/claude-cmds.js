// Included into claude.html's script by gt_ui.render_page (page scope: GTCON, sess, say, sayStatus, toggleHelp, toggleHist,
// toggleMenu, exportAs, refreshBanner, runConsoleCommand, G, modeNow, el). Owner request 2026-11-21: "works just like the
// Claude prompt". These are Claude Code's own built-in commands that cannot run in a headless session; the console now answers
// them itself from what it already knows, so none is sent to the model and none costs anything. Plain code, no model.
  var XCMD = {
    "x-help": function () { toggleHelp(true); },
    "x-keys": function () { toggleHelp(true); },
    "x-theme": function () { toggleMenu(true, "cl-m-appear"); },
    "x-resume": function () { toggleHist(true); },
    "x-export": function (c) { exportAs(c.arg === "md" ? "md" : "text"); },
    "x-doctor": function () { refreshBanner(true); if (G.up) { G.up({ gt: "open", page: "overview" }); } else { location.href = G.link("overview"); } },
    "x-memory": function () { if (G.up) { G.up({ gt: "open", page: "vault" }); } else { location.href = G.link("vault"); } },
    "x-permissions": function () {
      var ms = sess.modeState || { mode: "ask" }, w = sess.window || {}, chip = modeNow(), lines = [];
      lines.push("Mode: " + (chip && chip.text ? chip.text : "Ask") + (typeof ms.expires_at === "number" ? "" : ". Every tool call waits for your Allow."));
      lines.push("Folder the rules check: " + (w.folder || "the session's folder (no session yet)"));
      lines.push("Always asks, in every mode: credential files, ~/.claude, the vault, .git, anything outside the project, web access, subagents, questions and plans.");
      lines.push("Change the mode with /mode, or click the mode chip under the prompt.");
      say(lines);
    },
    "x-add-dir": function () {
      var w = sess.window || {};
      say(["This session works in " + (w.folder || "its own folder") + ". A session's folder is fixed for its life, so another folder means a new session started there (a terminal session can use /add-dir)."]);
    },
    "x-vim": function () { setPref("vim", !prefs.vim); say(["Vim keys are " + (prefs.vim ? "on" : "off") + " for the prompt (Esc for normal mode, i to insert). /vim again turns them " + (prefs.vim ? "off" : "on") + "."]); },
    // /copy [N]: the last answer, or the Nth from the last, masked as the Copy button masks it
    "x-copy": function (c) {
      var a = String(c.arg || "").trim(), n = a ? (/^[0-9]{1,4}$/.test(a) ? Number(a) : 0) : 1;
      if (n < 1) { say(["/copy takes a number: /copy copies the last answer, /copy 2 the one before it, and so on. \"" + a.slice(0, 20) + "\" is not one, so nothing was copied."]); return; }
      var answers = xAnswers(shownStore().list || []);
      if (!answers.length) { say(["There is no answer to copy yet."]); return; }
      if (n > answers.length) { say(["/copy " + n + ": there " + (answers.length === 1 ? "is only 1 answer" : "are only " + answers.length + " answers") + " here, so nothing was copied. /copy " + answers.length + " copies the oldest."]); return; }
      copyText(GTCON.scrubFigures(GTCON.mask(answers[answers.length - n], sess.shapes)), n === 1 ? "Copied the last answer." : "Copied answer " + n + " from the end.");
    },
    // /skills: the command list, as typing / opens it, with the session's skills in it
    "x-skills": function () {
      input.value = "/";
      grow();
      input.focus();
      complete();
    },
    // /tasks: the running-work list under the footer
    "x-tasks": function () {
      paintFooter();
      var box = $("cl-running");
      if (!box || box.hidden) { say(["Nothing is running in this session now: no agents, background shells or jobs."]); return; }
      if (box.scrollIntoView) { box.scrollIntoView({ block: "nearest" }); }
    },
    // /hooks: the status banner, unfolded, with its hooks row
    "x-hooks": function () {
      refreshBanner(false);
      bannerCollapsed = false;
      paintBannerBox();
      scroller.scrollTop = 0;
      if (banner.data) {
        var hk = GTCON.bannerLines(banner.data, bannerX()).filter(function (l) { return l.k === "hooks"; })[0];
        if (hk && hk.t) { say([hk.t]); }
      }
    },
    "x-diff": function () {
      var id = sess.id;
      if (!id) { say(["Start a session first"]); return; }
      G.read("/api/session/diff?id=" + encodeURIComponent(id)).then(function (r) {
        var d = r.data || {};
        if (r.status === 423) { onGate(d.gate); return; }
        if (sess.id !== id) { return; }
        var error = String(d.error || "");
        if (/not[ _-]+(?:a[ _-]+)?git\b/i.test(error)) {
          say(["This folder is not a git tree"]);
          return;
        }
        if (r.status !== 200 || error) {
          say(["Could not read the diff: " + GTCON.mask(error || ("HTTP " + r.status), sess.shapes)]);
          return;
        }
        var box = el("pre");
        box.style.whiteSpace = "pre";
        box.style.overflowWrap = "normal";
        box.style.overflow = "auto";
        box.style.maxWidth = "100%";
        box.style.maxHeight = "50vh";
        box.textContent = GTCON.mask([d.stat, d.diff].filter(Boolean).join("\n\n"), sess.shapes) || "No changes.";
        say(d.cut ? [box, "cut at 200 KB"] : [box]);
      }).catch(function () {
        if (sess.id === id) { say(["Could not read the diff: the page could not reach its server."]); }
      });
    },
    "x-background": function () {
      say(["A console session already runs without a window: closing this page does not stop it. /stop ends it."]);
    },
    "x-reload-plugins": function () {
      if (!sessionLive()) { say(["Start a session first"]); return; }
      rsOpen("Restart this console session to reload its plugins?");
    },
    // /gc: the console's own command. Alone it lists the console's commands; /gc terminal opens the "Continue in
    // terminal" hand-over (claude-golive.js, which asks again before it stops anything); /gc terminal /word offers
    // Claude Code's /word in a terminal. Anything else lists the forms. Nothing is sent.
    "x-gc": function (c) {
      var a = String(c.arg || "").trim(), parts = a ? a.split(/\s+/) : [];
      var forms = ["/gc takes one of these forms:",
        "/gc: list the commands only this console has",
        "/gc terminal: carry this session on in a terminal (Continue in terminal, which asks again first)",
        "/gc terminal /word: run Claude Code's own /word in a terminal"];
      if (!parts.length) {
        var lines = ["Commands only this console has (none is sent to the model):"];
        (GTCON.CONSOLE_CMDS || []).forEach(function (e) {
          if (e && typeof e.cmd === "string") { lines.push(e.cmd + ": " + String(e.does || "")); }
        });
        say(lines);
        return;
      }
      if (parts[0].toLowerCase() !== "terminal" || parts.length > 2) { say(forms); return; }
      if (parts.length === 1) {
        var go = $("cl-golive");
        if (!go || go.hidden || !sessionLive()) {
          say(["No session is running here, so there is nothing to continue in a terminal. Send a message first, then /gc terminal."]);
          return;
        }
        if (typeof GL === "object" && GL) { GL.armed = false; }
        go.click();
        if (go.scrollIntoView) { go.scrollIntoView({ block: "nearest" }); }
        say(["Continue in terminal now asks: click it again to stop this session here and get the command that carries it on in a terminal. Anything else leaves the session running."]);
        return;
      }
      var word = parts[1];
      if (!/^\/[A-Za-z0-9_:.-]{1,80}$/.test(word)) { say(forms); return; }
      terminalOffer(word);
      say(["In Claude Code's own screen, " + word + " means Claude Code's command, not this console's."]);
    },
    // /btw: the existing Quick Ask dialog (a question after /btw goes into its box; nothing is asked until Ask)
    // /plan [text]: switch to Plan through the mode route; the text is sent only after the switch is accepted
    "x-plan": function (c) {
      var text = String(c.arg || "").trim();
      if (!sessionLive()) { say(["Start a session first"]); return; }
      setMode("plan", function (ok) {
        if (!ok) { say(["Could not switch to Plan, so nothing was sent."]); return; }
        if (text) { sendToSession(text); }
      });
    },
    // /restart: the session restart confirmation (the same one /reload-plugins opens)
    "x-restart": function () {
      if (!sessionLive()) { say(["Start a session first"]); return; }
      rsOpen("Restart this console session?");
    },
    // /stop: asks first (askStop holds the confirmation); nothing stops without the second yes
    "x-stop": function () {
      if (!sessionLive()) { say(["No session is running here, so there is nothing to stop."]); return; }
      askStop();
    },
    // /cd [folder]: a session's folder is fixed, so offer a new session in the typed folder (nothing starts or stops here)
    "x-cd": function (c) {
      var folder = String(c.arg || "").trim();
      if (!folder) { say(["/cd takes a folder: /cd /path/to/folder. A session's folder is fixed, so another folder means a new session."]); return; }
      var go = el("button");
      go.textContent = "Start a new session in " + folder;
      go.addEventListener("click", function () {
        if (!sessionLive()) { startSession(folder); return; }
        if (go.dataset.sure !== "1") {   // no JavaScript dialog: the first press asks, a second press does it
          go.dataset.sure = "1";
          go.textContent = "Stop this session and start a new one in " + folder + "? Press again";
          return;
        }
        G.send("/api/session/stop", { session_id: sess.id }).then(function (r) {
          if (r.status !== 200 || (r.data && r.data.ok === false)) { say(["The session did not stop, so no new session was started."]); return; }
          startSession(folder);
        }).catch(function () { say(["The session did not stop: the page could not reach its server, so no new session was started."]); });
      });
      say(["A session's folder is fixed for its life: this session works in " + ((sess.window || {}).folder || "its own folder") + ". To work in " + folder + ", start a new session there.", go]);
    },
    "x-btw": function (c) {
      var b = $("cl-quickask-btn");
      if (!b || b.hidden) { say(["Quick Ask is off (the gt setting console_quick_ask), so /btw has nothing to open."]); return; }
      b.click();
      var q = String(c.arg || "").trim(), t = $("cl-quickask-text");
      if (q && t) { t.value = q.slice(0, 4000); }
    }
  };
  // each turn's final answer, oldest first (narration before a tool call is not an answer)
  function xAnswers(list) {
    var out = [], last = null;
    list.forEach(function (e) {
      if (!e) { return; }
      var d = e.data || {};
      if (e.kind === "user" && e.cat !== "system") { if (last !== null) { out.push(last); } last = null; return; }
      if (e.kind === "assistant_text" && e.cat !== "system" && !d.partial && String(d.text || "").trim()) { last = String(d.text); }
      if (e.kind === "tool_use") { last = null; }
    });
    if (last !== null) { out.push(last); }
    return out;
  }
  [
    { cmd: "/help", act: "x-help", does: "Show the keys and commands (console version of /help)" },
    { cmd: "/keybindings", act: "x-keys", does: "Show the keys (console version)" },
    { cmd: "/theme", act: "x-theme", does: "Open the appearance menu (console version of /theme)" },
    { cmd: "/resume", act: "x-resume", does: "Open the Sessions list to pick one up (console version of /resume)" },
    { cmd: "/export", act: "x-export", arg: ["text", "md"], does: "Save the transcript, text or md (console version of /export)" },
    { cmd: "/doctor", act: "x-doctor", does: "Refresh the status and open the Dashboard (console version of /doctor)" },
    { cmd: "/memory", act: "x-memory", does: "Open the vault, where memory lives (console version of /memory)" },
    { cmd: "/permissions", act: "x-permissions", does: "Show the mode and what always asks (console version of /permissions)" },
    { cmd: "/add-dir", act: "x-add-dir", does: "Say which folder this session works in (console version of /add-dir)" },
    { cmd: "/vim", act: "x-vim", does: "Turn vim keys on or off for the prompt (console version of /vim)" },
    { cmd: "/copy", act: "x-copy", arg: ["2", "3", "4", "5"], does: "Copy the last answer, or the Nth from the end, masked (console version of /copy)" },
    { cmd: "/skills", act: "x-skills", does: "Open the command list with the session's skills (console version of /skills)" },
    { cmd: "/tasks", act: "x-tasks", does: "Show the running-work list (console version of /tasks)" },
    { cmd: "/hooks", act: "x-hooks", does: "Open the status on its hooks row (console version of /hooks)" },
    { cmd: "/diff", act: "x-diff", does: "Show the git diff for this console session's folder" },
    { cmd: "/background", act: "x-background", does: "Explain what happens when you close the console" },
    { cmd: "/bg", act: "x-background", does: "Alias for /background" },
    { cmd: "/reload-plugins", act: "x-reload-plugins", does: "Open the restart confirmation to reload plugins" },
    { cmd: "/btw", act: "x-btw", does: "Open Quick Ask for a side question (console version of /btw)" },
    { cmd: "/plan", act: "x-plan", does: "Switch to Plan, then send the text after it (console version of /plan)" },
    { cmd: "/restart", act: "x-restart", does: "Restart this console session (asks first)" },
    { cmd: "/stop", act: "x-stop", does: "Stop this console session (asks first)" },
    { cmd: "/cd", act: "x-cd", does: "Say the folder is fixed and offer a new session in the folder typed" },
    { cmd: "/gc", act: "x-gc", arg: ["terminal"], does: "List the console's own commands; /gc terminal carries this session on in a terminal" }
  ].forEach(function (c) { GTCON.CONSOLE_CMDS.push(c); });
  // /copy takes any word (a bad one is answered here, never sent); /btw, /gc, /plan and /cd take the rest of the line
  (function () {
    var plainCmd = GTCON.consoleCommand;
    GTCON.consoleCommand = function (line) {
      var m = /^\s*\/(copy|btw|gc|plan|cd)(?:\s+([\s\S]*?))?\s*$/i.exec(String(line || ""));
      if (m && (m[1].toLowerCase() !== "copy" || !/\s/.test(m[2] || ""))) {
        var w = m[1].toLowerCase();
        return { cmd: "/" + w, act: "x-" + w, open: "", arg: w === "copy" ? String(m[2] || "").toLowerCase() : String(m[2] || "") };
      }
      return plainCmd(line);
    };
  }());
  (function () {
    var plainRun = runConsoleCommand;
    runConsoleCommand = function (c) {
      var h = XCMD[c.act];
      if (!h) { plainRun(c); return; }
      sayStatus(c.cmd + " ran in the console; nothing was sent to the model.", true);
      h(c);
    };
  }());
  // Claude Code's own commands that are sent on (to the session, or to an attached terminal). Without them in the
  // list "/context" only matched /gt-context, and Enter took that instead of what was typed (owner, 2026-12-01).
  var CC_CMDS = [["context", "show what fills the context"], ["cost", "show this session's cost"], ["usage", "show plan usage"],
    ["model", "change the model"], ["effort", "change the effort"], ["clear", "start the conversation again"],
    ["compact", "summarise the conversation to free context"], ["exit", "end the session"], ["init", "write a CLAUDE.md"],
    ["review", "review a pull request"], ["security-review", "review pending changes for security"]].map(function (c) { return { cmd: "/" + c[0], does: "Claude Code: " + c[1] }; });
  // One row of the list, weighed. src: 0 = the console's own (mine), 1 = CC_CMDS, 2 = served. rank: 0 the exact name typed,
  // 1 own name starts with the word, 2 name contains the word, 3 everything else, 4 a script entry (always last).
  function ccItem(c, src, i, word, w) {
    var row = {}, k;
    for (k in c) { if (Object.prototype.hasOwnProperty.call(c, k)) { row[k] = c[k]; } }
    var low = String(c.cmd).toLowerCase();
    var script = src === 2 && low.charAt(0) !== "/";
    var name = low.charAt(0) === "/" ? low.slice(1) : low;
    var at = name.indexOf(":"), plugin = at < 0 ? "" : name.slice(0, at), own = at < 0 ? name : name.slice(at + 1);
    var gtName = own.indexOf("gt-") === 0, bare = gtName ? own.slice(3) : own;
    var rank = 3;
    if (script) { rank = 4; }
    else if (low === word) { rank = 0; }
    else if (own.indexOf(w) === 0 || bare.indexOf(w) === 0) { rank = 1; }
    else if (name.indexOf(w) >= 0) { rank = 2; }
    row.tag = src === 0 ? "console" : (script ? "terminal" : "session");
    return { row: row, low: low, rank: rank, i: i, bare: bare,
      group: src === 0 ? 0 : (src === 1 ? 1 : ((gtName || plugin === "gt") ? 2 : 3)) };
  }
  function ccOrder(a, b) {
    if (a.rank !== b.rank) { return a.rank - b.rank; }
    if (a.rank === 1 || a.rank === 2) {
      if (a.group !== b.group) { return a.group - b.group; }
      if (a.group >= 2) {
        if (a.bare.length !== b.bare.length) { return a.bare.length - b.bare.length; }
        if (a.bare !== b.bare) { return a.bare < b.bare ? -1 : 1; }
        if (a.low !== b.low) { return a.low < b.low ? -1 : 1; }
      }
    }
    return a.i - b.i;
  }
  // -> the list's items, each a copy with a `tag` (console, session or terminal). Order: the exact name typed; own name
  // starts with the word; name contains the word; the rest the server sent; script entries last. A repeated cmd is dropped.
  function ccList(q, mine, served) {
    var word = q.trim().split(/\s+/)[0].toLowerCase();
    var w = word.charAt(0) === "/" ? word.slice(1) : word;
    var seen = {}, items = [];
    function add(list, src) {
      list.forEach(function (c) {
        var it = ccItem(c, src, items.length, word, w);
        if (seen[it.low]) { return; }
        seen[it.low] = true;
        items.push(it);
      });
    }
    add(mine, 0);
    add(CC_CMDS.filter(function (c) { return c.cmd.indexOf(word) === 0; }), 1);
    add(served, 2);
    items.sort(ccOrder);
    return items.map(function (it) { return it.row; });
  }
