#!/usr/bin/env python3
"""Record and report tests that failed and then passed on the same commit."""

import argparse
import contextlib
import datetime
import json
import math
import os
import sys
import tempfile
import time


_REQUIRED_FIELDS = {"test", "commit", "first", "last", "count", "expires"}


def _timestamp(value):
    """Return *value* as a finite Unix timestamp."""
    if isinstance(value, datetime.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=datetime.timezone.utc)
        value = value.timestamp()
    elif isinstance(value, datetime.date):
        value = datetime.datetime(
            value.year,
            value.month,
            value.day,
            tzinfo=datetime.timezone.utc,
        ).timestamp()

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("now must be a number, date, or datetime")

    result = float(value)
    if not math.isfinite(result):
        raise ValueError("now must be finite")
    return result


def _validate_days(days):
    if isinstance(days, bool) or not isinstance(days, (int, float)):
        raise TypeError("days must be a number")
    days = float(days)
    if not math.isfinite(days) or days < 0:
        raise ValueError("days must be a finite non-negative number")
    return days


def _validate_rows(value):
    if not isinstance(value, list):
        raise ValueError("flaky store must contain a JSON list")

    rows = []
    for index, row in enumerate(value):
        if not isinstance(row, dict) or not _REQUIRED_FIELDS.issubset(row):
            raise ValueError("invalid record at index {}".format(index))
        if not isinstance(row["test"], str) or not isinstance(row["commit"], str):
            raise ValueError("invalid test or commit at index {}".format(index))
        if (
            isinstance(row["count"], bool)
            or not isinstance(row["count"], int)
            or row["count"] < 1
        ):
            raise ValueError("invalid count at index {}".format(index))

        for field in ("first", "last", "expires"):
            value = row[field]
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
            ):
                raise ValueError(
                    "invalid {} at index {}".format(field, index)
                )
        rows.append(dict(row))
    return rows


def _load(store):
    try:
        with open(store, "r", encoding="utf-8") as stream:
            value = json.load(stream)
    except FileNotFoundError:
        return []
    return _validate_rows(value)


@contextlib.contextmanager
def _store_lock(store, timeout=30.0):
    lock_path = store + ".lock"
    deadline = time.monotonic() + timeout
    descriptor = None

    while descriptor is None:
        try:
            descriptor = os.open(
                lock_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    "timed out waiting for lock {}".format(lock_path)
                )
            time.sleep(0.05)

    try:
        os.write(descriptor, str(os.getpid()).encode("ascii"))
        os.close(descriptor)
        descriptor = None
        yield
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            os.unlink(lock_path)
        except FileNotFoundError:
            pass


def _atomic_write(store, rows):
    directory = os.path.dirname(os.path.abspath(store))
    descriptor, temporary = tempfile.mkstemp(
        prefix=".{}.".format(os.path.basename(store)),
        suffix=".tmp",
        dir=directory,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(
                rows,
                stream,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, store)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def note(store, test, commit, now, days=14):
    """Add or refresh a flaky-test record and return the resulting record."""
    store = os.fspath(store)
    if not isinstance(test, str) or not test:
        raise ValueError("test must be a non-empty string")
    if not isinstance(commit, str) or not commit:
        raise ValueError("commit must be a non-empty string")

    current = _timestamp(now)
    lifetime = _validate_days(days)
    expires = current + lifetime * 24 * 60 * 60

    directory = os.path.dirname(os.path.abspath(store))
    os.makedirs(directory, exist_ok=True)

    with _store_lock(store):
        rows = _load(store)
        result = None
        for row in rows:
            if row["test"] == test and row["commit"] == commit:
                row["last"] = current
                row["count"] += 1
                row["expires"] = expires
                result = row
                break

        if result is None:
            result = {
                "test": test,
                "commit": commit,
                "first": current,
                "last": current,
                "count": 1,
                "expires": expires,
            }
            rows.append(result)

        _atomic_write(store, rows)
        return dict(result)


def active(store, now):
    """Return unexpired records sorted by test and then commit."""
    current = _timestamp(now)
    rows = _load(os.fspath(store))
    result = [row for row in rows if float(row["expires"]) > current]
    result.sort(key=lambda row: (row["test"], row["commit"]))
    return result


def _parser():
    parser = argparse.ArgumentParser(
        description="Record and report flaky tests without changing gate results."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    note_parser = commands.add_parser("note", help="add or refresh a record")
    note_parser.add_argument("--store", required=True)
    note_parser.add_argument("--test", required=True)
    note_parser.add_argument("--commit", required=True)
    note_parser.add_argument("--days", type=int, default=14)

    list_parser = commands.add_parser("list", help="list active records")
    list_parser.add_argument("--store", required=True)

    return parser


def main(argv=None):
    parser = _parser()
    arguments = parser.parse_args(argv)

    try:
        current = time.time()
        if arguments.command == "note":
            note(
                arguments.store,
                arguments.test,
                arguments.commit,
                current,
                arguments.days,
            )
        else:
            for row in active(arguments.store, current):
                print(
                    json.dumps(
                        row,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
    except (OSError, TypeError, ValueError) as error:
        print("{}: {}".format(parser.prog, error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
