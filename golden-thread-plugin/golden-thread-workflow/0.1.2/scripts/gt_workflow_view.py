#!/usr/bin/env python3
"""gt_workflow_view.py -- the data behind the workflow view page (read-only, never runs anything).

For every workflow (yours and the starters) it emits the boxes of the flow: each step with the SHAPE for what it does,
the ICON in its corner, the CATEGORY (its fill colour), a plain-words line, how often runs reached it, and the RING for
what happened in the last run. A loop carries its passes. Counts come from the run folders gt keeps (RUN_KEEP_DAYS) and
the last run's own state; nothing a run produced is shown, only authored text and statuses.

The page draws; this script decides. Keeping the rules here means they are unit-tested in Python.
"""
import json
import os
import re
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

PAGE = "workflow-view"
BUDGET_SECONDS = 8
MAX_WORKFLOWS = 200
MAX_RUNS_PER_WORKFLOW = 40
MAX_STATE_BYTES = 1048576
TAG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")
MAX_TAGS = 6
RUN_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$")

# shape = what the step does; icon sits in the box's upper-left corner; category = the tool-chest group (fill colour)
SHAPE_ICON = {"doc": "⌕", "rect": "✎", "para": "⚒", "dia": "?", "hex": "✔", "fold": "▤",
              "pill": "", "frame": "↻", "clock": "◷"}
# 2026-11-22 tiles: wait is a script on the clock shape, if a diamond, set a lined page, folder the folder shape
CATEGORY_OF_KIND = {"claude": "claude", "agent": "claude", "farm": "farm", "run": "script", "you": "you",
                    "lotr": "lotr", "loop": "loop", "wait": "script", "if": "loop", "set": "script",
                    "folder": "script"}
SHAPE_OF_KIND = {"wait": "clock", "if": "dia", "set": "rect", "folder": "fold"}
CHECK_WORDS = re.compile(r"\b(review|check|verify|validate|audit|test|gate)\b", re.I)
SCOPE_WORDS = re.compile(r"\b(scope|plan|read|inspect|find|list|fetch|look)\b", re.I)
WRITE_WORDS = re.compile(r"\b(draft|write|compose|generate|summar)", re.I)
FIX_WORDS = re.compile(r"\b(fix|repair|apply|patch|redesign|edit|update)\b", re.I)
RECORD_SCRIPTS = ("gt_write_queue.py", "gt_log.py", "gt_sync.py")


def shape_of(st):
    """The shape for a step: an explicit `shape` the author gave, else from its kind and what it says it does."""
    kind = st.get("kind")
    if kind in SHAPE_OF_KIND:                                     # a tile's shape is fixed: no author's shape overrides it
        return SHAPE_OF_KIND[kind]
    explicit = st.get("shape")
    if explicit in SHAPE_ICON and explicit not in ("pill", "frame", "clock"):
        return explicit
    text = str(st.get("title") or st.get("id") or "")           # the title says what it does; long prompts mention everything
    if FIX_WORDS.search(text) and kind in ("claude", "agent", "farm"):
        return "para"
    if kind == "you":
        return "dia"
    if kind == "loop":
        return "frame"
    if kind == "run":
        script = str(st.get("script") or "")
        if script in RECORD_SCRIPTS:
            return "fold"
        if script in ("gt_test_run.py", "gt_check.py", "gt_scan.py") or CHECK_WORDS.search(text):
            return "hex"
        return "para"
    if kind == "farm":
        if st.get("class") == "review" or CHECK_WORDS.search(text):
            return "hex"
        return "rect"
    if kind in ("claude", "agent", "lotr"):
        if CHECK_WORDS.search(text):
            return "hex"
        if WRITE_WORDS.search(text):
            return "rect"
        if SCOPE_WORDS.search(text) and kind == "lotr":
            return "doc"
        return "para"
    return "para"


def tags_of(doc):
    """Up to MAX_TAGS lowercase tags from `tags` (the author's), else from `personas`."""
    raw = doc.get("tags")
    if not isinstance(raw, list):
        raw = doc.get("personas")
    out = []
    for t in raw if isinstance(raw, list) else []:
        t = str(t).strip().lower().replace(" ", "-")
        if TAG_RE.match(t) and t not in out:
            out.append(t)
    return out[:MAX_TAGS]


def base_id(sid, loop_ids):
    """'climb_p3_fix' -> ('fix', 3) for a step of loop 'climb'; ('climb', None) for 'climb_exhausted'; else (sid, None).
    A loop inside a loop is peeled prefix by prefix ('outer_p2_inner_p1_work' -> 'work'); the pass numbers are then
    combined so that a later pass still sorts later and two different passes stay different."""
    n = None
    again = True
    while again:
        again = False
        for lid in loop_ids:
            m = re.match(r"^%s_p([0-9]+)_(.+)$" % re.escape(lid), sid)
            if m:
                sid = m.group(2)
                n = (n or 0) * 10000 + int(m.group(1))
                again = True
                break
    return sid, n


def all_loop_ids(steps):
    """-> the ids of every loop in `steps`, nested ones included (a loop's body and redesign body, an if's branches),
    outer loops first; walked without recursion."""
    out = []
    todo = [steps]
    while todo:
        cur = todo.pop(0)
        for st in cur if isinstance(cur, list) else []:
            if not isinstance(st, dict):
                continue
            if st.get("kind") == "loop":
                if isinstance(st.get("id"), str) and st["id"] not in out:
                    out.append(st["id"])
                todo.append(st.get("body"))
                rd = st.get("redesign")
                if isinstance(rd, dict):
                    todo.append(rd.get("body"))
            elif st.get("kind") == "if":
                todo.extend(st.get(key) for key in ("then", "else"))
    return out


def read_state(path):
    try:
        if os.path.islink(path) or os.path.getsize(path) > MAX_STATE_BYTES:
            return None
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def collect_runs(wf, name):
    """-> the states (newest first) of this workflow's run folders that still exist, bounded."""
    root = wf.runs_dir()
    try:
        ids = sorted((i for i in os.listdir(root) if RUN_ID.match(i)), reverse=True)
    except OSError:
        return []
    out = []
    for rid in ids:
        st = read_state(os.path.join(root, rid, "state.json"))
        if st and st.get("name") == name and isinstance(st.get("steps"), dict):
            out.append(st)
            if len(out) >= MAX_RUNS_PER_WORKFLOW:
                break
    return out


def count_steps(runs, loop_ids):
    """-> {base id: {"reached", "ok", "failed", "waiting", "skipped"}} over every kept run."""
    counts = {}
    for st in runs:
        seen = set()
        for sid, rec in st["steps"].items():
            if not isinstance(rec, dict):
                continue
            base, _n = base_id(sid, loop_ids)
            c = counts.setdefault(base, {"reached": 0, "ok": 0, "failed": 0, "waiting": 0, "skipped": 0})
            status = rec.get("status")
            if status in c:
                c[status] += 1
            if status != "skipped" and (base, _n) not in seen:
                seen.add((base, _n))
                c["reached"] += 1
    return counts


def ring_of(status):
    return {"ok": "pass", "failed": "fail", "waiting": "wait", "skipped": "skip"}.get(status, "none")


def last_status(state, sid, loop_ids):
    """-> (ring, note) of a step in one run; for a loop body step, the latest pass that ran it."""
    if state is None:
        return "none", ""
    steps = state["steps"]
    best, best_n = None, -1                                       # the latest pass that RAN it (not skipped)
    any_rec, any_n = None, -1                                     # else the latest record at all (all skipped)
    for k, rec in steps.items():
        base, n = base_id(k, loop_ids)
        if base != sid or not isinstance(rec, dict):
            continue
        n = n if n is not None else 0
        if n >= any_n:
            any_rec, any_n = rec, n
        if rec.get("status") != "skipped" and n >= best_n:
            best, best_n = rec, n
    if best is None:
        best = any_rec
    if best is None:
        return "none", ""
    return ring_of(best.get("status")), str(best.get("note") or "")[:200]


def node_for(wf, ui, doc, st, scrub, approvals, counts, state, loop_ids):
    kind = st.get("kind") or "run"
    sid = st.get("id") if isinstance(st.get("id"), str) else ""
    try:
        words, badges = ui.step_words(wf, doc, st, approvals, scrub)
    except Exception:                                             # noqa: BLE001
        words, badges = "", []
    ring, note = last_status(state, sid, loop_ids)
    title = str(st.get("title") or sid)
    title = re.sub(r"\s*\([^)]*\{\{[^)]*\)", "", title)         # "(model {{loop.item}}, pass {{loop.n}})" is a run-time detail
    title = re.sub(r"\{\{[^}]*\}\}", "", title).strip() or sid
    if words.lower().startswith(title.lower()):                    # the title is shown on its own line already
        words = words[len(title):].lstrip(": ")
    shape = shape_of(st)
    node = {"id": scrub.text(sid, 40), "kind": scrub.text(kind, 20), "shape": shape, "icon": SHAPE_ICON.get(shape, ""),
            "category": CATEGORY_OF_KIND.get(kind, "script"),
            "title": scrub.text(title, 90), "words": scrub.text(words, 110),
            "badges": [scrub.text(b, 40) for b in badges][:4], "ring": ring,
            "counts": counts.get(sid, {"reached": 0, "ok": 0, "failed": 0, "waiting": 0, "skipped": 0}),
            "error": scrub.text(note, 160) if ring == "fail" and note else ""}
    if kind == "loop":
        over = st.get("over") if isinstance(st.get("over"), list) else None
        table = escalation_table_of(wf, st)
        if table:
            over = escalation_plan(wf, table)               # the planned model of each pass, on a single problem
        n_passes = len(over) if over else int(st.get("repeat") or 0)
        passes = []
        for i in range(1, n_passes + 1):
            item = scrub.text(over[i - 1], 24) if over else ""
            seen = [rec for k, rec in (state["steps"].items() if state else [])
                    if isinstance(rec, dict) and re.match(r"^%s_p%d_" % (re.escape(sid), i), k)]
            if not seen:
                status = "none"
            elif any(r.get("status") == "failed" for r in seen):
                status = "fail"
            else:
                status = "pass"
            passes.append({"n": i, "item": item, "ring": status})
        ran = [p for p in passes if p["ring"] != "none"]
        exhausted = bool(state and (state["steps"].get(sid + "_exhausted") or {}).get("status") == "ok")
        node["loop"] = {"passes": passes, "ran": len(ran), "of": n_passes,
                        "escalation": (scrub.text(st["escalation"], 40) if isinstance(st.get("escalation"), str)
                                       else "custom") if table else "",
                        "until": scrub.text(json.dumps(st.get("until")) if st.get("until") else "", 80),
                        "exhausted": scrub.text(st.get("exhausted") or "", 200)}
        node["ring"] = "fail" if exhausted else ("pass" if ran else "none")
        node["body"] = [node_for(wf, ui, doc, b, scrub, approvals, counts, state, loop_ids)
                        for b in (st.get("body") or []) if isinstance(b, dict)]
    if kind == "if":
        # 2026-11-22: the visible branch. Its id is gone once it expands, so its ring is read from its branch steps:
        # the branch whose steps ran is the one taken
        try:
            cond = wf.cond_text(st["condition"]) if isinstance(st.get("condition"), dict) else ""
        except Exception:                                         # noqa: BLE001
            cond = ""
        arms = {}
        for key in ("then", "else"):
            arms[key] = [node_for(wf, ui, doc, b, scrub, approvals, counts, state, loop_ids)
                         for b in (st.get(key) if isinstance(st.get(key), list) else []) if isinstance(b, dict)]

        def ran(lst):
            return [b for b in lst if b.get("ring") in ("pass", "fail", "wait")]
        taken = "then" if ran(arms["then"]) else "else" if ran(arms["else"]) else ""
        node["branch"] = {"condition": scrub.text(cond, 160), "then": arms["then"], "else": arms["else"], "taken": taken}
        rings = [b.get("ring") for b in ran(arms["then"]) + ran(arms["else"])]
        node["ring"] = "fail" if "fail" in rings else "wait" if "wait" in rings else "pass" if rings else "none"
    return node


def escalation_table_of(wf, st):
    """-> the resolved escalation table of a loop step, or None (no escalation, or one that does not check out)."""
    if not (isinstance(st, dict) and "escalation" in st and hasattr(wf, "escalation_resolve")):
        return None
    try:
        return wf.escalation_resolve(st.get("escalation"))[0]
    except Exception:                                             # noqa: BLE001
        return None


def escalation_plan(wf, table):
    """The model of each pass of an escalation as planned for ONE problem that stays the same (a different problem
    resets it at run time): one fix per strike, then the last pass, which only checks."""
    plan = []
    for r in table["rows"]:
        plan += [r["model"]] * r["strikes"]
    return plan + ["check"]


def ladder_of(doc, state, wf=None):
    """The model ladder of the first loop that walks models (`over`, or an escalation table), with the rungs the last
    run reached."""
    for st in doc.get("steps") or []:
        table = escalation_table_of(wf, st) if wf is not None else None
        if table:
            plan = [m for m in escalation_plan(wf, table) if m != "check"]
            order = []
            for m in plan:
                if m not in order:
                    order.append(m)
            used = {}
            for i, m in enumerate(plan, 1):
                for k in (state["steps"] if state else {}):
                    if re.match(r"^%s_p%d_" % (re.escape(st["id"]), i), k):
                        used[m] = used.get(m, 0) + 1
            return [{"model": m, "passes": used.get(m, 0)} for m in order]
        if isinstance(st, dict) and st.get("kind") == "loop" and isinstance(st.get("over"), list):
            order = []
            for m in st["over"]:
                if str(m) not in order:
                    order.append(str(m))
            used = {}
            for i, m in enumerate(st["over"], 1):
                for k in (state["steps"] if state else {}):
                    if re.match(r"^%s_p%d_" % (re.escape(st["id"]), i), k):
                        used[str(m)] = used.get(str(m), 0) + 1
            return [{"model": m, "passes": used.get(m, 0)} for m in order]
    return []


def run_passes(wf, doc, state, loop_ids):
    """-> (passes, top) for ONE kept run: how many loop passes it ran, and whether it reached the top model of the
    first loop that walks models (False when no loop walks more than one model)."""
    seen = set()
    for sid in (state.get("steps") or {}) if isinstance(state, dict) else ():
        for lid in loop_ids:
            m = re.match(r"^%s_p([0-9]+)_" % re.escape(lid), sid)
            if m:
                seen.add((lid, int(m.group(1))))
    plan, plan_lid = [], None
    for st in doc.get("steps") or []:
        if not (isinstance(st, dict) and st.get("kind") == "loop" and isinstance(st.get("id"), str)):
            continue
        table = escalation_table_of(wf, st)
        if table:
            plan = [m for m in escalation_plan(wf, table) if m != "check"]
        elif isinstance(st.get("over"), list):
            plan = [str(m) for m in st["over"]]
        if plan:
            plan_lid = st["id"]
            break
    top = False
    order = []
    for m in plan:
        if m not in order:
            order.append(m)
    if len(order) > 1:
        top = any(lid == plan_lid and 0 < n <= len(plan) and plan[n - 1] == order[-1] for lid, n in seen)
    return len(seen), top


def tile_approval(entry, approvals):
    """Slice 2b-2: a tile's approval badge, aggregated over its expanded write steps -> "all", "some", "none", or ""
    when it holds no write."""
    ids = [i for i in (entry.get("steps") or []) if i in approvals] if isinstance(entry, dict) else []
    if not ids:
        return ""
    ok = sum(1 for i in ids if approvals.get(i) == "approved")
    return "all" if ok == len(ids) else ("some" if ok else "none")


APPROVAL_BADGE = {"all": "approved", "some": "some changes approved", "none": "changes not approved"}


def pins_of(wf, doc, exp, prov, scrub):
    """Slice 2b-2: one read-only "pinned copy" per tile: its name, source, source hash, pin, and whether the original
    changed since ("newer version available")."""
    if prov is None or not hasattr(wf, "pinned_copies"):
        return []
    try:
        rows = wf.pinned_copies(doc, exp, prov)
    except Exception:                                             # noqa: BLE001
        return []
    return [{"tile": scrub.text(r["tile"], 120), "number": r["number"], "workflow": scrub.text(r["workflow"], 110),
             "shadow": scrub.text(r["shadow"], 130), "source": scrub.text(r["source"], 110),
             "source_sha": scrub.text(r["source_sha"], 80), "pin": scrub.text(r["pin"], 80), "newer": bool(r["newer"]),
             "original_gone": bool(r["original_gone"]), "words": scrub.text(r["words"], 160)} for r in rows]


def view_of(wf, ui, name, doc, mine, scrub, runlog):
    exp, prov = None, None
    try:
        # fix pass of 2b-1: the approvals of the EXPANDED document (a chain's are keyed by its expanded ids)
        if hasattr(wf, "ShadowProvider"):
            prov = wf.ShadowProvider(doc.get("name") if isinstance(doc, dict) else None)
            exp, bad = wf.expand_checked(doc, prov)
        else:
            exp, bad = wf.expand_checked(doc) if hasattr(wf, "expand_checked") else (None, None)
        approvals = {} if bad else wf.approval_status(doc, exp)
    except Exception:                                             # noqa: BLE001
        approvals, exp, prov = {}, None, None
    loop_ids = all_loop_ids(doc.get("steps") or [])            # nested loops too: their pass ids map back as well
    runs = collect_runs(wf, name) if mine else []
    counts = count_steps(runs, loop_ids)
    state = runs[0] if runs else None
    nodes = [node_for(wf, ui, doc, st, scrub, approvals, counts, state, loop_ids)
             for st in (doc.get("steps") or []) if isinstance(st, dict)]
    table = exp.get("_tiles") if isinstance(exp, dict) and isinstance(exp.get("_tiles"), dict) else {}
    for st, node in zip([s for s in (doc.get("steps") or []) if isinstance(s, dict)], nodes):
        if isinstance(node, dict) and st.get("kind") == "workflow":
            node["approval"] = tile_approval(table.get(st.get("id")), approvals)
            if node["approval"]:
                node.setdefault("badges", []).append(APPROVAL_BADGE[node["approval"]])
    log = [d for d in runlog if d.get("name") == name][-8:][::-1]
    # the stats count over the same kept runs the flow panel counts (the run folders), not the last 8 log lines
    stats = {"runs": len(runs), "done": 0, "failed": 0, "waiting": 0, "fix_passes_avg": None, "top_runs": 0}
    per_run = {}
    pass_counts = []
    for d in runs:
        s = d.get("status")
        if s in ("done", "owner-decided"):
            stats["done"] += 1
        elif s == "failed":
            stats["failed"] += 1
        elif s in ("waiting", "needs-attention"):
            stats["waiting"] += 1
        n_pass, top = run_passes(wf, doc, d, loop_ids)
        per_run[d.get("run")] = (n_pass, top)
        if n_pass:
            pass_counts.append(n_pass)
        if top:
            stats["top_runs"] += 1
    if pass_counts:
        stats["fix_passes_avg"] = round(sum(pass_counts) / len(pass_counts), 1)
    return {"name": scrub.text(name, 60), "title": scrub.text(doc.get("title"), 120),
            "description": scrub.text(doc.get("description"), 400), "tags": tags_of(doc), "mine": mine,
            "personas": [scrub.text(p, 24) for p in (doc.get("personas") or []) if isinstance(p, str)][:4],
            "inputs": [{"name": scrub.text(i.get("name"), 40), "type": scrub.text(i.get("type"), 16),
                        "required": bool(i.get("required")), "prompt": scrub.text(i.get("prompt"), 120)}
                       for i in (doc.get("inputs") or []) if isinstance(i, dict)][:12],
            "notes": [scrub.text(n, 200) for n in (doc.get("notes") or []) if isinstance(n, str)][:6],
            "nodes": nodes, "ladder": ladder_of(doc, state, wf), "stats": stats,
            "pins": pins_of(wf, doc, exp, prov, scrub) if table else [],
            "kept_runs": len(runs),
            "run_command": scrub.text(ui.run_command(["python3", ui.wf_script(wf)], name, doc)["command"], 400) if mine else "",
            "runs": [{"run": scrub.text(d.get("run"), 24), "started": scrub.text(d.get("started"), 30),
                      "status": scrub.text(d.get("status"), 20), "seconds": d.get("seconds"),
                      "escalated": len(d.get("escalated") or []),
                      "passes": per_run.get(d.get("run"), (None, False))[0],
                      "top": bool(per_run.get(d.get("run"), (None, False))[1])} for d in log]}


def build(wf):
    import gt_workflow_ui as ui
    scrub = ui.Scrub(wf)
    runlog = ui.read_runs_tail(wf)[0]
    out = {}
    for name in wf.user_names()[:MAX_WORKFLOWS]:
        doc, _e = wf.load_user(name)
        if isinstance(doc, dict):
            out[name] = view_of(wf, ui, name, doc, True, scrub, runlog)
    for name, doc in sorted(wf.load_starters().items())[:MAX_WORKFLOWS]:
        if isinstance(doc, dict) and name not in out:
            out[name] = view_of(wf, ui, name, doc, False, scrub, runlog)
    tags = sorted({t for v in out.values() for t in v["tags"]})
    return {"page": PAGE, "generated": time.strftime("%Y-%m-%d %H:%M:%S"), "workflows": out,
            "names": sorted(out), "tags": tags, "claude_requests": bool(ui.claude_requests_on())}


def main():
    done = []

    def watchdog():
        if not done:
            sys.stdout.write(json.dumps({"page": PAGE, "state": "unknown", "workflows": {}, "names": [], "tags": [],
                                         "error": "the workflows took too long to read"}) + "\n")
            sys.stdout.flush()
            os._exit(0)
    t = threading.Timer(BUDGET_SECONDS, watchdog)
    t.daemon = True
    t.start()
    try:
        import gt_workflow as wf
        data = build(wf)
    except Exception as e:                                        # noqa: BLE001 -- the page shows "unknown"
        data = {"page": PAGE, "state": "unknown", "workflows": {}, "names": [], "tags": [],
                "error": "the workflows could not be read (%s); try again, or run /gt:gt-doctor to check the install" % type(e).__name__}
    done.append(True)
    t.cancel()
    sys.stdout.write(json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
