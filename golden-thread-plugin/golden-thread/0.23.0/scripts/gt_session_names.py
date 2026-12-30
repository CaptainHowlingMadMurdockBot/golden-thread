"""The names given to sessions, kept in one small file under the user's home.

The file is {"v": 1, "names": {ID: {"name": TEXT, "at": EPOCH_SECONDS}}}, UTF-8, mode 0600.
An ID is a console session id (16 hex characters) or Claude Code's own session id (a UUID).
Standard library only.
"""

import json
import os
import re
import stat
import tempfile
import threading
import time

VERSION = 1
MAX_ENTRIES = 200
MAX_BYTES = 64 * 1024
MAX_NAME = 40
ID_RE = re.compile(r"[0-9A-Za-z-]{8,64}")

_LOCK = threading.Lock()


def path(home=None):
    if home is None:
        home = os.path.expanduser("~")
    return os.path.join(home, ".claude", "golden-thread", "state", "session-names.json")


def clean(text):
    if not isinstance(text, str):
        return ""
    kept = []
    for char in text:
        if char.isspace():
            kept.append(" ")
        elif char.isprintable():
            kept.append(char)
    one_line = " ".join("".join(kept).split())
    return one_line[:MAX_NAME].strip()


def _valid_id(value):
    return isinstance(value, str) and ID_RE.fullmatch(value) is not None


def _read(file_path):
    """Return {ID: {"name": str, "at": number}} from the store; {} when missing, linked, too big or damaged."""
    try:
        info = os.lstat(file_path)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            return {}
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(file_path, flags)
        with os.fdopen(fd, "rb") as handle:
            raw = handle.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return {}
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    names = data.get("names")
    if not isinstance(names, dict):
        return {}
    entries = {}
    for key, entry in names.items():
        if not _valid_id(key) or not isinstance(entry, dict):
            continue
        at = entry.get("at")
        if isinstance(at, bool) or not isinstance(at, (int, float)):
            continue
        name = clean(entry.get("name"))
        if not name:
            continue
        entries[key] = {"name": name, "at": at}
    return entries


def load(home=None):
    try:
        return {key: entry["name"] for key, entry in _read(path(home)).items()}
    except Exception:
        return {}


def _write(file_path, entries):
    folder = os.path.dirname(file_path)
    if not os.path.isdir(folder):
        os.makedirs(folder, mode=0o700, exist_ok=True)
    payload = json.dumps(
        {"v": VERSION, "names": entries}, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    fd, temp_path = tempfile.mkstemp(prefix=".session-names.", suffix=".tmp", dir=folder)
    try:
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, file_path)
        try:
            os.chmod(file_path, 0o600)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def save(ids, name, home=None, fresh=False):
    if isinstance(ids, str):
        ids = [ids]
    valid = []
    for key in ids or ():
        if _valid_id(key) and key not in valid:
            valid.append(key)
    if not valid:
        raise ValueError("no valid session id")
    wanted = clean(name)
    file_path = path(home)
    with _LOCK:
        entries = _read(file_path)
        before = {key: dict(entry) for key, entry in entries.items()}
        now = int(time.time())
        for key in valid:
            if not wanted:
                entries.pop(key, None)
            elif key in entries and (fresh or entries[key]["name"] == wanted):
                continue
            else:
                entries.pop(key, None)  # re-insert so the newest write is last
                entries[key] = {"name": wanted, "at": now}
        if len(entries) > MAX_ENTRIES:
            ranked = sorted(enumerate(entries.items()), key=lambda item: (item[1][1]["at"], item[0]))
            keep = {key for _, (key, _entry) in ranked[-MAX_ENTRIES:]}
            entries = {key: entry for key, entry in entries.items() if key in keep}
        if entries != before or (entries and not os.path.isfile(file_path)):
            _write(file_path, entries)
        entry = entries.get(valid[0])
        return entry["name"] if entry else None
