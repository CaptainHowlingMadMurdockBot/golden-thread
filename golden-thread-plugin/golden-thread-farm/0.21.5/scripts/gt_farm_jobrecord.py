"""Writer and reader of farm job records."""

import errno
import json
import math
import os
import re
import secrets
import stat
import time

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

try:
    _NOFOLLOW = os.O_NOFOLLOW
except AttributeError:  # pragma: no cover - Windows
    _NOFOLLOW = 0


JOB_RE = re.compile(r"^[A-Za-z0-9-]+$")
STATES = ("accepted", "started", "dispatching", "finished")
OUTCOMES = ("done", "failed", "refused", "cancelled", "unknown")
MAX_RECORD = 1024 * 1024                     # a record is a few hundred bytes


class RecordError(Exception):
    """Raised on any invalid job record operation or I/O failure."""


def _set_mode(path, mode, fd=None):
    if fd is not None:
        try:
            os.fchmod(fd, mode)
            return
        except AttributeError:
            pass
    os.chmod(path, mode)


def _write_all(fd, data):
    view = memoryview(data)
    total = 0
    while total < len(view):
        written = os.write(fd, view[total:])
        if written <= 0:
            raise OSError("short write")
        total += written


def _job_dir(root, job):
    if not isinstance(root, (str, bytes, os.PathLike)) or not root:
        raise RecordError("invalid root")
    if not isinstance(job, str) or not JOB_RE.match(job):
        raise RecordError("invalid job id: %r" % (job,))
    folder = os.path.join(root, job)
    try:
        info = os.lstat(folder)
    except OSError as exc:
        raise RecordError(str(exc)) from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise RecordError("invalid job folder")
    return folder


def _check_regular_or_missing(path):
    try:
        info = os.lstat(path)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return None
        raise RecordError(str(exc)) from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise RecordError("refusing non-regular file: %s" % path)
    return info


def _open_lock(folder):
    lock_path = os.path.join(folder, ".lock")
    _check_regular_or_missing(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | _NOFOLLOW | getattr(os, "O_BINARY", 0), 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RecordError("invalid lock file")
        _set_mode(lock_path, 0o600, fd)
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _close_lock(fd):
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _read_unlocked(folder, expected_job=None):
    rec_path = os.path.join(folder, "record.json")
    try:
        info = os.lstat(rec_path)
    except OSError as exc:
        raise RecordError(str(exc)) from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise RecordError("invalid record.json")
    try:
        fd = os.open(rec_path, os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        raise RecordError(str(exc)) from exc
    try:
        info2 = os.fstat(fd)
        if not stat.S_ISREG(info2.st_mode):
            raise RecordError("invalid record.json")
        chunks, size = [], 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_RECORD:
                raise RecordError("record.json is too large")
            chunks.append(chunk)
    except OSError as exc:
        raise RecordError(str(exc)) from exc
    finally:
        os.close(fd)

    try:
        data = json.loads(b"".join(chunks).decode("utf-8"))
    except (UnicodeDecodeError, ValueError, TypeError, RecursionError) as exc:
        raise RecordError(str(exc)) from exc
    if not isinstance(data, dict) or data.get("state") not in STATES:
        raise RecordError("corrupt record.json")
    if expected_job is not None and data.get("id") != expected_job:
        raise RecordError("record id mismatch")
    return data


def _sync_dir(path):
    """Make a new or replaced name in a folder survive a crash. Where a folder cannot be opened or synced, nothing."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


# What went wrong in plain words, by the reason code finish() is given. Fixed text: nothing an engine or a gateway
# said is ever copied into the record or its trail.
_PLAIN = {
    "empty_reply": "the engine answered with no text",
    "internal_error": "the farm broker hit an internal error",
    "http_400": "the engine answered HTTP 400: it did not accept the request",
    "http_401": "the engine answered HTTP 401: the sign-in was refused",
    "http_403": "the engine answered HTTP 403: access was refused",
    "http_404": "the engine answered HTTP 404: the address or model was not found",
    "http_408": "the engine answered HTTP 408: the request timed out",
    "http_429": "the engine answered HTTP 429: too many requests",
    "http_500": "the engine answered HTTP 500: it failed inside",
    "http_502": "the engine answered HTTP 502: bad gateway",
    "http_503": "the engine answered HTTP 503: unavailable",
    "http_504": "the engine answered HTTP 504: gateway timeout",
}


def _failure(record, reason):
    """Where a failed job got to and why: the step it had reached, stage, component, gateway, message."""
    code = reason if isinstance(reason, str) and re.fullmatch(r"[a-z0-9_]{1,40}", reason) else ""
    step = record.get("state")
    answered = code == "empty_reply" or re.fullmatch(r"http_[0-9]{3}", code) is not None
    if code in _PLAIN:
        message = _PLAIN[code]
    elif answered:
        message = "the engine answered HTTP %s" % code[5:]
    else:
        message = "the send failed" + (" (%s)" % code.replace("_", " ") if code else "")
    return {
        "step": step,
        "stage": "answer" if answered else "send" if step == "dispatching" else "prepare",
        "component": "engine %s" % str(record.get("engine"))[:80] if answered else "farm broker",
        "gateway": "LOTR" if record.get("route") == "lotr" else "direct",
        "message": message,
    }


def _append_event(folder, event, now, extra=None):
    """The trail beside the record. Best effort, all of it: nothing here may fail or undo a saved change."""
    path = os.path.join(folder, "events.jsonl")
    try:
        _check_regular_or_missing(path)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0), 0o600)
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                _set_mode(path, 0o600, fd)
                _write_all(fd, (json.dumps(dict(extra or {}, t=now, event=event), separators=(",", ":")) + "\n").encode("utf-8"))
                os.fsync(fd)
        finally:
            os.close(fd)
    except (OSError, RecordError):
        pass


def _write_and_log(folder, record, event, now):
    """Save record.json (the truth), then add the event line."""
    rec_path = os.path.join(folder, "record.json")
    _check_regular_or_missing(rec_path)
    try:
        payload = (json.dumps(record, indent=2) + "\n").encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise RecordError(str(exc)) from exc
    if len(payload) > MAX_RECORD:                  # never write what the reader refuses; the old record stays
        raise RecordError("record.json would be too large")

    tmp_path = os.path.join(folder, ".record.%s.tmp" % secrets.token_hex(8))
    tmp_fd = -1
    try:
        tmp_fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | getattr(os, "O_BINARY", 0), 0o600)
        _set_mode(tmp_path, 0o600, tmp_fd)
        _write_all(tmp_fd, payload)
        os.fsync(tmp_fd)
        os.close(tmp_fd)
        tmp_fd = -1
        _check_regular_or_missing(rec_path)
        os.replace(tmp_path, rec_path)
        _sync_dir(folder)
    except OSError as exc:
        raise RecordError(str(exc)) from exc
    finally:
        if tmp_fd >= 0:
            os.close(tmp_fd)
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
    _append_event(folder, event, now, record.get("failure") if event == "failed" else None)


def _mutate(root, job, event, updater):
    folder = _job_dir(root, job)
    try:
        lock_fd = _open_lock(folder)
    except OSError as exc:
        raise RecordError(str(exc)) from exc
    try:
        record = _read_unlocked(folder, expected_job=job)
        if record.get("state") == "finished":
            raise RecordError("job already finished: %s" % job)
        now = time.time()
        updater(record, now)
        _write_and_log(folder, record, event, now)
        return record
    finally:
        try:
            _close_lock(lock_fd)
        except OSError as exc:
            raise RecordError(str(exc)) from exc


def create(root, requester, route, engine, parent=None, project=None):
    """Create a new job directory, record.json, and initial event."""
    if not isinstance(requester, dict):
        raise RecordError("requester must be a dict")
    if not isinstance(root, (str, bytes, os.PathLike)) or not root:
        raise RecordError("invalid root")

    missing, probe = [], os.path.abspath(os.fsdecode(root))
    while not os.path.exists(probe) and os.path.dirname(probe) != probe:
        missing.append(probe)
        probe = os.path.dirname(probe)
    try:
        os.makedirs(root, mode=0o700, exist_ok=True)
        os.chmod(root, 0o700)
    except OSError as exc:
        raise RecordError(str(exc)) from exc

    now = time.time()
    stamp = max(0, int(now * 1000))
    folder = None
    job_id = None
    for _ in range(16):
        candidate = "%d-%s" % (stamp, secrets.token_hex(6))
        path = os.path.join(root, candidate)
        try:
            os.mkdir(path, 0o700)
            os.chmod(path, 0o700)
            folder = path
            job_id = candidate
            break
        except FileExistsError:
            continue
        except OSError as exc:
            raise RecordError(str(exc)) from exc
    if folder is None:
        raise RecordError("could not allocate unique job id")
    _sync_dir(root)                                # the job folder's name, and every folder just made above it
    for made in missing:
        _sync_dir(os.path.dirname(made))

    record = {
        "id": job_id,
        "parent": parent,
        "project": project,
        "requester": dict(requester),
        "route": route,
        "engine": engine,
        "endpoint": None,
        "worker": None,
        "accepted": now,
        "started": None,
        "dispatched": None,
        "ended": None,
        "state": "accepted",
        "outcome": None,
        "reason": None,
        "flags": {
            "redacted": False,
            "cut": False,
            "capture_failed": False,
            "log_pruned": False,
        },
    }

    try:
        lock_fd = _open_lock(folder)
        try:
            _write_and_log(folder, record, "accepted", now)
        finally:
            _close_lock(lock_fd)
    except BaseException as exc:
        for name in ("record.json", "events.jsonl", ".lock"):
            try:
                os.unlink(os.path.join(folder, name))
            except OSError:
                pass
        try:
            os.rmdir(folder)
        except OSError:
            pass
        if isinstance(exc, RecordError):
            raise
        if isinstance(exc, (OSError, TypeError, ValueError)):
            raise RecordError(str(exc)) from exc
        raise

    return job_id


def started(root, job, pid, start):
    """Mark a job started with its worker identity."""
    def _apply(record, now):
        record["state"] = "started"
        record["started"] = now
        record["worker"] = {"pid": pid, "start": start}

    _mutate(root, job, "started", _apply)


def dispatching(root, job, endpoint=None):
    """Record intent to dispatch a job before sending."""
    def _apply(record, now):
        record["state"] = "dispatching"
        record["dispatched"] = now
        if endpoint is not None:
            record["endpoint"] = endpoint

    _mutate(root, job, "dispatching", _apply)


def finish(root, job, outcome, reason=None):
    """Finalize a job with a terminal outcome."""
    if outcome not in OUTCOMES:
        raise RecordError("invalid outcome: %r" % (outcome,))

    def _apply(record, now):
        if outcome == "failed":
            record["failure"] = _failure(record, reason)     # before the state moves to "finished"
        record["state"] = "finished"
        record["ended"] = now
        record["outcome"] = outcome
        record["reason"] = reason

    # the trail names the failure; the record still ends as "finished"
    _mutate(root, job, "failed" if outcome == "failed" else "finished", _apply)


def read(root, job):
    """Read and return a job record dict without following symlinks."""
    folder = _job_dir(root, job)
    return _read_unlocked(folder, expected_job=job)


def status(record, alive):
    """Derive job status from a record dict and worker liveness callback."""
    if not isinstance(record, dict) or record.get("state") not in STATES:
        raise RecordError("invalid record")
    if record["state"] == "finished":
        outcome = record.get("outcome")
        if outcome not in OUTCOMES:
            raise RecordError("invalid outcome: %r" % (outcome,))
        return outcome
    worker = record.get("worker")
    if worker is not None:
        if not isinstance(worker, dict) or "pid" not in worker or "start" not in worker:
            raise RecordError("invalid worker")
        if not alive(worker["pid"], worker["start"]):
            if record.get("dispatched") is not None:
                return "unknown after dispatch"
            return "died"
    return "running"


def listing(root, limit=None):
    """Every readable job record: active ones first (newest accepted first), then finished (newest ended first).
    A missing root is no jobs. One bad entry never costs the others: whatever goes wrong with it, it is skipped.
    `limit` reads only that many of the newest entries by name (a job id starts with its time), for a caller that
    must answer quickly over a very large folder."""
    try:                                           # one place for every way a root can be unusable
        root = os.fsdecode(root)
        names = os.listdir(root) if root else None
    except FileNotFoundError:
        return []
    except Exception as exc:                       # noqa: BLE001
        raise RecordError("unusable root: %s" % exc) from exc
    if names is None:
        raise RecordError("invalid root")
    if limit is not None:
        names = sorted(names, reverse=True)[:limit]
    active, finished = [], []
    for name in names:
        try:
            record = read(root, name)
            status(record, lambda pid, start: True)   # what status() cannot judge is not listed
            done = record["state"] == "finished"
            when = record["ended" if done else "accepted"]
            if type(when) not in (int, float) or (type(when) is float and not math.isfinite(when)):
                continue
        except Exception:                          # noqa: BLE001 - skip this entry, list the rest
            continue
        (finished if done else active).append((when, name, record))
    return [item[2] for group in (active, finished) for item in sorted(group, key=lambda i: i[:2], reverse=True)]
