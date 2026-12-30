#!/usr/bin/env python3
"""pick_model.py: choose the starting model, effort and reviewer for a piece of gt build work from a table,
never from habit. The table is the owner's standing rule in code: start at the cheapest rung that can do the work;
go up only for security-critical work, or after three strikes on the same problem (the escalation ladder).

  pick_model.py KIND                      -> prints the pick (JSON with --json) and logs it
  pick_model.py KIND --want opus          -> a request ABOVE the table needs --reason "..." (exit 3 without)
  pick_model.py KIND --strikes N          -> the ladder: 3 strikes = one rung up, 6 = two, 9 = Top (Fable)
  pick_model.py --kinds                   -> list the kinds

Every call is appended to pick_model.log beside this file (time, kind, table pick, what was asked, reason).
Model names are Claude Code aliases (haiku, sonnet, opus, fable); effort only where the model has levels.
Rungs: farm (a local engine) < sonnet < opus < fable. Haiku is for rubric judging and sweeps, never a rung.
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "pick_model.log")

FARM_ONLY_FILE = os.path.join(HERE, "farm_only_until.txt")   # owner 2026-11-17: farm only for two days; ISO time, one line


def farm_only_active():
    """-> the end time (string) while farm-only mode is on, else None. A missing, unreadable or past file means off."""
    try:
        import datetime
        s = open(FARM_ONLY_FILE).read().strip().splitlines()[0].strip()
        end = datetime.datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
        return s if datetime.datetime.now() < end else None
    except Exception:                                    # noqa: BLE001 -- off on any doubt
        return None


RUNGS = ["sonnet", "opus", "fable"]          # Claude rungs, lowest first; the farm sits below them

# kind: (builder model, effort, reviewer model, reviewer effort, why)
TABLE = {
    # building
    "farm-function":      ("farm", "-", "sonnet", "high", "small pure function: send to the local engine, read every line, test it"),
    "build-ui":           ("sonnet", "high", "sonnet", "high", "page or screen work with no new trust decision"),
    "build-tool":         ("sonnet", "high", "sonnet", "high", "ordinary script or farm/CLI feature, no security surface"),
    "build-logic":        ("sonnet", "high", "opus", "high", "multi-file logic with tests, no secrets, no approvals"),
    "build-security":     ("sonnet", "high", "opus", "xhigh", "writes that gate, approve, scan secrets, launch models or change what runs"),
    "build-approvals":    ("sonnet", "high", "opus", "xhigh", "unattended runs, approval hashes, schedules, remote execution"),
    "fix-low":            ("same", "-", "same", "-", "small fixes from a review: resume the same builder and reviewer"),
    "fix-pass":           ("same", "-", "same", "-", "a fix list from a review: resume the same builder, then the same reviewer"),
    # reviewing
    "review-small":       ("sonnet", "high", "-", "-", "a small non-security change"),
    "review-logic":       ("opus", "high", "-", "-", "multi-file logic, no security surface"),
    "review-security":    ("opus", "xhigh", "-", "-", "first review of anything that gates, scans, approves or launches; climbs to fable after 3 strikes on the same problem"),
    "review-security-top": ("fable", "xhigh", "-", "-", "last independent pass before release on the riskiest packages, or after 3 strikes at opus"),
    "recheck-new":        ("sonnet", "high", "-", "-", "a NEW agent confirming a fix list item by item; resume the old reviewer only when its context is cheaper than a fresh read"),
    "recheck":            ("same", "-", "-", "-", "narrow re-check: resume the same reviewer"),
    # gt-console (owner 2026-11-30, replaces the Fable-only test): builds as ordinary work; review by a top-tier model,
    # none fixed ("top": any qualified top-tier engine or model, chosen each time; Opus is not preferred)
    "console-build":      ("sonnet", "high", "top", "high", "any build in the gt-console terminal window"),
    "console-review":     ("top", "high", "-", "-", "review of gt-console work: pick a qualified top-tier model each time"),
    "console-recheck":    ("sonnet", "high", "-", "-", "a narrow re-check of gt-console terminal-window work (tier C: Sonnet high; owner 2026-11-17)"),
    "console-review-deep": ("top", "high", "-", "-", "deeper review of console work, when the owner calls for it; a top-tier model, none fixed"),
    # other
    "docs":              ("sonnet", "medium", "sonnet", "medium", "help, manual, changelog text"),
    "lookup":             ("haiku", "-", "-", "-", "find, count, extract, sweep"),
    "design":             ("opus", "high", "opus", "xhigh", "a design document, then an independent review"),
    "design-cross":       ("fable", "xhigh", "fable", "xhigh", "design that crosses several modules or changes a trust boundary"),
}


def rung_index(model):
    return RUNGS.index(model) if model in RUNGS else -1


def climb(model, strikes):
    """The escalation ladder: three strikes on the same problem move up one rung, to the top (fable)."""
    if model not in RUNGS:
        return model
    return RUNGS[min(len(RUNGS) - 1, rung_index(model) + strikes // 3)]


def pick(kind, want=None, strikes=0):
    if kind not in TABLE:
        raise SystemExit("unknown kind %r; --kinds lists them" % kind)
    b, be, r, re_, why = TABLE[kind]
    out = {"kind": kind, "model": b, "effort": be, "reviewer": r, "reviewer_effort": re_, "why": why}
    if strikes and b in RUNGS:
        out["model"] = climb(b, strikes)
        out["note"] = "%d strikes: ladder moves %s -> %s" % (strikes, b, out["model"])
    elif strikes:
        out["note"] = "%d strikes noted; kind %s has no rung to climb" % (strikes, kind)
    above = False
    if want:
        base = out["model"]
        if rung_index(want) > rung_index(base) >= 0:
            above = True
        out["asked"] = want
    out["above_table"] = above
    return out


def log(entry, reason):
    try:
        with open(LOG, "a") as f:
            f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **entry, "reason": reason or ""}) + "\n")
    except OSError:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("kind", nargs="?")
    ap.add_argument("--want", choices=["sonnet", "opus", "fable"], help="a model you would rather use")
    ap.add_argument("--reason", help="required when --want is above the table's pick")
    ap.add_argument("--strikes", type=int, default=0)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--kinds", action="store_true")
    ap.add_argument("--security-critical", help="farm-only mode: why this work cannot be farmed (secrets, security-critical code, a trust-boundary design)")
    a = ap.parse_args(argv)
    if a.kinds or not a.kind:
        for k, v in TABLE.items():
            print("%-16s builder %-6s %-6s reviewer %-6s %-6s  %s" % (k, v[0], v[1], v[2], v[3], v[4]))
        return 0
    res = pick(a.kind, a.want, a.strikes)
    until = farm_only_active()
    if until and res["model"] != "farm" and not (a.security_critical or "").strip():
        res["refused"] = True
        log(res, "farm-only")
        sys.stderr.write("refused: FARM-ONLY until %s (owner 2026-11-17). Run %s on a farm engine (gt_farm_send.py ladder / the farm "
                         "classes in farm-ladder.tsv) or, if it is secrets, security-critical code or a trust-boundary design, pass "
                         "--security-critical \"why\".\n" % (until, a.kind))
        print(json.dumps(res) if a.json else "farm")
        return 4
    if res["above_table"] and not (a.reason or "").strip():
        res["refused"] = True
        log(res, "")
        sys.stderr.write("refused: --want %s is above the table's %s for %s; give --reason \"...\" or use the table\n"
                         % (a.want, res["model"], a.kind))
        print(json.dumps(res) if a.json else "use %s %s" % (res["model"], res["effort"]))
        return 3
    if res["above_table"]:
        res["model"] = a.want
        res["note"] = (res.get("note", "") + " above the table by request: " + a.reason).strip()
    log(res, a.reason)
    if a.json:
        print(json.dumps(res))
    else:
        rv = "" if res["reviewer"] == "-" else "; review with %s %s" % (res["reviewer"], res["reviewer_effort"])
        print("%s %s%s  [%s]%s" % (res["model"], res["effort"], rv, res["why"], ("  NOTE: " + res["note"]) if res.get("note") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
