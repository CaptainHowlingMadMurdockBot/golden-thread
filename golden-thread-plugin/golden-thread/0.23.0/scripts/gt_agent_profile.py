#!/usr/bin/env python3
"""gt_agent_profile.py -- read agent-profiles.json: what a spawn needs, and where its cut point is (stdlib only).

    gt_agent_profile.py list                          every profile with its measured start size
    gt_agent_profile.py show KIND                     one profile as JSON
    gt_agent_profile.py argv KIND                     the `claude` flags for KIND, as a JSON list (never runs anything)
    gt_agent_profile.py pick --tools Read,Grep        the smallest profile whose tools cover those
    gt_agent_profile.py floor KIND [--calls N]        the cut point for a session opened at KIND:
                                                      max(safety minimum, start + break-even gap for N calls per prompt)
    gt_agent_profile.py check                         validate the data file (exit 1 on any problem)

The data file is the one place the numbers live (measured, not guessed); this script only reads it. Read-only: it
writes nothing and launches nothing. The cut point is a prior from the auto-clear cost line (unverified against
billing). Run with `python3 -I`.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_FILE = os.path.join(os.path.dirname(HERE), "templates", "agent-profiles", "agent-profiles.json")


def load(path=None):
    with open(path or os.environ.get("GT_AGENT_PROFILES") or DEFAULT_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def gap_for(data, calls):
    """break-even gap (tokens above the post-cut start) for `calls` model calls per prompt: linear between the table's
    points, clamped at its ends. A non-positive or non-numeric count reads as 1 (the most cautious, largest gap)."""
    try:
        calls = float(calls)
    except (TypeError, ValueError):
        calls = 1.0
    if calls < 1:
        calls = 1.0
    pts = sorted((float(k), float(v)) for k, v in data["gap_by_calls_per_prompt"].items())
    if calls <= pts[0][0]:
        return int(pts[0][1])
    if calls >= pts[-1][0]:
        return int(pts[-1][1])
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= calls <= x1:
            return int(round(y0 + (y1 - y0) * (calls - x0) / (x1 - x0)))
    return int(pts[-1][1])


def floor_for(data, kind, calls=5):
    """cut point in tokens for a session opened at profile `kind` (or a reference row)."""
    row = data["profiles"].get(kind) or data["reference_rows"].get(kind)
    if row is None:
        raise KeyError(kind)
    return max(int(data["safety_min_cut_tokens"]), int(row["start_tokens"]) + gap_for(data, calls))


def pick(data, tools):
    """the smallest profile (by data['needs_to_profile']['order']) whose tools cover `tools`; None when none does.
    An empty set of tools picks the reasoner."""
    need = {t.strip() for t in tools if t and t.strip()}
    for kind in data["needs_to_profile"]["order"]:
        if need <= set(data["profiles"][kind]["tools"]):
            return kind
    return None


def check(data):
    """-> list of problems; empty means the file is usable."""
    bad = []
    if data.get("schema") != "gt.agent_profiles/0":
        bad.append("schema is not gt.agent_profiles/0")
    smin = data.get("safety_min_cut_tokens")
    if not isinstance(smin, int) or smin <= 0:
        bad.append("safety_min_cut_tokens must be a positive integer")
    gaps = data.get("gap_by_calls_per_prompt") or {}
    if not gaps:
        bad.append("gap_by_calls_per_prompt is empty")
    prev = None
    for k in sorted(gaps, key=float):
        v = gaps[k]
        if not isinstance(v, (int, float)) or v <= 0:
            bad.append("gap for %s calls is not a positive number" % k)
        elif prev is not None and v > prev:
            bad.append("gap grows with calls per prompt at %s calls; it must not" % k)
        prev = v if isinstance(v, (int, float)) else prev
    profs = data.get("profiles") or {}
    for kind, p in profs.items():
        for key in ("flags", "tools", "start_tokens", "measured_row"):
            if key not in p:
                bad.append("%s: missing %s" % (kind, key))
        if not isinstance(p.get("start_tokens"), int) or p.get("start_tokens", 0) <= 0:
            bad.append("%s: start_tokens must be a positive integer" % kind)
        if "--tools" in p.get("flags", []):
            i = p["flags"].index("--tools")
            named = [t for t in (p["flags"][i + 1] if i + 1 < len(p["flags"]) else "").split(",") if t]
            if sorted(named) != sorted(p.get("tools", [])):
                bad.append("%s: --tools flag and tools list disagree" % kind)
    for kind in (data.get("needs_to_profile") or {}).get("order", []):
        if kind not in profs:
            bad.append("needs_to_profile names unknown profile %s" % kind)
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_agent_profile.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--file", default=None, help="the data file (default: agent-profiles.json beside this script)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p = sub.add_parser("show"); p.add_argument("kind")
    p = sub.add_parser("argv"); p.add_argument("kind")
    p = sub.add_parser("pick"); p.add_argument("--tools", default="")
    p = sub.add_parser("floor"); p.add_argument("kind"); p.add_argument("--calls", default="5")
    sub.add_parser("check")
    a = ap.parse_args(argv)
    try:
        data = load(a.file)
    except (OSError, ValueError) as e:
        print("cannot read the profile file: %s" % e, file=sys.stderr)
        return 2
    if a.cmd == "check":
        bad = check(data)
        for b in bad:
            print("PROBLEM: " + b)
        print("ok: %d profiles" % len(data.get("profiles", {})) if not bad else "%d problem(s)" % len(bad))
        return 1 if bad else 0
    if a.cmd == "list":
        for kind, p in data["profiles"].items():
            print("%-12s %6d tokens  cut at %6d (5 calls/prompt)  %s" % (
                kind, p["start_tokens"], floor_for(data, kind, 5), p["label"]))
        return 0
    if a.cmd == "show":
        row = data["profiles"].get(a.kind) or data["reference_rows"].get(a.kind)
        if row is None:
            print("unknown profile: %s" % a.kind, file=sys.stderr)
            return 2
        print(json.dumps(row, indent=1))
        return 0
    if a.cmd == "argv":
        p = data["profiles"].get(a.kind)
        if p is None:
            print("unknown profile: %s" % a.kind, file=sys.stderr)
            return 2
        print(json.dumps(p["flags"]))
        return 0
    if a.cmd == "pick":
        kind = pick(data, a.tools.split(","))
        if kind is None:
            print("no profile covers those tools", file=sys.stderr)
            return 1
        print(kind)
        return 0
    if a.cmd == "floor":
        try:
            print(floor_for(data, a.kind, a.calls))
        except KeyError:
            print("unknown profile: %s" % a.kind, file=sys.stderr)
            return 2
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
