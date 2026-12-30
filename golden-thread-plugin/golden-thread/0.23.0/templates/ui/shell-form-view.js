// ---- the renderer (D10 4.1, 7.8). A form is drawn once a screen; typing hides and shows, it never rebuilds a control.
(function (G, F) {
  if (!G) { return; }
  var OPS = ["", "equals", "exists", "not", "all", "any"];
  var OP_WORDS = { "": "no test", equals: "equals", exists: "is filled in", not: "not", all: "all of", any: "any of" };
  var NEVER = "You type this in a Terminal at the store's own prompt; it never enters this page";
  var WARN = "This form asks for a secret in its instructions. Only continue if you trust who sent it.";
  var serial = 0, rules = null;
  function nextId() { serial += 1; return "gtf" + serial; }
  function own(o, k) { return Object.prototype.hasOwnProperty.call(o, k); }
  function isMap(v) { return v !== null && typeof v === "object" && !Array.isArray(v); }
  function copy(v) { return v === undefined ? undefined : JSON.parse(JSON.stringify(v)); }
  // a caller's per-field entry: a field may be called `constructor`
  function entry(map, id) { return map && own(map, id) ? map[id] : undefined; }
  function empty(v) { return v === undefined || v === null || v === "" || (Array.isArray(v) && !v.length); }
  // the named patterns and the token shapes: read once a page; without them the server's check still stands
  function loadRules() {
    if (!rules) { rules = G.api("/api/form/patterns").then(function (d) { return d || {}; }, function () { rules = null; return {}; }); }
    return rules;
  }
  function filled(text, answers) {                 // {{form.X}} -> the answer, or null when one is not there
    var missing = false;
    var out = String(text).replace(/\{\{\s*form\.([a-z][a-z0-9_]*)\s*\}\}/g, function (m, id) {
      if (!own(answers, id)) { missing = true; return ""; }
      return String(answers[id]);
    });
    return missing ? null : out;
  }
  function option(select, value, label) {
    var o = G.el("option", null, label);
    o.value = value;
    select.appendChild(o);
    return o;
  }
  function rows(list) {                            // choices and source items alike -> [{value, label}]
    return (list || []).map(function (c) {
      return isMap(c) ? { value: c.value, label: String(c.label || c.value) } : { value: c, label: String(c) };
    });
  }
  function refText(s) { return String(s).replace(/^\{\{/, "").replace(/\}\}$/, ""); }

  // ---- the condition editor's tree: {op, left, right, kids}; an operand is {pick, raw, lit}
  function operandOf(x) {
    if (typeof x === "string" && /^\{\{.*\}\}$/.test(x)) { return { pick: x }; }
    return { pick: "=", raw: x, lit: typeof x === "string" ? x : JSON.stringify(x) };
  }
  function nodeOf(c) {
    var op = isMap(c) ? Object.keys(c)[0] : undefined;
    if (OPS.indexOf(op) < 1) { return { op: "" }; }
    if (op === "equals") { return { op: op, left: operandOf(c[op][0]), right: operandOf(c[op][1]) }; }
    if (op === "exists") {
      var path = String(c[op]);
      return { op: op, left: { pick: /^\{\{.*\}\}$/.test(path) ? path : "{{" + path + "}}", raw: path, loaded: true } };
    }
    if (op === "not") { return { op: op, kids: [nodeOf(c[op])] }; }
    return { op: op, kids: (c[op] || []).map(nodeOf) };
  }
  function operandValue(o) {
    if (o.pick === "=") { return o.raw !== undefined ? o.raw : (o.lit ? o.lit : undefined); }
    return o.pick ? o.pick : undefined;
  }
  function condOf(n) {                             // undefined while any part is unfinished
    var out = {}, a, b;
    if (n.op === "equals") {
      a = operandValue(n.left);
      b = operandValue(n.right);
      if (a === undefined || b === undefined) { return undefined; }
      out.equals = [a, b];
    } else if (n.op === "exists") {
      if (!n.left.pick || n.left.pick === "=") { return undefined; }
      out.exists = n.left.loaded ? n.left.raw : n.left.pick;
    } else if (n.op === "not" || n.op === "all" || n.op === "any") {
      var kids = n.kids.map(condOf);
      if (!kids.length || kids.some(function (k) { return k === undefined; })) { return undefined; }
      out[n.op] = n.op === "not" ? kids[0] : kids;
    } else { return undefined; }
    return out;
  }
  function leaves(n) {
    return n.kids ? n.kids.reduce(function (sum, k) { return sum + leaves(k); }, 0) : 1;
  }

  G.form = function (box, def, opts) {
    opts = opts || {};
    var fields = def.fields || [], readonly = !!opts.readonly;
    var narrow = opts.narrow !== undefined ? !!opts.narrow : !!(window.matchMedia && window.matchMedia("(max-width: 599px)").matches);
    var held = Object.create(null), byId = Object.create(null), views = Object.create(null), reads = {}, table = {}, shapes = [];
    var seenErrors = Object.create(null), serverErrors = Object.create(null), state = { answers: {}, problems: [], visible: {} };
    // kept for the whole form, not the screen on show: the builder editors' state, and what each list was read for
    var trees = Object.create(null), binds = Object.create(null), readFor = Object.create(null);
    var at = 0, key = null, busy = false, closed = false, primary = null;
    var root = G.el("div", "gt-form"), head = null, body = null, say = null, row = null;
    fields.forEach(function (f) {
      byId[f.id] = f;
      var given = entry(opts.values, f.id);
      if (given === undefined || f.type === "info" || (f.type === "secret" && !stored(given))) { return; }
      held[f.id] = copy(given);
    });

    function given() {
      var out = {};
      Object.keys(held).forEach(function (id) { if (!empty(held[id])) { out[id] = held[id]; } });
      return out;
    }
    function recheck() {
      state = F.check(def, given(), { patterns: table, shapes: shapes, taken: opts.taken });
    }
    function answers() {
      var all = given(), out = {};
      Object.keys(all).forEach(function (id) { if (state.visible[id] && byId[id].type !== "info") { out[id] = copy(all[id]); } });
      return out;
    }
    // the only value a secret field takes from the caller: where it is stored, and whether it is there
    function stored(v) { return own(F.check({ fields: [{ id: "x", type: "secret" }] }, { x: v }, {}).answers, "x"); }
    // an editor the person started and has not finished: it is never left out quietly
    function unfinished(id) {
      if (trees[id] && trees[id].op !== "" && condOf(trees[id]) === undefined) { return "finish every test"; }
      if (binds[id] && binds[id].mode && held[id] === undefined) { return "finish this: type a value or pick a result"; }
      return "";
    }
    // what a shown field's problem is: the unfinished editor first, then the server's word, then the page's check
    function problemOf(id) {
      var f = byId[id], half = unfinished(id);
      if (!state.visible[id] || f.type === "info" || f.type === "secret") { return ""; }
      if (half) { return half; }
      if (own(serverErrors, id)) { return serverErrors[id]; }
      var hit = state.problems.filter(function (p) { return p.field === id; })[0];
      return hit ? hit.why : "";
    }
    function paint(id) {
      var v = views[id], why = seenErrors[id] || own(serverErrors, id) ? problemOf(id) : "";
      if (!v || !v.error) { return; }
      v.error.textContent = why;
      v.controls.forEach(function (c) {
        if (why) { c.setAttribute("aria-invalid", "true"); } else { c.removeAttribute("aria-invalid"); }
      });
    }
    // the arguments a list is read with, from the answers now; "" while one of them is missing
    function argsOf(source) {
      var args = {}, missing = false;
      Object.keys(source.args).forEach(function (k) {
        var a = source.args[k], v = typeof a === "string" ? filled(a, state.answers) : a;
        if (v === null) { missing = true; }
        args[k] = v;
      });
      return missing ? "" : JSON.stringify([source.name, args]);
    }
    // a pick from a list that depends on another answer goes when that answer changes or is emptied, whichever screen
    // shows it: with an argument missing there is no list and no control, so nothing may stay to be sent
    function dropStale() {
      fields.forEach(function (f) {
        // only a list gt reads: the caller's own list does not change with the answer, so its pick stays shown and sent
        var mine = f.type === "binding" || f.type === "info" || f.type === "secret" || entry(opts.items, f.id);
        var source = mine ? null : sourceOf(f);
        if (!source) { return; }
        var want = argsOf(source);
        if (held[f.id] !== undefined && (!want || (own(readFor, f.id) && readFor[f.id] !== want))) {
          delete held[f.id];
          recheck();                       // at once: a list that depends on this pick is judged in the same pass
        }
        if (want) { readFor[f.id] = want; }
      });
    }
    function refresh() {
      recheck();
      dropStale();
      Object.keys(views).forEach(function (id) {
        var v = views[id];
        v.wrap.hidden = !state.visible[id];
        if (v.update) { v.update(); }
        paint(id);
      });
      relabel();
    }
    // whether the screen on show is still the last one: a typed answer can add or take away a later screen
    function relabel() {
      if (!primary || !opts.submit) { return; }
      var list = screens();
      primary.textContent = place(list) >= list.length - 1 ? opts.submitLabel || "Next" : "Next";
    }
    function set(id, value) {
      if (value === undefined) { delete held[id]; } else { held[id] = value; }
      seenErrors[id] = true;
      delete serverErrors[id];
      refresh();
    }
    function guard() {
      try { G.assertNoSecretFields(root); } catch (e) { G.notice(e.message, "warn"); }
    }
    // after a part of the form is drawn again: switch it off when read only, then the secret-field guard
    function settle() {
      if (readonly) { off(root); }
      guard();
    }
    function off(node) {
      if (/^(INPUT|SELECT|TEXTAREA|BUTTON)$/.test(node.tagName)) { node.disabled = true; }
      Array.prototype.forEach.call(node.children || [], off);
    }

    // ---- controls: each is draw(box, value, change) and returns the elements that take aria
    function input(type, value) {
      var c = G.el(type === "longtext" ? "textarea" : "input");
      c.id = nextId();
      if (type !== "longtext") { c.type = type; }
      c.value = value === undefined || value === null ? "" : String(value);
      return c;
    }
    function listen(c, fn) {
      c.addEventListener("input", fn);
      c.addEventListener("change", fn);
    }
    function scalar(f, type, box2, value, change) {
      var c, number = type === "integer" || type === "number";
      if (type === "boolean") {
        var labels = f.labels || {}, made = [];
        [[true, labels.yes || "Yes"], [false, labels.no || "No"]].forEach(function (pair) {
          var b = G.el("button", null, pair[1]);
          b.type = "button";
          b.setAttribute("aria-pressed", String(value === pair[0]));
          b.addEventListener("click", function () {
            made.forEach(function (m) { m.setAttribute("aria-pressed", String(m === b)); });
            change(pair[0]);
          });
          made.push(b);
          box2.appendChild(b);
        });
        return made;
      }
      c = input(type === "longtext" ? "longtext" : type === "date" ? "date" : "text", value);
      if (number) { c.setAttribute("inputmode", type === "integer" ? "numeric" : "decimal"); }
      if (f.placeholder) { c.placeholder = f.placeholder; }
      if (type === "date") {
        var today = new Date(), iso = new Date(today.getTime() - today.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
        if (f.min) { c.setAttribute("min", f.min === "today" ? iso : f.min); }
        if (f.max) { c.setAttribute("max", f.max === "today" ? iso : f.max); }
      }
      listen(c, function () {
        var t = c.value;
        change(t === "" ? undefined : number && /^\s*-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\s*$/.test(t) ? Number(t) : t);
      });
      box2.appendChild(c);
      return [c];
    }
    function picks(box2, list, value, multi, change) {
      var items = rows(list), made = [], name = nextId();
      (empty(value) ? [] : multi && Array.isArray(value) ? value : [value]).forEach(function (v) {
        if (!items.some(function (x) { return x.value === v; })) { items.push({ value: v, label: v + " (not in this list)" }); }
      });
      if (!multi && items.length > 12) {
        var sel = G.el("select");
        sel.id = nextId();
        sel.size = 8;
        items.forEach(function (item, i) {
          var o = option(sel, String(i), item.label);
          if (item.value === value) { o.selected = true; sel.value = String(i); }
        });
        listen(sel, function () { change(sel.value === "" ? undefined : items[Number(sel.value)].value); });
        box2.appendChild(sel);
        return [sel];
      }
      items.forEach(function (item, i) {
        var line = G.el("div", "gt-opt"), c = G.el("input"), lab = G.el("label", null, item.label);
        c.type = multi ? "checkbox" : "radio";
        c.id = nextId();
        c.name = name;
        c.value = String(i);
        c.checked = multi ? Array.isArray(value) && value.indexOf(item.value) >= 0 : item.value === value;
        lab.htmlFor = c.id;
        c.addEventListener("change", function () {
          if (!multi) { change(item.value); return; }
          var chosen = items.filter(function (x, k) { return made[k].checked; }).map(function (x) { return x.value; });
          change(chosen.length ? chosen : undefined);
        });
        made.push(c);
        line.appendChild(c);
        line.appendChild(lab);
        box2.appendChild(line);
      });
      return made;
    }

    function named(f, made) {                        // a typed box that has no <label> of its own
      made.forEach(function (c) { if (c.tagName !== "BUTTON") { c.setAttribute("aria-label", f.label || ""); } });
      return made;
    }

    // ---- a list gt reads (2.5): the caller's items win; else one read per name and arguments, typed when unreadable
    function sourceOf(f) {
      if (f.type === "binding") { return f.type_of === "connection" ? { name: "lotr.connections", args: {} } : null; }
      if (f.type === "connection") { return { name: "lotr.connections", args: extra({}, f.tier, f.zone) }; }
      if (f.type === "op") {
        var from = byId[f.connection] || {};
        return { name: "lotr.ops", args: extra({ connection: "{{form." + f.connection + "}}" }, f.tier, from.zone) };
      }
      return f.source ? { name: f.source.name, args: f.source.args || {} } : null;
    }
    function extra(args, tier, zone) {
      if (tier) { args.tier = tier; }
      if (zone) { args.zone = zone; }
      return args;
    }
    function listed(f, box2, source, value, change, wired) {
      var shownFor = null, host = G.el("div");
      box2.appendChild(host);
      function show(items, why) {
        G.clear(host);
        if (why) { host.appendChild(G.el("p", "muted", why)); }
        var now = held[f.id] === undefined || f.type === "binding" ? value() : held[f.id];
        var made = items ? picks(host, items, now, f.type === "multi", change)
          : items === null ? named(f, scalar(f, "text", host, Array.isArray(now) ? now.join(", ") : now, function (t) {
              change(f.type === "multi" && t !== undefined ? String(t).split(/\s*,\s*/).filter(Boolean) : t);
            })) : [];
        wired(made);
        settle();
      }
      return function () {
        var want = argsOf(source), args = want ? JSON.parse(want)[1] : null;
        if (want === shownFor) { return; }
        var again = !!shownFor;                                       // typing in the field this list depends on
        shownFor = want;
        if (!want) { show(undefined, "Answer the question above first: this list depends on it."); return; }
        function ask(retried) {
          if (!reads[want]) {
            reads[want] = G.send("/api/form/source", { name: source.name, args: args }).then(function (r) { return r.data || {}; });
          }
          reads[want].then(function (d) {
            if (closed || shownFor !== want) { return; }             // the arguments moved on meanwhile
            if (d.ok) { show(d.items || []); return; }
            delete reads[want];
            if (d.state === "rate-limited" && !retried) { setTimeout(function () { ask(true); }, 2100); return; }
            show(null, d.why || d.error || "This list cannot be read here; type the value instead.");
          }, function () {
            delete reads[want];
            if (!closed && shownFor === want) { show(null, "This list cannot be read here; type the value instead."); }
          });
        }
        show(undefined, "Reading the list...");
        if (!again) { ask(false); return; }
        setTimeout(function () { if (!closed && shownFor === want) { ask(false); } }, 400);
      };
    }

    // ---- field kinds
    function binding(f, view, host) {
      var cur = isMap(held[f.id]) ? held[f.id] : {};
      var b = binds[f.id] || (binds[f.id] = {
        mode: own(cur, "ask") ? "ask" : own(cur, "ref") ? "ref" : own(cur, "value") ? "value" : "",
        typed: cur.value, ref: cur.ref || "" });
      var name = nextId(), radios = [], part = G.el("div"), loader = null;
      var refs = rows(entry(opts.items, f.id));
      if (b.ref && !refs.some(function (r) { return r.value === b.ref; })) { refs.push({ value: b.ref, label: b.ref }); }
      function put() {
        set(f.id, b.mode === "ask" ? { ask: true } : b.mode === "ref" && b.ref ? { ref: b.ref } :
          b.mode === "value" && !empty(b.typed) ? { value: b.typed } : undefined);
      }
      function value(box2) {
        function change(v) { b.typed = v; put(); }
        var source = sourceOf(f), t = f.type_of, mine = entry(opts.valueItems, f.id);
        if (mine) { view.add(picks(box2, mine, b.typed, false, change)); return; }
        if (source) {
          loader = listed(f, box2, source, function () { return b.typed; }, change, view.add);
          loader();
          return;
        }
        var kind = t === "integer" || t === "number" || t === "date" || t === "boolean" ? t : "text";
        view.add(named(f, scalar({ placeholder: f.placeholder }, kind, box2, b.typed, change)));
      }
      function draw() {
        G.clear(part);
        loader = null;
        view.controls.length = radios.length;
        if (b.mode === "value") { value(part); }
        if (b.mode === "ref") {
          var sel = G.el("select");
          sel.id = nextId();
          sel.setAttribute("aria-label", "Earlier result");
          option(sel, "", "choose...");
          refs.forEach(function (r) { option(sel, r.value, r.label); });
          sel.value = b.ref;
          listen(sel, function () { b.ref = sel.value; put(); });
          part.appendChild(sel);
          view.add([sel]);
        }
        settle();
      }
      [["value", "Type a value"], ["ask", "Ask each time"], ["ref", "Use an earlier result"]].forEach(function (pair) {
        var line = G.el("div", "gt-opt"), c = G.el("input"), lab = G.el("label", null, pair[1]);
        c.type = "radio";
        c.id = nextId();
        c.name = name;
        c.value = pair[0];
        c.checked = b.mode === pair[0];
        c.disabled = pair[0] === "ref" && !refs.length;
        lab.htmlFor = c.id;
        c.addEventListener("change", function () { b.mode = pair[0]; draw(); put(); });
        radios.push(c);
        line.appendChild(c);
        line.appendChild(lab);
        host.appendChild(line);
      });
      if (!refs.length) { host.appendChild(G.el("p", "muted", "No earlier step gives a result to use.")); }
      host.appendChild(part);
      view.add(radios);
      view.update = function () { if (loader) { loader(); } };
      draw();
    }

    function condition(f, view, host) {
      var tree = trees[f.id] || (trees[f.id] = nodeOf(held[f.id])), refs = rows(entry(opts.items, f.id)), part = G.el("div");
      function put() { set(f.id, condOf(tree)); }
      function redraw() { draw(); put(); }
      function operand(o, box2, label, literal) {
        var sel = G.el("select"), known = [""];
        sel.id = nextId();
        sel.setAttribute("aria-label", label);
        option(sel, "", "choose...");
        refs.forEach(function (r) {
          var v = "{{" + refText(r.value) + "}}";
          known.push(v);
          option(sel, v, r.label);
        });
        if (literal) { option(sel, "=", "type a value"); known.push("="); }
        if (o.pick && known.indexOf(o.pick) < 0) { option(sel, o.pick, refText(o.pick)); }
        sel.value = o.pick || "";
        box2.appendChild(sel);
        view.add([sel]);
        var text = null;
        function typedBox() {
          if (o.pick !== "=") { return; }
          text = input("text", o.lit);
          text.setAttribute("aria-label", label + ", typed");
          listen(text, function () {
            if (text.value !== o.lit) { o.lit = text.value; delete o.raw; put(); }
          });
          box2.appendChild(text);
          view.add([text]);
        }
        typedBox();
        sel.addEventListener("change", function () {
          if (sel.value === o.pick) { return; }
          o.pick = sel.value;
          delete o.raw;
          delete o.loaded;
          redraw();
        });
      }
      function node(n, box2, level, remove) {
        var wrap = G.el("div", "gt-cond"), sel = G.el("select");
        sel.id = nextId();
        sel.setAttribute("aria-label", "Test, level " + level);
        OPS.forEach(function (op) {
          if (level >= 4 && (op === "not" || op === "all" || op === "any") && op !== n.op) { return; }
          option(sel, op, OP_WORDS[op]);
        });
        sel.value = n.op;
        sel.addEventListener("change", function () {
          if (sel.value === n.op) { return; }
          var op = sel.value, kids = n.kids;
          n.op = op;
          n.left = op === "equals" || op === "exists" ? { pick: "" } : undefined;
          n.right = op === "equals" ? { pick: "" } : undefined;
          n.kids = op === "not" ? [kids && kids[0] || { op: "" }]
            : op === "all" || op === "any" ? (kids && kids.length ? kids : [{ op: "" }]) : undefined;
          redraw();
        });
        wrap.appendChild(sel);
        view.add([sel]);
        if (n.op === "equals") { operand(n.left, wrap, "First value", true); operand(n.right, wrap, "Second value", true); }
        if (n.op === "exists") { operand(n.left, wrap, "Value that must be filled in", false); }
        if (n.kids) {
          var many = n.op !== "not";
          n.kids.forEach(function (kid, i) {
            node(kid, wrap, level + 1, many && n.kids.length > 1 ? function () { n.kids.splice(i, 1); redraw(); } : null);
          });
          if (many) {
            var add = G.el("button", null, "Add a test");
            add.type = "button";
            add.disabled = leaves(tree) >= 16;
            add.addEventListener("click", function () {
              if (leaves(tree) >= 16) { return; }
              n.kids.push({ op: "" });
              redraw();
            });
            wrap.appendChild(add);
          }
        }
        if (remove) {
          var gone = G.el("button", null, "Remove");
          gone.type = "button";
          gone.addEventListener("click", remove);
          wrap.appendChild(gone);
        }
        box2.appendChild(wrap);
      }
      function draw() {
        G.clear(part);
        view.controls.length = 0;
        node(tree, part, 1, null);
        settle();
      }
      host.appendChild(part);
      draw();
    }

    function info(f, view, wrap) {
      var p = G.el("p", f.tone === "warn" ? "tone-warn" : f.tone === "note" ? "tone-note" : null), act = f.action || {};
      wrap.appendChild(p);
      view.update = function () {
        p.textContent = String(f.text || f.label || "").replace(/\{\{\s*form\.([a-z][a-z0-9_]*)\s*\}\}/g, function (m, id) {
          return own(state.answers, id) ? String(state.answers[id]) : "";
        });
      };
      if (act.command) { wrap.appendChild(G.runBox(act.command, { copyOnly: false })); }
      if (act.page) {
        var a = G.el("a", "btn", "Open the " + act.page + " page");
        a.href = G.link(act.page) + (typeof act.anchor === "string" ? "&a=" + encodeURIComponent(act.anchor) : "");
        wrap.appendChild(a);
      }
      if (act.guide) {
        var b = G.el("button", null, "Start: " + act.guide);
        b.type = "button";
        b.addEventListener("click", function () { if (window.GTGUIDE && window.GTGUIDE.open) { window.GTGUIDE.open(act.guide); } });
        wrap.appendChild(b);
      }
    }

    function secret(f, view, wrap) {                 // never an input, never a value
      wrap.appendChild(G.el("p", "gt-label", f.label || ""));
      wrap.appendChild(G.el("p", null, NEVER));
      if (f.store !== "translator-key") { return; }
      var host = G.el("div"), last = null;
      wrap.appendChild(host);
      view.update = function () {
        var name = filled(f.name || "", state.answers);
        if (name === last) { return; }
        last = name;
        G.clear(host);
        if (name !== null && /^[A-Z][A-Z0-9_]{0,63}$/.test(name)) {      // nothing else is put into a command line
          host.appendChild(G.runBox("python3 ~/.claude/golden-thread/hooks/gt_keystore.py put " + name, { copyOnly: true }));   // copy only: key entry
        }
      };
    }

    function build(f) {
      var wrap = G.el("div", "gt-field"), view = { wrap: wrap, controls: [], error: null };
      wrap.setAttribute("data-field", f.id);
      views[f.id] = view;
      if (f.type === "info") { info(f, view, wrap); return wrap; }
      if (f.type === "secret") { secret(f, view, wrap); return wrap; }
      var source = f.type === "binding" ? null : sourceOf(f);
      var group = f.type === "boolean" || f.type === "multi" || f.type === "choice" || f.type === "binding" ||
        f.type === "condition" || !!source;
      var host = G.el(group ? "fieldset" : "div"), name = G.el(group ? "legend" : "label", null, f.label || "");
      var help = f.help ? G.el("p", "muted", f.help) : null, error = G.el("div", "gt-error");
      error.id = nextId();
      error.setAttribute("role", "alert");
      if (help) { help.id = nextId(); }
      view.error = error;
      view.add = function (made) {
        made.forEach(function (c) {
          c.setAttribute("aria-describedby", (help ? help.id + " " : "") + error.id);
          view.controls.push(c);
        });
      };
      host.appendChild(name);
      wrap.appendChild(host);
      if (help) { wrap.appendChild(help); }
      var note = f.preset_note ? G.el("p", "muted", f.preset_note) : null;
      if (note) { wrap.appendChild(note); }
      wrap.appendChild(error);
      var computed = isMap(f.default), preset = f.default !== undefined && !computed ? f.default : undefined;
      var shownValue = held[f.id] !== undefined ? held[f.id] : preset;
      function noteShows() { if (note) { note.hidden = held[f.id] !== undefined || f.default === undefined; } }
      function change(v) { set(f.id, v); }
      if (f.type === "binding") { binding(f, view, host); return wrap; }
      if (f.type === "condition") { condition(f, view, host); return wrap; }
      if (source && !entry(opts.items, f.id)) {
        var load = listed(f, host, source, function () { return preset; }, change, function (made) {
          view.controls.length = 0;
          view.add(made);
        });
        view.update = function () { noteShows(); load(); };
        return wrap;
      }
      var list = entry(opts.items, f.id) || f.choices;
      var made = (f.type === "choice" || f.type === "multi" || source) && list
        ? picks(host, list, shownValue, f.type === "multi", change)
        : scalar(f, f.type, host, shownValue, change);
      if (!group) { name.htmlFor = made[0].id; }
      view.add(made);
      var touched = false;
      if (computed) { listen(made[0], function () { touched = true; }); }
      view.update = function () {
        noteShows();
        if (!computed || touched || held[f.id] !== undefined) { return; }
        var from = entry(state.answers, f.default.of), v = "";
        if (typeof from === "string") {
          try { v = F.transform(f.default.suggest, from, entry(opts.taken, f.id)); } catch (e) { v = ""; }
        }
        made[0].value = v;
      };
      return wrap;
    }

    // ---- screens: pages as the definition gives them; without pages one screen, or one field each on a phone
    function screens() {
      var ids = fields.map(function (f) { return f.id; });
      function visible(list) { return list.filter(function (id) { return state.visible[id]; }); }
      var pages = def.pages || [], used = Object.create(null), out = [];
      if (readonly) { return [{ key: "all", title: def.title, ids: ids }]; }
      if (!pages.length) {
        if (!narrow || !visible(ids).length) { return [{ key: "all", title: def.title, ids: ids }]; }
        return visible(ids).map(function (id) { return { key: "f:" + id, title: def.title, ids: [id] }; });
      }
      pages.forEach(function (p) {
        p.fields.forEach(function (id) { used[id] = true; });
        if (visible(p.fields).length) { out.push({ key: "p:" + p.id, title: p.title || def.title, ids: p.fields }); }
      });
      var rest = ids.filter(function (id) { return !used[id]; });
      if (visible(rest).length) { out.push({ key: "rest", title: def.title, ids: rest }); }
      return out.length ? out : [{ key: "none", title: def.title, ids: [] }];
    }
    function place(list) {                           // where the screen on show is now, by its key
      var keys = list.map(function (s) { return s.key; }), i = keys.indexOf(key);
      return i >= 0 ? i : Math.max(0, Math.min(at, list.length - 1));
    }
    function draw(list, index) {
      var screen = list[index];
      at = index;
      key = screen.key;
      views = {};
      primary = null;
      G.clear(body);
      G.clear(row);
      head.textContent = screen.title || def.title || "";
      if (index === 0 && def.description) { body.appendChild(G.el("p", "muted", def.description)); }
      screen.ids.forEach(function (id) { body.appendChild(build(byId[id])); });
      if (!readonly) {
        if (index > 0) { button("Back", "", back); }
        var isLast = index >= list.length - 1;
        primary = isLast && !opts.submit ? null : button(isLast ? opts.submitLabel || "Next" : "Next", "primary", next);
      }
      refresh();
      settle();
      head.focus();
    }
    function button(label, cls, fn) {
      var b = G.el("button", cls || null, label);
      b.type = "button";
      b.addEventListener("click", fn);
      row.appendChild(b);
      return b;
    }
    function back() {
      var list = screens(), i = place(list);
      if (!busy && i > 0) { draw(list, i - 1); }
    }
    // the first screen at or after `from` that holds a problem, marked and drawn; false when there is none
    function stop(ids) {
      var wrong = ids.filter(function (id) { return problemOf(id) !== ""; });
      ids.forEach(function (id) { seenErrors[id] = true; paint(id); });
      if (!wrong.length) { return false; }
      var c = views[wrong[0]] && views[wrong[0]].controls[0];
      if (c) { c.focus(); }
      return true;
    }
    function next() {
      if (busy) { return; }
      serverErrors = Object.create(null);           // pressing again asks the server again: its answer is the one used
      recheck();
      var list = screens(), i = place(list);
      say.textContent = "";
      if (stop(list[i].ids)) { return; }
      if (i < list.length - 1) { draw(list, i + 1); return; }
      if (!opts.submit) { return; }
      // an earlier screen's answer may have been unmade by a later one: go back to it
      for (var k = 0; k < i; k++) {
        var bad = list[k].ids.filter(function (id) { return problemOf(id) !== ""; });
        if (bad.length) {
          bad.forEach(function (id) { seenErrors[id] = true; });
          draw(list, k);
          return;
        }
      }
      busy = true;
      var go = primary;
      if (go) { go.disabled = true; }
      function done() { busy = false; if (go) { go.disabled = false; } }
      var sent;
      try { sent = opts.submit(answers()); } catch (e) { done(); say.textContent = e.message; return; }
      if (!sent || !sent.then) { done(); return; }
      sent.then(function (r) {
        done();
        if (closed || !r || r.ok !== false) { return; }
        refused(r.problems || []);
      }, function () {
        done();
        say.textContent = "The page could not reach its server. Nothing was changed; try again.";
      });
    }
    function refused(problems) {
      var target = null, loose = [];
      serverErrors = Object.create(null);
      problems.forEach(function (p) {
        var id = p.field || String(p.path || p.where || "").replace(/^answers\./, ""), why = String(p.why || p.message || "Check this");
        var f = own(byId, id) ? byId[id] : null;
        // a field with no place for an error (a secret card, a note, a hidden field): the status line says it
        if (f && f.type !== "secret" && f.type !== "info" && state.visible[id]) {
          serverErrors[id] = why;
          seenErrors[id] = true;
          target = target || id;
        } else { loose.push(f ? (f.label || id) + ": " + why : why); }
      });
      var list = screens();
      for (var k = 0; target && k < list.length; k++) {
        if (list[k].ids.indexOf(target) >= 0) {
          if (list[k].key !== key) { draw(list, k); } else { Object.keys(views).forEach(paint); }
          break;
        }
      }
      say.textContent = loose.length ? loose.join(" ") : target ? "" : "That was not accepted.";
    }
    function warns() {
      var texts = [def.title, def.description];
      (def.pages || []).forEach(function (p) { texts.push(p.title); });
      fields.forEach(function (f) {
        if (f.type === "secret") { return; }
        var typed = ["text", "longtext", "integer", "number", "date", "connection", "op", "binding"].indexOf(f.type) >= 0 ||
          ((f.type === "choice" || f.type === "multi") && f.source);
        if (!typed) { texts.push(f.id, f.label, f.help, f.placeholder, f.text); }
        texts.push(f.default, f.preset_note);
        if (f.labels) { texts.push(f.labels.yes, f.labels.no); }
        rows(f.choices).forEach(function (c) { texts.push(c.value, c.label); });
      });
      return texts.some(function (t) { return typeof t === "string" && !!G.secretWordsIn && G.secretWordsIn(t); });
    }

    G.clear(box);
    if (warns()) { root.appendChild(G.el("p", "warn", WARN)); }
    head = G.el("h3");
    head.tabIndex = -1;
    body = G.el("div");
    say = G.el("p", "gt-say warn");
    say.setAttribute("role", "status");
    row = G.el("div", "row");
    [head, body, say, row].forEach(function (n) { root.appendChild(n); });
    root.addEventListener("keydown", function (ev) {
      if (ev.key !== "Escape") { return; }
      ev.preventDefault();
      if (ev.stopPropagation) { ev.stopPropagation(); }
      closed = true;
      G.clear(box);
      if (opts.close) { opts.close(); }
    });
    box.appendChild(root);
    recheck();
    draw(screens(), 0);
    loadRules().then(function (d) {
      if (closed) { return; }
      table = d.table || {};
      shapes = d.shapes || [];
      refresh();
    });
  };
})(window.GTUI, GTFORM);
