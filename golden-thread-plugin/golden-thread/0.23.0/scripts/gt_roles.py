#!/usr/bin/env python3
"""gt_roles.py -- the role resolver (M5 / design 22 E2): which engines may do a role, in order.

    gt_roles.py resolve ROLE [--env FILE | --name NAME] [--private | --public-safe] [--min-context N] [--tools]
                              [--up ID ...] [--json]

A workflow step names a ROLE (planner, coder, reviewer, ...), not an engine. The active environment lists, for each
role, engine ids cheapest capable first. This keeps the ones that may take THIS job and says why each other was left out:

  * unknown id                          -> skipped
  * kind claude                         -> policies.claude: never = skipped; security-only = only the `security` role;
                                          any = kept; a missing policy counts as never
  * a private packet                    -> only engines whose privacy is `local` or `any` (not `public-safe-only`)
  * --min-context N                     -> capacity.max_input_tokens (else context_real) must be at least N
  * --tools                             -> capacity.tool_ok must be true
  * --up ID ...                         -> when given, only those engines (the ones a check found reachable)

Default packet privacy is private (the safe side). Output: the kept engines in order, the skipped with reasons. Exit 0
if at least one engine is kept, 1 if none, 2 on a usage or file problem. Pure data: it starts and contacts nothing.
The active environment is the name in ~/.claude/golden-thread/environments/active.json ({"name": "..."}).
"""
import argparse
import json
import os
import re
import sys

ENV_DIR = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "environments")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")


def _cap_context(eng):
    cap = eng.get("capacity") if isinstance(eng.get("capacity"), dict) else {}
    for k in ("max_input_tokens", "context_real"):
        v = cap.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and v > 0:
            return v
    return None


def resolve(env, role, private=True, min_context=0, tools=False, up=None):
    """-> {"role", "engines": [{id, kind, model, privacy}], "skipped": [{id, why}], "ok": bool}."""
    out = {"role": role, "engines": [], "skipped": [], "ok": False}
    if not isinstance(env, dict) or not isinstance(role, str):
        out["error"] = "no environment or role"
        return out
    roles = env.get("roles") if isinstance(env.get("roles"), dict) else {}
    ids = roles.get(role)
    if not isinstance(ids, list):
        out["error"] = "the environment has no role %r" % role[:40]
        return out
    engines = {e.get("id"): e for e in env.get("engines", []) if isinstance(e, dict) and isinstance(e.get("id"), str)}
    policies = env.get("policies") if isinstance(env.get("policies"), dict) else {}
    claude_pol = policies.get("claude") if policies.get("claude") in ("never", "security-only", "any") else "never"
    for eid in ids:
        eng = engines.get(eid) if isinstance(eid, str) else None
        why = None
        if eng is None:
            why = "not defined in the environment"
        elif eng.get("kind") == "claude" and (claude_pol == "never" or (claude_pol == "security-only" and role != "security")):
            why = "Claude is not allowed here (policy %s)" % claude_pol
        elif private and eng.get("privacy") not in ("local", "any"):
            why = "private packet, engine is %s" % eng.get("privacy")
        elif min_context and (_cap_context(eng) or 0) < min_context:
            why = "context %s is under %d" % (_cap_context(eng), min_context)
        elif tools and not (eng.get("capacity") or {}).get("tool_ok") is True:
            why = "no tool use"
        elif up is not None and eid not in up:
            why = "not reachable"
        if why:
            out["skipped"].append({"id": str(eid)[:60], "why": why})
        else:
            out["engines"].append({"id": eid, "kind": eng.get("kind"), "model": eng.get("model"),
                                   "privacy": eng.get("privacy")})
    out["ok"] = bool(out["engines"])
    return out


def load_env(path=None, name=None, env_dir=None):
    """-> (doc, None) or (None, reason). `path` wins; else `name`; else the active pointer."""
    env_dir = env_dir or ENV_DIR
    try:
        if not path:
            if not name:
                with open(os.path.join(env_dir, "active.json"), encoding="utf-8") as f:
                    name = (json.load(f) or {}).get("name")
            if not isinstance(name, str) or not NAME_RE.match(name):
                return None, "no active environment (or its name is not valid)"
            path = os.path.join(env_dir, name + ".json")
        with open(path, encoding="utf-8") as f:
            return json.load(f), None
    except (OSError, ValueError) as e:
        return None, "cannot read the environment: %s" % type(e).__name__


def env_from_services(path, name="local-farm"):
    """Build an environment from the farm service table: every `chat-completions` row becomes an engine (`local: yes` ->
    privacy local, anything else -> public-safe-only); roles `coder` (table order, cheapest first) and `reviewer` (local
    engines strongest first, then hosted). No `claude`-kind engine is added (policies.claude: never): the table's rows are the engines. -> the environment dict. Pure data, no network."""
    rows, header, fence = [], None, False
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("```"):
                fence = not fence
            if fence or not line.startswith("|"):
                continue
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if cells and cells[0] == "name":
                header = cells
            elif header and len(cells) == len(header) and not set(cells[0]) <= set("-: "):
                rows.append(dict(zip(header, cells)))
    engines = []
    for r in rows:
        if r.get("transport") != "chat-completions" or not NAME_RE.match(r.get("name", "")):
            continue
        local = r.get("local", "").lower() == "yes"
        engines.append({"id": r["name"], "kind": "local" if local else "hosted", "model": r.get("model", ""),
                        "privacy": "local" if local else "public-safe-only"})
    loc = [e["id"] for e in engines if e["kind"] == "local"]
    host = [e["id"] for e in engines if e["kind"] == "hosted"]
    return {"name": name, "engines": engines, "policies": {"claude": "never"},
            "roles": {"coder": loc + host, "reviewer": loc[::-1] + host}}


def write_env(env, env_dir=None, activate=True):
    """Write `<name>.json` (and the active pointer) atomically, mode 600. -> the path."""
    env_dir = env_dir or ENV_DIR
    os.makedirs(env_dir, exist_ok=True)
    def put(fname, obj):
        tmp = os.path.join(env_dir, fname + ".tmp")
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(obj, fh, indent=1, sort_keys=True)
        os.replace(tmp, os.path.join(env_dir, fname))
    put(env["name"] + ".json", env)
    if activate:
        put("active.json", {"name": env["name"]})
    return os.path.join(env_dir, env["name"] + ".json")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_roles", description="which engines may do a role")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("resolve")
    r.add_argument("role")
    r.add_argument("--env")
    r.add_argument("--name")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--private", action="store_true")
    g.add_argument("--public-safe", action="store_true")
    r.add_argument("--min-context", type=int, default=0)
    r.add_argument("--tools", action="store_true")
    r.add_argument("--up", nargs="*")
    r.add_argument("--json", action="store_true")
    g2 = sub.add_parser("init-env")
    g2.add_argument("services")
    g2.add_argument("--name", default="local-farm")
    g2.add_argument("--env-dir")
    a = ap.parse_args(argv)
    if a.cmd == "init-env":
        try:
            path = write_env(env_from_services(a.services, a.name), a.env_dir)
        except (OSError, ValueError) as e:
            print("gt_roles: %s" % type(e).__name__, file=sys.stderr)
            return 2
        print(path)
        return 0
    env, why = load_env(a.env, a.name)
    if why:
        print("gt_roles: " + why, file=sys.stderr)
        return 2
    res = resolve(env, a.role, private=not a.public_safe, min_context=max(0, a.min_context), tools=a.tools, up=a.up)
    if a.json:
        print(json.dumps(res, sort_keys=True))
    else:
        for e in res["engines"]:
            print("%-20s %-12s %s" % (e["id"], e["kind"], e["model"]))
        for s in res["skipped"]:
            print("skipped %-12s %s" % (s["id"], s["why"]))
        if res.get("error"):
            print("gt_roles: " + res["error"], file=sys.stderr)
    return 0 if res["ok"] else (2 if res.get("error") else 1)


if __name__ == "__main__":
    sys.exit(main())
