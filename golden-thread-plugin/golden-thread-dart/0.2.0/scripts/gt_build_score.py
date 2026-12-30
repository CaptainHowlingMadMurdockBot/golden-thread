#!/usr/bin/env python3
"""Score how well the build line works, from the gt_build_events.py log.

Library:
    score(events) -> {"items", "merged", "first_try", "hand_items",
                      "first_try_rate", "merged_rate", "tokens"}
    compare(old, new) -> {"first_try_rate": {"old", "new", "change"},
                          "enough": bool}

CLI:
    gt_build_score.py --log P [--since ISO] [--until ISO]
    gt_build_score.py --log P --split ISO

Prints one JSON object. A bad time option exits 2. A missing log scores as
no events. Log contents are never printed. Standard library only.
"""

import argparse
import datetime
import json
import sys

MERGE_OK = ("ok", "done", "merged")
BAD_RESULTS = ("fail", "parked", "owner", "conflict", "backed_out")
HAND_ACTORS = ("claude", "owner")
ENOUGH_ITEMS = 10


def _rate(num, den):
    if not den:
        return None
    return round(float(num) / den, 3)


def _valid(event):
    if not isinstance(event, dict):
        return False
    item = event.get("item")
    return isinstance(item, str) and bool(item)


def score(events):
    """Score a list of event dicts; order in the list is "before"."""
    order = []
    per_item = {}
    tokens = 0
    for event in events or []:
        if not _valid(event):
            continue
        item = event["item"]
        if item not in per_item:
            per_item[item] = []
            order.append(item)
        per_item[item].append(event)
        tok = event.get("tokens")
        if isinstance(tok, int) and not isinstance(tok, bool):
            tokens += tok

    merged = 0
    first_try = 0
    hand_items = 0
    for item in order:
        evs = per_item[item]
        hand = any(e.get("actor") in HAND_ACTORS for e in evs)
        if hand:
            hand_items += 1
        merge_at = None
        for idx, e in enumerate(evs):
            if e.get("step") == "merge" and e.get("result") in MERGE_OK:
                merge_at = idx
                break
        if merge_at is None:
            continue
        merged += 1
        if hand:
            continue
        if any(e.get("result") in BAD_RESULTS for e in evs[:merge_at]):
            continue
        first_try += 1

    items = len(order)
    return {
        "items": items,
        "merged": merged,
        "first_try": first_try,
        "hand_items": hand_items,
        "first_try_rate": _rate(first_try, items),
        "merged_rate": _rate(merged, items),
        "tokens": tokens,
    }


def compare(old, new):
    old_rate = (old or {}).get("first_try_rate")
    new_rate = (new or {}).get("first_try_rate")
    if old_rate is None or new_rate is None:
        change = None
    else:
        change = round(new_rate - old_rate, 3)
    old_items = (old or {}).get("items") or 0
    new_items = (new or {}).get("items") or 0
    return {
        "first_try_rate": {"old": old_rate, "new": new_rate, "change": change},
        "enough": bool(old_items >= ENOUGH_ITEMS and new_items >= ENOUGH_ITEMS),
    }


def parse_time(text):
    """Return an aware datetime, or None when ``text`` cannot be read."""
    if not isinstance(text, str):
        return None
    value = text.strip()
    if not value:
        return None
    if value[-1] in ("Z", "z"):
        value = value[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def read_log(path):
    events = []
    try:
        fh = open(path, "r", encoding="utf-8", errors="replace")
    except (FileNotFoundError, NotADirectoryError):
        return events
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(obj, dict):
                events.append(obj)
    return events


def _timed(events):
    out = []
    for event in events:
        if not isinstance(event, dict):
            continue
        at = parse_time(event.get("at"))
        if at is None:
            continue
        out.append((at, event))
    return out


def _parser():
    parser = argparse.ArgumentParser(
        prog="gt_build_score.py", description="Score the build line."
    )
    parser.add_argument("--log", required=True)
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--split")
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)  # argparse exits 2 on bad usage
    times = {}
    for name in ("since", "until", "split"):
        raw = getattr(args, name)
        if raw is None:
            continue
        dt = parse_time(raw)
        if dt is None:
            sys.stderr.write("gt_build_score: bad --%s time\n" % name)
            return 2
        times[name] = dt

    try:
        events = read_log(args.log)
    except OSError as exc:
        sys.stderr.write(
            "gt_build_score: cannot read log: %s\n" % (exc.strerror or "I/O error")
        )
        return 1

    if times:
        timed = _timed(events)
        since = times.get("since")
        until = times.get("until")
        if since is not None:
            timed = [(at, e) for at, e in timed if at >= since]
        if until is not None:
            timed = [(at, e) for at, e in timed if at < until]
        split = times.get("split")
        if split is not None:
            before = score([e for at, e in timed if at < split])
            after = score([e for at, e in timed if at >= split])
            print(json.dumps(
                {"before": before, "after": after, "compare": compare(before, after)}
            ))
            return 0
        events = [e for _, e in timed]

    print(json.dumps(score(events)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
