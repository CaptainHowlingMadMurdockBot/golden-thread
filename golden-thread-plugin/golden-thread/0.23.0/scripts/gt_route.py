#!/usr/bin/env python3
"""Layer 1 pre-LLM routing: request text in, execution path out. Standard library only.

    gt_route.py [--rules F] [--policy F] [--capacity F] [--mode interactive|background] [--log] [--json] TEXT...
    gt_route.py --after TIER                      the next available tier above TIER (after a failure)
    gt_route.py outcome EVENT_ID ok|failed|escalated|overridden [--tier T] [--tokens N] [--seconds S]
                [--reopened yes|no] [--validation agree|disagree] [--needed-tier T] [--log-file F]
    gt_route.py pending-validation [--log-file F]      event ids still owed a validation check

Used for EVERY request, whether or not a local model exists: it is a rules table, no model and no
network, so it costs milliseconds and no tokens. It returns a class, a start tier on a ladder (script,
local models, hosted open models, Haiku, Sonnet, Opus) and a route, or "unsure" (exit 3) so a later layer
decides. Three local files tailor it to one person, all optional, in GT_ROUTE_HOME (default
~/.claude/golden-thread/route): route-policy.json (an overlay: start tiers, added rules, weights),
route-capacity.json (which tiers exist, their slots and modes) and route-events.jsonl (the decision log,
which holds rule ids and lengths, never the request text). The overlay can add or tune rules but can never
remove or lower a hard override or start a class below its floor. A tier that is unavailable, or not for
the request's mode, is skipped upward; escalation only ever goes up.

Exit: 0 decided, 3 unsure (or no next tier), 2 a file is missing, unreadable or invalid (no route printed).
"""
import argparse, copy, json, os, re, sys, time, uuid
from pathlib import Path

MAX_CHARS = 20000
MODES = ("interactive", "background")
DEFAULT_AVAILABLE = ("script", "haiku", "sonnet", "opus-medium", "opus-xhigh")
RESULTS = ("ok", "failed", "escalated", "overridden")
VALIDATIONS = ("agree", "disagree")
MAX_DEPTH_LIMIT = 4
OVERLAY_KEYS = {"version", "unsure_below", "start", "rules", "hard_overrides", "weights", "disable_rules",
                "max_depth", "validation"}
DEFAULT_RULES = Path(__file__).resolve().parent / "gt_route_rules.json"
_CACHE = {}


class RulesError(Exception):
    pass


def state_dir():
    env = os.environ.get("GT_ROUTE_HOME")
    return Path(env) if env else Path.home() / ".claude" / "golden-thread" / "route"


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _patterns(items, where):
    if not isinstance(items, list) or not items or not all(isinstance(p, str) for p in items):
        raise RulesError("%s: 'any' must be a non-empty list of strings" % where)
    try:
        return [re.compile(p, re.IGNORECASE) for p in items]
    except re.error as e:
        raise RulesError("%s: bad pattern (%s)" % (where, e))


def _check_ladder(rules):
    ladder = rules.get("ladder")
    if ladder is None:
        return
    if not isinstance(ladder, list) or not ladder or not all(isinstance(t, str) for t in ladder) \
            or len(set(ladder)) != len(ladder):
        raise RulesError("ladder must be a non-empty list of unique tier names")
    for name, c in rules["classes"].items():
        s, f = c.get("start"), c.get("floor")
        if s is not None and s != "main" and s not in ladder:
            raise RulesError("class %r: start %r is not on the ladder" % (name, s))
        if f is not None:
            if f not in ladder:
                raise RulesError("class %r: floor %r is not on the ladder" % (name, f))
            if s is not None and s != "main" and ladder.index(s) < ladder.index(f):
                raise RulesError("class %r: start is below its floor" % name)


def _check_extras(rules):
    md = rules.get("max_depth", 2)
    if isinstance(md, bool) or not isinstance(md, int) or not 0 <= md <= MAX_DEPTH_LIMIT:
        raise RulesError("max_depth must be an integer from 0 to %d" % MAX_DEPTH_LIMIT)
    v = rules.get("validation")
    if v is None:
        return
    if not isinstance(v, dict) or not _num(v.get("sample")) or not 0 <= v["sample"] <= 1:
        raise RulesError("validation needs a sample between 0 and 1")
    try:
        time.strptime(str(v.get("until")), "%Y-%m-%d")
    except ValueError:
        raise RulesError("validation needs an until date (YYYY-MM-DD)")


def validate_rules(rules):
    """Raise RulesError unless the rules are well formed; return (threshold, overrides, rules)."""
    if not isinstance(rules, dict) or rules.get("version") != 1:
        raise RulesError("rules must be an object with version 1")
    classes = rules.get("classes")
    if not isinstance(classes, dict) or "unsure" not in classes:
        raise RulesError("classes must be an object that contains 'unsure'")
    for name, c in classes.items():
        if not isinstance(c, dict) or not isinstance(c.get("route"), str):
            raise RulesError("class %r needs a route" % name)
    _check_ladder(rules)
    _check_extras(rules)
    thr = rules.get("unsure_below", 0.6)
    if not _num(thr) or not 0 < thr <= 1:
        raise RulesError("unsure_below must be a number in (0, 1]")
    overrides, scored, seen = [], [], set()
    for o in rules.get("hard_overrides", []):
        if not isinstance(o, dict) or not isinstance(o.get("id"), str) or o.get("class") not in classes:
            raise RulesError("bad hard override %r" % (o,))
        if o["id"] in seen:
            raise RulesError("duplicate id %s" % o["id"])
        seen.add(o["id"])
        overrides.append((o["id"], o["class"], _patterns(o.get("any"), "override " + o["id"])))
    for r in rules.get("rules", []):
        if not isinstance(r, dict) or not isinstance(r.get("id"), str) or r.get("class") not in classes:
            raise RulesError("bad rule %r" % (r,))
        if r["id"] in seen:
            raise RulesError("duplicate id %s" % r["id"])
        seen.add(r["id"])
        w = r.get("weight")
        if not _num(w) or w <= 0:
            raise RulesError("rule %s needs a weight > 0" % r["id"])
        allp = _patterns(r["all"], "rule " + r["id"]) if "all" in r else []
        scored.append((r["id"], r["class"], _patterns(r.get("any"), "rule " + r["id"]), allp, w))
    if not scored and not overrides:
        raise RulesError("no rules")
    return thr, overrides, scored


def _compiled(rules):
    key = id(rules)
    hit = _CACHE.get(key)
    if hit is None or hit[0] is not rules:
        _CACHE[key] = hit = (rules, validate_rules(rules))
    return hit[1]


def merge_overlay(base, ov):
    """Return a new rules dict: base plus a person's overlay. Never lowers a hard override or a floor."""
    if not isinstance(ov, dict) or ov.get("version") != 1:
        raise RulesError("overlay must be an object with version 1")
    extra = set(ov) - OVERLAY_KEYS
    if extra:
        raise RulesError("unknown overlay keys: %s" % ", ".join(sorted(extra)))
    m = copy.deepcopy(base)
    validate_rules(m)
    ladder = m.get("ladder") or []
    if "unsure_below" in ov:
        m["unsure_below"] = ov["unsure_below"]
    for k in ("max_depth", "validation"):
        if k in ov:
            m[k] = ov[k]
    start = ov.get("start", {})
    if not isinstance(start, dict):
        raise RulesError("start must be an object")
    for cls, tier in start.items():
        if cls not in m["classes"] or tier not in ladder:
            raise RulesError("start: unknown class or tier (%s -> %s)" % (cls, tier))
        floor = m["classes"][cls].get("floor")
        if floor and ladder.index(tier) < ladder.index(floor):
            raise RulesError("start: %s cannot start below its floor %s" % (cls, floor))
        m["classes"][cls]["start"] = tier
    scored = {r["id"]: r for r in m.get("rules", [])}
    hard = {o["id"] for o in m.get("hard_overrides", [])}
    weights = ov.get("weights", {})
    if not isinstance(weights, dict):
        raise RulesError("weights must be an object")
    for rid, w in weights.items():
        if rid not in scored or not _num(w) or w <= 0:
            raise RulesError("weights: unknown rule or bad weight (%s)" % rid)
        scored[rid]["weight"] = w
    gone = ov.get("disable_rules", [])
    if not isinstance(gone, list):
        raise RulesError("disable_rules must be a list")
    for rid in gone:
        if rid in hard:
            raise RulesError("cannot disable hard override %s" % rid)
        if rid not in scored:
            raise RulesError("disable_rules: unknown rule %s" % rid)
    m["rules"] = [r for r in m.get("rules", []) if r["id"] not in gone] + list(ov.get("rules", []))
    m["hard_overrides"] = list(m.get("hard_overrides", [])) + list(ov.get("hard_overrides", []))
    validate_rules(m)
    return m


def validate_capacity(cap, ladder=None):
    if not isinstance(cap, dict) or cap.get("version") != 1 or not isinstance(cap.get("tiers"), dict):
        raise RulesError("capacity must be an object with version 1 and a tiers object")
    for name, t in cap["tiers"].items():
        if ladder is not None and name not in ladder:
            raise RulesError("capacity: tier %r is not on the ladder" % name)
        if not isinstance(t, dict) or not isinstance(t.get("available"), bool):
            raise RulesError("capacity: tier %r needs available true or false" % name)
        modes = t.get("modes")
        if modes is not None and (not isinstance(modes, list) or not modes or not set(modes) <= set(MODES)):
            raise RulesError("capacity: tier %r modes must be a subset of %s" % (name, list(MODES)))
        slots = t.get("slots")
        if slots is not None and (isinstance(slots, bool) or not isinstance(slots, int) or slots < 1):
            raise RulesError("capacity: tier %r slots must be an integer >= 1" % name)
        cost = t.get("cost_per_mtok")
        if cost is not None and (not _num(cost) or cost < 0):
            raise RulesError("capacity: tier %r cost_per_mtok must be a number >= 0" % name)
    return cap


def _tier_ok(tier, cap, mode):
    entry = cap["tiers"].get(tier) if cap else None
    if entry is None:
        return (True, "") if tier in DEFAULT_AVAILABLE else (False, "not declared available")
    if not entry["available"]:
        return False, "declared unavailable"
    if mode not in entry.get("modes", MODES):
        return False, "not for %s mode" % mode
    return True, ""


def pick_tier(rules, cls, cap, mode, bump=0):
    ladder, start = rules.get("ladder"), rules["classes"][cls].get("start")
    if not ladder or start is None:
        return None, []
    if start not in ladder:
        return start, []
    i = ladder.index(start)
    if start != "script":
        i = min(i + bump, len(ladder) - 1)
    skipped = []
    for t in ladder[i:]:
        ok, why = _tier_ok(t, cap, mode)
        if ok:
            return t, skipped
        skipped.append({"tier": t, "reason": why})
    return "main", skipped


def next_tier(after, rules, cap, mode="interactive"):
    ladder = rules.get("ladder") or []
    if after not in ladder:
        raise RulesError("unknown tier %r" % after)
    if cap is not None:
        validate_capacity(cap, ladder)
    for t in ladder[ladder.index(after) + 1:]:
        if _tier_ok(t, cap, mode)[0]:
            return t
    return None


def _result(rules, cls, conf, matched, reason, t0, cap, mode, locked=False, bump=0, depth=0):
    c = rules["classes"][cls]
    tier, skipped = pick_tier(rules, cls, cap, mode, bump)
    out = {"class": cls, "route": c["route"], "effort": c.get("effort", "none"), "tier": tier, "mode": mode,
           "skipped": skipped, "confidence": round(conf, 3), "decided_by": "script", "matched": matched,
           "escalate": cls == "unsure", "reason": reason, "bump": bump, "depth": depth,
           "may_delegate": depth < rules.get("max_depth", 2),
           "elapsed_ms": round((time.perf_counter() - t0) * 1000, 3)}
    if locked:
        out["locked"] = True
    return out


def route(text, rules, capacity=None, mode="interactive", bump=0, depth=0):
    t0 = time.perf_counter()
    if mode not in MODES:
        raise RulesError("mode must be one of %s" % list(MODES))
    for name, v in (("bump", bump), ("depth", depth)):
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise RulesError("%s must be an integer >= 0" % name)
    thr, overrides, scored = _compiled(rules)
    if capacity is not None:
        validate_capacity(capacity, rules.get("ladder"))
    R = lambda cls, conf, matched, why, locked=False: _result(rules, cls, conf, matched, why, t0, capacity, mode,
                                                              locked, bump, depth)
    if not isinstance(text, str) or not text.strip():
        return R("unsure", 0.0, [], "empty or non-text request")
    text = text[:MAX_CHARS]
    for oid, cls, pats in overrides:
        if any(p.search(text) for p in pats):
            return R(cls, 1.0, [oid], "hard override " + oid, True)
    totals, matched = {}, []
    for rid, cls, anyp, allp, w in scored:
        if any(p.search(text) for p in anyp) and all(p.search(text) for p in allp):
            totals[cls] = totals.get(cls, 0) + w
            matched.append(rid)
    ranked = sorted(totals.items(), key=lambda kv: -kv[1])
    if not ranked:
        return R("unsure", 0.0, [], "no rule matched")
    best, second = ranked[0][1], (ranked[1][1] if len(ranked) > 1 else 0)
    if best == second:
        return R("unsure", 0.0, matched, "tie between classes")
    conf = best / (best + second + 1.0)
    if conf < thr:
        return R("unsure", conf, matched, "confidence below threshold")
    return R(ranked[0][0], conf, matched, "rules matched")


def _append(path, line):
    path = Path(path)
    fresh = not path.parent.exists()
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if fresh:
        os.chmod(path.parent, 0o700)
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    try:
        os.write(fd, (json.dumps(line, separators=(",", ":")) + "\n").encode())
    finally:
        os.close(fd)


def should_validate(event_id, validation, today=None):
    """Deterministic sample: true for about `sample` of events until the `until` date (then never)."""
    if not isinstance(validation, dict) or not isinstance(event_id, str) or not re.fullmatch(r"[0-9a-f]{12}", event_id):
        return False
    today = today or time.strftime("%Y-%m-%d")
    if today > str(validation.get("until")):
        return False
    return int(event_id, 16) % 10000 < int(validation.get("sample", 0) * 10000)


def _event_id(v, what):
    if v is not None and (not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{12}", v)):
        raise ValueError("%s must be 12 hex characters" % what)


def log_event(result, path, text=None, parent=None, validation=None, today=None, extra=None):
    """Append one decision line (rule ids, class, tier, lengths; never the request text); return its id."""
    _event_id(parent, "parent")
    eid = uuid.uuid4().hex[:12]
    line = {"type": "route", "id": eid, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    for k in ("class", "route", "tier", "mode", "confidence", "matched", "escalate", "elapsed_ms", "bump", "depth"):
        line[k] = result.get(k)
    line["locked"] = bool(result.get("locked"))
    line["parent"] = parent
    line["validate"] = should_validate(eid, validation, today)
    line["chars"] = len(text) if isinstance(text, str) else None
    for k, v in (extra or {}).items():     # the delegation hook's short labels; never the request text
        line.setdefault(k, v[:80] if isinstance(v, str) else None)
    _append(path, line)
    return eid


def _shipped_tiers():
    try:
        return set(json.loads(DEFAULT_RULES.read_text()).get("ladder", [])) | {"main"}
    except (OSError, ValueError):
        return {"main"}


def log_outcome(path, event_id, result, tier=None, tokens=None, seconds=None, reopened=None, validation=None,
                needed_tier=None):
    _event_id(event_id, "event id")
    if not event_id:
        raise ValueError("event id must be 12 hex characters")
    if result not in RESULTS:
        raise ValueError("result must be one of %s" % list(RESULTS))
    if validation is not None and validation not in VALIDATIONS:
        raise ValueError("validation must be one of %s" % list(VALIDATIONS))
    if reopened is not None and not isinstance(reopened, bool):
        raise ValueError("reopened must be true or false")
    if needed_tier is not None and needed_tier not in _shipped_tiers():
        raise ValueError("needed_tier must be a tier on the ladder")
    _append(path, {"type": "outcome", "ref": event_id, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                   "result": result, "tier": tier, "tokens": tokens, "seconds": seconds, "reopened": reopened,
                   "validation": validation, "needed_tier": needed_tier})


def pending_validation(path):
    """Event ids flagged for validation that have no validated outcome yet."""
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return []
    flagged, done = [], set()
    for ln in lines:
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        if e.get("type") == "route" and e.get("validate") is True:
            flagged.append(e["id"])
        elif e.get("type") == "outcome" and e.get("validation") in VALIDATIONS:
            done.add(e.get("ref"))
    return [i for i in flagged if i not in done]


def _load(path, required):
    p = Path(path)
    if not p.exists() and not required:
        return None
    return json.loads(p.read_text())


def _outcome_cli(argv):
    ap = argparse.ArgumentParser(prog="gt_route.py outcome")
    ap.add_argument("event_id")
    ap.add_argument("result")
    ap.add_argument("--tier")
    ap.add_argument("--tokens", type=int)
    ap.add_argument("--seconds", type=float)
    ap.add_argument("--reopened", choices=("yes", "no"))
    ap.add_argument("--validation", choices=VALIDATIONS)
    ap.add_argument("--needed-tier")
    ap.add_argument("--log-file")
    a = ap.parse_args(argv)
    try:
        log_outcome(a.log_file or state_dir() / "route-events.jsonl", a.event_id, a.result, a.tier, a.tokens, a.seconds,
                    None if a.reopened is None else a.reopened == "yes", a.validation, a.needed_tier)
    except (OSError, ValueError) as e:
        print("gt_route: %s" % e, file=sys.stderr)
        return 2
    return 0


def _pending_cli(argv):
    ap = argparse.ArgumentParser(prog="gt_route.py pending-validation")
    ap.add_argument("--log-file")
    a = ap.parse_args(argv)
    for i in pending_validation(a.log_file or state_dir() / "route-events.jsonl"):
        print(i)
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "outcome":
        return _outcome_cli(argv[1:])
    if argv and argv[0] == "pending-validation":
        return _pending_cli(argv[1:])
    ap = argparse.ArgumentParser(
        description="Layer 1 request routing (no model)", formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="subcommands (each has its own --help):\n"
               "  outcome EVENT_ID ok|failed|escalated|overridden [--tier T] [--tokens N] [--seconds S]\n"
               "          [--reopened yes|no] [--validation agree|disagree] [--needed-tier T] [--log-file F]\n"
               "  pending-validation [--log-file F]")
    ap.add_argument("--rules")
    ap.add_argument("--policy")
    ap.add_argument("--capacity")
    ap.add_argument("--mode", default="interactive", choices=MODES)
    ap.add_argument("--log", action="store_true")
    ap.add_argument("--log-file")
    ap.add_argument("--after")
    ap.add_argument("--depth", type=int, default=0)
    ap.add_argument("--parent")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("text", nargs="*")
    a = ap.parse_args(argv)
    if not a.text and not a.after:
        ap.error("give the request text, or --after TIER")
    sd = state_dir()
    try:
        rules = _load(a.rules or DEFAULT_RULES, True)
        validate_rules(rules)
        pol = _load(a.policy or sd / "route-policy.json", bool(a.policy))
        if pol is not None:
            rules = merge_overlay(rules, pol)
        cap = _load(a.capacity or sd / "route-capacity.json", bool(a.capacity))
        if cap is not None:
            validate_capacity(cap, rules.get("ladder"))
        if a.after:
            nxt = next_tier(a.after, rules, cap, a.mode)
            print(json.dumps({"after": a.after, "next": nxt}) if a.json else (nxt or ""))
            return 0 if nxt else 3
        text = sys.stdin.read() if a.text == ["-"] else " ".join(a.text)
        res = route(text, rules, cap, a.mode, depth=a.depth)
        if a.log:
            res["event_id"] = log_event(res, a.log_file or sd / "route-events.jsonl", text, a.parent, rules.get("validation"))
            res["validate"] = should_validate(res["event_id"], rules.get("validation"))
    except (OSError, ValueError, RulesError) as e:
        print("gt_route: problem: %s" % e, file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(res))
    else:
        print("%s %s %s %.2f %s" % (res["class"], res["route"], res["effort"], res["confidence"], res["tier"]))
    return 3 if res["escalate"] else 0


if __name__ == "__main__":
    sys.exit(main())
