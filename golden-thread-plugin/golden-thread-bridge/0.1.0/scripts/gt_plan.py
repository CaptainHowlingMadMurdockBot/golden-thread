#!/usr/bin/env python3
"""gt_plan.py - validate an execution plan for the orchestrator and its drones.

READ-ONLY. No model, no network, no vault write. Standard library only.

    gt_plan.py validate PLAN.json [--parallel-max N] [--json]
    gt_plan.py hash PLAN.json
    gt_plan.py example

A plan is a JSON object (format version 1):

  version        1
  plan_id        slug, [a-z0-9][a-z0-9-]{2,60}
  title          short text
  budget         {max_usd, max_wall_minutes}            whole-plan caps
  parallel_max   int 1..7 (design cap; the machine-wide gt setting still binds)
  orchestrator   {backend, model}                      it never does the work
  escalate_on    list of triggers that stop a unit and ask the owner (phone card)
  approval       {approved_by, approved_at, plan_hash} written by the owner's approval,
                 never by the orchestrator; omit while drafting
  units[]        id, goal, depends_on[], profile{backend, model, settings_file?},
                 tools[], scope{paths[], writes[]}, budget{max_usd, max_turns, max_tokens_eq?},
                 result{max_bytes}, acceptance{checks[], verifier_unit}

Rounds mode (gt_mc, D7): `rounds` true, `rounds_ledger` (the review ledger's absolute path),
optional `max_rounds` (1..6, a per-window ceiling), optional `budget.max_tokens_eq`
(cumulative) and unit `budget.max_tokens_eq` (per round). None of these is allowed in a
plan without `"rounds": true`.

Drone scope comes from the approved plan, never from the orchestrator at run time:
`hash` prints the digest the approval must carry, so a plan edited after approval
no longer validates as approved.

Exit 0 = valid (warnings allowed), 1 = invalid, 2 = usage / unreadable file.
"""
import hashlib
import json
import math
import os
import re
import sys

VERSION = 1
HARD_PARALLEL_CAP = 7
MAX_ROUNDS = 6   # D7: the per-window ceiling of a rounds plan
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,60}$")
UNIT_RE = re.compile(r"^[a-z][a-z0-9_]{0,30}$")
BACKENDS = {"claude", "local"}
UNIT_BACKENDS = BACKENDS | {"dart"}   # a unit may run through DART (gt_drone); the orchestrator may not
DART_TEST_RE = re.compile(r"\Atest_[A-Za-z0-9_]{1,60}\Z")   # a DART unit's test module names
CHECK_TYPES = {"command", "file_exists", "file_contains", "review"}
ESCALATIONS = {
    "missing_information", "production", "money", "secrets", "destruction",
    "market_hours", "budget_overrun", "repeated_failure", "acceptance_failed",
}
# the escalations a plan may not drop: the owner's standing rulings
REQUIRED_ESCALATIONS = {"secrets", "destruction", "production", "budget_overrun",
                        "acceptance_failed"}
FORBIDDEN_TOOLS = {"*", "Bash(*)", "Bash:*"}  # an unrestricted shell is not a scope
SECRET_PATH_RE = re.compile(
    r"(\.env\b|\.ssh|\.aws|\.gnupg|id_rsa|id_ed25519|credentials?|secrets?\b|"
    r"\.age\b|keychain|token|passw)", re.I)
PROTECTED_WRITE_RE = re.compile(
    r"(^|/)(\.claude|\.git|golden-thread/hooks|core-rules)(/|$)")


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)


TOKENS_MAX = 10 ** 12   # the largest max_tokens_eq a plan may name


def _pos(v):
    """A number > 0 and at most TOKENS_MAX (not a bool). An int is compared as an int, so a huge one never overflows."""
    if not _num(v):
        return False
    if isinstance(v, float) and not math.isfinite(v):
        return False
    return 0 < v <= TOKENS_MAX


def _tokens_field(v, name, rounds, need):
    if need(rounds, f"{name} is only in a rounds plan (\"rounds\": true)"):
        need(_pos(v), f"{name} must be a number > 0 and at most {TOKENS_MAX:.0e}")


def _rounds_fields(plan, rounds, need):
    """D7 rounds mode (gt_mc): `rounds` true, `rounds_ledger` the review ledger (absolute path), `max_rounds` the
    per-window ceiling 1..MAX_ROUNDS, `budget.max_tokens_eq` cumulative. None of them is allowed without rounds."""
    if "rounds" in plan:
        need(rounds, "rounds must be true (or left out)")
    if "rounds_ledger" in plan or rounds:
        lp = plan.get("rounds_ledger")
        if need(rounds, "rounds_ledger is only in a rounds plan (\"rounds\": true)"):
            need(isinstance(lp, str) and os.path.isabs(lp) and ".." not in re.split(r"[\\/]", lp),
                 "rounds_ledger must be the review ledger's absolute path, without ..")
    if "max_rounds" in plan:
        mr = plan["max_rounds"]
        if need(rounds, "max_rounds is only in a rounds plan (\"rounds\": true)"):
            need(_int(mr) and 1 <= mr <= MAX_ROUNDS, f"max_rounds must be an integer 1..{MAX_ROUNDS} (a per-window ceiling)")
    bud = plan.get("budget")
    if isinstance(bud, dict) and "max_tokens_eq" in bud:
        _tokens_field(bud["max_tokens_eq"], "budget.max_tokens_eq", rounds, need)


def plan_hash(plan):
    """Digest of everything except `approval`: what the owner approves."""
    body = {k: v for k, v in plan.items() if k != "approval"}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


def toposort(units):
    """Return (waves, cycle_ids). waves = list of lists of unit ids."""
    ids = {u["id"] for u in units if isinstance(u, dict) and isinstance(u.get("id"), str)}
    deps = {u["id"]: [d for d in (u.get("depends_on") or []) if d in ids]
            for u in units if isinstance(u, dict) and u.get("id") in ids}
    done, waves = set(), []
    while len(done) < len(deps):
        wave = sorted(i for i in deps if i not in done and all(d in done for d in deps[i]))
        if not wave:
            return waves, sorted(i for i in deps if i not in done)
        waves.append(wave)
        done.update(wave)
    return waves, []


def shared_writes(unit_by_id):
    """Return [(a, b, path, both_dart)] for parallel units writing overlapping paths."""
    results = []
    ids = sorted(unit_by_id.keys())
    for i, aid in enumerate(ids):
        for bid in ids[i+1:]:
            ua, ub = unit_by_id[aid], unit_by_id[bid]
            # Check if reachable (depends_on chain)
            def reachable(start, target, visited=None):
                if visited is None:
                    visited = set()
                if start == target:
                    return True
                if start in visited:
                    return False
                visited.add(start)
                deps = unit_by_id.get(start, {}).get("depends_on", [])
                for d in deps:
                    if isinstance(d, str) and d in unit_by_id:
                        if reachable(d, target, visited):
                            return True
                return False

            if reachable(aid, bid) or reachable(bid, aid):
                continue

            # Get writes
            def get_writes(u):
                scope = u.get("scope", {})
                writes = scope.get("writes", [])
                if not isinstance(writes, list):
                    return []
                return [w for w in writes if isinstance(w, str)]

            writes_a = get_writes(ua)
            writes_b = get_writes(ub)
            if not writes_a or not writes_b:
                continue

            # Normalize paths
            def norm(p):
                p = os.path.normpath(p).replace("\\", "/")
                if p.startswith("./"):
                    p = p[2:]
                return p

            norm_a = [norm(p) for p in writes_a]
            norm_b = [norm(p) for p in writes_b]

            overlap_path = None
            for pa in sorted(norm_a):
                for pb in sorted(norm_b):
                    if pa == pb:
                        overlap_path = pa
                        break
                    elif pa.startswith(pb + "/"):
                        overlap_path = pb
                        break
                    elif pb.startswith(pa + "/"):
                        overlap_path = pa
                        break
                if overlap_path:
                    break

            if overlap_path:
                backend_a = (ua.get("profile") or {}).get("backend")
                backend_b = (ub.get("profile") or {}).get("backend")
                both_dart = (backend_a == "dart" and backend_b == "dart")
                results.append((aid, bid, overlap_path, both_dart))
    return results


def validate(plan, parallel_max=None):
    """Return (errors, warnings, info). Never raises on a malformed plan."""
    err, warn, info = [], [], {}
    if not isinstance(plan, dict):
        return ["plan is not a JSON object"], warn, info

    def need(cond, msg):
        if not cond:
            err.append(msg)
        return cond

    need(plan.get("version") == VERSION, f"version must be {VERSION}")
    need(isinstance(plan.get("plan_id"), str) and ID_RE.match(plan["plan_id"]),
         "plan_id must match [a-z0-9][a-z0-9-]{2,60}")
    need(isinstance(plan.get("title"), str) and plan["title"].strip(), "title is required")

    cap = plan.get("parallel_max")
    if need(_int(cap) and 1 <= cap <= HARD_PARALLEL_CAP,
            f"parallel_max must be an integer 1..{HARD_PARALLEL_CAP}"):
        if parallel_max is not None and cap > parallel_max:
            err.append(f"parallel_max {cap} exceeds the machine limit {parallel_max}")

    bud = plan.get("budget")
    plan_usd = None
    if need(isinstance(bud, dict), "budget is required"):
        if need(_num(bud.get("max_usd")) and bud["max_usd"] > 0, "budget.max_usd must be a number > 0"):
            plan_usd = float(bud["max_usd"])
        need(_num(bud.get("max_wall_minutes")) and bud["max_wall_minutes"] > 0,
             "budget.max_wall_minutes must be a number > 0")

    orch = plan.get("orchestrator")
    if need(isinstance(orch, dict), "orchestrator is required"):
        need(orch.get("backend") in BACKENDS, f"orchestrator.backend must be one of {sorted(BACKENDS)}")
        need(isinstance(orch.get("model"), str) and orch["model"], "orchestrator.model is required")

    esc = plan.get("escalate_on")
    if need(isinstance(esc, list) and esc, "escalate_on must be a non-empty list"):
        unknown = sorted(set(map(str, esc)) - ESCALATIONS)
        need(not unknown, f"escalate_on has unknown triggers: {unknown}")
        missing = sorted(REQUIRED_ESCALATIONS - set(esc))
        need(not missing, f"escalate_on must include the standing triggers: {missing}")

    rounds = plan.get("rounds") is True
    _rounds_fields(plan, rounds, need)

    units = plan.get("units")
    if not need(isinstance(units, list) and units, "units must be a non-empty list"):
        return err, warn, info
    seen, unit_by_id = set(), {}
    for n, u in enumerate(units):
        tag = f"units[{n}]"
        if not need(isinstance(u, dict), f"{tag} is not an object"):
            continue
        uid = u.get("id")
        if not need(isinstance(uid, str) and UNIT_RE.match(uid),
                    f"{tag}.id must match [a-z][a-z0-9_]{{0,30}}"):
            continue
        tag = f"unit {uid}"
        if uid in seen:
            err.append(f"{tag}: duplicate id")
            continue
        seen.add(uid)
        unit_by_id[uid] = u
        need(isinstance(u.get("goal"), str) and len(u["goal"].strip()) >= 10,
             f"{tag}: goal is required (at least 10 characters)")
        deps = u.get("depends_on", [])
        need(isinstance(deps, list) and all(isinstance(d, str) for d in deps),
             f"{tag}: depends_on must be a list of unit ids")
        prof = u.get("profile")
        if need(isinstance(prof, dict), f"{tag}: profile is required"):
            need(prof.get("backend") in UNIT_BACKENDS, f"{tag}: profile.backend must be one of {sorted(UNIT_BACKENDS)}")
            need(isinstance(prof.get("model"), str) and prof["model"], f"{tag}: profile.model is required")
            if prof.get("backend") == "local":
                need(isinstance(prof.get("settings_file"), str) and prof["settings_file"],
                     f"{tag}: a local-model unit needs profile.settings_file (mode-600 file)")
            if "base_url" in prof:
                err.append(f"{tag}: profile.base_url is not allowed; the backend comes from settings_file")
            if prof.get("backend") == "dart":
                dart = u.get("dart") if isinstance(u.get("dart"), dict) else {}
                tests = dart.get("tests")
                scope = u.get("scope") if isinstance(u.get("scope"), dict) else {}
                need(prof.get("model") == "dart",
                     f'{tag}: a DART unit\'s profile.model is "dart" (DART picks the engine; a plan never names one)')
                need(isinstance(tests, list) and 1 <= len(tests) <= 10
                     and all(isinstance(t, str) and DART_TEST_RE.match(t) for t in tests),
                     f"{tag}: a DART unit needs dart.tests: 1 to 10 test module names (test_...)")
                need(u.get("tools") == ["Read"],
                     f'{tag}: a DART unit lists tools ["Read"] only: DART writes, into its own copy, '
                     "and the owner applies the change")
                need(isinstance(scope.get("writes"), list) and len(scope["writes"]) > 0,
                     f"{tag}: a DART unit needs scope.writes: the files DART may change")
            elif "dart" in u:
                err.append(f"{tag}: dart is allowed only with profile.backend dart")
        tools = u.get("tools")
        if need(isinstance(tools, list) and tools and all(isinstance(t, str) for t in tools),
                f"{tag}: tools must be a non-empty list of strings"):
            bad = sorted(set(tools) & FORBIDDEN_TOOLS)
            need(not bad, f"{tag}: unrestricted tool grant {bad}; name the tools or command patterns")
        scope = u.get("scope")
        if need(isinstance(scope, dict), f"{tag}: scope is required"):
            paths, writes = scope.get("paths"), scope.get("writes", [])
            if need(isinstance(paths, list) and paths and all(isinstance(p, str) for p in paths),
                    f"{tag}: scope.paths must be a non-empty list"):
                for p in paths:
                    need(p.startswith("/") or p.startswith("./"), f"{tag}: scope path {p!r} must be absolute or ./relative")
                    need(".." not in p.split("/"), f"{tag}: scope path {p!r} contains ..")
                    need(not SECRET_PATH_RE.search(p), f"{tag}: scope path {p!r} looks like a secret location")
            if need(isinstance(writes, list) and all(isinstance(p, str) for p in writes),
                    f"{tag}: scope.writes must be a list"):
                for p in writes:
                    need(".." not in p.split("/"), f"{tag}: write path {p!r} contains ..")
                    need(not SECRET_PATH_RE.search(p), f"{tag}: write path {p!r} looks like a secret location")
                    need(not PROTECTED_WRITE_RE.search(p), f"{tag}: write path {p!r} is protected (.claude, .git, hooks, core-rules)")
                    if paths and isinstance(paths, list) and not any(
                            p == q or p.startswith(q.rstrip("/") + "/") for q in paths):
                        err.append(f"{tag}: write path {p!r} is outside scope.paths")
        ub = u.get("budget")
        if need(isinstance(ub, dict), f"{tag}: budget is required"):
            need(_num(ub.get("max_usd")) and ub["max_usd"] > 0, f"{tag}: budget.max_usd must be a number > 0")
            need(_int(ub.get("max_turns")) and ub["max_turns"] > 0, f"{tag}: budget.max_turns must be an integer > 0")
            if "max_tokens_eq" in ub:
                _tokens_field(ub["max_tokens_eq"], f"{tag}: budget.max_tokens_eq (per round)", rounds, need)
        res = u.get("result", {})
        need(isinstance(res, dict), f"{tag}: result must be an object")
        if isinstance(res, dict) and "max_bytes" in res:
            need(_int(res["max_bytes"]) and 256 <= res["max_bytes"] <= 16384,
                 f"{tag}: result.max_bytes must be 256..16384 (a short result plus a file reference)")
        elif isinstance(res, dict):
            warn.append(f"{tag}: result.max_bytes not set; default cap applies")
        acc = u.get("acceptance")
        if need(isinstance(acc, dict), f"{tag}: acceptance is required"):
            checks = acc.get("checks")
            if need(isinstance(checks, list) and checks, f"{tag}: acceptance.checks must be a non-empty list"):
                for i, c in enumerate(checks):
                    if not need(isinstance(c, dict) and c.get("type") in CHECK_TYPES,
                                f"{tag}: acceptance.checks[{i}].type must be one of {sorted(CHECK_TYPES)}"):
                        continue
                    t = c["type"]
                    key = {"command": "run", "file_exists": "path", "file_contains": "path",
                           "review": "question"}[t]
                    need(isinstance(c.get(key), str) and c[key].strip(),
                         f"{tag}: acceptance.checks[{i}] ({t}) needs {key}")
                    if t == "file_contains":
                        need(isinstance(c.get("text"), str) and c["text"], f"{tag}: acceptance.checks[{i}] needs text")
            need(isinstance(acc.get("verifier_unit"), str) or acc.get("verifier_unit") is None,
                 f"{tag}: acceptance.verifier_unit must be a unit id")

    # cross-unit checks
    for uid, u in unit_by_id.items():
        for d in (u.get("depends_on") or []):
            if isinstance(d, str):
                if d not in unit_by_id:
                    err.append(f"unit {uid}: depends_on unknown unit {d!r}")
                elif d == uid:
                    err.append(f"unit {uid}: depends on itself")
        acc = u.get("acceptance") if isinstance(u.get("acceptance"), dict) else {}
        v = acc.get("verifier_unit")
        if v is not None and isinstance(v, str):
            if v == uid:
                err.append(f"unit {uid}: verifier_unit is the unit itself; verification must be a different drone")
            elif v not in unit_by_id:
                err.append(f"unit {uid}: verifier_unit {v!r} is not a unit")
            else:
                vu = unit_by_id[v]
                if uid not in (vu.get("depends_on") or []):
                    err.append(f"unit {uid}: verifier unit {v!r} must depend_on {uid!r} so it runs after the work")
        elif any(isinstance(c, dict) and c.get("type") == "review" for c in acc.get("checks") or []):
            err.append(f"unit {uid}: a review check needs acceptance.verifier_unit")

    waves, cyc = toposort(list(unit_by_id.values()))
    if cyc:
        err.append(f"dependency cycle among units: {cyc}")
    width = max((len(w) for w in waves), default=0)
    if _int(cap) and width > cap:
        warn.append(f"widest wave runs {width} units; parallel_max {cap} will queue the rest")
    if not cyc:
        for a, b, path, both_dart in shared_writes(unit_by_id):
            if both_dart:
                warn.append(f"units {a} and {b} can run at the same time and both write {path}: each builds on its own DART copy, so the change applied second may need redoing")
            else:
                warn.append(f"units {a} and {b} can run at the same time and both write {path}: they share one workspace, so a change there is not attributed to its writer")

    if plan_usd is not None:
        total = sum(u["budget"]["max_usd"] for u in unit_by_id.values()
                    if isinstance(u.get("budget"), dict) and _num(u["budget"].get("max_usd")))
        if total > plan_usd:
            err.append(f"unit budgets add up to ${total:.2f}, over the plan budget ${plan_usd:.2f}")
        info["unit_budget_total_usd"] = round(total, 4)

    # the orchestrator must not be a worker: no unit may use its identity to do plan work
    # (advisory: the same model as a verifier weakens independence)
    for uid, u in unit_by_id.items():
        acc = u.get("acceptance") if isinstance(u.get("acceptance"), dict) else {}
        v = acc.get("verifier_unit")
        if isinstance(v, str) and v in unit_by_id:
            a, b = u.get("profile") or {}, unit_by_id[v].get("profile") or {}
            if a.get("model") and a.get("model") == b.get("model") and a.get("backend") == b.get("backend"):
                warn.append(f"unit {uid}: verifier {v!r} runs the same model as the worker; "
                            "a different model is a stronger check")

    ap = plan.get("approval")
    h = plan_hash(plan)
    info.update(plan_hash=h, units=len(unit_by_id), waves=waves, widest_wave=width)
    if ap is None:
        info["approved"] = False
        warn.append("not approved: no drone may start until the owner's approval carries this plan_hash")
    elif not isinstance(ap, dict) or not all(isinstance(ap.get(k), str) and ap[k]
                                             for k in ("approved_by", "approved_at", "plan_hash")):
        err.append("approval needs approved_by, approved_at and plan_hash")
        info["approved"] = False
    elif ap["plan_hash"] != h:
        err.append(f"approval is stale: plan changed since approval (approved {ap['plan_hash']}, now {h})")
        info["approved"] = False
    else:
        info["approved"] = True
    return err, warn, info


def render(plan, err, warn, info):
    lines = []
    if info:
        lines.append(f"plan {plan.get('plan_id', '?')}: {info.get('units', 0)} unit(s), "
                     f"{len(info.get('waves', []))} wave(s), widest {info.get('widest_wave', 0)}")
        for i, w in enumerate(info.get("waves", []), 1):
            lines.append(f"  wave {i}: {', '.join(w)}")
        if "unit_budget_total_usd" in info:
            lines.append(f"  unit budgets total ${info['unit_budget_total_usd']:.2f} of "
                         f"${plan.get('budget', {}).get('max_usd', '?')}")
        lines.append(f"  approved: {'yes' if info.get('approved') else 'no'}   {info.get('plan_hash', '')}")
    for e in err:
        lines.append(f"ERROR   {e}")
    for w in warn:
        lines.append(f"warning {w}")
    lines.append("INVALID" if err else "VALID")
    return "\n".join(lines)


EXAMPLE = {
    "version": 1,
    "plan_id": "toy-two-drones",
    "title": "Walking skeleton: one builder, one independent checker",
    "budget": {"max_usd": 2.0, "max_wall_minutes": 30},
    "parallel_max": 2,
    "orchestrator": {"backend": "local", "model": "ling"},
    "escalate_on": ["missing_information", "production", "money", "secrets", "destruction",
                    "market_hours", "budget_overrun", "repeated_failure", "acceptance_failed"],
    "units": [
        {"id": "build", "goal": "Write hello.py that prints the word hello",
         "depends_on": [],
         "profile": {"backend": "claude", "model": "sonnet"},
         "tools": ["Read", "Write", "Edit"],
         "scope": {"paths": ["./toy"], "writes": ["./toy/hello.py"]},
         "budget": {"max_usd": 0.5, "max_turns": 8},
         "result": {"max_bytes": 2048},
         "acceptance": {"checks": [{"type": "file_exists", "path": "./toy/hello.py"},
                                   {"type": "review", "question": "Does hello.py print hello and do nothing else?"}],
                        "verifier_unit": "verify"}},
        {"id": "verify", "goal": "Independently check the build unit's output against its goal",
         "depends_on": ["build"],
         "profile": {"backend": "claude", "model": "haiku"},
         "tools": ["Read"],
         "scope": {"paths": ["./toy"], "writes": []},
         "budget": {"max_usd": 0.2, "max_turns": 4},
         "result": {"max_bytes": 1024},
         "acceptance": {"checks": [{"type": "file_contains", "path": "./toy/hello.py", "text": "hello"}]}},
    ],
}


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if argv else 2
    cmd = argv[0]
    if cmd == "example":
        print(json.dumps(EXAMPLE, indent=2))
        return 0
    if cmd in ("validate", "hash") and len(argv) >= 2:
        try:
            with open(argv[1], encoding="utf-8") as f:
                plan = json.load(f)
        except (OSError, ValueError) as e:
            print(f"cannot read plan: {e}", file=sys.stderr)
            return 2
        if cmd == "hash":
            if not isinstance(plan, dict):
                print("plan is not a JSON object", file=sys.stderr)
                return 2
            print(plan_hash(plan))
            return 0
        pm = None
        if "--parallel-max" in argv:
            try:
                pm = int(argv[argv.index("--parallel-max") + 1])
            except (IndexError, ValueError):
                print("--parallel-max needs an integer", file=sys.stderr)
                return 2
        err, warn, info = validate(plan, pm)
        if "--json" in argv:
            print(json.dumps({"valid": not err, "errors": err, "warnings": warn, "info": info}, indent=2))
        else:
            print(render(plan if isinstance(plan, dict) else {}, err, warn, info))
        return 1 if err else 0
    print("usage: gt_plan.py validate PLAN.json [--parallel-max N] [--json] | hash PLAN.json | example",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
