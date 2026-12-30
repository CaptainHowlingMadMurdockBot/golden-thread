#!/usr/bin/env python3
"""Pre-LLM brief builder and context prefetch. Standard library only, no model, no network.

    gt_route_brief.py [--root DIR ...] [--test-command CMD] [--mode M] [--log] [--json] TEXT...

Runs the Layer 1 router (gt_route.py) on the request, then builds the packet a subagent or farm engine
would otherwise get from a person typing it: a per-class template (role, constraints, return contract),
the files and lines most relevant to the request found by a small BM25 over the given roots, the test
command, and preflight checks. The model starts with the material instead of spending turns finding it.
Classes that need no model brief (a script does it, the main session does it, or the class is unsure)
return kind "none" with the reason. Secrets stay out: secret-looking files are never opened, secret-looking
lines are never quoted, symlinks, binary and huge files are skipped, and the log holds counts, never text.

Exit: 0 brief built, 3 no brief (kind none), 2 a file is missing, unreadable or invalid.
"""
import argparse, fnmatch, json, math, os, re, sys, time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import gt_route as gr  # noqa: E402
import gt_complexity as gc  # noqa: E402

SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".tox", ".mypy_cache", ".pytest_cache"}
DENY_NAMES = (".env*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "*credential*", "*secret*",
              "*token*", "*.age", "*.sops.*", "*.keychain*", ".netrc", "*.kdbx")
MAX_BYTES = 200000
STOP = set("a an the is are am of to in on for and or my me i you it do does what which how can with from this that be as at by "
           "please make let us we".split())
SECRET_LINE = re.compile(r"(AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}"
                         r"|(?i:(api[_-]?key|secret|passw(or)?d|token|auth)\s*[:=]\s*['\"]?[A-Za-z0-9/+_\-]{8,}))")
PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY")


def toks(s):
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    return [w for w in re.findall(r"[a-z0-9]+", s.lower()) if w not in STOP]


def _eligible(name):
    low = name.lower()
    return not any(fnmatch.fnmatch(low, p) for p in DENY_NAMES)


def _read(path):
    try:
        if os.path.islink(path) or os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
    except OSError:
        return None
    if b"\0" in raw[:2048]:
        return None
    text = raw.decode("utf-8", "ignore")
    return None if PEM.search(text) else text


def prefetch(request, roots, max_files=6, max_chars=4000, max_scan=5000, max_seconds=2.0):
    t0 = time.perf_counter()
    terms = sorted(set(toks(request if isinstance(request, str) else "")))
    stats = {"scanned": 0, "chars": 0, "ms": 0.0, "truncated": False}
    if not terms:
        stats["ms"] = round((time.perf_counter() - t0) * 1000, 2)
        return {"files": [], "stats": stats}
    docs = []  # (display path, abs path, length, Counter of query terms)
    tset = set(terms)
    many = len(roots) > 1
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dp, dns, fns in os.walk(root, followlinks=False):
            dns[:] = sorted(d for d in dns if d not in SKIP_DIRS)
            for fn in sorted(fns):
                if stats["scanned"] >= max_scan or time.perf_counter() - t0 > max_seconds:
                    stats["truncated"] = True
                    break
                full = os.path.join(dp, fn)
                if not _eligible(fn):
                    continue
                text = _read(full)
                if text is None:
                    continue
                stats["scanned"] += 1
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                if many:
                    rel = os.path.basename(os.path.normpath(root)) + "/" + rel
                words = toks(text) + toks(rel) * 3
                tf = Counter(w for w in words if w in tset)
                if tf:
                    docs.append((rel, full, len(words), tf))
            if stats["truncated"]:
                break
        if stats["truncated"]:
            break
    scored = []
    if docs:
        n = len(docs)
        avg = sum(d[2] for d in docs) / n
        df = Counter(w for d in docs for w in d[3])
        for rel, full, ln, tf in docs:
            s = 0.0
            for w, f in tf.items():
                idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
                s += idf * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * ln / avg))
            scored.append((round(s, 3), rel, full))
    scored.sort(key=lambda x: (-x[0], x[1]))
    out, budget = [], max_chars
    for s, rel, full in scored:
        if len(out) >= max_files or budget <= 0:
            break
        text = _read(full)
        if text is None:
            continue
        cands = []
        for i, line in enumerate(text.splitlines(), 1):
            if SECRET_LINE.search(line):
                continue
            hit = len(tset & set(toks(line)))
            if hit:
                cands.append((-hit, i, line.strip()[:160]))
        cands.sort()
        snips = []
        for _, i, line in sorted(cands[:4], key=lambda c: c[1]):
            if budget <= 0:
                break
            line = line[:budget]
            snips.append({"line": i, "text": line})
            budget -= len(line)
            stats["chars"] += len(line)
        if snips:
            out.append({"path": rel, "score": s, "lines": len(text.splitlines()), "snippets": snips})
    stats["ms"] = round((time.perf_counter() - t0) * 1000, 2)
    return {"files": out, "stats": stats}


def validate_templates(t):
    if not isinstance(t, dict) or t.get("version") != 1 or not isinstance(t.get("classes"), dict):
        raise gr.RulesError("templates must be an object with version 1 and classes")
    for name, c in t["classes"].items():
        if not isinstance(c, dict) or not isinstance(c.get("role"), str) or not isinstance(c.get("return_contract"), str) \
                or not isinstance(c.get("verify"), str) or not isinstance(c.get("constraints"), list) \
                or not c["constraints"] or not all(isinstance(x, str) for x in c["constraints"]):
            raise gr.RulesError("template %r is incomplete" % name)
    nr = t.get("none_reasons", {})
    if not isinstance(nr, dict) or not all(isinstance(v, str) for v in nr.values()):
        raise gr.RulesError("none_reasons must map class to text")
    return t


def build_brief(text, rules, templates, roots=None, capacity=None, mode="interactive", test_command=None,
                max_files=6, max_chars=4000, depth=0, parent_event=None, log_path=None, history=None):
    validate_templates(templates)
    route = gr.route(text, rules, capacity, mode, depth=depth)
    cls = route["class"]
    tpl = templates["classes"].get(cls)
    if tpl is None:
        reason = templates.get("none_reasons", {}).get(cls) or "no brief template for class %s" % cls
        return {"kind": "none", "route": route, "reason": reason}
    roots = list(roots) if roots else [os.getcwd()]
    pre = [{"check": "root exists", "ok": os.path.isdir(r), "detail": r} for r in roots]
    code = cls in ("code_build", "bug_fix")
    if code:
        pre.append({"check": "test command given", "ok": bool(test_command),
                    "detail": test_command or "a build with no test command cannot be verified"})
    ctx = prefetch(text, roots, max_files, max_chars)
    if history is None:
        history = gc.history_from_log(log_path, cls) if log_path else {"fixes": 0, "reopened": 0}
        history["fixes"] = gc.git_fix_count(roots[0], [f["path"] for f in ctx["files"][:3]]) if os.path.isdir(roots[0]) else 0
    cmp_ = gc.complexity(text, ctx, history, route["confidence"], needs_tests=code, test_command=test_command)
    if cmp_["score"]:
        route = gr.route(text, rules, capacity, mode, bump=cmp_["score"], depth=depth)
    return {"kind": "brief", "request": text, "route": route, "role": tpl["role"],
            "constraints": list(tpl["constraints"]), "return_contract": tpl["return_contract"],
            "verify": tpl["verify"], "test_command": test_command, "complexity": cmp_,
            "routing": {"depth": depth, "max_depth": rules.get("max_depth", 2), "may_delegate": route["may_delegate"],
                        "parent": parent_event},
            "context": ctx, "preflight": pre}


def render_md(b):
    r = b["route"]
    if b["kind"] == "none":
        return "# No brief (%s, tier %s)\n\n%s\n" % (r["class"], r["tier"], b["reason"])
    ctx = b["context"]
    L = ["# Brief: %s (tier %s, effort %s)" % (r["class"], r["tier"], r["effort"]), "", b["role"], "",
         "## Request", b["request"], "", "## Constraints"] + ["- " + c for c in b["constraints"]]
    L += ["", "## Context (%d files, prefetched by script; check before relying on it)" % len(ctx["files"])]
    for f in ctx["files"]:
        L.append("### %s (score %s)" % (f["path"], f["score"]))
        L += ["L%d: %s" % (s["line"], s["text"]) for s in f["snippets"]]
    L += ["", "## Verify", b["verify"]]
    if b["test_command"]:
        L.append("Test command: `%s`" % b["test_command"])
    L += ["", "## Return contract", b["return_contract"], "", "## Complexity %d of 3 (script-scored; tier bumped %d)" % (
        b["complexity"]["score"], r.get("bump", 0))]
    L += ["- " + x for x in b["complexity"]["reasons"]] or ["- no risk signals found"]
    rt = b["routing"]
    L += ["", "## Routing inside this task",
          "You are at delegation depth %d of at most %d." % (rt["depth"], rt["max_depth"])]
    if rt["may_delegate"]:
        L.append("If you hand any part to a subagent, route it first: `python3 gt_route_brief.py --depth %d --parent %s "
                 "--root DIR \"<sub-request>\"`. Use the tier it returns or a higher one, never a lower one." % (
                     rt["depth"] + 1, rt["parent"] or b.get("event_id") or "<this-event-id>"))
    else:
        L.append("Do not delegate further: do the work yourself.")
    L += ["", "## Preflight"]
    L += ["- [%s] %s: %s" % ("ok" if p["ok"] else "FAIL", p["check"], p["detail"]) for p in b["preflight"]]
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Pre-LLM brief builder and prefetch (no model)")
    ap.add_argument("--root", action="append")
    ap.add_argument("--test-command")
    ap.add_argument("--templates")
    ap.add_argument("--rules")
    ap.add_argument("--policy")
    ap.add_argument("--capacity")
    ap.add_argument("--mode", default="interactive", choices=gr.MODES)
    ap.add_argument("--max-files", type=int, default=6)
    ap.add_argument("--max-chars", type=int, default=4000)
    ap.add_argument("--depth", type=int, default=0)
    ap.add_argument("--parent")
    ap.add_argument("--log", action="store_true")
    ap.add_argument("--log-file")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("text", nargs="+")
    a = ap.parse_args(argv)
    sd = gr.state_dir()
    try:
        rules = gr._load(a.rules or gr.DEFAULT_RULES, True)
        gr.validate_rules(rules)
        pol = gr._load(a.policy or sd / "route-policy.json", bool(a.policy))
        if pol is not None:
            rules = gr.merge_overlay(rules, pol)
        cap = gr._load(a.capacity or sd / "route-capacity.json", bool(a.capacity))
        if cap is not None:
            gr.validate_capacity(cap, rules.get("ladder"))
        tpl = gr._load(a.templates or HERE / "gt_route_brief_templates.json", True)
        text = sys.stdin.read() if a.text == ["-"] else " ".join(a.text)
        lp = a.log_file or sd / "route-events.jsonl"
        b = build_brief(text, rules, tpl, a.root, cap, a.mode, a.test_command, a.max_files, a.max_chars,
                        depth=a.depth, parent_event=a.parent, log_path=lp)
        if a.log:
            eid = gr.log_event(b["route"], lp, text, a.parent, rules.get("validation"))
            b["event_id"] = eid
            b["validate"] = gr.should_validate(eid, rules.get("validation"))
            st = b.get("context", {}).get("stats", {})
            gr._append(lp, {"type": "brief", "ref": eid, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "kind": b["kind"],
                            "class": b["route"]["class"], "tier": b["route"]["tier"], "files": len(b.get("context", {}).get("files", [])),
                            "chars": st.get("chars"), "ms": st.get("ms"), "truncated": st.get("truncated"),
                            "complexity": b.get("complexity", {}).get("score")})
    except (OSError, ValueError, gr.RulesError) as e:
        print("gt_route_brief: problem: %s" % e, file=sys.stderr)
        return 2
    print(json.dumps(b) if a.json else render_md(b), end="\n" if a.json else "")
    return 0 if b["kind"] == "brief" else 3


if __name__ == "__main__":
    sys.exit(main())
