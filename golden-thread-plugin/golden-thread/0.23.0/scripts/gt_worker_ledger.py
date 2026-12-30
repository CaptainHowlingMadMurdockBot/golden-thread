"""Worker ledger: one JSON file per worker (design-workers 5.4).

Each worker has one row, stored whole in
``<home>/.claude/golden-thread/state/workers/<id>.json``.

Rules kept here:

* the folder is mode 700 and each file is mode 600;
* a row is written whole to a temporary file and renamed into place;
* a link in place of the folder or of a file is refused, never followed;
* an id is ``w_`` plus 12 hex characters, anything else is refused;
* only the fields in ``FIELDS`` can be stored, a string over 1,000
  characters or one with a line break is refused, so a brief or an answer
  cannot be stored, and no field says "working";
* ``rows`` skips a file it cannot read and counts it;
* ``prune`` removes only rows that ended more than 7 days ago.

Standard library only.
"""
import datetime
import json
import math
import os
import re
import secrets
import stat
import tempfile
import time

FIELDS = frozenset((
    "id", "kind", "class", "host", "model", "effort", "asked_by", "name",
    "session_id", "platform_id", "pid", "pid_start", "brief_path",
    "report_path", "record_path", "started", "ended", "exit", "limits",
))
CLASSES = ("helper", "walled", "runner", "drone")
MAX_STRING = 1000
MAX_FILE_BYTES = 1024 * 1024
MAX_DEPTH = 4
DAY_SECONDS = 86400

_ID_RE = re.compile(r"w_[0-9a-f]{12}")
_LINE_BREAKS = frozenset("\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")
_UTC = datetime.timezone.utc


class LedgerError(ValueError):
    """The ledger refused the request."""


# ids and paths ---------------------------------------------------------


def _check_id(wid):
    if not isinstance(wid, str) or not _ID_RE.fullmatch(wid):
        raise LedgerError("bad worker id: %r" % (wid,))
    return wid


def _folder_path(home):
    try:
        home = os.fspath(home)
    except TypeError:
        raise LedgerError("bad home: %r" % (home,))
    if not isinstance(home, str) or not home:
        raise LedgerError("bad home: %r" % (home,))
    return os.path.join(home, ".claude", "golden-thread", "state", "workers")


def _folder(home, make=False):
    """Return the workers folder, or None if it is absent and make is false.

    A link, or anything else that is not a real folder, is refused.
    """
    path = _folder_path(home)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        if not make:
            return None
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
        info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        raise LedgerError("the workers folder is a link: %s" % path)
    if not stat.S_ISDIR(info.st_mode):
        raise LedgerError("the workers folder is not a folder: %s" % path)
    if make and os.name == "posix" and stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(path, 0o700)
    return path


# times -----------------------------------------------------------------


def _to_epoch(value):
    """Seconds since the epoch from a number, a datetime, or an ISO string."""
    if value is None:
        return time.time()
    if isinstance(value, bool):
        raise LedgerError("bad time: %r" % (value,))
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            raise LedgerError("bad time: %r" % (value,))
        return number
    if isinstance(value, datetime.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=_UTC)
        return value.timestamp()
    if isinstance(value, str):
        text = value.strip()
        if text[-1:] in ("Z", "z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.datetime.fromisoformat(text)
        except ValueError:
            raise LedgerError("bad time: %r" % (value,))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=_UTC)
        return parsed.timestamp()
    raise LedgerError("bad time: %r" % (value,))


def _stamp(value=None):
    """A UTC time as text: 2026-01-31T12:00:00Z."""
    epoch = _to_epoch(value)
    try:
        moment = datetime.datetime.fromtimestamp(int(epoch), _UTC)
    except (OverflowError, OSError, ValueError):
        raise LedgerError("bad time: %r" % (value,))
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


# fields ----------------------------------------------------------------


def _check_string(key, value):
    if len(value) > MAX_STRING:
        raise LedgerError("field %s: string over %d characters" % (key, MAX_STRING))
    if any(ch in _LINE_BREAKS for ch in value):
        raise LedgerError("field %s: string with a line break" % key)


def _check_value(key, value, depth=0):
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise LedgerError("field %s: bad number" % key)
        return
    if isinstance(value, str):
        _check_string(key, value)
        return
    if key == "limits" and depth < MAX_DEPTH:
        if isinstance(value, dict):
            for sub_key, sub_value in value.items():
                if not isinstance(sub_key, str):
                    raise LedgerError("field limits: bad key %r" % (sub_key,))
                _check_string(key, sub_key)
                _check_value(key, sub_value, depth + 1)
            return
        if isinstance(value, list) and depth > 0:
            for item in value:
                _check_value(key, item, depth + 1)
            return
    raise LedgerError("field %s: bad value of type %s" % (key, type(value).__name__))


def _check_row(row):
    if not isinstance(row, dict):
        raise LedgerError("a row must be an object")
    for key, value in row.items():
        if key not in FIELDS:
            raise LedgerError("unknown field: %r" % (key,))
        _check_value(key, value)
    _check_id(row.get("id"))
    cls = row.get("class")
    if cls is not None and cls not in CLASSES:
        raise LedgerError("bad class: %r" % (cls,))
    for key in ("pid", "exit"):
        value = row.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise LedgerError("field %s must be a whole number" % key)
    return row


# files -----------------------------------------------------------------


def _write(folder, wid, row):
    """Write the row whole to a temporary file, then rename it into place."""
    text = json.dumps(row, sort_keys=True, allow_nan=False) + "\n"
    path = os.path.join(folder, wid + ".json")
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".part", dir=folder)
    try:
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            handle = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def _read_file(folder, wid):
    path = os.path.join(folder, wid + ".json")
    try:
        info = os.lstat(path)
    except OSError:
        raise LedgerError("no row for %s" % wid)
    if stat.S_ISLNK(info.st_mode):
        raise LedgerError("the row file is a link: %s" % path)
    if not stat.S_ISREG(info.st_mode):
        raise LedgerError("the row file is not a file: %s" % path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as error:
        raise LedgerError("cannot open %s: %s" % (path, error))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise LedgerError("the row file is not a file: %s" % path)
        chunks = []
        size = 0
        while size <= MAX_FILE_BYTES:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except OSError as error:
        raise LedgerError("cannot read %s: %s" % (path, error))
    finally:
        os.close(fd)
    if size > MAX_FILE_BYTES:
        raise LedgerError("the row file is too large: %s" % path)
    try:
        row = json.loads(b"".join(chunks).decode("utf-8"))
    except ValueError as error:
        raise LedgerError("cannot parse %s: %s" % (path, error))
    _check_row(row)
    if row["id"] != wid:
        raise LedgerError("the row in %s has another id" % path)
    return row


# the five functions ----------------------------------------------------


def create(home, **fields):
    """Store a new row and return its id. Refuses anything outside the rules."""
    row = {key: value for key, value in fields.items() if value is not None}
    for key in row:
        if key not in FIELDS:
            raise LedgerError("unknown field: %r" % (key,))
    given_id = "id" in row
    if given_id:
        _check_id(row["id"])
    else:
        row["id"] = "w_" + secrets.token_hex(6)
    row["started"] = _stamp(row.get("started"))
    if "ended" in row:
        row["ended"] = _stamp(row["ended"])
    _check_row(row)
    folder = _folder(home, make=True)
    while os.path.lexists(os.path.join(folder, row["id"] + ".json")):
        if given_id:
            raise LedgerError("a row for %s already exists" % row["id"])
        row["id"] = "w_" + secrets.token_hex(6)
    _write(folder, row["id"], row)
    return row["id"]


def read(home, id):
    """Return the row for this id as a dict. Refuses a bad id or a link."""
    wid = _check_id(id)
    folder = _folder(home)
    if folder is None:
        raise LedgerError("no row for %s" % wid)
    return _read_file(folder, wid)


def end(home, id, exit, at=None):
    """Record the exit code and the end time of a worker. Returns the row."""
    wid = _check_id(id)
    if exit is not None and (isinstance(exit, bool) or not isinstance(exit, int)):
        raise LedgerError("exit must be a whole number")
    ended = _stamp(at)
    folder = _folder(home)
    if folder is None:
        raise LedgerError("no row for %s" % wid)
    row = _read_file(folder, wid)
    row["exit"] = exit
    row["ended"] = ended
    _check_row(row)
    if os.name == "posix" and stat.S_IMODE(os.lstat(folder).st_mode) != 0o700:
        os.chmod(folder, 0o700)
    _write(folder, wid, row)
    return row


def rows(home):
    """Return (rows, skipped): every readable row, and how many files were skipped."""
    folder = _folder(home)
    if folder is None:
        return [], 0
    found = []
    skipped = 0
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".json"):
            continue
        try:
            found.append(_read_file(folder, _check_id(name[:-5])))
        except (ValueError, OSError):
            skipped += 1
    return found, skipped


def prune(home, now=None, days=7):
    """Remove rows that ended more than `days` days ago. Returns the ids removed."""
    if isinstance(days, bool) or not isinstance(days, (int, float)) or not days >= 0:
        raise LedgerError("bad days: %r" % (days,))
    now_epoch = _to_epoch(now)
    folder = _folder(home)
    if folder is None:
        return []
    removed = []
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".json"):
            continue
        try:
            wid = _check_id(name[:-5])
            row = _read_file(folder, wid)
            ended = row.get("ended")
            if not ended:
                continue
            ended_epoch = _to_epoch(ended)
        except (ValueError, OSError):
            continue
        if now_epoch - ended_epoch > days * DAY_SECONDS:
            try:
                os.unlink(os.path.join(folder, name))
            except OSError:
                continue
            removed.append(wid)
    return removed
