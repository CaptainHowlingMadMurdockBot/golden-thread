"use strict";
// gt-form-pure:begin -- no DOM in here: tests run this block in node
// The page's quick copy of gt_form's answer checks (D10 2.4 steps 1-5). The server is the authority and its answer is
// the one used; a contract test runs both on the same cases.
var GTFORM = (function () {
  var CAP = { text: 400, longtext: 4000, multi: 50, depth: 4, leaves: 16 };
  var REF = /^(?:store|keystore):[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
  var DATE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/;
  function own(o, k) { return Object.prototype.hasOwnProperty.call(o, k); }
  // a caller's per-field entry: a field may be called `constructor`
  function entry(map, id) { return map && own(map, id) ? map[id] : undefined; }
  function isList(v) { return Array.isArray(v); }
  function isMap(v) { return v !== null && typeof v === "object" && !Array.isArray(v); }
  function size(s) { return Array.from(s).length; }
  function empty(v) {
    return v === undefined || v === null || v === "" || (isList(v) && !v.length) || (isMap(v) && !Object.keys(v).length);
  }
  // every string in a value, object keys too; false when it nests past 64
  function strings(v, out, depth) {
    out = out || [];
    depth = depth || 0;
    if (typeof v === "string") { out.push(v); }
    else if (depth < 64 && isList(v)) { v.forEach(function (x) { strings(x, out, depth + 1); }); }
    else if (depth < 64 && isMap(v)) { Object.keys(v).forEach(function (k) { out.push(k); strings(v[k], out, depth + 1); }); }
    return out;
  }
  function canon(v) {
    if (isList(v)) { return "[" + v.map(canon).join(",") + "]"; }
    if (isMap(v)) { return "{" + Object.keys(v).sort().map(function (k) { return JSON.stringify(k) + ":" + canon(v[k]); }).join(",") + "}"; }
    return JSON.stringify(v);
  }
  function toText(v) {
    if (v === null || v === undefined) { return ""; }
    if (typeof v === "boolean") { return v ? "true" : "false"; }
    if (typeof v === "string" || typeof v === "number") { return String(v); }
    return canon(v);
  }
  // only {{form.FIELD}} resolves on a form; anything else is "no value"
  function resolve(path, answers) {
    var m = /^form\.([a-z][a-z0-9_]{0,39})$/.exec(String(path).trim());
    if (!m || !own(answers, m[1])) { throw new Error("no such value"); }
    return answers[m[1]];
  }
  function wholeRef(s) {
    var t = s.trim();
    if (t.length < 4 || t.slice(0, 2) !== "{{" || t.slice(-2) !== "}}") { return null; }
    var inner = t.slice(2, -2);
    return inner.indexOf("{{") >= 0 || inner.indexOf("}}") >= 0 ? null : inner;
  }
  function fill(s, answers) {
    var out = "", pos = 0;
    for (;;) {
      var start = s.indexOf("{{", pos), stop = start < 0 ? -1 : s.indexOf("}}", start + 2);
      if (stop < 0) { return out + s.slice(pos); }
      out += s.slice(pos, start) + toText(resolve(s.slice(start + 2, stop), answers));
      pos = stop + 2;
    }
  }
  function operand(x, answers) {
    if (typeof x !== "string") { return x; }
    var whole = wholeRef(x);
    return whole !== null ? resolve(whole, answers) : fill(x, answers);
  }
  function equal(a, b) {
    if (canon(a) === canon(b)) { return true; }
    function scalar(v) { return typeof v === "string" || typeof v === "number" || typeof v === "boolean"; }
    return scalar(a) && scalar(b) && !(typeof a === "boolean" && typeof b === "boolean") && toText(a) === toText(b);
  }
  function opOf(cond) {
    var keys = isMap(cond) ? Object.keys(cond) : [];
    if (keys.length !== 1 || ["equals", "exists", "not", "all", "any"].indexOf(keys[0]) < 0) {
      throw new Error("a condition is one of equals, exists, not, all, any");
    }
    return keys[0];
  }
  function evalWhen(cond, answers) {
    if (cond === null || cond === undefined) { return true; }
    var op = opOf(cond), arg = cond[op], i, want;
    if (op === "equals") {
      if (!isList(arg) || arg.length !== 2) { throw new Error("equals needs a list of two values"); }
      return equal(operand(arg[0], answers), operand(arg[1], answers));
    }
    if (op === "exists") {
      if (typeof arg !== "string") { throw new Error("exists needs a reference"); }
      var t = arg.trim(), path = t.length >= 4 && t.slice(0, 2) === "{{" && t.slice(-2) === "}}" ? t.slice(2, -2) : arg;
      try { return !empty(resolve(path, answers)); } catch (e) { return false; }
    }
    if (op === "not") {
      if (!isMap(arg)) { throw new Error("not needs one condition"); }
      return !evalWhen(arg, answers);
    }
    if (!isList(arg) || !arg.length) { throw new Error(op + " needs a list of conditions"); }
    want = op === "any";
    for (i = 0; i < arg.length; i++) { if (evalWhen(arg[i], answers) === want) { return want; } }
    return !want;
  }
  function whenSize(cond) {
    function walk(node, depth) {
      if (depth > 64) { throw new Error("too deep"); }
      var op = opOf(node), val = node[op];
      if (op === "equals") {
        if (!isList(val) || val.length !== 2) { throw new Error("equals needs a list of two values"); }
        return { depth: 1, leaves: 1 };
      }
      if (op === "exists") {
        if (typeof val !== "string") { throw new Error("exists needs a reference"); }
        return { depth: 1, leaves: 1 };
      }
      if (op === "not") {
        if (!isMap(val)) { throw new Error("not needs one condition"); }
        var one = walk(val, depth + 1);
        return { depth: 1 + one.depth, leaves: one.leaves };
      }
      if (!isList(val) || !val.length) { throw new Error(op + " needs a list of conditions"); }
      var deep = 0, leaves = 0;
      val.forEach(function (item) { var r = walk(item, depth + 1); deep = Math.max(deep, r.depth); leaves += r.leaves; });
      return { depth: 1 + deep, leaves: leaves };
    }
    return walk(cond, 0);
  }
  function whenProblem(cond) {
    var s;
    try { s = whenSize(cond); } catch (e) { return e.message === "too deep" ? "a condition is at most 4 deep" : e.message; }
    if (s.depth > CAP.depth) { return "a condition is at most " + CAP.depth + " deep"; }
    if (s.leaves > CAP.leaves) { return "a condition has at most " + CAP.leaves + " tests"; }
    if (strings(cond).some(function (x) { return size(x) > CAP.text; })) {
      return "a condition's values are at most " + CAP.text + " characters";
    }
    return null;
  }
  // ---- transforms: twins of gt_form.TRANSFORMS, for live display only. The two web-address transforms have no twin
  // here (a page holds no web address, gt's page rule): the server applies and checks those.
  var SERVER_ONLY = ["https_base", "host_of"];
  function slug(text) {
    return String(text).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40).replace(/-+$/, "");
  }
  function freeName(name, taken) {
    taken = taken || [];
    if (taken.indexOf(name) < 0) { return name; }
    for (var n = 2; n < 100; n++) {
      var cand = name.slice(0, 32 - String(n).length - 1).replace(/-+$/, "") + "-" + n;
      if (taken.indexOf(cand) < 0) { return cand; }
    }
    return name;
  }
  function hfRepo(text) {
    var no = "paste a Hugging Face model page, like huggingface.co/owner/model";
    if (text.length > 500) { throw new Error(no); }
    var t = text.trim();
    if (!t) { return ""; }
    t = t.split("#")[0].split("?")[0].trim();
    var scheme = /^[a-z][a-z0-9+.-]*:\/\//i, had = scheme.test(t);
    var parts = t.replace(scheme, "").split("/").filter(function (p) { return p; });
    if (parts.length && (had || /[.:@]/.test(parts[0]))) {
      parts = ["huggingface.co", "www.huggingface.co", "hf.co"].indexOf(parts[0].toLowerCase()) >= 0 ? parts.slice(1) : [];
    }
    if (parts.length >= 2 && parts[0] === "models") { parts = parts.slice(1); }
    if (parts.length < 2 || !parts.slice(0, 2).every(function (p) {
      return /^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$/.test(p) && p.indexOf("..") < 0;
    })) { throw new Error(no); }
    return parts[0] + "/" + parts[1];
  }
  var TRANSFORMS = {
    trim: function (v) { return v.trim(); },
    lower: function (v) { return v.toLowerCase(); },
    slug: slug,
    free_name: freeName,
    hf_repo: hfRepo,
    issue_key: function (v) {
      var k = v.trim().toUpperCase();
      if (!/^[A-Z][A-Z0-9_]*-[0-9]+$/.test(k)) { throw new Error("that is not an issue key (like PROJ-123)"); }
      return k;
    }
  };
  function transform(name, value, taken) {
    if (!own(TRANSFORMS, name)) { throw new Error("not a transform gt knows"); }
    if (typeof value !== "string") { throw new Error("a transform takes text"); }
    return TRANSFORMS[name](value, taken);
  }
  // ---- answers
  // the shapes come from the server's own scanner (/api/form/patterns); a match refuses, and nothing is echoed
  function secretShaped(text, shapes) {
    return (shapes || []).some(function (s) {
      try { return new RegExp(s.source, s.flags).test(String(text)); } catch (e) { return false; }
    });
  }
  var KEYISH = "that looks like a key or a password; keys are typed at LOTR's prompt, never here";
  function realDate(v) {
    var d = new Date(v + "T00:00:00Z");
    return !isNaN(d.getTime()) && d.toISOString().slice(0, 10) === v;
  }
  function today() {
    var d = new Date();
    return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  }
  function patternOk(name, v, patterns) {
    if (patterns && own(patterns, name)) {
      var m = new RegExp(patterns[name]).exec(v);
      if (!m || m[0] !== v) { return false; }
    } else { return true; }                      // the table has not arrived: the server decides
    if (name === "date") { return realDate(v); }
    if (name === "hostname") { return v.split(".").every(function (x) { return x.length >= 1 && x.length <= 63; }); }
    if (name === "port") { return Number(v) >= 1 && Number(v) <= 65535; }
    return true;
  }
  function choiceValues(list) { return list.map(function (c) { return isMap(c) ? c.value : c; }); }
  function bad(why) { return { why: why }; }
  function good(value) { return { value: value }; }
  // the only value a secret field ever takes: where it is stored, and whether it is there
  function storedRef(v) {
    return isMap(v) && Object.keys(v).sort().join(",") === "present,stored" && typeof v.stored === "string" &&
      REF.test(v.stored) && typeof v.present === "boolean";
  }
  function scanned(v, opts) { return strings(v).some(function (s) { return secretShaped(s, opts.shapes); }); }
  function builderValue(f, v, opts) {
    var label = f.label || f.id;
    if (f.type === "condition") {
      var why = whenProblem(v);
      return why ? bad(label + ": " + why) : scanned(v, opts) ? bad(KEYISH) : good(v);
    }
    var keys = isMap(v) ? Object.keys(v) : [], k = keys[0], x = keys.length === 1 ? v[k] : undefined;
    if (k === "ask" && x === true) { return good(v); }
    if (k === "value" && keys.length === 1 && !isList(x) && !isMap(x)) {
      if (typeof x === "string" && size(x) > 2 * CAP.text) { return bad(label + ": a value is at most " + CAP.text + " characters"); }
      if (typeof x === "number" && !isFinite(x)) { return bad(label + ": a value is a finite number"); }
      return scanned(x, opts) ? bad(KEYISH) : good(v);
    }
    if (k === "ref" && typeof x === "string" && /^steps\.[a-z][a-z0-9_]*\.output(?:\.[A-Za-z0-9_-]+)*$/.test(x.trim())) {
      return good(v);
    }
    return bad(label + ": type a value, ask each time, or pick an earlier result");
  }
  // One field's answer -> {value} or {why}. `why` never holds what was typed.
  function checkValue(f, v, opts) {
    var type = f.type, label = f.label || f.id, required = f.required !== false, i;
    if (type === "secret") {
      return storedRef(v) ? good(v) : bad(label + " is typed at the store's own prompt, never into a form");
    }
    if (type === "binding" || type === "condition") { return builderValue(f, v, opts); }
    var cap = 2 * (type === "longtext" ? CAP.longtext : CAP.text), all = strings(v);
    if (all.some(function (s) { return size(s) > cap; })) { return bad(label + " is too long"); }
    if (all.some(function (s) { return secretShaped(s, opts.shapes); })) { return bad(KEYISH); }
    if (type === "text" || type === "longtext" || type === "connection" || type === "op") {
      if (typeof v !== "string") { return bad(label + " is text"); }
      if (type === "text" && SERVER_ONLY.indexOf(f.transform) >= 0) { return good(v); }
      if (type === "text" && f.transform) {
        try { v = transform(f.transform, v, entry(opts.taken, f.id)); } catch (e) { return bad(label + ": " + e.message); }
      }
      if (!v.trim() && required) { return bad(label + " is needed"); }
      var most = type === "longtext" ? CAP.longtext : CAP.text, max = Math.min(f.max_length === undefined ? most : f.max_length, most);
      if (size(v) > max) { return bad(label + " is at most " + max + " characters"); }
      if (size(v) < (f.min_length || 0)) { return bad(label + " is at least " + f.min_length + " characters"); }
      var pattern = f.pattern || (type === "connection" ? "connection-id" : type === "op" ? "op-name" : "");
      if (pattern && v && !patternOk(pattern, v, opts.patterns)) { return bad(label + " does not fit the " + pattern + " rule"); }
      if (f.raw_json && v.trim()) {
        var got;
        try { got = JSON.parse(v); } catch (e) { return bad(label + " is not valid JSON"); }
        if (f.raw_json === "object" && !isMap(got)) { return bad(label + " is JSON, but it must be an object ({...})"); }
        if (f.raw_json === "array" && !isList(got)) { return bad(label + " is JSON, but it must be a list ([...])"); }
      }
      return good(v);
    }
    if (type === "integer" || type === "number") {
      if (typeof v !== "number" || !isFinite(v) || (type === "integer" && !Number.isInteger(v))) {
        return bad(label + " is a " + (type === "integer" ? "whole number" : "number"));
      }
      if (f.min !== undefined && v < f.min) { return bad(label + " is at least " + f.min); }
      if (f.max !== undefined && v > f.max) { return bad(label + " is at most " + f.max); }
      return good(v);
    }
    if (type === "boolean") { return typeof v === "boolean" ? good(v) : bad(label + " is yes or no"); }
    if (type === "date") {
      if (typeof v !== "string" || !DATE.test(v) || !realDate(v)) { return bad(label + " is a date (YYYY-MM-DD)"); }
      var now = opts.today || today();
      if (f.min !== undefined && v < (f.min === "today" ? now : f.min)) { return bad(label + " is on or after " + (f.min === "today" ? now : f.min)); }
      if (f.max !== undefined && v > (f.max === "today" ? now : f.max)) { return bad(label + " is on or before " + (f.max === "today" ? now : f.max)); }
      return good(v);
    }
    if (type === "choice") {
      if (typeof v !== "string" && typeof v !== "number") { return bad(label + " is one of the choices"); }
      if (typeof v === "string" && size(v) > CAP.text) { return bad(label + " is at most " + CAP.text + " characters"); }
      return f.choices && choiceValues(f.choices).indexOf(v) < 0 ? bad(label + " is one of the choices") : good(v);
    }
    if (type === "multi") {
      if (!isList(v) || v.length > CAP.multi) { return bad(label + " is a list of at most " + CAP.multi + " choices"); }
      var vals = [];
      for (i = 0; i < v.length; i++) {
        var x = v[i];
        if ((typeof x !== "string" && typeof x !== "number") || (typeof x === "string" && size(x) > CAP.text) ||
            (f.choices && choiceValues(f.choices).indexOf(x) < 0)) { return bad(label + " holds only choices"); }
        if (vals.indexOf(x) < 0) { vals.push(x); }
      }
      if (vals.length < (f.min_items || 0)) { return bad(label + " needs at least " + f.min_items); }
      if (vals.length > (f.max_items === undefined ? CAP.multi : f.max_items)) { return bad(label + " takes at most " + f.max_items); }
      return good(vals);
    }
    return bad(label + " cannot be answered here");
  }
  // -> {answers, problems: [{field, why}], dropped, visible}: visibility in field order over the cleaned answers so far
  function check(def, answers, opts) {
    opts = opts || {};
    var res = { answers: {}, problems: [], dropped: [], visible: {} }, fields = def.fields || [], known = {};
    var pageWhen = Object.create(null);
    (def.pages || []).forEach(function (p) {
      (p.fields || []).forEach(function (id) { if (p.when !== undefined) { pageWhen[id] = p.when; } });
    });
    fields.forEach(function (f) { known[f.id] = true; });
    Object.keys(answers).forEach(function (k) {
      if (!own(known, k)) { res.problems.push({ field: k, why: "this form has no field " + k }); }
    });
    fields.forEach(function (f) {
      var id = f.id, seen = true;
      [pageWhen[id], f.when].forEach(function (cond) {
        if (cond === undefined || cond === null || !seen) { return; }
        try { seen = evalWhen(cond, res.answers); } catch (e) { seen = false; }
      });
      res.visible[id] = seen;
      if (f.type === "info") { return; }
      if (!seen) {
        if (own(answers, id)) { res.dropped.push(id); }
        return;
      }
      var raw = null, d = f.default;
      if (own(answers, id) && !empty(answers[id])) { raw = answers[id]; }
      else if (d !== undefined) {
        if (isMap(d)) {
          var base = entry(res.answers, d.of);
          if (typeof base === "string") { try { raw = transform(d.suggest, base, entry(opts.taken, id)); } catch (e) { raw = null; } }
        } else { raw = isList(d) ? d.slice() : d; }
      }
      if (empty(raw)) {
        if (isMap(d) && SERVER_ONLY.indexOf(d.suggest) >= 0) { return; }          // the server fills this one
        if (f.required !== false) { res.problems.push({ field: id, why: (f.label || id) + " is needed" }); }
        return;
      }
      var got = checkValue(f, raw, opts);
      if (got.why) { res.problems.push({ field: id, why: got.why }); return; }
      res.answers[id] = got.value;
    });
    return res;
  }
  return { check: check, evalWhen: evalWhen, transform: transform, whenSize: whenSize, whenProblem: whenProblem, secretShaped: secretShaped };
})();
// gt-form-pure:end
