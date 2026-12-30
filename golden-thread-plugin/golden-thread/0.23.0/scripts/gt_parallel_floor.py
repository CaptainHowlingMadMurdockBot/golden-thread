#!/usr/bin/env python3
"""Keep at least N builders running while there is build work, from "start" until "off".

Usage: gt_parallel_floor.py start WORKLIST [--floor N] | off | status
       gt_parallel_floor.py hook            (the Stop hook; payload on stdin)

WORKLIST is a text file. Each "- [ ] name" line is an item that can start now or
is being built; write a blocked item as "- [-] name" until it can start. The hook
refuses a stop when fewer than min(floor, open items) builders are running. A
builder is a running agent whose description is "build: name" of an open item.
"""
import json
import os
import re
import stat
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_auto  # noqa: E402
import gt_expiry_guard  # noqa: E402

FLOOR = 4
MAX_BLOCKS = 3      # refusals per turn, whatever the count does; then let go, a spawn may be impossible
MAX_IDLE = 7200     # seconds with no tick on the work list: a floor nobody turned off (a failed build) ends
AGENTS = ("subagent", "teammate")
MARK = "build:"
OPEN = re.compile(r"^\s*- \[ \] +(\S.*?)\s*$", re.M)


def state_path(pid, start):
    return gt_auto.window_path(pid, start)[:-len(".window")] + ".floor"


def load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
        return record if isinstance(record, dict) else None
    except (OSError, ValueError):
        return None


def save(path, record):
    gt_expiry_guard.private_dirs()
    temporary = "%s.%d.tmp" % (path, os.getpid())
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600), "w", newline="\n") as handle:
        json.dump(record, handle)
    os.replace(temporary, path)


def read_list(worklist):
    """(names of the open items, time of last change); ([], 0) unless it is a readable regular file."""
    try:
        # one non-blocking open, then fstat: a FIFO swapped in cannot hang the hook
        fd = os.open(worklist, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                return [], 0
            text = handle.read(1 << 20).decode("utf-8", "replace")
        return OPEN.findall(text), info.st_mtime
    except (OSError, TypeError):
        return [], 0


def decide(payload, record, now=None):
    """(reason to refuse the stop or None, the record to keep)."""
    if not record:
        return None, record
    now = time.time() if now is None else now
    left, changed = read_list(record.get("worklist"))
    if record.get("expired") or now - max(record.get("started", 0), changed) > MAX_IDLE:
        return None, dict(record, expired=True)     # only "start" turns it on again
    tasks = payload.get("background_tasks")
    if not isinstance(tasks, list):                     # cannot tell: never block
        return None, record
    # a stop that is not a re-entry begins a new turn; only that resets the refusals
    blocks = record.get("blocks", 0) if payload.get("stop_hook_active") else 0
    record = dict(record, blocks=blocks)
    said = str(payload.get("last_assistant_message") or "").strip().splitlines()
    if (said and said[-1].startswith("Waiting on you:")) or blocks >= MAX_BLOCKS:
        return None, record
    wanted = {" ".join((MARK + " " + name).lower().split()) for name in left}
    # one per item: two agents on one item are one builder, and another build's items do not count
    running = len(wanted & {" ".join(str(t.get("description") or "").lower().split()) for t in tasks
                            if isinstance(t, dict) and t.get("type") in AGENTS and t.get("status") == "running"})
    floor = record.get("floor") if isinstance(record.get("floor"), int) else FLOOR
    want = min(floor, len(wanted))
    if running >= want:
        return None, record
    reason = ("Parallel floor: %d builder(s) running, at least %d wanted. Start %d more on open items "
              "in %s that depend on nothing unfinished, all in one message, each described exactly 'build: <item name>', and tick each item when it is "
              "done. If only the owner can unblock the rest, end with 'Waiting on you: <what>'."
              % (running, want, want - running, record.get("worklist")))
    return reason, dict(record, blocks=blocks + 1)


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if args[:1] == ["hook"]:
        try:
            payload = json.load(sys.stdin)
            pid, start, _ = gt_expiry_guard.claude_ancestor()
            if pid and start:
                path = state_path(pid, start)
                record = load(path)
                reason, kept = decide(payload, record)
                if kept != record:
                    save(path, kept)
                if reason:
                    print(json.dumps({"decision": "block", "reason": reason}))
        except Exception as error:                      # a broken floor must never wedge a session
            print("gt_parallel_floor: %s" % error, file=sys.stderr)
        return 0
    floor = FLOOR
    if len(args) == 4 and args[0] == "start" and args[2] == "--floor" and args[3].isdigit():
        floor, args = int(args[3]), args[:2]
    if not ((len(args) == 2 and args[0] == "start" and 1 <= floor <= 16) or args in (["off"], ["status"])):
        print(__doc__, file=sys.stderr)
        return 2
    pid, start, _ = gt_expiry_guard.claude_ancestor()
    if not pid or not start:
        print("gt_parallel_floor: no Claude Code process found", file=sys.stderr)
        return 2
    path = state_path(pid, start)
    if args[0] == "start":
        worklist = os.path.abspath(args[1])
        if not os.path.isfile(worklist):
            print("gt_parallel_floor: no such work list: %s" % worklist, file=sys.stderr)
            return 2
        save(path, {"worklist": worklist, "floor": floor, "blocks": 0, "started": time.time()})
    elif args[0] == "off" and os.path.exists(path):
        os.remove(path)
    record = load(path)
    print("Parallel floor %d on %s: %d open." % (record["floor"], record["worklist"], len(read_list(record["worklist"])[0]))
          if record and not record.get("expired") else "Parallel floor is off.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
