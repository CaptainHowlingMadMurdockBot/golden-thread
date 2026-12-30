#!/usr/bin/env python3
"""Rank what costs the build the most, from the event log.

The event log is JSON lines; each event is an object with the keys
item, step, actor, result, and optionally cause and tokens.

Usage: gt_build_optimize.py --log P [--top N]

Prints a JSON list of ranked rows. Only aggregated rows are printed,
never the contents of log lines.
"""
import argparse
import json
import sys

PLAIN_RESULTS = ("ok", "intent", "done")
HAND_ACTORS = ("claude", "owner")


def _text(value, default):
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value
    return str(value)


def _is_hand(event):
    actor = event.get("actor")
    return isinstance(actor, str) and actor in HAND_ACTORS


def _is_costly(event):
    if _is_hand(event):
        return True
    result = event.get("result")
    return not (isinstance(result, str) and result in PLAIN_RESULTS)


def _item_key(item):
    try:
        hash(item)
        return item
    except TypeError:
        return repr(item)


def rank(events):
    """Group costly events by (cause or "unknown", step) and rank them."""
    groups = {}
    for event in events or []:
        if not isinstance(event, dict):
            continue
        if not _is_costly(event):
            continue
        cause = _text(event.get("cause"), "unknown")
        step = _text(event.get("step"), "")
        group = groups.get((cause, step))
        if group is None:
            group = {
                "cause": cause,
                "step": step,
                "count": 0,
                "items": set(),
                "hand": 0,
                "tokens": 0,
            }
            groups[(cause, step)] = group
        group["count"] += 1
        item = event.get("item")
        if item is not None:
            group["items"].add(_item_key(item))
        if _is_hand(event):
            group["hand"] += 1
        tokens = event.get("tokens")
        if isinstance(tokens, int) and not isinstance(tokens, bool):
            group["tokens"] += tokens

    rows = []
    for group in groups.values():
        rows.append(
            {
                "cause": group["cause"],
                "step": group["step"],
                "count": group["count"],
                "items": len(group["items"]),
                "hand": group["hand"],
                "tokens": group["tokens"],
            }
        )
    rows.sort(
        key=lambda r: (
            -r["hand"],
            -r["items"],
            -r["count"],
            -r["tokens"],
            r["cause"],
            r["step"],
        )
    )
    return rows


def read_events(path):
    """Read JSON-lines events; bad lines and non-dicts are skipped."""
    events = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    events.append(event)
    except OSError:
        return []
    return events


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Rank what costs the build the most, from the event log."
    )
    parser.add_argument("--log", required=True, help="path to the JSONL event log")
    parser.add_argument("--top", type=int, default=5, help="rows to print (default 5)")
    args = parser.parse_args(argv)

    rows = rank(read_events(args.log))
    rows = rows[: max(args.top, 0)]
    json.dump(rows, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
