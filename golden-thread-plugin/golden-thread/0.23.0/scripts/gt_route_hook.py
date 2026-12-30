#!/usr/bin/env python3
"""gt_route_hook.py -- run the router at the delegation point (0.23.0, owner decision 2026-11-20). Standard library only.

    gt_route_hook.py pre --hook    PreToolUse on Agent|Task: route the spawn's prompt and log one line
    gt_route_hook.py stop --hook   Stop: say so when a delegation of this turn has no line in the log
    gt_route_hook.py report [--days N] [--json]
                                   farm work routed against delegations the router thought an engine could take

Setting `route`, off by default. It changes NOTHING about the spawn: it never denies, rewrites or blocks, and
`farm_first` works as before. The log line holds rule ids, class, tier and lengths (never the prompt), plus the
session, the tool call id, the agent's type and model and the farm_first value, so the two can be compared later.
Both halves fail open: any error prints nothing and exits 0.
"""
import argparse
import collections
import datetime
import json
import os
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

TOOLS = ("Agent", "Task")
TRANSCRIPT_TAIL = 4 * 1024 * 1024
LOG_TAIL = 512 * 1024


def _setting(name, default):
    try:
        import gt_settings
        return gt_settings.get(name) or default
    except Exception:                                         # noqa: BLE001 - fail open
        return default


def log_file():
    import gt_route
    return gt_route.state_dir() / "route-events.jsonl"


def pre(payload):
    if payload.get("tool_name") not in TOOLS:
        return None
    ti = payload.get("tool_input")
    text = ti.get("prompt") if isinstance(ti, dict) else None
    if not isinstance(text, str) or not text.strip():
        return None
    import gt_route as R
    sd = R.state_dir()
    rules = R._load(R.DEFAULT_RULES, True)
    R.validate_rules(rules)
    pol = R._load(sd / "route-policy.json", False)
    if pol is not None:
        rules = R.merge_overlay(rules, pol)
    cap = R._load(sd / "route-capacity.json", False)
    if cap is not None:
        R.validate_capacity(cap, rules.get("ladder"))
    res = R.route(text, rules, cap, "interactive")
    R.log_event(res, log_file(), text, None, rules.get("validation"), extra={
        "session": payload.get("session_id"), "tool_use_id": payload.get("tool_use_id"),
        "agent_type": ti.get("subagent_type"), "agent_model": ti.get("model"),
        "farm_first": _setting("farm_first", "suggest")})
    return None                                               # no output: the spawn is untouched


def _tail(path, limit):
    with open(path, "rb") as fh:
        size = fh.seek(0, os.SEEK_END)
        fh.seek(max(0, size - limit))
        lines = fh.read().decode("utf-8", "replace").split("\n")
    return lines[1:] if size > limit else lines


def _rows(path, limit):
    for line in _tail(path, limit):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def turn_delegations(transcript):
    """-> the ids of the Agent/Task calls since the last prompt a person typed."""
    ids = []
    for row in _rows(transcript, TRANSCRIPT_TAIL):
        if row.get("isSidechain"):
            continue
        msg = row.get("message") if isinstance(row.get("message"), dict) else {}
        content = msg.get("content")
        if row.get("type") == "user" and not row.get("isMeta"):
            if isinstance(content, str) or (isinstance(content, list) and not any(
                    isinstance(b, dict) and b.get("type") == "tool_result" for b in content)):
                ids = []
        elif row.get("type") == "assistant" and isinstance(content, list):
            ids += [b.get("id") for b in content if isinstance(b, dict) and b.get("type") == "tool_use"
                    and b.get("name") in TOOLS and (b.get("input") or {}).get("prompt")]
    return ids


def stop(payload):
    if payload.get("stop_hook_active"):
        return None
    ids = turn_delegations(payload.get("transcript_path"))
    if not ids:
        return None
    path = log_file()
    seen = {r.get("tool_use_id") for r in _rows(path, LOG_TAIL)} if os.path.exists(path) else set()
    missing = [i for i in ids if i not in seen]
    if not missing:
        return None
    return {"systemMessage": "gt route: %d of %d delegation(s) this turn have no routing log line (%s). "
                             "Nothing was blocked." % (len(missing), len(ids), path)}


CLAUDE_TIERS = ("haiku", "sonnet", "opus", "fable", "main")


def report(days=7, now=None, home=None):
    """-> counts over the last `days`. `eligible`: delegations to a Claude agent that the router classed (not unsure)
    for a non-Claude tier. `farmed`: accepted farm ladder runs, by task class. The two are NOT matched one to one
    (a farm run is not a delegation), so read them side by side, not as one share."""
    since = (now or time.time()) - days * 86400
    def when(s):
        for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ"):
            try:
                t = datetime.datetime.strptime(str(s), fmt)
            except ValueError:
                continue
            return (t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)).timestamp()
        return None
    def recent(path):
        if not os.path.exists(path):
            return []
        return [r for r in _rows(path, 8 * 1024 * 1024) if (when(r.get("ts")) or 0) >= since]
    routed = [r for r in recent(log_file()) if r.get("type") == "route" and r.get("tool_use_id")]
    unsure = sum(1 for r in routed if r.get("escalate"))
    eligible = sum(1 for r in routed if not r.get("escalate") and r.get("tier")
                   and not str(r["tier"]).startswith(CLAUDE_TIERS))
    farmed = collections.Counter(
        str(r.get("task_class")) for r in recent(os.path.join(home or os.path.expanduser("~"), ".claude",
                                                               "golden-thread", "farm", "ladder-runs.jsonl"))
        if r.get("accepted") is True)
    return {"days": days, "delegations": len(routed), "eligible": eligible, "unsure": unsure,
            "farmed": dict(sorted(farmed.items()))}


def _report_cli(argv):
    ap = argparse.ArgumentParser(prog="gt_route_hook.py report")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = report(a.days)
    if a.json:
        print(json.dumps(r))
        return 0
    print("last %(days)d day(s): %(delegations)d delegation(s) logged; the router thought a non-Claude tier could "
          "take %(eligible)d and was unsure about %(unsure)d" % r)
    print("accepted farm runs: " + (", ".join("%s %d" % kv for kv in r["farmed"].items()) or "none"))
    if _setting("route", "off") != "on":
        print("route is off: delegations are not being logged (gt_settings.py set route on)")
    return 0


def main(argv=None, stdin=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "report":
        return _report_cli(argv[1:])
    half = {"pre": pre, "stop": stop}.get(argv[0] if argv else "")
    if half is None:
        print(__doc__)
        return 2
    try:
        payload = json.loads((stdin or sys.stdin).read() or "{}")
        if isinstance(payload, dict) and _setting("route", "off") == "on":
            out = half(payload)
            if out:
                sys.stdout.write(json.dumps(out))
    except Exception:                                         # noqa: BLE001 - fail open, silent
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
