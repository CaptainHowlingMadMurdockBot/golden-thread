"""Post-mortem: split job log lines into the window under study and the one before it."""

import json
from datetime import datetime, timedelta


def split(lines, until, days=3):
    now = []
    before = []
    unreadable = 0
    no_time = 0

    try:
        until_dt = datetime.strptime(until, "%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return {"now": [], "before": [], "unreadable": 0, "no_time": 0}

    now_start = until_dt - timedelta(days=days)
    before_start = until_dt - timedelta(days=2 * days)

    for i, line in enumerate(lines, start=1):
        if line is None:
            line = ""
        line = line.strip()
        if not line:
            continue

        try:
            row = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            unreadable += 1
            continue

        if not isinstance(row, dict):
            unreadable += 1
            continue

        at = row.get("at")
        if not isinstance(at, str):
            no_time += 1
            continue

        try:
            at_dt = datetime.strptime(at, "%Y-%m-%d %H:%M")
        except ValueError:
            no_time += 1
            continue

        if before_start <= at_dt < now_start:
            before.append((i, row))
        elif now_start <= at_dt < until_dt:
            now.append((i, row))

    return {"now": now, "before": before, "unreadable": unreadable, "no_time": no_time}
