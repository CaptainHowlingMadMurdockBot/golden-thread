"use strict";
// ---- the approval dialog (0.23.0; owner, 2026-11-17) --------------------------------------------------------------
// A Console's approval request is shown in the browser's own modal dialog (<dialog>, showModal()), opened by the TOP
// page: the workbench for the consoles in its frames, the Console page itself when it is no frame. The browser draws
// a modal dialog in its top layer, above everything else of the page, and makes the rest of the page inert. One
// request shows at a time; the others wait in line. The words are built here from the request's DATA, with
// textContent, never from a node of the Console. ONE guard: Allow and Deny are taken only once this page has been
// visible for ARM_MS since the request was shown, or since the browser tab was seen again; and a key that repeats
// (a held key) decides nothing. Stop (end the session) and Esc (stop the turn) are never held. Not defended: a script inside the page, another
// application's window over the browser, a user style sheet.
// gt-pure:card-begin -- no DOM in here: tests/test_gt_ui_card_row.py runs this block in node when it can.
var GTDLG = (function () {
  var ARM_MS = 700;                               // visible this long before Allow or Deny is taken
  var STALE_MS = 5000;                            // a request its Console has not repeated for this long is let go
  function hex(c) { var h = c.toString(16).toUpperCase(); return "0000".slice(h.length) + h; }
  // a character that draws nothing or changes the order the others are drawn in: a control character (a line break
  // and a tab are kept), a zero-width or filler character, a direction mark, half of a pair
  function odd(c) {
    return (c < 0x20 && c !== 0x0A && c !== 0x09) || (c >= 0x7F && c <= 0x9F) || c === 0xAD || c === 0x61C || c === 0x115F ||
      c === 0x1160 || c === 0x180E || (c >= 0x200B && c <= 0x200F) || (c >= 0x2028 && c <= 0x202E) ||
      (c >= 0x2060 && c <= 0x206F) || c === 0x3164 || c === 0xFEFF || c === 0xFFA0 || (c >= 0xFFF9 && c <= 0xFFFB) ||
      (c >= 0xD800 && c <= 0xDFFF);
  }
  // text as it is shown: every such character is written out as its code (‮), so it is seen and reorders nothing
  function clean(v) {
    var s = v === undefined || v === null ? "" : String(v), out = "", i, c, n, cp;
    for (i = 0; i < s.length; i++) {
      c = s.charCodeAt(i);
      n = c >= 0xD800 && c <= 0xDBFF && i + 1 < s.length ? s.charCodeAt(i + 1) : 0;
      if (n >= 0xDC00 && n <= 0xDFFF) {
        cp = (c - 0xD800) * 0x400 + (n - 0xDC00) + 0x10000;
        out += cp >= 0xE0000 && cp <= 0xE0FFF ? "\\u{" + cp.toString(16).toUpperCase() + "}" : s.charAt(i) + s.charAt(i + 1);
        i += 1;
      } else { out += odd(c) ? "\\u" + hex(c) : s.charAt(i); }
    }
    return out;
  }
  var MAIN = ["command", "file_path", "path", "pattern", "url", "query", "prompt"];   // what the server's summary quotes
  var KEPT = "_truncated";                         // the server's name for an input it kept only the start of
  function plainText(v) {
    if (typeof v === "string") { return v; }
    try { return String(JSON.stringify(v, null, 2)); } catch (e) { return "(this part cannot be shown)"; }
  }
  // the action as it is shown: {head, fields}. head is the summary, with the whole main value in place of the copy of it
  // (often cut) that the summary holds, so a command reads once, with its real line breaks. Every other part of the input
  // is a field of its own, drawn as a node of its own: no text in one value can pass for the name of another. Nothing is
  // cut for length here.
  function action(summary, input) {
    var raw = summary === undefined || summary === null ? "" : String(summary), head = raw, used = null, i, m, said, cut;
    var obj = input && typeof input === "object" && !Array.isArray(input) ? input : null, fields = [];
    for (i = 0; obj && i < MAIN.length && used === null; i++) { if (typeof obj[MAIN[i]] === "string") { used = MAIN[i]; } }
    m = used === null ? null : /^[^:\n]{1,128}: /.exec(raw);
    if (m) {
      said = raw.slice(m[0].length);
      cut = / \[cut\]$/.test(said);
      if (cut) { said = said.slice(0, -6); }
      if (cut ? obj[used].indexOf(said) === 0 : obj[used] === said) { head = m[0] + obj[used]; } else { m = null; }
    }
    if (obj) {
      Object.keys(obj).forEach(function (k) {
        if (m && k === used) { return; }
        fields.push([k === KEPT ? "input (the server keeps only its start; the rest is not in this dialog)" : clean(k), clean(plainText(obj[k]))]);
      });
    } else if (input !== undefined && input !== null) { fields.push(["input", clean(plainText(input))]); }
    return { head: clean(head), fields: fields };
  }
  // the words of a request of this kind; ask: the Console's plain words for a tool ("Run a command"), or ""
  function words(kind, ask) {
    if (kind === "question") {
      return { head: "Claude asks you a question", allow: "Send answer", deny: "Decline",
               rule: "Pick an answer for each question. No answer in time declines. Esc stops this turn; the session stays." };
    }
    if (kind === "plan") {
      return { head: "Claude asks you to approve a plan", allow: "Approve plan", deny: "Keep planning",
               rule: "Approve plan lets Claude start on it; Keep planning sends it back. No answer in time keeps planning. Esc stops this turn; the session stays." };
    }
    return { head: ask ? "Claude wants to " + ask.charAt(0).toLowerCase() + ask.slice(1) : "Claude wants to use a tool",
             allow: "Allow once", deny: "Deny",
             rule: "Allow once lets this one call run. No answer in time is a deny. Esc stops this turn; the session stays." };
  }
  // THE guard. armAt: when the request was shown on a visible page, or the page was seen again (null while hidden)
  function armed(armAt, now, visibility) {
    return visibility === "visible" && typeof armAt === "number" && typeof now === "number" && now - armAt >= ARM_MS;
  }
  function mmss(s) {
    s = Math.max(0, Math.round(s));
    var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), p = function (n) { return (n < 10 ? "0" : "") + n; };
    return (h ? h + ":" + p(m) : String(m)) + ":" + p(s % 60);
  }
  function list(v) { return Array.isArray(v) ? v : []; }
  // the rows of an exact request, [[name, text], ...] as the server wrote them, or null. They are printed as they came:
  // nothing here changes, joins or reorders them
  function exact(v) {
    return Array.isArray(v) && v.length > 0 && v.every(function (r) {
      return Array.isArray(r) && r.length === 2 && typeof r[0] === "string" && typeof r[1] === "string";
    }) ? v : null;
  }
  // SHA-256 (hex) of the rows as received, the same as the server's rows_sha: it goes back with an Allow
  function seal(rows) {
    return Promise.resolve().then(function () { return crypto.subtle.digest("SHA-256", new TextEncoder().encode(JSON.stringify(rows))); })
      .then(function (b) { return Array.prototype.map.call(new Uint8Array(b), function (x) { return (x < 16 ? "0" : "") + x.toString(16); }).join(""); });
  }
  // What a Console sent -> the request as the dialog shows it; null when it is no request.
  // d: {id, kind, tool, summary, input, rows, whole, reason, agent, path, expires, name, ask, why, preset, many, def, locked, n, note}
  // whole with rows: they are exactly what runs, and only then is there an Allow. Else `input` (cleaned here) is shown
  function request(d) {
    if (!d || typeof d !== "object" || typeof d.id !== "string" || !d.id || d.id.length > 200) { return null; }
    var kind = d.kind === "question" || d.kind === "plan" ? d.kind : "tool", input = d.input && typeof d.input === "object" ? d.input : {};
    var rows = d.whole === true ? exact(d.rows) : null;
    // a suspected credential comes without its rows: they are fetched when the person asks ("Show it")
    var secret = d.open_first === true, hidden = secret && d.whole === true && (d.rows === undefined || d.rows === null);
    var shown = kind === "tool" && !rows ? action(d.summary, d.input) : { head: "", fields: [] }, r = { id: d.id, kind: kind, name: clean(d.name), tool: clean(d.tool) || "?", agent: clean(d.agent), path: clean(d.path),
             folder: clean(typeof d.folder === "string" ? Array.from(d.folder).slice(0, 80).join("") : ""),
             session_id: clean(typeof d.session_id === "string" ? Array.from(d.session_id).slice(0, 8).join("") : ""),
             preset: clean(d.preset) || "?", why: clean(d.why), ask: kind === "tool" ? clean(d.ask) : "", note: clean(d.note),
             expires: typeof d.expires === "number" && isFinite(d.expires) ? d.expires : null, many: d.many === true,
             def: d.def === "deny" ? "deny" : "allow", locked: d.locked === true, n: typeof d.n === "number" ? d.n : 0,
             action: shown.head, fields: shown.fields, rows: rows, open_first: secret, hidden: hidden, whole: rows !== null || hidden, cut: rows === null && !hidden, reason: clean(d.reason),
             plan: kind === "plan" && !rows ? clean(input.plan || d.summary || "") : "",
             questions: kind !== "question" ? [] : list(input.questions).map(function (q) {
               q = q && typeof q === "object" ? q : {};
               return { raw: String(q.question || ""), text: clean((q.header ? q.header + ": " : "") + (q.question || "")),
                        multi: !!q.multiSelect, options: list(q.options).map(function (o) {
                          o = o && typeof o === "object" ? o : {};
                          return { raw: String(o.label || ""), text: clean(o.label || ""), more: o.description ? clean(o.description) : "" };
                        }) };
             }) };
    return r;
  }
  // the answers picked: checked[i][k] says whether option k of question i is picked -> {question: "label, label"},
  // or null until every question has an answer
  function answers(questions, checked) {
    var out = {}, ok = questions.length > 0;
    questions.forEach(function (q, i) {
      var got = q.options.filter(function (o, k) { return !!(checked[i] || [])[k]; }).map(function (o) { return o.raw; });
      if (!got.length) { ok = false; } else { out[q.raw] = got.join(", "); }
    });
    return ok ? out : null;
  }
  return { ARM_MS: ARM_MS, STALE_MS: STALE_MS, clean: clean, action: action, words: words, armed: armed, mmss: mmss,
           request: request, exact: exact, seal: seal, answers: answers };
})();
// gt-pure:card-end
// The shell every gt_ui page shares. Text goes in with textContent only; nothing is ever parsed as markup.
window.GTUI = (function () {
  var token = new URLSearchParams(location.hash.slice(1)).get("t") || "";
  var page = document.body.getAttribute("data-page") || "";
  // "" the workbench (this document holds no page: each page runs in a frame of its own); "tab" a page in a
  // tab's frame; "panel" the console in the workbench's bottom panel
  var embed = document.body.getAttribute("data-embed") || "";
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) { e.className = cls; }
    if (text !== undefined && text !== null) { e.textContent = String(text); }
    return e;
  }
  function clear(node) { while (node.firstChild) { node.removeChild(node.firstChild); } }
  function notice(text, tone) {
    var n = document.getElementById("gt-notice");
    n.className = "notice" + (tone ? " tone-" + tone : "");
    n.textContent = String(text || "");
    n.hidden = !text;
  }
  function link(id) { return "/p/" + encodeURIComponent(id) + "#t=" + encodeURIComponent(token); }
  function reply(r) {
    return r.json().catch(function () { return { error: "an unreadable reply" }; }).then(function (j) {
      if (!r.ok) { throw new Error(j.error || ("HTTP " + r.status)); }
      return j;
    });
  }
  function api(path, signal) {
    return fetch(path, { headers: { "X-GT-UI-Token": token }, credentials: "omit", cache: "no-store",
                         signal: signal }).then(reply);
  }
  function propose(kind, payload) {
    return fetch("/api/propose", {
      method: "POST", credentials: "omit", cache: "no-store",
      headers: { "X-GT-UI-Token": token, "Content-Type": "application/json" },
      body: JSON.stringify({ page: page, kind: kind, payload: payload })
    }).then(reply);
  }
  function post(path) {
    // An action route that takes no data from the page (an empty body), e.g. /api/open-terminal.
    return fetch(path, {
      method: "POST", credentials: "omit", cache: "no-store",
      headers: { "X-GT-UI-Token": token, "Content-Type": "application/json" }, body: "{}"
    }).then(reply);
  }
  function send(path, body) {
    // A POST whose reply is read whatever its status: -> {status, data}. The presence gate answers 200 with
    // ok false for a check that did not pass, and 423 when the page is locked.
    return fetch(path, {
      method: "POST", credentials: "omit", cache: "no-store",
      headers: { "X-GT-UI-Token": token, "Content-Type": "application/json" }, body: JSON.stringify(body || {})
    }).then(function (r) {
      return r.json().catch(function () { return { error: "an unreadable reply" }; })
        .then(function (j) { return { status: r.status, data: j }; });
    });
  }
  function read(path, ms) {
    // ms: give up on a reply that has not arrived in this time (a request that never settles stops a poll)
    var opts = { headers: { "X-GT-UI-Token": token }, credentials: "omit", cache: "no-store" }, timer = null;
    if (ms > 0) {
      var stop = new AbortController();
      opts.signal = stop.signal;
      timer = setTimeout(function () { stop.abort(); }, ms);
    }
    function done() { if (timer) { clearTimeout(timer); } }
    return fetch(path, opts)
      .then(function (r) {
        return r.json().catch(function () { return { error: "an unreadable reply" }; })
          .then(function (j) { return { status: r.status, data: j }; });
      })
      .then(function (v) { done(); return v; }, function (e) { done(); throw e; });
  }
  function commands(box, list) {
    if (list && list.length) { box.appendChild(el("pre", "cmd", list.join("\n"))); }
  }
  function spinner(button, words) {
    clear(button);
    button.appendChild(el("span", "gt-spin"));
    button.appendChild(el("span", null, words));
  }
  // The lock card: ONE click (J9b, no Touch ID) unlocks the page for this browser session.
  // Nothing here can unlock by itself: the server decides, from the native check, and keeps the unlock in memory.
  function lockCard(host, opts) {
    opts = opts || {};
    clear(host);
    var card = el("section", "lockcard");
    card.setAttribute("aria-labelledby", "gt-lock-h");
    var h = el("h2", null, opts.title || "This page is locked");
    h.id = "gt-lock-h";
    var why = el("p", "muted", opts.why || "One click shows every gt_ui page, in every window of this console, until it locks (after a while with no activity).");
    var say = el("p", "gt-say");
    say.setAttribute("role", "status");
    say.setAttribute("aria-live", "polite");
    var cmds = el("div");
    var row = el("div", "row");
    var b = el("button", "primary", opts.button || "Show page");
    b.type = "button";
    row.appendChild(b);
    card.appendChild(h);
    card.appendChild(why);
    card.appendChild(row);
    card.appendChild(say);
    card.appendChild(cmds);
    host.appendChild(card);
    var label = opts.button || "Show page";
    var timer = null, offered = null;
    // What the page says once the unlock passed (opts.onUnlocked's second argument): the card never stays
    // half-done. say(text, tone) tells why the page did not open; offer(text, fn) makes the button the one
    // action that fixes it (reload, reconnect); again() puts the unlock itself back on the button.
    var after = {
      say: function (text, tone) { say.className = "gt-say" + (tone ? " " + tone : ""); say.textContent = String(text || ""); },
      offer: function (text, fn) { clearInterval(timer); offered = fn; b.dataset.mode = "offer"; idle(text); },
      again: function () { show({ presence: { ready: true, label: label } }); },
      commands: function (list) { clear(cmds); commands(cmds, list); }
    };
    function idle(text) {
      clear(b);
      b.textContent = text;
      b.disabled = false;
      card.removeAttribute("aria-busy");
    }
    function wait(seconds, text) {
      var left = Math.max(1, Math.round(seconds));
      b.disabled = true;
      clearInterval(timer);
      timer = setInterval(function () {
        left -= 1;
        if (left <= 0) { clearInterval(timer); idle(text); } else { b.textContent = text + " (" + left + " s)"; }
      }, 1000);
      b.textContent = text + " (" + left + " s)";
    }
    function show(g) {
      // J9b: the click is the unlock; no presence check, so nothing here waits on gt unlock or Touch ID
      clear(cmds);
      h.textContent = opts.title || "This page is locked";
      b.dataset.mode = "unlock";
      idle(label);
    }
    function opened(g) {
      // the unlock passed: the button and aria-busy are reset at once, whatever the page does next. By default
      // the button reads the lock again (and opens the page if it is still unlocked); the page may say why it
      // did not open and offer a better action through `after`.
      b.dataset.mode = "check";
      idle("Open the page");
      if (opts.onUnlocked) { opts.onUnlocked(g || {}, after); }
    }
    function check() {
      read("/api/gate").then(function (r) {
        if (r.status !== 200) { say.className = "gt-say warn"; say.textContent = r.data.error || "The page could not read its lock."; return; }
        if (r.data.unlocked && opts.onUnlocked) { opened(r.data); return; }
        show(r.data);
      }).catch(function () { say.className = "gt-say warn"; say.textContent = "The page could not reach its server."; });
    }
    b.addEventListener("click", function () {
      if (b.dataset.mode === "offer" && offered) { var fn = offered; offered = null; say.textContent = ""; fn(after); return; }
      if (b.dataset.mode !== "unlock") { say.textContent = ""; check(); return; }
      b.disabled = true;
      card.setAttribute("aria-busy", "true");
      spinner(b, "Opening");
      say.className = "gt-say";
      say.textContent = "";
      clear(cmds);
      send("/api/unlock", {}).then(function (r) {
        var d = r.data || {};
        if (r.status === 200 && d.ok === true && d.state === "passed") {
          say.className = "gt-say good";
          say.textContent = "Unlocked for this browser session.";
          opened(d.gate);
          return;
        }
        say.className = "gt-say warn";
        say.textContent = d.message || d.error || ("Not unlocked (HTTP " + r.status + ").");
        commands(cmds, d.commands);
        if (d.state === "not_enabled") { show(d.gate || { presence: { state: "not_enabled", commands: d.commands, message: d.message } }); return; }
        if (d.retry_in) { idle("Try again"); wait(d.retry_in, "Try again"); return; }
        idle("Try again");
      }).catch(function () {
        say.className = "gt-say warn";
        say.textContent = "The page lost its server while waiting; nothing was unlocked. Try again.";
        idle("Try again");
      });
    });
    check();
    return { refresh: check };
  }
  // A change: the server hashes the exact payload (prepare), then a presence check whose dialog names that
  // hash applies exactly what was hashed (apply). opts.done(result) is called once with the outcome.
  // opts.prepared(status) is called when prepare answers or refuses (0 when the server was not reached).
  // opts.sentences: the change's lines are sentences, shown as a list that wraps, not as a fixed-width box.
  // A PREFERENCE (prepare answers presence: false; the notification and hint-bar settings, owner ruling 2026-11-21)
  // asks no one: it is applied as soon as it is prepared, and nothing here says Touch ID.
  function change(box, kind, payload, opts) {
    opts = opts || {};
    clear(box);
    var wrap = el("div", "gt-confirm");
    var say = el("p", "gt-say");
    say.setAttribute("role", "status");
    say.setAttribute("aria-live", "polite");
    var hash = el("p", "gt-hash");
    var cmds = el("div");
    var row = el("div", "row");
    var go = el("button", "primary", "Confirm with Touch ID");
    go.type = "button";
    var no = el("button", null, "Cancel");
    no.type = "button";
    row.appendChild(go);
    row.appendChild(no);
    wrap.appendChild(say);
    wrap.appendChild(hash);
    wrap.appendChild(row);
    wrap.appendChild(cmds);
    box.appendChild(wrap);
    var label = "Touch ID";
    var sha = "";
    function finish(result) { if (opts.done) { opts.done(result); } }
    function prepare() {
      go.disabled = true;
      say.className = "gt-say";
      say.textContent = "Preparing the change…";
      send("/api/change/prepare", { kind: kind, payload: payload }).then(function (r) {
        var d = r.data || {};
        if (opts.prepared) { opts.prepared(r.status); }
        if (r.status === 423) { finish({ locked: true, gate: d.gate }); return; }
        if (r.status !== 200) { say.className = "gt-say warn"; say.textContent = "Not changed: " + (d.error || ("HTTP " + r.status)); commands(cmds, d.problems); go.hidden = true; return; }
        sha = d.sha256;
        if (d.presence === false) { plain = true; say.textContent = "Changing: " + d.summary + "…"; go.hidden = true; apply(); return; }
        label = ((d.gate || {}).presence || {}).label || label;
        say.textContent = d.summary + ". The " + label + " dialog will name this change; nothing changes unless you confirm it there.";
        hash.textContent = "change sha256 " + sha;
        clear(cmds);
        if (opts.sentences) { sentences(cmds, d.changes); } else { commands(cmds, d.changes); }
        clear(go);
        go.textContent = "Confirm with " + label;
        go.disabled = false;
      }).catch(function () {
        if (opts.prepared) { opts.prepared(0); }
        say.className = "gt-say warn";
        say.textContent = "Not changed: the page could not reach its server.";
      });
    }
    var plain = false;                                 // a preference: no dialog, so no dialog words
    go.addEventListener("click", function () {
      if (!sha) { prepare(); return; }
      apply();
    });
    function apply() {
      go.disabled = true;
      no.disabled = true;
      wrap.setAttribute("aria-busy", "true");
      if (!plain) {
        spinner(go, "Waiting for " + label);
        say.textContent = "Answer the dialog on your screen (" + label + "). It names change sha256 " + sha.slice(0, 12) + "…";
      }
      var used = sha;
      sha = "";
      send("/api/change/apply", { sha256: used }).then(function (r) {
        var d = r.data || {};
        wrap.removeAttribute("aria-busy");
        no.disabled = false;
        if (r.status === 423) { finish({ locked: true, gate: d.gate }); return; }
        if (r.status === 200 && d.ok === true && d.applied === true) {
          say.className = "gt-say good";
          say.textContent = d.message || "Done.";
          go.hidden = true;
          no.textContent = "Close";
          finish(d);
          return;
        }
        say.className = "gt-say warn";
        say.textContent = (d.message || d.error || ("Not changed (HTTP " + r.status + ").")) + " Nothing was changed.";
        commands(cmds, d.commands);
        clear(go);
        go.textContent = "Try again";
        go.hidden = false;
        go.disabled = false;
        if (d.retry_in) {
          go.disabled = true;
          setTimeout(function () { go.disabled = false; }, d.retry_in * 1000);
        }
      }).catch(function () {
        wrap.removeAttribute("aria-busy");
        no.disabled = false;
        say.className = "gt-say warn";
        say.textContent = "The page lost its server while waiting; it cannot tell whether the change was applied. Reload to see.";
      });
    }
    no.addEventListener("click", function () { clear(box); finish({ cancelled: true }); });
    prepare();
  }
  function sentences(box, list) {
    if (!list || !list.length) { return; }
    var ul = el("ul", "gt-preview-lines gt-sentences");
    list.forEach(function (line) { ul.appendChild(el("li", null, line)); });
    box.appendChild(ul);
  }
  // No secret field, ever (design 26, 3.5; wizard-ux-spec B1.3): a field is refused when it is a password field or
  // its name, id, autocomplete, label, aria-label or placeholder names a key, token, secret or password.
  // gt-pure:secret-begin
  // The same sources as gt_form's SECRET_WORDS, SECRET_CAMEL and SECRET_ALLOW (a test pins them equal): long words
  // anywhere, a bare "pass" with a trailing edge, a bare "key" with ASCII edges, a camel-case Key. The allow list of
  // honest phrases is owner-approved on 2026-11-16: each allowed only as the WHOLE text, exactly; never a bare word.
  // Owner decision 2026-11-16: a GUARDRAIL for the form tool, not a security boundary. It REFUSES only an input
  // field's name, id, label, aria-label or placeholder (secretFieldWhy, below); every other text of a form (info text,
  // titles, descriptions, choices, defaults) only WARNS. F3 MUST show the server's form warnings (or secretWordsIn on
  // those texts) as a banner: "This form asks for a secret in its instructions. Only continue if you trust who sent it."
  var SECRET_WORDS = /password|passphrase|passwd|passkey|pass[0-9]*(?![A-Za-z0-9])|secret|token|bearer|credential|(?:api|private|ssh|access|auth|openai)[ \t_-]*key|(?:^|[^A-Za-z0-9])keys?[0-9]*(?![A-Za-z0-9])/i;
  var SECRET_CAMEL = /[a-z0-9]Keys?[0-9]*(?![a-z])/;
  var SECRET_ALLOW = ["tokenizer", "Secretary", "Issue key", "Max tokens", "Sort key", "Primary key", "Key results", "Bypass the cache", "Pass count"];
  function secretWordsIn(text) {
    var s = String(text || "");
    if (SECRET_ALLOW.indexOf(s) >= 0) { return false; }
    var spaced = s.replace(/\s/g, " ");                 // every Unicode space to a plain one (never deleted)
    var views = [spaced, spaced.normalize ? spaced.normalize("NFKC") : spaced];   // NFKC: fullwidth reads as ASCII
    for (var i = 0; i < views.length; i++) {
      if (SECRET_WORDS.test(views[i]) || SECRET_CAMEL.test(views[i])) { return true; }
    }
    return false;
  }
  function secretFieldWhy(f) {
    f = f || {};
    var type = String(f.type || "").toLowerCase();
    if (type === "password") { return "a password field"; }
    var words = [f.name, f.id, f.autocomplete, f.label, f.aria, f.placeholder].map(function (w) { return String(w || ""); });
    if (/^(?:current|new)-password$|^one-time-code$/i.test(String(f.autocomplete || ""))) { return "a password field"; }
    for (var i = 0; i < words.length; i++) {
      if (secretWordsIn(words[i])) { return "a field named like a key or a password (" + words[i].slice(0, 40) + ")"; }
    }
    return "";
  }
  // gt-pure:secret-end
  // gt-wizard:begin (the preview and the field guard; node runs this block with a fake DOM)
  function fieldFacts(n) {
    var lab = "";
    if (n.labels && n.labels.length) { lab = Array.prototype.map.call(n.labels, function (l) { return l.textContent; }).join(" "); }
    else if (n.closest && n.closest("label")) { lab = n.closest("label").textContent; }
    function at(k) { return n.getAttribute(k) || n[k] || ""; }
    // a radio or a checkbox takes no typed text: its label is the words of a choice (a list item's name), not the name
    // of a field a key could be typed into. Its own name, id and aria-label are still read.
    if (/^(?:radio|checkbox)$/.test(at("type"))) { lab = ""; }
    return { type: at("type"), name: at("name"), id: n.id || "", autocomplete: at("autocomplete"), label: lab,
             aria: n.getAttribute("aria-label") || "", placeholder: at("placeholder") };
  }
  // Every page that shows a wizard screen calls this after building it. An offending field is taken out of the
  // page before anything can be typed into it, then this throws (a bug, never a state to run in).
  function assertNoSecretFields(root) {
    var bad = [];
    var nodes = (root || document).querySelectorAll("input, textarea, select, [contenteditable]");
    Array.prototype.forEach.call(nodes, function (n) {
      var why = secretFieldWhy(fieldFacts(n));
      if (why) { bad.push(why); if (n.parentNode) { n.parentNode.removeChild(n); } }
    });
    if (bad.length) { throw new Error("refused " + bad.length + " secret field(s): " + bad.join("; ")); }
    return true;
  }
  // A wizard's preview (wizard-ux-spec F3): the change lines, the diff, the short hash the dialog names, and the
  // route's one button. `prepared` is /api/change/prepare's answer. "direct" applies here and "terminal" opens a
  // Terminal, both after a presence check that names the hash; "command" (gt unlock off, or no Touch ID here)
  // copies what the server gave to paste yourself. opts: {title, applyLabel, notes[], done(result), back()}.
  function preview(box, prepared, opts) {
    opts = opts || {};
    var d = prepared || {};
    clear(box);
    var wrap = el("div", "gt-confirm gt-preview");
    if (opts.title) { var h = el("h3", null, opts.title); h.tabIndex = -1; wrap.appendChild(h); }
    var lines = (d.changes || []).concat(opts.notes || []);
    if (lines.length) {
      var ul = el("ul", "gt-preview-lines");
      lines.forEach(function (l) { ul.appendChild(el("li", null, l)); });
      wrap.appendChild(ul);
    }
    if ((d.diff || []).length) {
      wrap.appendChild(el("pre", "cmd gt-preview-diff", d.diff.join("\n")));
    }
    var hash = el("p", "gt-hash", "Change " + String(d.short || d.sha256 || "").slice(0, 8));
    wrap.appendChild(hash);
    var say = el("p", "gt-say");
    say.setAttribute("role", "status");
    say.setAttribute("aria-live", "polite");
    var cmds = el("div");
    var row = el("div", "row");
    var label = ((d.gate || {}).presence || {}).label || "Touch ID";
    var route = d.route === "direct" || d.route === "terminal" ? d.route : "command";
    var go = el("button", "primary");
    go.type = "button";
    go.textContent = route === "command" ? "Copy" : route === "terminal" ? "Start in Terminal (" + label + ")" :
                     (opts.applyLabel || "Apply") + " (" + label + ")";
    row.appendChild(go);
    if (opts.back) {
      var back = el("button", null, "Back");
      back.type = "button";
      back.addEventListener("click", function () { opts.back(); });
      row.appendChild(back);
    }
    if (route === "command") {
      if (d.copy_note) { wrap.appendChild(el("p", "muted", d.copy_note)); }
      else { wrap.appendChild(el("p", "muted", label + " cannot confirm this here (gt unlock is off, or this computer has no " + label + "), so copy it and make the change yourself.")); }
      commands(cmds, d.commands);
    }
    wrap.appendChild(row);
    wrap.appendChild(say);
    wrap.appendChild(cmds);
    box.appendChild(wrap);
    function finish(r) { if (opts.done) { opts.done(r); } }
    go.addEventListener("click", function () {
      if (route === "command") {
        var text = (d.commands || []).join("\n");
        var ok = function () { say.className = "gt-say good"; say.textContent = "Copied."; };
        var no = function () { say.className = "gt-say warn"; say.textContent = "Copy did not work here: select the text above and copy it."; };
        if (navigator.clipboard && navigator.clipboard.writeText) { navigator.clipboard.writeText(text).then(ok, no); } else { no(); }
        return;
      }
      go.disabled = true;
      wrap.setAttribute("aria-busy", "true");
      spinner(go, "Waiting for " + label);
      say.className = "gt-say";
      say.textContent = "Answer the dialog on your screen (" + label + "). It names change " + String(d.sha256 || "").slice(0, 12) + "…";
      send("/api/change/apply", { sha256: d.sha256 }).then(function (r) {
        var a = r.data || {};
        wrap.removeAttribute("aria-busy");
        if (r.status === 200 && a.ok === true && a.applied === true) {
          go.hidden = true;
          say.className = "gt-say good";
          say.textContent = a.message || "Done.";
          finish(a);
          return;
        }
        a.status = r.status;
        say.className = "gt-say warn";
        say.textContent = a.message || a.error || ("Not changed (HTTP " + r.status + ").");
        commands(cmds, a.commands);
        go.hidden = true;                                   // a prepared change is used once: the page prepares again
        finish(a);
      }).catch(function () {
        wrap.removeAttribute("aria-busy");
        say.className = "gt-say warn";
        say.textContent = "The page lost its server while waiting; it cannot tell whether the change was applied. Reload to see.";
        finish({ ok: false, lost: true });
      });
    });
    assertNoSecretFields(box);
    return { button: go, say: say };
  }
  // gt-wizard:end
  // A fix box (owner, 2026-11-14: "copy, then open a terminal, then paste is two steps where one should do"): the
  // command, then ONE primary button. A command shaped `python3 <gt script>/gt_*.py words` gets "Run this in a
  // terminal": the server holds it (/api/run/prepare) and shows the exact command with "Open a terminal and run
  // this?"; Run asks the server to run it (/api/run/apply), which runs it only after its own presence check
  // (Touch ID) shows the script name and every word (a command too long for it is refused). The question drawn here is not the gate. Anything else, or a server that cannot
  // confirm it, keeps "Copy command". Copy stays as a small link beside Run.
  // opts: {title (what led to it: sent for the journal), close (a Close button calls it), copyOnly (a command that is
  // a template to edit, or one the owner keeps at the terminal: Copy command only, never Run), runLabel (the Run
  // button's words), copied (what a Copy-only box says after copying, when the command is not for a terminal), done (called with the attempt's answer when it has ended; a captured dry run's plan is its `result`)}.
  // gt-pure:run-begin
  function runnable(cmd, mac) {
    var t = String(cmd || "").trim();
    if (!t || t.length > 2000 || /[\x00-\x1f\x7f]/.test(t) || !mac) { return false; }
    if (t === "llm stop") { return true; }
    if (/^llm start [A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(t)) { return true; }      // the one non-gt command; the server checks the model is in the launcher's list
    t = t.replace(/"<gt scripts>"|<gt scripts>/g, "/GT").replace(/"([^"]*)"/g, function (m, inner) { return inner.replace(/ /g, "_"); });
    var m = /^python3 +(\S+)((?: +[A-Za-z0-9_.\/:=@+,-]+)*)$/.exec(t);
    return !!m && /^\/[^'`$;|&<>\\()*?!#~%{}\[\]]*\/(?:gt_[A-Za-z0-9_]+|vault_init)\.py$/.test(m[1]);
  }
  // gt-pure:run-end
  function copyInto(text, say, words) {
    function ok() { say.className = "gt-say good"; say.textContent = words || "Copied. Paste it in a terminal and press Enter."; }
    function no() {
      var ta = el("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.className = "sr-only";
      document.body.appendChild(ta);
      ta.select();
      var good = false;
      try { good = document.execCommand("copy"); } catch (e) { good = false; }
      document.body.removeChild(ta);
      if (good) { ok(); } else { say.className = "gt-say warn"; say.textContent = "Copy did not work here: select the command above and copy it."; }
    }
    if (navigator.clipboard && navigator.clipboard.writeText) { navigator.clipboard.writeText(text).then(ok, no); } else { no(); }
  }
  function runBox(cmd, opts) {
    opts = opts || {};
    cmd = String(cmd || "");
    var wrap = el("div", "gt-run");
    wrap.appendChild(el("pre", "cmd", cmd));
    var row = el("div", "row");
    var say = el("p", "gt-say");
    say.setAttribute("role", "status");
    say.setAttribute("aria-live", "polite");
    var ask = el("div", "gt-run-ask");
    ask.hidden = true;
    var mac = /Mac/i.test(navigator.platform || navigator.userAgent || "");
    // a block with a prompt line ("$ " or "% ") is a transcript, not one command: Copy only, never Run
    var copyOnly = !!opts.copyOnly || /(?:^|\n)[ \t]*[$%] /.test(cmd);
    var can = !copyOnly && runnable(cmd, mac);
    var started = false;                               // the person clicked Run: a late tier answer changes nothing
    var WARNING = "gt does not know this command. It will run exactly as shown, as you, and can change or delete anything you can. Read it first.";
    var run = el("button", "primary gt-run-go", can ? (opts.runLabel || "Run this in a terminal") : "Copy command");
    run.type = "button";
    row.appendChild(run);
    var copy = null;
    if (can) {
      copy = el("button", "gt-link", "Copy");
      copy.type = "button";
      copy.title = "Copy the command to run it yourself";
      copy.addEventListener("click", function () { copyInto(cmd, say); });
      row.appendChild(copy);
    }
    if (opts.close) {
      var shut = el("button", null, "Close");
      shut.type = "button";
      shut.addEventListener("click", function () { opts.close(); });
      row.appendChild(shut);
    }
    wrap.appendChild(row);
    wrap.appendChild(ask);
    wrap.appendChild(say);
    function toCopy(words, tone) {
      // the server cannot run it here: Copy becomes the one primary button
      run.hidden = false;
      run.disabled = false;
      run.textContent = "Copy command";
      can = false;
      if (copy && copy.parentNode) { copy.parentNode.removeChild(copy); }
      say.className = "gt-say" + (tone ? " " + tone : "");
      say.textContent = words || "";
    }
    // J10: the server's tier for this command (verified, unknown, yourself, blocked), asked once when the box is seen
    var opener = null, asked = false;
    function openButton() {
      // the existing blank Terminal window (/api/open-terminal), to paste a copied command into
      if (opener) { return; }
      opener = el("button", null, "Open a terminal");
      opener.type = "button";
      opener.title = "Open a blank Terminal window";
      opener.addEventListener("click", function (ev) {
        if (!ev || ev.isTrusted !== true) { return; }
        opener.disabled = true;
        post("/api/open-terminal").then(function (j) {
          opener.disabled = false;
          say.className = "gt-say good";
          say.textContent = (j && j.message) || "A Terminal window opened. Paste the command there.";
        }, function (e) {
          opener.disabled = false;
          say.className = "gt-say warn";
          say.textContent = "No Terminal window opened: " + ((e && e.message) || "the page could not reach its server") + ".";
        });
      });
      row.insertBefore(opener, run.nextSibling || null);
    }
    function note(text, cls) {
      var p = el("p", cls, text);
      wrap.insertBefore(p, row);
      return p;
    }
    function block(reason) {
      // blocked or refused: the reason, and no Run button
      can = false;
      note(reason, "gt-run-why gt-run-blocked");
      if (run.parentNode) { run.parentNode.removeChild(run); }
      if (copy && copy.parentNode) { copy.parentNode.removeChild(copy); }
    }
    function tier(r) {
      var d = r && r.data;
      if (started || !r || r.status !== 200 || !d || typeof d !== "object") { return; }
      if (d.ok !== true || d.tier === "blocked") { block(String(d.reason || d.error || d.message || "This command cannot run from here.")); return; }
      if (d.tier === "yourself") {
        note(String(d.reason || "This one is for your own terminal."), "gt-run-why");
        toCopy("");
        openButton();
        return;
      }
      if (d.tier !== "verified" && d.tier !== "unknown") { return; }
      if (d.tier === "unknown") {
        note(WARNING, "gt-run-warn");
        if (typeof d.folder === "string" && d.folder) { note("It runs in " + d.folder, "gt-run-folder"); }
      }
      if (d.route !== "terminal") { toCopy(String(d.message || "This computer cannot confirm a command here; copy it instead.")); openButton(); }
    }
    function probe() {
      if (asked || !can) { return; }
      asked = true;
      var body = { command: cmd, check: true };
      if (opts.session_id) { body.session_id = String(opts.session_id).slice(0, 200); }
      if (opts.title) { body.title = String(opts.title).slice(0, 200); }
      send("/api/run/prepare", body).then(tier, function () { /* no answer: the box stays as it is */ });
    }
    if (can) {
      if (typeof IntersectionObserver === "function") {
        var seen = new IntersectionObserver(function (list) {
          if (list.some(function (e) { return e.isIntersecting; })) { seen.disconnect(); probe(); }
        });
        seen.observe(wrap);
      } else { setTimeout(probe, 0); }
    } else if (!copyOnly && !mac) { openButton(); }
    function watch(aid, tries) {
      if (!document.body.contains(wrap) || tries > 300) { return; }
      setTimeout(function () {
        read("/api/run/attempt?id=" + encodeURIComponent(aid)).then(function (r) {
          var a = r.data || {};
          if (r.status !== 200) { return; }
          if (a.state === "finished") {
            say.className = "gt-say " + (a.exit === 0 ? "good" : "warn");
            say.textContent = a.exit === 0 ? "Finished: it worked (exit 0)." : "It ended with exit " + a.exit + ": see the Terminal window for why.";
            if (opts.done) { opts.done(a); }
            return;
          }
          if (a.state === "not_finished") { say.className = "gt-say warn"; say.textContent = "It did not finish."; return; }
          watch(aid, tries + 1);
        }).catch(function () { watch(aid, tries + 5); });
      }, tries < 15 ? 2000 : 6000);
    }
    function confirmRun(d) {
      clear(ask);
      ask.appendChild(el("p", "gt-run-q", d.question || "Open a terminal and run this?"));
      ask.appendChild(el("pre", "cmd", d.display || cmd));
      var label = d.label || "Touch ID";
      ask.appendChild(el("p", "muted", label + " asks you next. Its dialog names change " + String(d.short || "").slice(0, 12) + "; nothing runs unless you confirm it there."));
      var btns = el("div", "row");
      var yes = el("button", "primary", "Run (" + label + ")");
      yes.type = "button";
      var no = el("button", null, "Cancel");
      no.type = "button";
      btns.appendChild(yes);
      btns.appendChild(no);
      ask.appendChild(btns);
      ask.hidden = false;
      run.hidden = true;
      no.addEventListener("click", function () { clear(ask); ask.hidden = true; run.hidden = false; run.disabled = false; say.textContent = "Cancelled. Nothing ran."; run.focus(); });
      var tries = 0, cur = d.sha256;
      function apply() {
        yes.disabled = true;
        no.disabled = true;
        spinner(yes, "Waiting for " + label);
        say.className = "gt-say";
        say.textContent = "Answer the " + label + " dialog on your screen.";
        send("/api/run/apply", { sha256: cur }).then(function (r) {
          var a = r.data || {};
          clear(ask);
          ask.hidden = true;
          if (r.status === 200 && a.ok === true && a.applied === true) {
            run.hidden = false;
            run.disabled = false;
            say.className = "gt-say good";
            say.textContent = a.message || "A Terminal window opened.";
            if (a.attempt) { watch(a.attempt, 0); }
            return;
          }
          if (a.state === "too_soon" && a.retry_in > 0 && a.retry_in <= 70 && tries < 2) {
            // gt unlock confirmed a moment ago and will not show a second dialog naming this request: wait out the
            // window here and ask again (the server still asks the presence check, naming this command's hash).
            tries += 1;
            var left = Math.ceil(a.retry_in);
            say.className = "gt-say";
            var tick = function () {
              if (left <= 0) {
                // the server drops a held command at every apply, pass or fail: hold it again, then ask
                send("/api/run/prepare", opts.title ? { command: cmd, title: String(opts.title).slice(0, 200) } : { command: cmd }).then(function (p) {
                  var pd = p.data || {};
                  if (p.status !== 200 || pd.ok !== true || pd.route !== "terminal") { toCopy((pd.error || pd.message || "It could not be held again") + ". Copy it instead.", "warn"); return; }
                  cur = pd.sha256;
                  apply();
                }).catch(function () { toCopy("The page could not reach its server; copy the command instead.", "warn"); });
                return;
              }
              say.textContent = "Touch ID was confirmed a moment ago. Asking again in " + left + " s.";
              left -= 1;
              setTimeout(tick, 1000);
            };
            tick();
            return;
          }
          if (r.status === 200 && a.state && a.state !== "cancelled" && a.state !== "failed" && a.state !== "timeout" && a.state !== "busy" && a.state !== "too_soon" && a.state !== "locked") {
            toCopy((a.message || a.error || "It cannot run from here.") + " Nothing ran.", "warn");
            return;
          }
          run.hidden = false;
          run.disabled = false;
          say.className = "gt-say warn";
          say.textContent = (a.message || a.error || ("Not run (HTTP " + r.status + ").")) + " Nothing ran." +
            (a.state === "locked" && (a.commands || []).length ? " " + a.commands.join(" ") : "");
        }).catch(function () {
          clear(ask);
          ask.hidden = true;
          run.hidden = false;
          run.disabled = false;
          say.className = "gt-say warn";
          say.textContent = "The page lost its server while waiting; it cannot tell whether the command started.";
        });
      }
      yes.addEventListener("click", function (ev) { if (!ev || ev.isTrusted !== true) { return; } apply(); });
      yes.focus();
    }
    run.addEventListener("click", function (ev) {
      if (!can) { copyInto(cmd, say, opts.copied); return; }
      if (!ev || ev.isTrusted !== true) { return; }        // Run needs a real click
      started = true;
      run.disabled = true;
      say.className = "gt-say";
      say.textContent = "Checking the command…";
      send("/api/run/prepare", opts.title ? { command: cmd, title: String(opts.title).slice(0, 200) } : { command: cmd }).then(function (r) {
        var d = r.data || {};
        if (r.status !== 200 || d.ok !== true) { toCopy((d.error || ("HTTP " + r.status)) + ". Copy it instead.", "warn"); return; }
        if (d.route !== "terminal") { toCopy(d.message || "This computer cannot confirm a command here; copy it instead.", "warn"); return; }
        say.textContent = "";
        confirmRun(d);
      }).catch(function () { toCopy("The page could not reach its server; copy the command instead.", "warn"); });
    });
    return wrap;
  }
  // The workbench's keys, the same in the workbench and in every frame (a frame passes them up).
  function editable(t) {
    return !!t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName || ""));
  }
  function hotkey(ev) {
    if (ev.ctrlKey && ev.shiftKey && !ev.metaKey && !ev.altKey && (ev.code === "Backquote" || ev.key === "~" || ev.key === "`")) {
      return "newconsole";
    }
    // Ctrl+N or Cmd+N opens a new Console tab, as the "+" button does (owner, 2026-11-14; checked in the clean app window,
    // where the browser hands the key to the page). Alt+N (Option+N on a Mac) does the same, for a browser that keeps
    // Ctrl/Cmd+N. Ctrl+Shift+` does too.
    if (!ev.shiftKey && ((((ev.ctrlKey || ev.metaKey) && !ev.altKey) || (ev.altKey && !ev.ctrlKey && !ev.metaKey)) &&
        (ev.code === "KeyN" || ev.key === "n" || ev.key === "N"))) {
      return "newconsole";
    }
    if ((ev.ctrlKey || ev.metaKey) && ev.shiftKey && !ev.altKey && (ev.code === "KeyP" || ev.key === "P" || ev.key === "p")) {
      return "palette";
    }
    if (ev.ctrlKey && !ev.metaKey && !ev.altKey && (ev.code === "Backquote" || ev.key === "`")) { return "panel"; }
    if ((ev.ctrlKey || ev.metaKey) && ev.shiftKey && !ev.altKey && (ev.code === "KeyE" || ev.key === "E" || ev.key === "e")) {
      return "explorer";
    }
    if ((ev.ctrlKey || ev.metaKey) && !ev.shiftKey && !ev.altKey && (ev.code === "KeyB" || ev.key === "b" || ev.key === "B")) {
      return "sidebar";
    }
    if (ev.key === "/" && !ev.ctrlKey && !ev.metaKey && !ev.altKey && !ev.defaultPrevented && !editable(ev.target)) {
      return "palette";
    }
    return null;
  }
  // Tooltips (every page and the workbench): hover or keyboard focus for 300 ms, or a long press on a touch
  // screen, shows a control's name; Esc, leaving, blur and scrolling hide it. A title moves into data-tip, so the
  // browser's own tip never doubles it.
  function tips() {
    var tip = null, timer = null, cur = null, touchAt = 0;
    var SEL = "button[title], a[title], [role=tab][title], [data-tip]";
    function hide() {
      clearTimeout(timer);
      timer = null;
      if (tip) { tip.hidden = true; }
      if (cur) { cur.removeAttribute("aria-describedby"); cur = null; }
    }
    function show(t) {
      var words = t.getAttribute("data-tip");
      if (!words || !document.body.contains(t)) { return; }
      if (!tip) { tip = el("div", "gt-tip"); tip.id = "gt-tip"; tip.setAttribute("role", "tooltip"); document.body.appendChild(tip); }
      tip.textContent = words;
      tip.hidden = false;
      cur = t;
      t.setAttribute("aria-describedby", "gt-tip");
      var r = t.getBoundingClientRect(), w = tip.offsetWidth, h = tip.offsetHeight;
      var vw = document.documentElement.clientWidth, vh = window.innerHeight;
      var top = r.bottom + 6 + h > vh - 4 ? Math.max(4, r.top - h - 6) : r.bottom + 6;
      tip.style.top = top + "px";
      tip.style.left = Math.max(4, Math.min(r.left + r.width / 2 - w / 2, vw - w - 4)) + "px";
    }
    function target(n) {
      var t = n && n.closest ? n.closest(SEL) : null;
      if (t && t.hasAttribute("title")) { t.setAttribute("data-tip", t.getAttribute("title")); t.removeAttribute("title"); }
      return t;
    }
    function later(t, ms) { hide(); if (t) { timer = setTimeout(function () { show(t); }, ms); } }
    document.addEventListener("pointerover", function (ev) {
      if (ev.pointerType === "touch") { return; }
      var t = target(ev.target);
      if (t && t !== cur) { later(t, 300); }
    });
    document.addEventListener("pointerout", function (ev) {
      var t = target(ev.target);
      if (t && (!ev.relatedTarget || !t.contains(ev.relatedTarget))) { hide(); }
    });
    document.addEventListener("pointerdown", function (ev) {
      if (ev.pointerType !== "touch") { hide(); return; }
      touchAt = Date.now();
      later(target(ev.target), 500);                      // a long press
    });
    ["pointerup", "pointercancel"].forEach(function (k) {
      document.addEventListener(k, function (ev) {
        if (ev.pointerType !== "touch") { return; }
        if (tip && !tip.hidden) { setTimeout(hide, 1500); } else { clearTimeout(timer); }
      });
    });
    document.addEventListener("focusin", function (ev) { if (Date.now() - touchAt > 800) { later(target(ev.target), 300); } });
    document.addEventListener("focusout", hide);
    document.addEventListener("keydown", function (ev) { if (ev.key === "Escape" && tip && !tip.hidden) { hide(); } }, true);
    document.addEventListener("scroll", hide, true);
  }
  try { tips(); } catch (e) { /* no tooltips: every control still has its aria-label */ }
