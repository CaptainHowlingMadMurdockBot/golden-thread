#!/usr/bin/env python3
"""Append-only build event log (JSON Lines).

Library:
    append(path, event) -> stored dict (adds ``id`` and ``at``)
    read(path, item=None) -> list of event dicts, in file order

CLI:
    gt_build_events.py add  --log P --item I --step S --actor A --result R [--cause C]
    gt_build_events.py list --log P [--item I]

Bad input exits 2. Standard library only.
"""

import argparse
import datetime
import fcntl
import json
import os
import sys
import uuid

ACTORS = ("script", "engine", "claude", "owner")
REQUIRED_TEXT = ("item", "step", "result")


def _validate(event):
    if not isinstance(event, dict):
        raise ValueError("event must be a dict")
    for key in event:
        if not isinstance(key, str):
            raise ValueError("event keys must be strings")
    for key in REQUIRED_TEXT:
        value = event.get(key)
        if not isinstance(value, str) or not value:
            raise ValueError("event field %r must be a non-empty string" % key)
    actor = event.get("actor")
    if not isinstance(actor, str) or actor not in ACTORS:
        raise ValueError("event field 'actor' must be one of: %s" % ", ".join(ACTORS))


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def append(path, event):
    """Validate ``event``, stamp it and append it as one JSON line.

    Raises ValueError (and writes nothing) when the event is not valid.
    Returns the stored dict.
    """
    _validate(event)
    stored = dict(event)
    stored["id"] = uuid.uuid4().hex
    stored["at"] = _now()
    try:
        line = json.dumps(stored)
    except (TypeError, ValueError) as exc:
        raise ValueError("event is not JSON serialisable: %s" % exc)

    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)

    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            data = (line + "\n").encode("utf-8")
            # If an earlier writer left a torn last line, start on a fresh line
            # so this event stays exactly one parseable line.
            size = os.fstat(fd).st_size
            if size > 0 and os.pread(fd, 1, size - 1) != b"\n":
                data = b"\n" + data
            while data:
                written = os.write(fd, data)
                data = data[written:]
            os.fsync(fd)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
    return stored


def read(path, item=None):
    """Return the events in file order; a missing file gives [].

    Lines that are not a JSON object are skipped. With ``item`` set, only
    events for that item are returned.
    """
    events = []
    try:
        fh = open(path, "r", encoding="utf-8", errors="replace")
    except FileNotFoundError:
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
            if not isinstance(obj, dict):
                continue
            if item is not None and obj.get("item") != item:
                continue
            events.append(obj)
    return events


def _parser():
    parser = argparse.ArgumentParser(
        prog="gt_build_events.py", description="Append-only build event log."
    )
    sub = parser.add_subparsers(dest="command")
    sub.required = True

    add = sub.add_parser("add", help="append one event")
    add.add_argument("--log", required=True)
    add.add_argument("--item", required=True)
    add.add_argument("--step", required=True)
    add.add_argument("--actor", required=True)
    add.add_argument("--result", required=True)
    add.add_argument("--cause")

    lst = sub.add_parser("list", help="print events, one JSON line each")
    lst.add_argument("--log", required=True)
    lst.add_argument("--item")
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)  # argparse exits 2 on bad usage
    try:
        if args.command == "add":
            event = {
                "item": args.item,
                "step": args.step,
                "actor": args.actor,
                "result": args.result,
            }
            if args.cause is not None:
                event["cause"] = args.cause
            stored = append(args.log, event)
            print(stored["id"])
        else:
            for event in read(args.log, item=args.item):
                print(json.dumps(event))
    except ValueError as exc:
        sys.stderr.write("gt_build_events: bad input: %s\n" % exc)
        return 2
    except OSError as exc:
        sys.stderr.write(
            "gt_build_events: cannot access log: %s\n" % (exc.strerror or "I/O error")
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
