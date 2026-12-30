#!/usr/bin/env python3
"""
gt_env – validation of environment configuration files.

Provides:
    validate(doc) -> list[tuple[str, str]]
    command line interface:
        python3 gt_env.py check FILE [--json]
"""

import argparse
import json
import os
import re
import sys
from typing import Any, Dict, List, Tuple, Set, Union

# ----------------------------------------------------------------------
# Constants
# ----------------------------------------------------------------------
ALLOWED_TOP_KEYS = {"name", "version", "engines", "roles", "policies"}
ALLOWED_KINDS = {"local-free", "remote-free", "remote-paid", "claude"}
ALLOWED_ENDPOINT_TYPES = {"openai-compatible", "llama-server", "anthropic"}
ALLOWED_PRIVACY = {"local", "public-safe-only", "any"}
ALLOWED_THINKING = {"on", "off"}
ALLOWED_ROLES = {"orchestrator", "planner", "coder", "reviewer",
                 "summariser", "security", "overseer", "scrubber"}
ALLOWED_CLAUDE_POLICIES = {"never", "security-only", "any"}

SECRET_PREFIXES = ("sk-", "ghp_", "xox", "AKIA", "Bearer ")
SECRET_PREFIX_RE = re.compile(r"(?<![A-Za-z0-9])(?:sk-|ghp_|xox|AKIA|Bearer )")
SECRET_REGEX = re.compile(r"^[A-Za-z0-9_-]{32,}$")


# ----------------------------------------------------------------------
# Helper utilities
# ----------------------------------------------------------------------
def _path_to_str(path: List[Union[str, int]]) -> str:
    """Convert a list path like ['engines', 1, 'key_ref'] to a string."""
    parts = []
    for p in path:
        if isinstance(p, int):
            parts.append(f"[{p}]")
        else:
            if parts and parts[-1].endswith("]"):
                parts.append(f".{p}")
            else:
                parts.append(p)
    return "".join(parts)


def _is_secret_like(value: str,
                    ignore_set: Set[str]) -> bool:
    """Return True if value looks like a secret and is not in ignore_set."""
    if SECRET_PREFIX_RE.search(value):
        return True
    if SECRET_REGEX.fullmatch(value) and value not in ignore_set:
        return True
    return False


def _walk_strings(obj: Any,
                  path: List[Union[str, int]],
                  callback):
    """Recursively walk through obj, calling callback(value, path) for each string."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            _walk_strings(v, path + [k], callback)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _walk_strings(v, path + [i], callback)
    elif isinstance(obj, str):
        callback(obj, path)


# ----------------------------------------------------------------------
# Validation
# ----------------------------------------------------------------------
def validate(doc: Any) -> List[Tuple[str, str]]:
    """
    Validate an environment configuration document.

    Returns a list of (code, message) tuples. Empty list means the document is valid.
    The function never raises on malformed input.
    """
    problems: List[Tuple[str, str]] = []

    # ------------------------------------------------------------------
    # Top‑level checks
    # ------------------------------------------------------------------
    if not isinstance(doc, dict):
        problems.append(("E_TOPKEY", "Document is not a JSON object"))
        return problems

    for key in doc.keys():
        if key not in ALLOWED_TOP_KEYS:
            problems.append(("E_TOPKEY", f"Unexpected top-level key '{key}'"))

    version = doc.get("version")
    if version != 1:
        problems.append(("E_VERSION", f"Unsupported version {version}"))

    # ------------------------------------------------------------------
    # Engines
    # ------------------------------------------------------------------
    engines = doc.get("engines", [])
    if not isinstance(engines, list):
        engines = []  # treat as empty for further checks, but will raise field errors later

    engine_ids: Set[str] = set()
    duplicate_ids: Set[str] = set()
    # collect values to ignore when scanning for secret‑like strings
    ignore_strings: Set[str] = set()

    for idx, eng in enumerate(engines):
        path_prefix = ["engines", idx]
        if not isinstance(eng, dict):
            problems.append(("E_ENGINE_FIELD",
                             f"{_path_to_str(path_prefix)} is not an object"))
            continue

        # ---- required fields ----
        required_fields = ["id", "kind", "endpoint_type", "where",
                           "model", "capacity", "privacy"]
        for field in required_fields:
            if field not in eng:
                problems.append(("E_ENGINE_FIELD",
                                 f"{_path_to_str(path_prefix)} missing field '{field}'"))
        # ---- field type / value checks ----
        # id
        eng_id = eng.get("id")
        if isinstance(eng_id, str):
            if eng_id in engine_ids:
                duplicate_ids.add(eng_id)
            else:
                engine_ids.add(eng_id)
            ignore_strings.add(eng_id)
        else:
            if eng_id is not None:
                problems.append(("E_ENGINE_FIELD",
                                 f"{_path_to_str(path_prefix + ['id'])} must be a string"))

        # kind
        kind = eng.get("kind")
        if not isinstance(kind, str) or kind not in ALLOWED_KINDS:
            problems.append(("E_ENGINE_FIELD",
                             f"{_path_to_str(path_prefix + ['kind'])} invalid kind"))

        # endpoint_type
        ep_type = eng.get("endpoint_type")
        if not isinstance(ep_type, str) or ep_type not in ALLOWED_ENDPOINT_TYPES:
            problems.append(("E_ENGINE_FIELD",
                             f"{_path_to_str(path_prefix + ['endpoint_type'])} invalid endpoint_type"))

        # where
        where = eng.get("where")
        if not isinstance(where, str):
            problems.append(("E_ENGINE_FIELD",
                             f"{_path_to_str(path_prefix + ['where'])} must be a string"))
        else:
            ignore_strings.add(where)

        # model
        model = eng.get("model")
        if isinstance(model, str):
            ignore_strings.add(model)
        else:
            if model is not None:
                problems.append(("E_ENGINE_FIELD",
                                 f"{_path_to_str(path_prefix + ['model'])} must be a string"))

        # privacy
        privacy = eng.get("privacy")
        if not isinstance(privacy, str) or privacy not in ALLOWED_PRIVACY:
            problems.append(("E_ENGINE_FIELD",
                             f"{_path_to_str(path_prefix + ['privacy'])} invalid privacy"))

        # capacity
        capacity = eng.get("capacity")
        if not isinstance(capacity, dict):
            problems.append(("E_ENGINE_FIELD",
                             f"{_path_to_str(path_prefix + ['capacity'])} must be an object"))
            capacity = {}
        # capacity required fields
        cap_req = ["context_real", "tps", "max_input_tokens", "tool_ok", "thinking"]
        for cf in cap_req:
            if cf not in capacity:
                problems.append(("E_ENGINE_FIELD",
                                 f"{_path_to_str(path_prefix + ['capacity', cf])} missing"))
        # context_real
        context_real = capacity.get("context_real")
        if isinstance(context_real, int):
            if context_real <= 0:
                problems.append(("E_NO_CONTEXT",
                                 f"{_path_to_str(path_prefix + ['capacity', 'context_real'])} must be positive"))
        else:
            if context_real is not None:
                problems.append(("E_ENGINE_FIELD",
                                 f"{_path_to_str(path_prefix + ['capacity', 'context_real'])} must be int"))
        # max_input_tokens
        max_input = capacity.get("max_input_tokens")
        if isinstance(max_input, int):
            if isinstance(context_real, int) and max_input > context_real:
                problems.append(("E_INPUT_TOO_BIG",
                                 f"{_path_to_str(path_prefix + ['capacity', 'max_input_tokens'])} exceeds context_real"))
        else:
            if max_input is not None:
                problems.append(("E_ENGINE_FIELD",
                                 f"{_path_to_str(path_prefix + ['capacity', 'max_input_tokens'])} must be int"))
        # tool_ok
        tool_ok = capacity.get("tool_ok")
        if not isinstance(tool_ok, bool):
            if tool_ok is not None:
                problems.append(("E_ENGINE_FIELD",
                                 f"{_path_to_str(path_prefix + ['capacity', 'tool_ok'])} must be bool"))
        # thinking
        thinking = capacity.get("thinking")
        if not isinstance(thinking, str) or thinking not in ALLOWED_THINKING:
            if thinking is not None:
                problems.append(("E_ENGINE_FIELD",
                                 f"{_path_to_str(path_prefix + ['capacity', 'thinking'])} invalid value"))

        # languages (optional, v23: accepted and checked for shape, never used; plan section 19)
        langs = capacity.get("languages")
        if langs is not None:
            lp = _path_to_str(path_prefix + ["capacity", "languages"])
            if not isinstance(langs, dict):
                problems.append(("E_ENGINE_FIELD", f"{lp} must be an object"))
            else:
                for lname, rec in langs.items():
                    if not isinstance(lname, str) or not re.fullmatch(r"[a-z0-9][a-z0-9+#-]{0,29}", lname):
                        problems.append(("E_ENGINE_FIELD", f"{lp}: language name {str(lname)[:30]!r} invalid"))
                    if not isinstance(rec, dict) or set(rec) - {"score", "probe", "date"}:
                        problems.append(("E_ENGINE_FIELD", f"{lp}.{str(lname)[:30]} must be an object with score, probe, date"))
                        continue
                    sc = rec.get("score")
                    if sc is not None and (isinstance(sc, bool) or not isinstance(sc, (int, float)) or not 0 <= sc <= 1):
                        problems.append(("E_ENGINE_FIELD", f"{lp}.{str(lname)[:30]}.score must be a number from 0 to 1"))
                    pr = rec.get("probe")
                    if pr is not None and (not isinstance(pr, str) or not 0 < len(pr) <= 60):
                        problems.append(("E_ENGINE_FIELD", f"{lp}.{str(lname)[:30]}.probe must be a short string"))
                    dt = rec.get("date")
                    if dt is not None and (not isinstance(dt, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dt)):
                        problems.append(("E_ENGINE_FIELD", f"{lp}.{str(lname)[:30]}.date must be YYYY-MM-DD"))

        # key_ref (optional)
        if "key_ref" in eng:
            key_ref = eng["key_ref"]
            if not isinstance(key_ref, str) or not key_ref.startswith("secret:"):
                problems.append(("E_KEY_VALUE",
                                 f"{_path_to_str(path_prefix + ['key_ref'])} invalid key_ref"))

        # cost (optional)
        if "cost" in eng:
            cost = eng["cost"]
            if not isinstance(cost, dict):
                problems.append(("E_ENGINE_FIELD",
                                 f"{_path_to_str(path_prefix + ['cost'])} must be object"))
            else:
                per_job = cost.get("per_job_usd")
                monthly = cost.get("monthly_usd")
                if (not isinstance(per_job, (int, float)) or per_job <= 0 or
                        not isinstance(monthly, (int, float)) or monthly <= 0):
                    problems.append(("E_NO_CAP",
                                     f"{_path_to_str(path_prefix + ['cost'])} missing or non‑positive fields"))

        # provider_block (optional)
        if "provider_block" in eng:
            pb = eng["provider_block"]
            if not isinstance(pb, bool):
                problems.append(("E_ENGINE_FIELD",
                                 f"{_path_to_str(path_prefix + ['provider_block'])} must be bool"))

        # hosted privacy check (later, needs policies)
        # will be handled after policies are read

    # duplicate ids
    for dup in duplicate_ids:
        problems.append(("E_ENGINE_DUP", f"Duplicate engine id '{dup}'"))

    # ------------------------------------------------------------------
    # Policies
    # ------------------------------------------------------------------
    policies = doc.get("policies")
    if not isinstance(policies, dict):
        problems.append(("E_POLICY", "Missing or invalid policies object"))
        policies = {}
    # auto_clear_pct
    ac_pct = policies.get("auto_clear_pct")
    if not isinstance(ac_pct, int) or not (1 <= ac_pct <= 100):
        problems.append(("E_POLICY", "auto_clear_pct must be int in 1..100"))
    # auto_clear_every_n
    ac_every = policies.get("auto_clear_every_n")
    if not isinstance(ac_every, int) or ac_every < 1:
        problems.append(("E_POLICY", "auto_clear_every_n must be int >= 1"))
    # claude policy
    claude_pol = policies.get("claude")
    if not isinstance(claude_pol, str) or claude_pol not in ALLOWED_CLAUDE_POLICIES:
        problems.append(("E_POLICY", "claude policy must be one of never, security-only, any"))
    # hosted_requires_public_safe
    hosted_req = policies.get("hosted_requires_public_safe")
    if not isinstance(hosted_req, bool):
        # treat missing as False for later checks (spec only cares when true)
        hosted_req = False

    # ------------------------------------------------------------------
    # Roles
    # ------------------------------------------------------------------
    roles = doc.get("roles", {})
    if not isinstance(roles, dict):
        roles = {}
    for role_name, engine_list in roles.items():
        role_path = ["roles", role_name]
        if role_name not in ALLOWED_ROLES:
            problems.append(("E_ROLE", f"Invalid role name '{role_name}'"))
        if not isinstance(engine_list, list):
            problems.append(("E_ROLE", f"{_path_to_str(role_path)} must be a list"))
            continue
        if len(engine_list) == 0:
            problems.append(("E_ROLE", f"{_path_to_str(role_path)} is empty"))
        for i, eid in enumerate(engine_list):
            if not isinstance(eid, str):
                problems.append(("E_ROLE", f"{_path_to_str(role_path + [i])} engine id must be string"))
                continue
            if eid not in engine_ids:
                problems.append(("E_ROLE", f"{_path_to_str(role_path + [i])} references unknown engine '{eid}'"))
    # problems above are reported; later checks only see well-formed role lists
    roles = {k: [e for e in v if isinstance(e, str)] if isinstance(v, list) else []
             for k, v in roles.items()}

    # ------------------------------------------------------------------
    # Cross‑checks involving engines and roles
    # ------------------------------------------------------------------
    # Build a map from engine id to its definition for quick lookup
    engine_map: Dict[str, Dict[str, Any]] = {eng.get("id"): eng for eng in engines if isinstance(eng, dict) and isinstance(eng.get("id"), str)}

    # E_NO_CAP for remote-paid / claude without cost (already partially checked)
    for eng in engines:
        if not isinstance(eng, dict):
            continue
        kind = eng.get("kind")
        if kind in ("remote-paid", "claude"):
            cost = eng.get("cost")
            if not isinstance(cost, dict):
                problems.append(("E_NO_CAP", f"Engine '{eng.get('id')}' of kind '{kind}' missing cost"))
                continue
            per_job = cost.get("per_job_usd")
            monthly = cost.get("monthly_usd")
            if (not isinstance(per_job, (int, float)) or per_job <= 0 or
                    not isinstance(monthly, (int, float)) or monthly <= 0):
                problems.append(("E_NO_CAP", f"Engine '{eng.get('id')}' cost fields must be positive numbers"))

    # E_NO_PROVIDER_BLOCK
    for eng in engines:
        if not isinstance(eng, dict):
            continue
        where = eng.get("where", "")
        if isinstance(where, str) and "openrouter.ai" in where:
            if eng.get("provider_block") is not True:
                problems.append(("E_NO_PROVIDER_BLOCK",
                                 f"Engine '{eng.get('id')}' uses openrouter.ai without provider_block true"))

    # E_HOSTED_PRIVACY
    for eng in engines:
        if not isinstance(eng, dict):
            continue
        kind = eng.get("kind")
        privacy = eng.get("privacy")
        if kind != "local-free" and privacy == "any" and not hosted_req:
            problems.append(("E_HOSTED_PRIVACY",
                             f"Engine '{eng.get('id')}' privacy 'any' not allowed without hosted_requires_public_safe"))

    # E_CLAUDE_ROLE
    if claude_pol == "never":
        # any claude engine in any role is forbidden
        for role, eids in roles.items():
            for eid in eids:
                eng = engine_map.get(eid)
                if eng and eng.get("kind") == "claude":
                    problems.append(("E_CLAUDE_ROLE",
                                     f"Claude engine '{eid}' used in role '{role}' while policy is never"))
    elif claude_pol != "any":
        # only allowed in security role
        for role, eids in roles.items():
            if role == "security":
                continue
            for eid in eids:
                eng = engine_map.get(eid)
                if eng and eng.get("kind") == "claude":
                    problems.append(("E_CLAUDE_ROLE",
                                     f"Claude engine '{eid}' used in role '{role}' not permitted"))

    # E_ROLE_FIT
    # orchestrator: tool_ok false or thinking "on"
    orchestrator_list = roles.get("orchestrator", [])
    for eid in orchestrator_list:
        eng = engine_map.get(eid)
        if not eng:
            continue
        cap = eng.get("capacity", {})
        if cap.get("tool_ok") is False:
            problems.append(("E_ROLE_FIT",
                             f"Orchestrator role engine '{eid}' has tool_ok false"))
        if cap.get("thinking") == "on":
            problems.append(("E_ROLE_FIT",
                             f"Orchestrator role engine '{eid}' has thinking on"))

    # planner: context_real under 32768
    planner_list = roles.get("planner", [])
    for eid in planner_list:
        eng = engine_map.get(eid)
        if not eng:
            continue
        cap = eng.get("capacity", {})
        cr = cap.get("context_real")
        if isinstance(cr, int) and cr < 32768:
            problems.append(("E_ROLE_FIT",
                             f"Planner role engine '{eid}' context_real {cr} < 32768"))

    # ------------------------------------------------------------------
    # Secret‑like value detection (E_KEY_VALUE)
    # ------------------------------------------------------------------
    def secret_callback(value: str, path: List[Union[str, int]]):
        if _is_secret_like(value, ignore_strings):
            problems.append(("E_KEY_VALUE",
                             f"{_path_to_str(path)} contains a secret-like value"))

    _walk_strings(doc, [], secret_callback)

    # ------------------------------------------------------------------
    # Return accumulated problems
    # ------------------------------------------------------------------
    return problems


# ----------------------------------------------------------------------
# Command line interface
# ----------------------------------------------------------------------
def _cli_check(args: argparse.Namespace) -> int:
    filename = args.file
    try:
        with open(filename, "r", encoding="utf-8") as f:
            content = f.read()
        doc = json.loads(content)
    except Exception as exc:
        print(f"E_FILE: {exc}")
        return 1

    problems = validate(doc)
    if not problems:
        if args.json:
            print(json.dumps({"ok": True, "problems": []}))
        else:
            name = doc.get("name", "<unnamed>")
            print(f"OK {name}")
        return 0
    else:
        if args.json:
            print(json.dumps({"ok": False, "problems": problems}))
        else:
            for code, msg in problems:
                print(f"{code}: {msg}")
        return 1


def main(argv: List[str] = None) -> None:
    parser = argparse.ArgumentParser(prog="gt_env")
    subparsers = parser.add_subparsers(dest="command", required=True)

    check_parser = subparsers.add_parser("check", help="Validate a file")
    check_parser.add_argument("file", help="Path to JSON file")
    check_parser.add_argument("--json", action="store_true",
                              help="Output JSON instead of human readable")
    check_parser.set_defaults(func=_cli_check)

    args = parser.parse_args(argv)
    exit_code = args.func(args)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
