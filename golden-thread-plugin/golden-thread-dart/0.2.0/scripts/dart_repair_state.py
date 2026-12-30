import copy
import fcntl
import json
import os
import tempfile
import time


class RecordError(Exception):
    pass


STATES = ("parked", "owner-action", "released", "done")
ATTEMPT_STATES = ("issued", "started", "ended", "abandoned")
REASONS = {
    "no-exposure": "No exposed issue was found.",
    "base-lacks-fix": "The base branch lacks the required fix.",
    "landed-fix-unusable": "The landed fix is unusable.",
    "no-approved-fix": "No approved fix is available.",
    "attempts-exhausted": "Repair attempts have been exhausted.",
    "cap-reached": "The repair cap has been reached.",
}


def _validate_row(row):
    if not isinstance(row, str) or not row or any(
        not ("A" <= char <= "Z" or "a" <= char <= "z" or
             "0" <= char <= "9" or char in "_-")
        for char in row
    ):
        raise RecordError("bad row id")


def record_path(root, row):
    _validate_row(row)
    return os.path.join(root, row + ".json")


def new_record(row):
    _validate_row(row)
    return {
        "row": row,
        "version": 0,
        "generation": 1,
        "scope": "unknown",
        "waiters": [],
        "attempts": [],
        "fix": None,
        "proof": {"jobs": []},
        "history": [],
    }


def load(root, row):
    path = record_path(root, row)
    try:
        with open(path, "r") as stream:
            value = json.load(stream)
    except FileNotFoundError:
        return new_record(row)
    except Exception as exc:
        raise RecordError("invalid record") from exc
    if not isinstance(value, dict) or value.get("row") != row:
        raise RecordError("invalid record")
    return value


def update(root, row, change):
    path = record_path(root, row)
    os.makedirs(root, exist_ok=True)
    lock_path = os.path.join(root, "repair.lock")
    lock = open(lock_path, "a+")
    acquired = False
    temporary = None
    try:
        deadline = time.monotonic() + 10
        while True:
            if time.monotonic() >= deadline:
                raise RecordError("lock busy")
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                time.sleep(0.05)

        old = load(root, row)
        current = copy.deepcopy(old)
        change(current)
        current["version"] = old["version"] + 1

        fd, temporary = tempfile.mkstemp(dir=root)
        with os.fdopen(fd, "w") as stream:
            json.dump(current, stream, sort_keys=True, indent=1)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
        return current
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass
        if acquired:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()


def add_event(record, event_id, kind, at=None, **fields):
    for event in record["history"]:
        if event.get("id") == event_id:
            return False
    entry = {
        "id": event_id,
        "kind": kind,
        "at": at or time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    entry.update(fields)
    record["history"].append(entry)
    return True


def add_waiter(record, item, reason, at=None):
    for waiter in record["waiters"]:
        if waiter.get("item") == item and waiter.get("state") != "done":
            return False
    record["waiters"].append({
        "item": item,
        "state": "parked",
        "reason": reason,
        "since": at or time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    return True


def _open_waiter(record, item):
    for waiter in reversed(record["waiters"]):
        if waiter.get("item") == item and waiter.get("state") != "done":
            return waiter
    return None


def set_waiter(record, item, state):
    if state not in STATES:
        raise ValueError("bad waiter state")
    waiter = _open_waiter(record, item)
    if waiter is None:
        raise RecordError("no open waiter")
    waiter["state"] = state


def rollover(record):
    record["generation"] += 1
    record["fix"] = None
    record["proof"] = {"jobs": []}
    for waiter in record["waiters"]:
        if waiter.get("state") == "released":
            waiter["state"] = "parked"
    for attempt in record["attempts"]:
        if attempt.get("state") in ("issued", "started"):
            attempt["state"] = "abandoned"
    add_event(
        record,
        "rollover-g%d" % record["generation"],
        "rollover",
    )


def attempt_id(row, generation, item, n):
    _validate_row(row)
    return "%s-g%d-%s-a%d" % (row, generation, item, n)


def _is_current(attempt, row, generation, item):
    if "item" in attempt and attempt["item"] != item:
        return False
    identifier = attempt.get("id")
    if not isinstance(identifier, str):
        return False
    prefix = "%s-g%d-%s-a" % (row, generation, item)
    if not identifier.startswith(prefix):
        return False
    rest = identifier[len(prefix):]
    return rest.isdigit() and rest.isascii()


def next_attempt(record, item, now, stale_s=1800, max_attempts=3):
    row = record["row"]
    generation = record["generation"]
    current = [
        attempt for attempt in record["attempts"]
        if _is_current(attempt, row, generation, item)
    ]

    if not current:
        identifier = attempt_id(row, generation, item, 1)
        record["attempts"].append({
            "id": identifier,
            "item": item,
            "n": 1,
            "state": "issued",
            "time": now,
            "heartbeat": now,
        })
        return "issue", identifier

    newest = current[-1]
    if newest["state"] == "ended":
        return "done", None

    if newest["state"] in ("issued", "started"):
        if now - newest["heartbeat"] < stale_s:
            return "wait", newest["id"]
        newest["state"] = "abandoned"

    n = newest["n"]
    if n >= max_attempts:
        waiter = _open_waiter(record, item)
        if waiter is not None:
            waiter["state"] = "owner-action"
            waiter["reason"] = "attempts-exhausted"
        return "owner-action", None

    identifier = attempt_id(row, generation, item, n + 1)
    record["attempts"].append({
        "id": identifier,
        "item": item,
        "n": n + 1,
        "state": "issued",
        "time": now,
        "heartbeat": now,
    })
    return "issue", identifier


def touch_attempt(record, attempt, state, now):
    if state not in ATTEMPT_STATES:
        raise ValueError("bad attempt state")
    for entry in record["attempts"]:
        if entry.get("id") == attempt:
            entry["state"] = state
            entry["heartbeat"] = now
            return True
    return False
