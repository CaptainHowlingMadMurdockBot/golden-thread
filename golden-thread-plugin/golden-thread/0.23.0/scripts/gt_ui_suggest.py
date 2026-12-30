#!/usr/bin/env python3
"""gt_ui_suggest.py -- the console's guide suggestions: run a guide's judge step on LOCAL engines only (never a paid
or live-session one) and return the values it may pre-fill. Nothing is saved; the person sees and edits each value."""
import sys
sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
import os, re, json, hashlib, secrets, datetime, copy
from gt_form import validate_guide

def _read_default(name, args, home):
    import gt_form
    return gt_form.read_source(name, args, home=home)

def _abs_path(v):
    return isinstance(v, str) and v != "" and os.path.isabs(os.path.expanduser(v))


def _in_project(v, project):
    """True when the path `v` is the project folder or under it. No project known: False (nothing is listed)."""
    if not project:
        return False
    try:
        p = os.path.realpath(os.path.expanduser(v))
        root = os.path.realpath(os.path.expanduser(str(project)))
    except (OSError, ValueError, TypeError):
        return False
    return p == root or p.startswith(root.rstrip(os.sep) + os.sep)


def _scope(opts, project):
    """A source's options limited to the session's project: a file path outside it (or any path when the project is
    not known) is left out; a value that is not a path is kept."""
    return [o for o in opts if not _abs_path(o) or _in_project(o, project)]


def suggest(roots, name, answers, *, home, judge_cls=None, read=None, project=None) -> dict:
    """`project`: the console session's working project folder. Only its files are offered or accepted; with no
    known project no file is."""
    if project is not None and (not isinstance(project, str) or not os.path.isdir(project)):
        project = None
    # name check
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name):
        return {"ok": False, "why": "no such guide"}
    # locate guide
    guide = None; guide_path = None
    for r in roots:
        p = os.path.join(r, "templates", "guides", f"{name}.json")
        if not os.path.isfile(p):
            continue
        try:
            with open(p, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
        except Exception:
            continue
        if not validate_guide(doc, origin="gt"):
            guide, guide_path = doc, p
            break
    if not guide:
        return {"ok": False, "why": "no such guide"}
    # find judge step
    judge = next((s for s in guide["steps"] if s.get("kind") == "judge" and s.get("suggests")), None)
    if not judge or not (str(judge.get("model", "")).startswith("farm:") and str(judge.get("max_model", "")).startswith("farm:")):
        return {"ok": False, "why": "this guide has no suggestion step"}
    # first form step
    first = next((s for s in guide["steps"] if s.get("kind") == "form"), None)
    if not isinstance(answers, dict) or set(answers) != {f["id"] for f in first.get("fields", [])}:
        return {"ok": False, "why": "type something first"}
    for v in answers.values():
        if not isinstance(v, str) or not v.strip() or len(v) > 2000:
            return {"ok": False, "why": "type something first"}
    # target step
    target = next((s for s in guide["steps"] if s.get("id") == judge["suggests"]["step"]), None)
    # options for suggested fields
    read = read or _read_default
    opts_map = {}
    scoped = set()                  # props whose options came from a source and were limited to the project
    for fid, prop in judge["suggests"]["fields"].items():
        fld = next((f for f in target.get("fields", []) if f.get("id") == fid), {})
        if isinstance(fld.get("choices"), list):
            opts = fld["choices"]
        elif "source" in fld:
            src = fld["source"]
            r = read(src["name"], src.get("args", {}), home)
            opts = [i["value"] for i in r.get("items", []) if isinstance(i, dict) and "value" in i] if r.get("ok") else []
            opts = _scope(opts, project)
            scoped.add(prop)
        else:
            opts = []
        if opts:
            opts_map[prop] = opts
    # build step for local engine
    step = copy.deepcopy(judge)
    step["engines"] = ["farm-local"]
    step["choose"] = [{"field": p, "options": o} for p, o in opts_map.items()]
    if not step["choose"]:
        step.pop("choose", None)
    step["input"] = dict(judge.get("input") or {}, options=opts_map)
    # ctx & run
    today = datetime.date.today().isoformat()
    ctx = {"inputs": {}, "run": {"id": "ui", "dir": "", "date": today},
           "steps": {first["id"]: {"status": "ok", "output": dict(answers)}}}
    with open(guide_path, "rb") as fh:
        sha = "sha256:" + hashlib.sha256(fh.read()).hexdigest()
    run_ctx = {"name": name, "sha": sha, "start": "attended",
               "kinds": {s["id"]: s.get("kind") for s in guide["steps"]},
               "judge_paid": "off", "consent": [], "session_ok": False,
               "run_id": secrets.token_hex(8), "enabled_by_owner": False,
               "spent_usd": 0.0, "run_cap_usd": 0.0}
    # judge execution
    if judge_cls is None:
        from gt_judge import JudgeRun
        judge_cls = JudgeRun
    j = None
    try:
        j = judge_cls(step, ctx, run_ctx)
        out = j.next()
    except Exception as e:
        typ = type(e).__name__
        return {"ok": True, "step": target["id"], "fields": {}, "why": f"the local model could not be asked ({typ})"}
    finally:
        if j is not None:
            j.close()
    # interpret result
    if out.get("do") == "done" and out.get("suggest"):
        raw = out["suggest"].get("fields", {})
        keep = {}
        for k, v in raw.items():
            if k not in judge["suggests"]["fields"]:
                continue
            opts = opts_map.get(k, [])
            if opts:
                if v in opts:
                    keep[k] = v
            elif k in scoped:
                continue            # a source field with nothing in this project: nothing may be suggested
            else:
                if isinstance(v, str) and len(v) <= 400 and (not _abs_path(v) or _in_project(v, project)):
                    keep[k] = v
        return {"ok": True, "step": target["id"], "fields": keep,
                "label": out["suggest"].get("label", "suggested by a model")}
    if out.get("do") == "fallback":
        return {"ok": True, "step": target["id"], "fields": {}, "why": str(out.get("why", ""))[:300]}
    return {"ok": True, "step": target["id"], "fields": {}, "why": "no local engine can answer this"}
