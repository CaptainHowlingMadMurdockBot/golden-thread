"""DART repair observe: mode decisions and plain-text reporting."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import json

import dart_repair_scope as SC
import dart_repair_state as S


MODES = ("off", "observe", "on")

_ROW_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
)


def mode_of(value):
    if isinstance(value, str) and value in MODES:
        return value
    return "off"


def observe_dir(root):
    return os.path.join(root, "observe")


def would_do(mode, scope):
    selected = mode_of(mode)
    active = selected == "on" and bool(SC.treat_as_system(scope))
    return {
        "mode": selected,
        "scope": scope,
        "park": active,
        "suppress": active,
    }


def _check_row(row):
    if (
        not isinstance(row, str)
        or not row
        or any(char not in _ROW_CHARS for char in row)
    ):
        raise S.RecordError("bad row id")


def _append_line(path, data):
    """Append data to path; never leave a partial line behind.

    On failure the file is cut back to its earlier size (best effort). If a
    fragment is still there from an earlier crash, a newline is written first
    so the new line starts on its own line.
    """
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.fchmod(fd, 0o600)
        size = os.fstat(fd).st_size
        if size > 0 and os.pread(fd, 1, size - 1) != b"\n":
            data = b"\n" + data
        try:
            offset = 0
            while offset < len(data):
                written = os.write(fd, data[offset:])
                if written <= 0 or written > len(data) - offset:
                    raise OSError("short write")
                offset += written
        except BaseException:
            try:
                os.ftruncate(fd, size)
            except OSError:
                pass
            raise
    finally:
        os.close(fd)


def observe_failure(root, row, failure, seen, now_str, stage_named=None):
    _check_row(row)
    scope = SC.classify(failure, seen, stage_named)
    signature = failure.get("signature")
    if signature is None:
        signature = ""

    entry = {
        "at": now_str,
        "row": row,
        "item": failure.get("item"),
        "scope": scope,
        "would_park": bool(SC.treat_as_system(scope)),
        "signature": str(signature)[:200],
    }

    try:
        directory = observe_dir(root)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, row + ".jsonl")
        data = (json.dumps(entry, sort_keys=True) + "\n").encode("utf-8")
        _append_line(path, data)
    except Exception as exc:
        entry["error"] = str(exc)

    return entry


def read_observed(root, row):
    path = os.path.join(observe_dir(root), str(row) + ".jsonl")
    try:
        with open(path, "rb") as stream:
            raw_lines = stream.read().splitlines()
    except OSError:
        return []

    entries = []
    for raw_line in raw_lines:
        try:
            value = json.loads(raw_line.decode("utf-8"))
        except (UnicodeError, ValueError):
            continue
        if isinstance(value, dict):
            entries.append(value)
    return entries


def _waiter_lines(record):
    waiters = record.get("waiters") if isinstance(record, dict) else None
    if isinstance(waiters, dict):
        values = []
        for item, value in waiters.items():
            if isinstance(value, dict):
                waiter = dict(value)
                waiter.setdefault("item", item)
            else:
                waiter = {"item": item, "state": value}
            values.append(waiter)
        waiters = values

    if not isinstance(waiters, (list, tuple)):
        return []

    lines = []
    for waiter in waiters:
        if not isinstance(waiter, dict):
            waiter = {"item": waiter}
        lines.append(
            "  waiter %s: %s, %s"
            % (
                waiter.get("item", ""),
                waiter.get("state", ""),
                waiter.get("reason", ""),
            )
        )
    return lines


def _landed_sha(value):
    if isinstance(value, dict):
        if value.get("landed_sha"):
            return value["landed_sha"]
        for child in value.values():
            found = _landed_sha(child)
            if found:
                return found
    elif isinstance(value, (list, tuple)):
        for child in value:
            found = _landed_sha(child)
            if found:
                return found
    return None


def report(root, rows, mode):
    rows = list(rows or [])
    if not rows:
        return "no rows"

    selected = mode_of(mode)
    lines = []
    for row in rows:
        lines.append("row: %s  mode: %s" % (row, selected))
        record = None
        try:
            record = S.load(root, row)
            lines.extend(_waiter_lines(record))
        except S.RecordError:
            lines.append("  record unreadable")

        observed = read_observed(root, row)
        would_park = sum(
            1 for entry in observed if entry.get("would_park")
        )
        lines.append(
            "  observed: %d failures, %d would park"
            % (len(observed), would_park)
        )

        landed_sha = _landed_sha(record)
        if landed_sha:
            lines.append("  fix: %s" % landed_sha)
        else:
            lines.append("  fix: none")

    return "\n".join(lines)
