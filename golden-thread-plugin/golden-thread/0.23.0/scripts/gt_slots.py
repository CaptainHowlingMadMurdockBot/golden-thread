#!/usr/bin/env python3
"""Machine-wide, process-owned worker slots (ADR-7)."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import uuid

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import gt_ipc
import gt_settings


def _directory(home):
    root = Path(os.path.expanduser("~") if home is None else home).expanduser()
    if not root.is_absolute():
        root = Path(__file__).resolve().parents[1] / root
    return root / ".claude" / "golden-thread"


@contextmanager
def _locked(home):
    directory = _directory(home)
    directory.mkdir(parents=True, exist_ok=True)
    lock_path = directory / "slots.lock"
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "r+b", buffering=0) as lock:
        if os.name == "nt":
            import errno
            import msvcrt

            while True:
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    time.sleep(0.05)
            try:
                yield directory / "slots.json"
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield directory / "slots.json"
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _read(path):
    try:
        with path.open("r", encoding="utf-8") as stream:
            state = json.load(stream)
        leases = state.get("leases", []) if isinstance(state, dict) else []
        if not isinstance(leases, list):
            return []
        return [
            lease for lease in leases
            if isinstance(lease, dict)
            and all(key in lease for key in
                    ("id", "pid", "host", "start", "kind", "n", "at"))
            and isinstance(lease["id"], str)
            and isinstance(lease["host"], str)
            and type(lease["pid"]) is int
            and lease["kind"] in ("cpu", "io")
            and type(lease["n"]) is int
            and lease["n"] >= 1
        ]
    except (OSError, ValueError, UnicodeError, RecursionError):
        return []


def _write(path, leases):
    fd, name = tempfile.mkstemp(prefix=".slots-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            os.chmod(name, 0o600)
            json.dump({"leases": leases}, stream, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, str(path))
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


def _live(leases, host):
    kept = []
    for lease in leases:
        if lease["host"] != host:
            kept.append(lease)
            continue
        info = gt_ipc.process_info(lease["pid"])
        if info is not None and info["start"] == lease["start"]:
            kept.append(lease)
    return kept


def _held(leases, host, kind):
    return sum(lease["n"] for lease in leases
               if lease["host"] == host and lease["kind"] == kind)


def acquire(n, kind, pid=None, home=None):
    """Reserve workers; a valid request always receives at least one slot."""
    if type(n) is not int or n < 1:
        raise ValueError("n must be an integer of at least 1")
    if kind not in ("cpu", "io"):
        raise ValueError("kind must be 'cpu' or 'io'")
    if pid is None:
        pid = os.getpid()
    try:
        pid = int(pid)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("pid must be a positive integer") from None
    if pid <= 0:
        raise ValueError("pid must be a positive integer")
    # A lease is owned by a live process; one whose start cannot be read could never be
    # checked or kept, so it is refused rather than granted untracked.
    info = gt_ipc.process_info(pid)
    if info is None or not info.get("start"):
        raise ValueError("pid %d is not a live process this machine can read" % pid)

    with _locked(home) as path:
        host = socket.gethostname()
        leases = _live(_read(path), host)
        maximum = int(gt_settings.machine_profile()[kind + "_max"])
        free = maximum - _held(leases, host, kind)
        try:
            load = os.getloadavg()[0]
        except (AttributeError, OSError, NotImplementedError):
            load = 0
        over = max(0, int(load - (os.cpu_count() or 1)))
        granted = max(1, min(n, free - over))
        lease = {
            "id": uuid.uuid4().hex,
            "pid": pid,
            "host": host,
            "start": info["start"],
            "kind": kind,
            "n": granted,
            "at": time.time(),
        }
        leases.append(lease)
        _write(path, leases)
        return {"id": lease["id"], "granted": granted, "kind": kind}


def release(lease_id, home=None):
    """Remove a live lease by ID; return whether it was present."""
    with _locked(home) as path:
        original = _read(path)
        leases = _live(original, socket.gethostname())
        remaining = [lease for lease in leases if lease["id"] != lease_id]
        found = len(remaining) != len(leases)
        if remaining != original:
            _write(path, remaining)
        return found


def status(home=None):
    """Return pool limits, local live usage, and all retained leases."""
    with _locked(home) as path:
        host = socket.gethostname()
        original = _read(path)
        leases = _live(original, host)
        profile = gt_settings.machine_profile()
        result = {
            kind: {
                "max": int(profile[kind + "_max"]),
                "held": _held(leases, host, kind),
            }
            for kind in ("cpu", "io")
        }
        result["leases"] = leases
        if leases != original:
            _write(path, leases)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    reserve = commands.add_parser("acquire")
    reserve.add_argument("n", type=int)
    pool = reserve.add_mutually_exclusive_group(required=True)
    pool.add_argument("--cpu", dest="kind", action="store_const", const="cpu")
    pool.add_argument("--io", dest="kind", action="store_const", const="io")
    reserve.add_argument("--pid", type=int, default=os.getppid())
    relinquish = commands.add_parser("release")
    relinquish.add_argument("id")
    inspect = commands.add_parser("status")
    inspect.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "acquire":
        try:
            lease = acquire(args.n, args.kind, pid=args.pid)
        except ValueError as exc:
            parser.error(str(exc))
        print("{} {}".format(lease["id"], lease["granted"]))
    elif args.command == "release":
        release(args.id)
    else:
        snapshot = status()
        if args.json:
            print(json.dumps(snapshot, sort_keys=True))
        else:
            for kind in ("cpu", "io"):
                print("{}: {} / {}".format(
                    kind, snapshot[kind]["held"], snapshot[kind]["max"]))
            for lease in snapshot["leases"]:
                print("{} {} {} pid={} host={}".format(
                    lease["id"], lease["kind"], lease["n"],
                    lease["pid"], lease["host"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
