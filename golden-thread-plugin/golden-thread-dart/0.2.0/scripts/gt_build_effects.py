#!/usr/bin/env python3
"""Run a side-effect step at most once, safely and unattended.

run_once(store, key, lookup, act) -> (state, result)

One OS lock on FILE.lock is held without a break across the journal read,
lookup, intent record and act. The kernel drops it when the process dies, so
a killed run never leaves a stale lock behind.
  * store records done            -> return it; nothing is called.
  * otherwise call lookup(key):
      done    -> record done, return ("done", result).
      unknown -> record parked, return ("parked", None) without acting.
                 The park is marked permanent if an intent was on record.
      absent  -> if parked, stay parked and do not act.
                 Otherwise record intent, call act(), record done.
                 If act raises, record a permanent park.
A park is cleared only by lookup reporting "done".

Threads of one process calling with the same store and key share that one
held lock and may be inside lookup together; other keys and other processes
wait outside. Sharers take turns for everything after lookup, and a sharer
whose "absent" was followed by any journal write from another sharer does
not act: it returns what the journal now says.

The store is one JSON file, replaced atomically. An unreadable or
wrong-shaped store raises and is never overwritten.

CLI:  gt_build_effects.py list --store FILE
Standard library only.
"""

import argparse
import json
import os
import sys
import tempfile
import threading
import time
from contextlib import contextmanager

try:
    import fcntl  # type: ignore
except ImportError:  # pragma: no cover
    fcntl = None
try:
    import msvcrt  # type: ignore
except ImportError:  # pragma: no cover
    msvcrt = None

STATES = ("intent", "done", "parked")
_GROUPS = {}
_GROUPS_GUARD = threading.Lock()


class StoreError(Exception):
    """The store exists but cannot be read or has the wrong shape."""


def _default_store():
    return os.path.join(os.path.expanduser("~"), ".golden-thread", "effects.json")


class _Group(object):
    """In-process state for one store: who holds the OS lock, and for which key."""

    def __init__(self):
        self.cond = threading.Condition()
        self.turn = threading.Lock()
        self.key = None
        self.members = 0
        self.fd = None
        self.writes = 0


def _group(path):
    with _GROUPS_GUARD:
        group = _GROUPS.get(path)
        if group is None:
            group = _Group()
            _GROUPS[path] = group
        return group


def _acquire(lock_path):
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        elif msvcrt is not None:  # pragma: no cover
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _release(fd):
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
        elif msvcrt is not None:  # pragma: no cover
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)


@contextmanager
def _locked(store, key):
    path = os.path.abspath(store)
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    group = _group(path)
    with group.cond:
        while group.members and group.key != key:
            group.cond.wait()
        if not group.members:
            group.fd = _acquire(path + ".lock")
            group.key = key
        group.members += 1
    try:
        yield group
    finally:
        with group.cond:
            group.members -= 1
            if not group.members:
                fd = group.fd
                group.fd = None
                group.key = None
                try:
                    _release(fd)
                finally:
                    group.cond.notify_all()


def _read(store):
    try:
        with open(store, "r", encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        return {"version": 1, "keys": {}}
    except OSError as error:
        raise StoreError("cannot read store %s: %s" % (store, error))
    try:
        data = json.loads(text)
    except ValueError as error:
        raise StoreError("store %s is not valid JSON: %s" % (store, error))
    if not isinstance(data, dict) or not isinstance(data.get("keys"), dict):
        raise StoreError("store %s has the wrong shape" % store)
    for key, record in data["keys"].items():
        if not isinstance(record, dict) or record.get("state") not in STATES:
            raise StoreError("store %s has a bad record for %r" % (store, key))
    return data


def _write(store, data):
    path = os.path.abspath(store)
    directory = os.path.dirname(path) or "."
    payload = json.dumps(data, indent=2, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".effects-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def _record(store, data, key, state, result=None, permanent=False, error=None):
    entry = {
        "state": state,
        "result": result,
        "permanent": bool(permanent),
        "updated": time.time(),
    }
    if error is not None:
        entry["error"] = error
    data["keys"][key] = entry
    _write(store, data)


def run_once(store, key, lookup, act):
    store = str(store)
    key = str(key)
    with _locked(store, key) as group:

        def put(data, state, result=None, permanent=False, error=None):
            group.writes += 1
            _record(store, data, key, state, result, permanent=permanent, error=error)

        with group.turn:
            data = _read(store)
            seen = group.writes
            current = data["keys"].get(key)
            if current is not None and current["state"] == "done":
                return ("done", current.get("result"))

        outcome = lookup(key)
        if not isinstance(outcome, (tuple, list)) or len(outcome) != 2:
            raise ValueError("lookup must return (state, result), got %r" % (outcome,))
        status, result = outcome
        if status not in ("done", "unknown", "absent"):
            raise ValueError("lookup returned unknown state %r" % (status,))

        with group.turn:
            if group.writes != seen:
                # A thread sharing this lock wrote the journal after our read,
                # so our lookup answer may predate its action.
                data = _read(store)
                current = data["keys"].get(key)
                if current is not None and current["state"] == "done":
                    return ("done", current.get("result"))
                if status == "absent" and current is not None:
                    if current["state"] == "intent":
                        put(
                            data, "parked", None, permanent=True,
                            error="an attempt sharing this lock did not finish",
                        )
                    return ("parked", None)

            was_intent = current is not None and current["state"] == "intent"
            was_parked = current is not None and current["state"] == "parked"

            if status == "done":
                put(data, "done", result)
                return ("done", result)

            if status == "unknown":
                permanent = bool(
                    was_intent or (was_parked and current.get("permanent"))
                )
                put(data, "parked", None, permanent=permanent)
                return ("parked", None)

            if was_parked:
                return ("parked", None)

            put(data, "intent")
            try:
                value = act()
            except Exception as error:
                put(
                    data, "parked", None, permanent=True,
                    error="%s: %s" % (type(error).__name__, error),
                )
                return ("parked", None)
            except BaseException as error:
                put(
                    data, "parked", None, permanent=True,
                    error="%s: %s" % (type(error).__name__, error),
                )
                raise
            put(data, "done", value)
            return ("done", value)


def _cmd_list(args):
    data = _read(args.store)
    for key in sorted(data["keys"]):
        row = {"key": key}
        row.update(data["keys"][key])
        sys.stdout.write(json.dumps(row, sort_keys=True) + "\n")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Once-only side-effect journal.")
    sub = parser.add_subparsers(dest="command")
    listing = sub.add_parser("list", help="print one JSON row per key")
    listing.add_argument("--store", default=_default_store())
    listing.set_defaults(func=_cmd_list)
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help(sys.stderr)
        return 2
    try:
        return args.func(args)
    except StoreError as error:
        sys.stderr.write("error: %s\n" % error)
        return 1


if __name__ == "__main__":
    sys.exit(main())
