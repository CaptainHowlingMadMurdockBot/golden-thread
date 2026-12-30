#!/usr/bin/env python3
"""
gt_plan – validation utilities for execution plans.
"""

import argparse
import json
import os
import re
import sys
from collections import defaultdict, deque
from typing import Any, Dict, List, Tuple, Set, Union

# ----------------------------------------------------------------------
# Helper types
# ----------------------------------------------------------------------
JSONType = Union[dict, list, str, int, float, bool, None]

# ----------------------------------------------------------------------
# Validation codes
# ----------------------------------------------------------------------
TOP_KEYS = {"name", "version", "goal", "budget", "limits", "units"}
ALLOWED_ROLES = {"orchestrator", "planner", "coder", "reviewer", "summariser", "security", "overseer", "scrubber"}
ALLOWED_KINDS = {"farm", "drone"}
CHAIN_MODULES = {"run", "accept", "retry", "climb", "viability", "fix", "owner-card"}
# a unit's keys: the plan's own, then the worker's (gt_worker.py, gt_job.py run_unit)
UNIT_KEYS = {"id", "role", "kind", "brief", "language", "depends_on", "scope", "chain", "ladder", "retry_limit",
             "budget_usd", "accept", "acceptance", "accept_cmd", "allow_remote", "routing_log"}
FORBIDDEN_SCOPE_PATH_SEGMENTS = {
    ".claude", ".ssh", ".gnupg", ".env", "secrets", "credentials"
}
SECRET_PREFIXES = ("sk-", "ghp_", "xox", "AKIA", "Bearer ")
SECRET_PREFIX_RE = re.compile(r"(?<![A-Za-z0-9])(?:sk-|ghp_|xox|AKIA|Bearer )")
SECRET_REGEX = re.compile(r"^[A-Za-z0-9_-]{40,}$")

# ----------------------------------------------------------------------
# Chain semantics
# ----------------------------------------------------------------------
MODULE_OUTPUTS: Dict[str, Set[str]] = {
    "run": {"pass", "fail"},
    "accept": {"pass", "fail", "unconfirmed"},      # unconfirmed: a weaker check passed it (gt_chain)
    "retry": {"pass", "fail", "unconfirmed"},
    "climb": {"fail", "owner"},
    "viability": {"viable", "not-viable"},
    "fix": {"fixed"},
    "owner-card": {"owner"},
}
MODULE_INPUTS: Dict[str, Set[str]] = {
    "run": {"start"},
    "accept": {"pass", "fixed"},
    "retry": {"fail"},
    "climb": {"fail"},
    "viability": {"fail"},
    "fix": {"viable"},
    "owner-card": {"pass", "fail", "owner", "not-viable", "fixed", "unconfirmed"},
}


# ----------------------------------------------------------------------
# Utility functions
# ----------------------------------------------------------------------
def _add_error(errors: List[Tuple[str, str]], code: str, message: str) -> None:
    errors.append((code, message))


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


MONEY_MAX = 10_000_000          # USD; a bound, so a huge JSON integer (10**400) is refused, never an OverflowError
MINUTES_MAX = 1_000_000


def _is_money(v: Any) -> bool:
    """A finite number of at most MONEY_MAX either way (never a bool, NaN or infinity: JSON reads NaN and Infinity,
    and a NaN cap compares false with every spend, which turns the cap off). A chained comparison, not
    math.isfinite, which raises OverflowError on 10**400; NaN and infinity fail it too."""
    return _is_number(v) and -MONEY_MAX <= v <= MONEY_MAX


def _walk_strings(
    obj: JSONType, path: List[Union[str, int]], callback
) -> None:
    """Recursively walk through JSON structure and call callback on each string."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            _walk_strings(v, path + [k], callback)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _walk_strings(v, path + [i], callback)
    elif isinstance(obj, str):
        callback(obj, path)


def _path_to_str(path: List[Union[str, int]]) -> str:
    parts = []
    for p in path:
        if isinstance(p, int):
            parts.append(f"[{p}]")
        else:
            if parts and not parts[-1].endswith("]"):
                parts.append(".")
            parts.append(p)
    return "".join(parts)


# ----------------------------------------------------------------------
# Core validation
# ----------------------------------------------------------------------
def validate_unit(unit: Any, path_prefix: str = "unit", run: bool = False) -> List[Tuple[str, str]]:
    """One unit's rules, for a plan's units and for a unit.json that gt_job runs. Never raises, never changes `unit`.
    Unknown keys are reported. With `run`, a unit whose accept.check is `tests` or `script` must carry `accept_cmd`
    (the command the worker runs in its sandbox): without one, nothing would run the tests or the script."""
    errors: List[Tuple[str, str]] = []
    if not isinstance(unit, dict):
        _add_error(errors, "P_FIELD", f"{path_prefix} must be an object")
        return errors
    if not isinstance(unit.get("id"), str):
        _add_error(errors, "P_FIELD", f"{path_prefix}.id missing or not a string")
    for key in unit:
        if key not in UNIT_KEYS:
            _add_error(errors, "P_UNIT_KEY", f"{path_prefix}: unknown key {str(key)[:40]}")
    # role
    role = unit.get("role")
    if role not in ALLOWED_ROLES:
        _add_error(errors, "P_FIELD", f"{path_prefix}.role invalid")

    # kind
    kind = unit.get("kind")
    if kind not in ALLOWED_KINDS:
        _add_error(errors, "P_FIELD", f"{path_prefix}.kind invalid")

    # brief
    if not isinstance(unit.get("brief"), str):
        _add_error(errors, "P_FIELD", f"{path_prefix}.brief missing or not a string")

    # language (optional, v23: accepted and checked for shape, never used; plan section 19)
    if "language" in unit and not (isinstance(unit["language"], str) and
                                   re.fullmatch(r"[a-z0-9][a-z0-9+#-]{0,29}", unit["language"])):
        _add_error(errors, "P_FIELD", f"{path_prefix}.language must be a lower-case name such as python")

    # depends_on
    depends = unit.get("depends_on")
    if not isinstance(depends, list) or not all(isinstance(d, str) for d in depends):
        _add_error(errors, "P_FIELD", f"{path_prefix}.depends_on must be list of strings")

    # scope
    scope = unit.get("scope")
    if kind == "farm":
        if scope is not None:
            _add_error(errors, "P_KIND_SCOPE", f"{path_prefix}: farm unit must not have scope")
    else:  # drone
        if not isinstance(scope, dict):
            _add_error(errors, "P_KIND_SCOPE", f"{path_prefix}: drone unit must have scope")
        else:
            # paths
            paths = scope.get("paths")
            if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
                _add_error(errors, "P_FIELD", f"{path_prefix}.scope.paths invalid")
            else:
                for p in paths:
                    # absolute?
                    if os.path.isabs(p):
                        _add_error(errors, "P_SCOPE_PATH", f"{path_prefix}.scope.paths contains absolute path: {p}")
                        continue
                    # ".." segment?
                    segs = p.split("/")
                    if ".." in segs:
                        _add_error(errors, "P_SCOPE_PATH", f"{path_prefix}.scope.paths contains parent reference: {p}")
                        continue
                    # forbidden segment?
                    if any(seg in FORBIDDEN_SCOPE_PATH_SEGMENTS for seg in segs):
                        _add_error(errors, "P_SCOPE_PATH", f"{path_prefix}.scope.paths contains forbidden segment: {p}")

            # write
            if not isinstance(scope.get("write"), bool):
                _add_error(errors, "P_FIELD", f"{path_prefix}.scope.write must be bool")

    # chain
    chain = unit.get("chain")
    if not isinstance(chain, list) or not all(isinstance(m, str) for m in chain):
        _add_error(errors, "P_FIELD", f"{path_prefix}.chain invalid")
        chain = []
    else:
        # module names
        for m in chain:
            if m not in CHAIN_MODULES:
                _add_error(errors, "P_CHAIN_MODULE", f"{path_prefix}.chain contains invalid module: {m}")

        if chain:
            if chain[0] != "run":
                _add_error(errors, "P_CHAIN_START", f"{path_prefix}.chain does not start with run")
            if chain[-1] != "owner-card":
                _add_error(errors, "P_CHAIN_END", f"{path_prefix}.chain does not end with owner-card")
            if "accept" not in chain:   # nothing would check the answer (gt_chain refuses it too)
                _add_error(errors, "P_CHAIN_ACCEPT", f"{path_prefix}.chain has no accept step")
            # step compatibility
            for a, b in zip(chain, chain[1:]):
                if not MODULE_OUTPUTS.get(a, set()) & MODULE_INPUTS.get(b, set()):
                    _add_error(
                        errors,
                        "P_CHAIN_STEP",
                        f"{path_prefix}.chain step {a}->{b} incompatible",
                    )
        # retry limit check
        if "retry" in chain:
            rl = unit.get("retry_limit")
            if not isinstance(rl, int) or rl < 1:
                _add_error(errors, "P_RETRY_LIMIT", f"{path_prefix}: retry present but retry_limit missing or <1")

        # ladder check for climb
        if "climb" in chain:
            ladder = unit.get("ladder")
            if not isinstance(ladder, list) or not all(isinstance(e, str) for e in ladder):
                _add_error(errors, "P_LADDER", f"{path_prefix}.ladder must be list of strings")
            else:
                if len(ladder) < 2:
                    _add_error(errors, "P_LADDER", f"{path_prefix}.ladder must have at least 2 entries")
                if len(set(ladder)) != len(ladder):
                    _add_error(errors, "P_LADDER", f"{path_prefix}.ladder contains duplicate entries")

    # ladder: every unit needs one (gt_chain refuses a unit without a model to run)
    lad = unit.get("ladder")
    if not isinstance(lad, list) or not lad or not all(isinstance(e, str) and e for e in lad):
        _add_error(errors, "P_FIELD", f"{path_prefix}.ladder is required: a list of at least one model")

    # retry_limit
    if not isinstance(unit.get("retry_limit"), int) or unit["retry_limit"] < 0:
        _add_error(errors, "P_FIELD", f"{path_prefix}.retry_limit missing or negative")

    # budget_usd
    bud = unit.get("budget_usd")
    if not _is_money(bud) or bud < 0:
        _add_error(errors, "P_FIELD", f"{path_prefix}.budget_usd missing, negative, not a finite number or above {MONEY_MAX}")

    # accept
    accept = unit.get("accept")
    if not isinstance(accept, dict):
        _add_error(errors, "P_FIELD", f"{path_prefix}.accept missing or not object")
    else:
        chk = accept.get("check")
        if chk not in {"tests", "review", "script"}:
            _add_error(errors, "P_FIELD", f"{path_prefix}.accept.check invalid")
        if not isinstance(accept.get("ref"), str):
            _add_error(errors, "P_FIELD", f"{path_prefix}.accept.ref missing or not string")

    # the worker's own fields (gt_worker.py): shapes only
    if "acceptance" in unit and not isinstance(unit["acceptance"], str):
        _add_error(errors, "P_FIELD", f"{path_prefix}.acceptance must be a string")
    if "allow_remote" in unit and not isinstance(unit["allow_remote"], bool):
        _add_error(errors, "P_FIELD", f"{path_prefix}.allow_remote must be true or false")
    if "routing_log" in unit and not isinstance(unit["routing_log"], str):
        _add_error(errors, "P_FIELD", f"{path_prefix}.routing_log must be a string")
    if "accept_cmd" in unit:
        cmd = unit["accept_cmd"]
        if (not isinstance(cmd, list) or not cmd or not all(isinstance(a, str) and "\0" not in a for a in cmd)
                or not cmd[0] or cmd[0].startswith("-")):
            _add_error(errors, "P_ACCEPT_CMD", f"{path_prefix}.accept_cmd must be a command as a list of strings")
    elif run and isinstance(accept, dict) and accept.get("check") in ("tests", "script"):
        _add_error(errors, "P_ACCEPT_CMD", f"{path_prefix}: accept.check is {accept['check']} but there is no "
                                           "accept_cmd to run it")
    return errors


def validate(doc: Any) -> List[Tuple[str, str]]:
    """Validate an execution plan. Returns list of (code, message). Never raises."""
    errors: List[Tuple[str, str]] = []

    if not isinstance(doc, dict):
        _add_error(errors, "P_FIELD", "Top level must be an object")
        return errors

    # ---- top‑level keys ----
    for key in doc:
        if key not in TOP_KEYS:
            _add_error(errors, "P_TOPKEY", f"Unknown top‑level key: {key}")

    # ---- required top‑level fields ----
    def require(key, typ, cond=lambda x: True, msg=""):
        if key not in doc:
            _add_error(errors, "P_FIELD", f"Missing top‑level field: {key}")
            return None
        val = doc[key]
        if not isinstance(val, typ):
            _add_error(errors, "P_FIELD", f"Field {key} has wrong type")
            return None
        if not cond(val):
            _add_error(errors, "P_FIELD", f"Field {key} invalid: {msg}")
            return None
        return val

    name = require("name", str)
    version = require("version", int)
    if version is not None and version != 1:
        _add_error(errors, "P_VERSION", "Version not 1")
    goal = require("goal", str)

    budget = require(
        "budget",
        dict,
        lambda b: _is_money(b.get("max_usd"))
        and b["max_usd"] > 0
        and isinstance(b.get("max_minutes"), int) and not isinstance(b["max_minutes"], bool)
        and 0 < b["max_minutes"] <= MINUTES_MAX,
        "budget fields invalid",
    )
    limits = require("limits", dict)
    units = require("units", list, lambda u: all(isinstance(x, dict) for x in u), "units must be list of objects")

    # ---- per‑unit validation ----
    unit_ids: Set[str] = set()
    unit_by_id: Dict[str, dict] = {}
    if isinstance(units, list):
        for idx, unit in enumerate(units):
            path_prefix = f"units[{idx}]"
            # id
            uid = unit.get("id")
            if not isinstance(uid, str):
                _add_error(errors, "P_FIELD", f"{path_prefix}.id missing or not a string")
                continue
            if uid in unit_ids:
                _add_error(errors, "P_UNIT_DUP", f"Duplicate unit id: {uid}")
            unit_ids.add(uid)
            unit_by_id[uid] = unit
            errors.extend(validate_unit(unit, path_prefix))

    # ---- dependency checks ----
    # missing dependencies
    for uid, unit in unit_by_id.items():
        for dep in unit.get("depends_on", []):
            if dep not in unit_ids:
                _add_error(errors, "P_DEP_MISSING", f"Unit {uid} depends on unknown {dep}")

    # cycle detection
    visited: Set[str] = set()
    rec_stack: Set[str] = set()

    def dfs(u: str) -> bool:
        visited.add(u)
        rec_stack.add(u)
        for v in (d for d in unit_by_id[u].get("depends_on", []) if isinstance(d, str) and d in unit_by_id):
            if v not in visited:
                if dfs(v):
                    return True
            elif v in rec_stack:
                _add_error(errors, "P_CYCLE", f"Dependency cycle involving {v}")
                return True
        rec_stack.remove(u)
        return False

    for uid in unit_ids:
        if uid not in visited:
            if dfs(uid):
                break  # report first cycle

    # ---- budget limits ----
    if isinstance(budget, dict):
        max_usd = budget.get("max_usd")
        total = sum(
            unit.get("budget_usd", 0) for unit in unit_by_id.values() if isinstance(unit.get("budget_usd"), (int, float))
        )
        if isinstance(max_usd, (int, float)) and total > max_usd:
            _add_error(errors, "P_BUDGET", f"Total unit budget {total} exceeds max_usd {max_usd}")

    # ---- parallel limits ----
    if isinstance(limits, dict):
        pm = limits.get("parallel_max")
        if not isinstance(pm, int) or not (1 <= pm <= 7):
            _add_error(errors, "P_PARALLEL", "parallel_max missing or out of range 1..7")

    # ---- secret detection ----
    def secret_check(s: str, path: List[Union[str, int]]) -> None:
        if SECRET_PREFIX_RE.search(s) or any(SECRET_REGEX.fullmatch(w) for w in re.split(r"[^A-Za-z0-9_-]+", s)):
            _add_error(errors, "P_SECRET", f"Potential secret at {_path_to_str(path)}")

    _walk_strings(doc, [], secret_check)

    return errors


def levels(doc: Any) -> List[List[str]]:
    """Return dependency levels (list of list of unit ids). Assumes no cycles."""
    if not isinstance(doc, dict) or "units" not in doc or not isinstance(doc["units"], list):
        return []

    units = doc["units"]
    unit_by_id: Dict[str, dict] = {}
    for u in units:
        if isinstance(u, dict) and isinstance(u.get("id"), str):
            unit_by_id[u["id"]] = u

    indegree: Dict[str, int] = {uid: 0 for uid in unit_by_id}
    graph: Dict[str, List[str]] = defaultdict(list)
    for uid, unit in unit_by_id.items():
        for dep in unit.get("depends_on", []):
            if dep in unit_by_id:
                graph[dep].append(uid)
                indegree[uid] += 1

    # Kahn's algorithm
    q = deque([uid for uid, deg in indegree.items() if deg == 0])
    level_map: Dict[str, int] = {}
    current_level = 0
    while q:
        next_q = deque()
        while q:
            uid = q.popleft()
            level_map[uid] = current_level
            for nxt in graph[uid]:
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    next_q.append(nxt)
        q = next_q
        current_level += 1

    max_level = max(level_map.values(), default=-1)
    levels_list: List[List[str]] = [[] for _ in range(max_level + 1)]
    for uid, lvl in level_map.items():
        levels_list[lvl].append(uid)

    for lvl in levels_list:
        lvl.sort()
    return levels_list


# ----------------------------------------------------------------------
# Command line interface
# ----------------------------------------------------------------------
def _load_file(path: str) -> Tuple[bool, Any, str]:
    """Return (ok, data, error_message)."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return True, data, ""
    except Exception as e:
        return False, None, f"P_FILE: {e}"


def cmd_check(args: argparse.Namespace) -> int:
    ok, doc, err = _load_file(args.file)
    if not ok:
        print(err)
        return 1
    problems = validate(doc)
    if not problems:
        name = doc.get("name", "<unnamed>")
        n_units = len(doc.get("units", []))
        lvl = levels(doc)
        n_levels = len(lvl)
        widest = max((len(l) for l in lvl), default=0)
        if args.json:
            print(json.dumps([{"code": c, "msg": m} for c, m in problems]))
        else:
            print(f"OK {name}: {n_units} units, {n_levels} levels, widest level {widest}")
        return 0
    else:
        for code, msg in problems:
            print(f"{code}: {msg}")
        return 1


def cmd_levels(args: argparse.Namespace) -> int:
    ok, doc, err = _load_file(args.file)
    if not ok:
        print(err)
        return 1
    lvl = levels(doc)
    for i, level in enumerate(lvl):
        print(f"level {i}: {', '.join(level)}")
    return 0


def main(argv: List[str] = None) -> None:
    parser = argparse.ArgumentParser(prog="gt_plan")
    subparsers = parser.add_subparsers(dest="cmd", required=True)

    check_p = subparsers.add_parser("check", help="validate a plan")
    check_p.add_argument("file")
    check_p.add_argument("--json", action="store_true")
    check_p.set_defaults(func=cmd_check)

    levels_p = subparsers.add_parser("levels", help="show dependency levels")
    levels_p.add_argument("file")
    levels_p.set_defaults(func=cmd_levels)

    args = parser.parse_args(argv)
    exit_code = args.func(args)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
