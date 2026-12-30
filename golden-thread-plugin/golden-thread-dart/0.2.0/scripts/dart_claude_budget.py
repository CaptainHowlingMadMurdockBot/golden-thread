"""Claude turn budget projection and durable debit ledger."""

import contextlib
import fcntl
import json
import math
import os


DEBIT = {"seven_day": 1.0, "five_hour": 5.0}
SPAN = {"seven_day": 7 * 86400, "five_hour": 5 * 3600}
MAX_AGE = 1800
SEND_S = 900

LOCK = "~/.claude/golden-thread/farm/claude-turn.lock"
LEDGER = "~/.claude/golden-thread/farm/claude-turn.jsonl"


def _finite_number(value):
    """Return whether value is a finite int or float, excluding booleans."""
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def _path(path):
    """Resolve a path, expanding the current user's home at call time."""
    return os.path.expanduser(os.fspath(path))


def projected(usage, debits, reserve, now):
    """Return a projected usage reading when a Claude turn can be admitted."""
    if not _finite_number(now):
        return None, "now is not a finite number"

    if not _finite_number(reserve) or not 0 <= reserve <= 100:
        return None, "reserve is not a finite number in 0..100"

    if not isinstance(usage, dict):
        return None, "usage is not a dict"

    timestamp = usage.get("ts")
    if not _finite_number(timestamp):
        return None, "usage timestamp is missing or not finite"
    if timestamp < now - MAX_AGE:
        return None, "usage reading is too old"
    if timestamp > now:
        return None, "usage reading is later than now"

    for window in DEBIT:
        figure = usage.get(window)
        if not _finite_number(figure) or not 0 <= figure <= 100:
            return None, "{} figure is missing or invalid".format(window)

        reset = usage.get(window + "_resets")
        if not _finite_number(reset):
            return None, "{} reset is missing or not finite".format(window)
        if reset <= now:
            return None, "{} reset is not later than now".format(window)

    if debits is None:
        return None, "debit ledger is unavailable"

    debit_rows = []
    try:
        for row in debits:
            if not isinstance(row, dict):
                return None, "debit ledger contains an invalid row"
            debit_ts = row.get("ts")
            job = row.get("job")
            if not _finite_number(debit_ts) or not isinstance(job, str):
                return None, "debit ledger contains an invalid row"
            debit_rows.append(row)
    except (TypeError, ValueError, OverflowError):
        return None, "debit ledger contains an invalid row"

    reading = dict(usage)
    limit = 100 - reserve

    for window, candidate_debit in DEBIT.items():
        figure = usage[window]
        for row in debit_rows:
            if now < row["ts"] + SEND_S + SPAN[window]:
                figure += candidate_debit
        figure += candidate_debit

        if figure >= limit:
            return None, "{} projected usage reaches the reserve".format(window)
        reading[window] = figure

    return reading, None


def debits(path):
    """Read and validate debit rows from a JSON-lines ledger."""
    filename = _path(path)

    try:
        with open(filename, "r", encoding="utf-8") as ledger:
            rows = []
            for line in ledger:
                row = json.loads(line)
                if not isinstance(row, dict):
                    return None
                timestamp = row.get("ts")
                job = row.get("job")
                if not _finite_number(timestamp) or not isinstance(job, str):
                    return None
                rows.append({"ts": timestamp, "job": job})
            return rows
    except FileNotFoundError:
        return []
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        return None


def book(path, job_id, now):
    """Durably append one debit to the ledger."""
    filename = _path(path)
    folder = os.path.dirname(filename) or "."
    os.makedirs(folder, exist_ok=True)

    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_EXCL
    created = False
    try:
        descriptor = os.open(filename, flags, 0o600)
        created = True
    except FileExistsError:
        descriptor = os.open(filename, os.O_WRONLY | os.O_APPEND)

    try:
        with os.fdopen(descriptor, "a", encoding="utf-8") as ledger:
            json.dump(
                {"ts": now, "job": job_id},
                ledger,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            ledger.write("\n")
            ledger.flush()
            os.fsync(ledger.fileno())
    except BaseException:
        if created:
            try:
                directory_descriptor = os.open(folder, os.O_RDONLY)
                try:
                    os.fsync(directory_descriptor)
                finally:
                    os.close(directory_descriptor)
            except OSError:
                pass
        raise

    if created:
        directory_descriptor = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)


@contextlib.contextmanager
def held(path):
    """Hold an exclusive advisory lock for the duration of the context."""
    filename = _path(path)
    folder = os.path.dirname(filename) or "."
    os.makedirs(folder, exist_ok=True)

    lock_file = open(filename, "a+")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    finally:
        lock_file.close()
