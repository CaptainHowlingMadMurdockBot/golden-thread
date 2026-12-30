#!/usr/bin/env python3
"""Open, close or show the window in which gt carries on by itself after a clear.

The window belongs to one Claude Code process: its file is named for that
process's pid and start.

Usage: gt_auto.py on DURATION | off | status
"""
import json
import os
import re
import stat
import sys
import tempfile
import time
from fractions import Fraction

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_expiry_guard  # noqa: E402

MAX_SPAN = 86400
MAX_BYTES = 256
USAGE = "usage: gt_auto.py on DURATION | off | status  (DURATION: 2h, 45m, 1h30m; at most 24h)"


def window_path(pid, start):
    pickup = str(gt_expiry_guard.pickup_path(pid, start))
    key = os.path.basename(pickup)[len("pickup-"):-len(".json")]
    return os.path.join(os.path.dirname(pickup), "autonomous-%s.window" % key)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _reject_constant(value):
    raise ValueError("nonstandard JSON constant: %s" % value)


def window_until(pid, start, now=None):
    """The end of the open window as a float, else 0. Never raises."""
    try:
        if now is None:
            now = time.time()
        # Non-blocking, so that a FIFO at this path cannot hang the caller.
        fd = os.open(window_path(pid, start), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return 0
            data = handle.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            return 0
        record = json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
        if not isinstance(record, dict):
            return 0
        until, opened = record.get("until"), record.get("opened")
        if not (_is_number(until) and _is_number(opened)):
            return 0
        # Fractions: the 24 h ceiling is exact, never rounded up by float addition.
        if opened <= now < until and Fraction(until) - Fraction(opened) <= MAX_SPAN:
            return float(until)
        return 0
    except Exception:
        return 0


def _seconds(text):
    """The length of a DURATION in seconds, or None when it is not a valid one."""
    match = re.fullmatch(r"(\d+h)?(\d+m)?", text)
    if not match:
        return None

    values = []
    for part in match.groups():
        if not part:
            values.append(0)
            continue
        # \d takes any Unicode decimal digit: make them ASCII, one at a time,
        # so that leading zeros of every script are stripped.
        digits = "".join(str(int(char)) for char in part[:-1]).lstrip("0")
        if not digits:
            values.append(0)
            continue
        if len(digits) > 5:
            return None
        values.append(int(digits))

    hours, minutes = values
    total = hours * 3600 + minutes * 60
    return total if 0 < total <= MAX_SPAN else None


def _clock(until):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(until))


def _write_window(path, seconds):
    """Replace the window file atomically and return the new end time."""
    gt_expiry_guard.private_dirs()
    # Whole seconds, so that until - opened is exactly the duration asked for: a float sum can
    # round to more than 24 h, which window_until() would read as closed.
    now = int(time.time())
    until = now + seconds
    fd, temporary = tempfile.mkstemp(prefix=".autonomous-", suffix=".tmp",
                                     dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            if hasattr(os, "fchmod"):      # not on Windows; mkstemp already made it owner-only
                os.fchmod(handle.fileno(), 0o600)
            json.dump({"until": until, "opened": now}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.lexists(temporary):
            os.remove(temporary)
    return until


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    seconds = None
    if len(args) == 2 and args[0] == "on":
        seconds = _seconds(args[1])
        if seconds is None:
            print("gt_auto: bad duration %r\n%s" % (args[1], USAGE), file=sys.stderr)
            return 2
    elif args not in (["off"], ["status"]):
        print(USAGE, file=sys.stderr)
        return 2

    pid, start, _ = gt_expiry_guard.claude_ancestor()
    if not pid or start is None or start == "":
        reason = "no Claude Code process found" if not pid else "the Claude Code process has no start time"
        print("gt_auto: %s" % reason, file=sys.stderr)
        return 2

    if args[0] == "status":
        until = window_until(pid, start)
        print("Autonomous until %s" % _clock(until) if until else "Autonomous is off.")
        return 0

    try:
        path = window_path(pid, start)
        if args[0] == "off":
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
        else:
            until = _write_window(path, seconds)
    except Exception as error:
        print("gt_auto: %s" % error, file=sys.stderr)
        return 1

    if args[0] == "off":
        print("Autonomous off.")
    else:
        print("Autonomous until %s: it carries on after each clear without asking between steps."
              % _clock(until))
    return 0


if __name__ == "__main__":
    sys.exit(main())
