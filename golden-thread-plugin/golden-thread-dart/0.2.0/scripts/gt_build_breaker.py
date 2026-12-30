#!/usr/bin/env python3
"""Build line circuit breaker.

Says whether the build line should pause because one cause keeps failing
across different items (a full disk, an engine down, a broken base). It only
reads the event log written by gt_build_events.py; it stops nothing itself and
writes nothing.

Library:
    check(events, limit=3) -> {"open": bool, "trips": [{"cause", "step",
                                "items", "last_at"}]}

CLI:
    gt_build_breaker.py --log P [--limit N]

Prints the check result as JSON. Exit 0 when closed, 3 when open, 2 on a bad
argument or a log that exists but cannot be read. A missing log is closed.
Standard library only.
"""

import argparse
import json
import sys

FAIL_RESULTS = ("fail", "parked")
CLEAR_RESULTS = ("ok", "done", "merged")
RESET_ACTORS = ("owner", "claude")


def _valid_limit(limit):
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 2:
        raise ValueError("limit must be an int of at least 2")
    return limit


def _usable(event):
    if not isinstance(event, dict):
        return False
    for key in ("item", "step", "result"):
        if not isinstance(event.get(key), str):
            return False
    return True


def check(events, limit=3):
    """Return whether the breaker is open and which (cause, step) tripped it."""
    limit = _valid_limit(limit)
    # (cause, step) -> {"items": [names in first-failure order], "last_at": at}
    state = {}
    for event in events:
        if not _usable(event):
            continue
        step = event["step"]
        result = event["result"]
        if step == "breaker" and result == "reset":
            if event.get("actor") in RESET_ACTORS:
                state = {}
            continue
        if result in CLEAR_RESULTS:
            for key in [k for k in state if k[1] == step]:
                del state[key]
            continue
        if result in FAIL_RESULTS:
            cause = event.get("cause")
            if not isinstance(cause, str) or not cause or cause == "unknown":
                continue
            entry = state.setdefault((cause, step), {"items": [], "last_at": None})
            if event["item"] not in entry["items"]:
                entry["items"].append(event["item"])
            entry["last_at"] = event.get("at")

    trips = []
    for (cause, step), entry in state.items():
        if len(entry["items"]) >= limit:
            trips.append(
                {
                    "cause": cause,
                    "step": step,
                    "items": list(entry["items"]),
                    "last_at": entry["last_at"],
                }
            )
    trips.sort(key=lambda t: (-len(t["items"]), t["cause"], t["step"]))
    return {"open": bool(trips), "trips": trips}


def _read_log(path):
    """Return the log rows; a missing file gives []. Other OS errors propagate."""
    rows = []
    try:
        fh = open(path, "r", encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return rows
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except (ValueError, RecursionError):
                continue
    return rows


def _parser():
    parser = argparse.ArgumentParser(
        prog="gt_build_breaker.py",
        description="Say whether the build line should pause.",
    )
    parser.add_argument("--log", required=True)
    parser.add_argument("--limit", type=int, default=3)
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)  # argparse exits 2 on bad usage
    try:
        _valid_limit(args.limit)
    except ValueError as exc:
        sys.stderr.write("gt_build_breaker: bad argument: %s\n" % exc)
        return 2
    try:
        events = _read_log(args.log)
    except OSError as exc:
        sys.stderr.write(
            "gt_build_breaker: cannot read log: %s\n" % (exc.strerror or "I/O error")
        )
        return 2
    result = check(events, limit=args.limit)
    print(json.dumps(result))
    return 3 if result["open"] else 0


if __name__ == "__main__":
    sys.exit(main())
