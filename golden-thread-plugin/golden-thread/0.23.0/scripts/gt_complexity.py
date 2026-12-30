#!/usr/bin/env python3
"""Complexity score for a request: a script, no model. Standard library only.

Class says what kind of work a request is; complexity says how risky it is at the class's start tier.
The score (0 to 3) is a count of cheap, explainable signals; the router moves the start tier UP by
the score and never down. Every point has a reason string, so a person (or the weekly review) can see
why a tier was chosen and tune the thresholds from real outcomes. A script measures size, breadth and
history, not whether the logic is subtle, so borderline cases escalate and the rework history (work
that came back) is the strongest signal and the way the score learns from its misses.
"""
import json, re, subprocess, time
from pathlib import Path

SHARED = re.compile(r"\b(race|locks?|locking|deadlock\w*|concurren\w*|thread\w*|async\w*|atomic\w*|transaction\w*|"
                    r"migrat\w*|shared state|global state|mutex\w*)\b", re.I)
SEPARATORS = re.compile(r",|;|\band\b|\b\d+[.)]")
BREADTH_FILES = 4
SIZE_LINES = 1500
REQUIREMENTS = 3
AMBIGUOUS_BELOW = 0.65
REOPENED_ONE_POINT = 2
REOPENED_TWO_POINTS = 4
FIXES_ONE_POINT = 5


def complexity(request, prefetch=None, history=None, confidence=1.0, needs_tests=False, test_command=None):
    text = request if isinstance(request, str) else ""
    files = prefetch.get("files", []) if isinstance(prefetch, dict) else []
    hist = history if isinstance(history, dict) else {}
    reasons, pts = [], 0
    if len(files) >= BREADTH_FILES:
        pts += 1
        reasons.append("breadth: %d files look involved" % len(files))
    lines = sum(f["lines"] for f in files if isinstance(f, dict) and isinstance(f.get("lines"), int))
    if lines >= SIZE_LINES:
        pts += 1
        reasons.append("size: %d lines in the files likely involved" % lines)
    if SHARED.search(text):
        pts += 1
        reasons.append("shared state or concurrency wording in the request")
    if needs_tests and not test_command:
        pts += 1
        reasons.append("no test command: the result cannot be verified")
    reopened = hist.get("reopened") if isinstance(hist.get("reopened"), int) else 0
    fixes = hist.get("fixes") if isinstance(hist.get("fixes"), int) else 0
    if reopened >= REOPENED_TWO_POINTS:
        pts += 2
        reasons.append("rework: %d reopened outcomes for this class" % reopened)
    elif reopened >= REOPENED_ONE_POINT:
        pts += 1
        reasons.append("rework: %d reopened outcomes for this class" % reopened)
    if fixes >= FIXES_ONE_POINT:
        pts += 1
        reasons.append("rework: %d fix commits on these files" % fixes)
    if len(SEPARATORS.findall(text)) >= REQUIREMENTS:
        pts += 1
        reasons.append("requirements: several separate asks in one request")
    if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) and confidence < AMBIGUOUS_BELOW:
        pts += 1
        reasons.append("ambiguity: the class match is weak (%.2f)" % confidence)
    return {"score": min(3, pts), "points": pts, "reasons": reasons}


def history_from_log(path, cls, days=30, now=None):
    """Count outcomes marked reopened for events of this class in the last N days (zeros if no log)."""
    out = {"fixes": 0, "reopened": 0}
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return out
    now = time.time() if now is None else now
    ids = set()
    for ln in lines:
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        if e.get("type") == "route" and e.get("class") == cls:
            ids.add(e.get("id"))
        elif e.get("type") == "outcome" and e.get("ref") in ids and e.get("reopened") is True:
            try:
                ts = time.mktime(time.strptime(e["ts"][:19], "%Y-%m-%dT%H:%M:%S"))
            except (KeyError, ValueError, TypeError):
                ts = now
            if now - ts <= days * 86400:
                out["reopened"] += 1
    return out


def git_fix_count(repo, paths, limit=200):
    """Number of recent commits touching these paths whose subject says fix (0 if not a git repo)."""
    if not paths:
        return 0
    try:
        p = subprocess.run(["git", "-C", str(repo), "log", "--oneline", "-n", str(limit), "--"] + list(paths),
                           capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return 0
    if p.returncode != 0:
        return 0
    return sum(1 for ln in p.stdout.splitlines() if re.search(r"\bfix", ln, re.I))
