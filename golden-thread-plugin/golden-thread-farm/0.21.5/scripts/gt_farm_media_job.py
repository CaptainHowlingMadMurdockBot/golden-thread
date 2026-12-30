"""Media long-job records, addresses and polling (design-media job A4).

Standard library only.  This module opens no connection itself: the caller
passes in ``get(url) -> (status, headers, body)``.

Records live in a folder the caller has already opened (a directory file
descriptor).  One record per (class, task hash).  A link is never followed.
"""

import errno
import json
import os
import re
import stat
from urllib.parse import urlsplit

FIELDS = (
    "class",
    "task_sha",
    "engine",
    "model",
    "base_url",
    "state",
    "file_id",
    "reserve",
    "time",
)

MAX_AGE = 24 * 60 * 60
POLL_SECONDS = 5
MAX_RECORD_BYTES = 64 * 1024

_CLS_RE = re.compile(r"[a-z0-9_-]{1,32}")
_SHA_RE = re.compile(r"[0-9a-f]{64}")
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_REDIRECTS = (301, 302, 303, 307, 308)

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)


# ---------------------------------------------------------------- records


def _name(cls, task_sha):
    if not isinstance(cls, str) or not _CLS_RE.fullmatch(cls):
        raise ValueError("bad job class")
    if not isinstance(task_sha, str) or not _SHA_RE.fullmatch(task_sha):
        raise ValueError("bad task hash")
    return "mediajob-%s-%s.json" % (cls, task_sha)


def _encode(rec):
    doc = {}
    for key in FIELDS:
        doc[key] = rec.get(key)
    return json.dumps(doc, sort_keys=True).encode("utf-8")


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]
    try:
        os.fsync(fd)
    except OSError:
        pass


def _write_new(dirfd, name, data):
    """Create `name` exclusively (mode 600) and write data; never follows a link."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC
    fd = os.open(name, flags, 0o600, dir_fd=dirfd)
    try:
        try:
            _write_all(fd, data)
        except BaseException:
            try:
                os.unlink(name, dir_fd=dirfd)
            except OSError:
                pass
            raise
    finally:
        os.close(fd)


def _read(dirfd, cls, task_sha):
    name = _name(cls, task_sha)
    flags = os.O_RDONLY | _NOFOLLOW | _CLOEXEC | _NONBLOCK
    try:
        fd = os.open(name, flags, dir_fd=dirfd)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return None
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("job record is not a regular file")
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, 8192)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_RECORD_BYTES:
                raise ValueError("job record is too large")
            chunks.append(chunk)
    finally:
        os.close(fd)
    try:
        doc = json.loads(b"".join(chunks).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ValueError("job record is not valid JSON")
    if not isinstance(doc, dict):
        raise ValueError("job record is not an object")
    if doc.get("class") != cls or doc.get("task_sha") != task_sha:
        raise ValueError("job record does not match its name")
    return doc


def create(dirfd, rec):
    """Write a new record.  Fails if one exists for the same class and task hash."""
    if not isinstance(rec, dict):
        raise ValueError("record must be a dict")
    name = _name(rec.get("class"), rec.get("task_sha"))
    _write_new(dirfd, name, _encode(rec))
    return name


def drop(dirfd, cls, task_sha):
    """Remove the record.  True if one was removed."""
    name = _name(cls, task_sha)
    try:
        os.unlink(name, dir_fd=dirfd)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return False
        raise
    return True


def find(dirfd, cls, task_sha, now):
    """Return the record dict, or None.  A record older than 24 hours is forgotten."""
    doc = _read(dirfd, cls, task_sha)
    if doc is None:
        return None
    when = doc.get("time")
    fresh = False
    if isinstance(when, (int, float)) and not isinstance(when, bool):
        fresh = (_time(now) - float(when)) <= MAX_AGE
    if not fresh:
        drop(dirfd, cls, task_sha)
        return None
    return doc


def set_file(dirfd, cls, task_sha, file_id):
    """Store the remote file id in an existing record.  False if there is none."""
    if not isinstance(file_id, str) or not _ID_RE.fullmatch(file_id):
        raise ValueError("bad file id")
    doc = _read(dirfd, cls, task_sha)
    if doc is None:
        return False
    doc["file_id"] = file_id
    name = _name(cls, task_sha)
    tmp = ".%s.tmp.%d" % (name, os.getpid())
    try:
        os.unlink(tmp, dir_fd=dirfd)
    except OSError:
        pass
    _write_new(dirfd, tmp, _encode(doc))
    try:
        os.rename(tmp, name, src_dir_fd=dirfd, dst_dir_fd=dirfd)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=dirfd)
        except OSError:
            pass
        raise
    return True


# -------------------------------------------------------------- addresses


def _base(base_url):
    """Return (clean base url, netloc) or raise ValueError."""
    if not isinstance(base_url, str) or not base_url:
        raise ValueError("bad base url")
    if re.search(r"[\x00-\x20\x7f\\]", base_url):
        raise ValueError("bad base url")
    parts = urlsplit(base_url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("base url must be https")
    if parts.username is not None or parts.password is not None:
        raise ValueError("base url must not carry credentials")
    if parts.query or parts.fragment or "?" in base_url or "#" in base_url:
        raise ValueError("base url must not carry a query")
    if ".." in parts.path.split("/"):
        raise ValueError("bad base url path")
    return base_url.rstrip("/"), parts.netloc.lower()


def _check_id(fid):
    if not isinstance(fid, str) or not _ID_RE.fullmatch(fid):
        raise ValueError("bad file id")
    return fid


def file_id(uri, base_url):
    """Return the id from `<base_url>/files/<id>`; raise ValueError for anything else."""
    base, _ = _base(base_url)
    if not isinstance(uri, str):
        raise ValueError("bad file uri")
    prefix = base + "/files/"
    if not uri.startswith(prefix):
        raise ValueError("file uri is not under the base url")
    return _check_id(uri[len(prefix):])


def file_url(base_url, fid):
    base, _ = _base(base_url)
    return base + "/files/" + _check_id(fid)


def download_url(base_url, fid):
    return file_url(base_url, fid) + ":download?alt=media"


def same_file_redirect(location, base_url, fid):
    """True only for the same scheme and host and a path ending files/<id>:download."""
    try:
        _, netloc = _base(base_url)
        _check_id(fid)
        if not isinstance(location, str) or not location:
            return False
        if re.search(r"[\x00-\x20\x7f\\]", location):
            return False
        parts = urlsplit(location)
        if parts.scheme != "https":
            return False
        if parts.netloc.lower() != netloc:
            return False
        if parts.fragment:
            return False
        path = parts.path
        if "%" in path:
            return False
        segments = path.split("/")
        if ".." in segments or "." in segments:
            return False
        return path.endswith("/files/" + fid + ":download")
    except ValueError:
        return False


# ----------------------------------------------------------------- finish


def _time(now):
    if callable(now):
        return float(now())
    return float(now)


def _header(headers, name):
    if not headers:
        return None
    try:
        items = headers.items()
    except AttributeError:
        try:
            items = list(headers)
        except TypeError:
            return None
    want = name.lower()
    for item in items:
        try:
            key, value = item
        except (TypeError, ValueError):
            continue
        if isinstance(key, bytes):
            key = key.decode("latin-1")
        if isinstance(key, str) and key.lower() == want:
            if isinstance(value, bytes):
                value = value.decode("latin-1")
            return value
    return None


def _why(doc):
    err = doc.get("error")
    if isinstance(err, dict):
        msg = err.get("message")
        if isinstance(msg, str) and msg:
            return msg[:500]
        code = err.get("code")
        if code is not None:
            return "remote error %s" % (code,)
    elif isinstance(err, str) and err:
        return err[:500]
    return "remote job failed"


def _transient(status):
    return status == 429 or (isinstance(status, int) and 500 <= status <= 599)


def _download(get, base_url, fid, check):
    """Return ("done", bytes), ("failed", why) or ("retry", None)."""
    check()
    status, headers, body = get(download_url(base_url, fid))
    if status in _REDIRECTS:
        location = _header(headers, "Location")
        if not same_file_redirect(location, base_url, fid):
            return "failed", "download redirect refused"
        check()
        status, headers, body = get(location)
        if status in _REDIRECTS:
            return "failed", "second download redirect refused"
    if status == 200:
        return "done", bytes(body or b"")
    if _transient(status):
        return "retry", None
    return "failed", "download gave status %s" % (status,)


def finish(get, base_url, file_id, deadline, now, sleep, check):
    """Poll the remote file every 5 s until done, failed, or the deadline.

    Returns ("running", None), ("done", bytes) or ("failed", why).
    `check()` runs before every `get` call and may raise to stop the loop.
    """
    try:
        meta_url = file_url(base_url, file_id)
    except ValueError as exc:
        return "failed", str(exc)
    limit = float(deadline)
    while True:
        if _time(now) >= limit:
            return "running", None
        check()
        status, _headers, body = get(meta_url)
        if status == 200:
            try:
                if isinstance(body, (bytes, bytearray)):
                    body = bytes(body).decode("utf-8")
                doc = json.loads(body)
            except (ValueError, TypeError, UnicodeDecodeError):
                return "failed", "status reply is not valid JSON"
            if not isinstance(doc, dict):
                return "failed", "status reply is not an object"
            state = doc.get("state")
            if state == "FAILED":
                return "failed", _why(doc)
            if state == "ACTIVE":
                result, value = _download(get, base_url, file_id, check)
                if result != "retry":
                    return result, value
        elif not _transient(status):
            return "failed", "status check gave status %s" % (status,)
        remaining = limit - _time(now)
        if remaining <= 0:
            return "running", None
        sleep(min(POLL_SECONDS, remaining))
