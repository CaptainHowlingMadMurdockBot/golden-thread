#!/usr/bin/env python3
"""gt_ui_diag.py: a small, bounded diagnostic log for the console server.

It holds ids, states and fixed codes only, never message text, so it needs no cleaning. Two files at most, in
<home>/.claude/golden-thread/state/: console-diag.jsonl and console-diag.1.jsonl. Standard library only; nothing runs
at import.

  gt_ui_diag.py [--minutes N] [--home DIR]    print the rows of the last N minutes (default 30), one JSON line each
"""
import argparse
import json
import os
import re
import sys
import time

EVENTS = ("follow_ok", "follow_error", "send_ok", "send_error", "approve_ok", "approve_error", "session_reveal")
MAX_BYTES = 262144
_SID = re.compile(r"[0-9a-f-]{8,64}")
_STATE = re.compile(r"[a-z_]{1,32}")
_CODE = re.compile(r"[A-Za-z0-9_]{1,48}")


def log_path(home):
    return os.path.join(str(home), ".claude", "golden-thread", "state", "console-diag.jsonl")


def _keep(value, pattern):
    return value if isinstance(value, str) and pattern.fullmatch(value) else ""


def note(home, event, sid="", state="", code="", now=None):
    """Append one row; True when written. Never raises."""
    if event not in EVENTS:
        return False
    if home is None or str(home) == "":
        return False
    try:
        row = {"t": round(time.time() if now is None else float(now), 3), "event": event,
               "sid": _keep(sid, _SID)[:8], "state": _keep(state, _STATE), "code": _keep(code, _CODE)}
        line = (json.dumps(row) + "\n").encode("utf-8")
        path = log_path(home)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        try:
            if os.lstat(path).st_size >= MAX_BYTES:
                os.replace(path, path[:-len(".jsonl")] + ".1.jsonl")
        except FileNotFoundError:
            pass
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
        return True
    except (OSError, ValueError, TypeError):
        return False


def recent(home, minutes=30, now=None):
    """The rows of both files within the last `minutes`, oldest first."""
    now = time.time() if now is None else now
    if home is None or str(home) == "":
        return []
    path = log_path(home)
    rows = []
    for name in (path[:-len(".jsonl")] + ".1.jsonl", path):
        try:
            with open(name, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        for line in text.split("\n"):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            t = row.get("t") if isinstance(row, dict) else None
            if isinstance(t, bool) or not isinstance(t, (int, float)) or now - t > minutes * 60:
                continue
            rows.append(row)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_ui_diag.py", description="print the console's recent diagnostic rows")
    ap.add_argument("--minutes", type=float, default=30)
    ap.add_argument("--home", default=os.path.expanduser("~"))
    a = ap.parse_args(argv)
    for row in recent(a.home, a.minutes):
        print(json.dumps(row))
    return 0


if __name__ == "__main__":
    sys.exit(main())
