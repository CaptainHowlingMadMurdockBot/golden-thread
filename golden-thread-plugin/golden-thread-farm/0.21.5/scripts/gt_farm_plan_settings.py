"""Strict reader for the Claude and ChatGPT plan route settings.

Reads ``~/.claude/vault-config.json`` and returns a fresh dict with exactly
the keys ``route``, ``overage_use``, ``refresh``, ``refresh_max``,
``fresh_s``, ``weekly_cap_pct`` and ``chatgpt_route``.

The reader is deliberately paranoid:

* it never raises and never writes anything;
* it never follows symlinks;
* a missing file yields the documented defaults;
* a file that cannot be trusted yields the documented "strictest" values;
* a single malformed value only affects the key it belongs to.

Standard library only.
"""

import json
import os
import stat

__all__ = ["load"]

#: Location of the vault configuration; expanded at call time, never at import.
CONFIG_PATH = "~/.claude/vault-config.json"

#: Anything bigger than this is refused outright.
MAX_BYTES = 1024 * 1024

_ABSENT = object()
_DOUBT = object()

# (output key, setting key, kind, spec, default, strictest)
#
# kind "choice" -> spec is a tuple of (accepted text, value) pairs.
# kind "int"    -> spec is (low, high, scale); the parsed number is scaled.
_SPECS = (
    ("route", "claude_plan_route", "choice",
     (("off", False), ("on", True)), False, False),
    ("overage_use", "claude_plan_overage", "choice",
     (("off", False), ("use", True)), False, False),
    ("refresh", "claude_usage_refresh_call", "choice",
     (("on", True), ("off", False)), True, False),
    ("refresh_max", "claude_usage_refresh_max_per_day", "int",
     (1, 96, 1), 24, 1),
    ("fresh_s", "claude_usage_refresh_minutes", "int",
     (1, 1440, 60), 600, 60),
    ("weekly_cap_pct", "claude_weekly_cap_pct", "int",
     (1, 100, 1), 100, 1),
    ("chatgpt_route", "chatgpt_plan_route", "choice",
     (("off", False), ("on", True)), False, False),
)

_DIGITS = "0123456789"


def _defaults():
    """A fresh dict holding the documented default values."""
    return {spec[0]: spec[4] for spec in _SPECS}


def _strictest():
    """A fresh dict holding the documented strictest values."""
    return {spec[0]: spec[5] for spec in _SPECS}


def _stat_is_trustworthy(st):
    """True when a stat result describes a plain, owned, single link file."""
    try:
        if not stat.S_ISREG(st.st_mode):
            return False
        if st.st_nlink > 1:
            return False
        if st.st_size > MAX_BYTES:
            return False
        getuid = getattr(os, "getuid", None)
        if getuid is not None and st.st_uid != getuid():
            return False
    except Exception:
        return False
    return True


def _read_bytes(path):
    """Read the file without following symlinks; None when untrustworthy."""
    flags = os.O_RDONLY
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except Exception:
        return None
    try:
        try:
            fst = os.fstat(fd)
        except Exception:
            return None
        if not _stat_is_trustworthy(fst):
            return None
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_BYTES:
                return None
            chunks.append(chunk)
        return b"".join(chunks)
    except Exception:
        return None
    finally:
        try:
            os.close(fd)
        except Exception:
            pass


def _read_config(path):
    """Return the parsed mapping, _ABSENT (no file) or _DOUBT (in doubt)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return _ABSENT
    except NotADirectoryError:
        return _ABSENT
    except OSError:
        return _DOUBT
    except Exception:
        return _DOUBT

    if not _stat_is_trustworthy(st):
        return _DOUBT

    raw = _read_bytes(path)
    if raw is None:
        return _DOUBT
    try:
        text = raw.decode("utf-8")
    except Exception:
        return _DOUBT
    try:
        data = json.loads(text)
    except Exception:
        return _DOUBT
    if not isinstance(data, dict):
        return _DOUBT
    return data


def _parse_choice(raw, spec, default, strictest):
    """Parse one of the on/off style settings."""
    if raw is None:
        return default
    if not isinstance(raw, str):
        return strictest
    if raw == "":
        return default
    text = raw.strip()
    for name, value in spec:
        if text == name:
            return value
    return strictest


def _parse_int(raw, spec, default, strictest):
    """Parse one of the numeric settings (ASCII digits only)."""
    low, high, scale = spec
    if raw is None:
        return default
    if not isinstance(raw, str):
        return strictest
    if raw == "":
        return default
    text = raw.strip()
    if not text:
        return strictest
    for char in text:
        if char not in _DIGITS:
            return strictest
    digits = text.lstrip("0")
    if not digits or len(digits) > 6:
        return strictest
    try:
        value = int(digits)
    except Exception:
        return strictest
    if value < low or value > high:
        return strictest
    return value * scale


def load(path=None):
    """Return the plan settings as a fresh dict.  Never raises, never writes."""
    try:
        if path is None:
            path = os.path.expanduser(CONFIG_PATH)
        data = _read_config(path)
    except Exception:
        return _strictest()

    if data is _ABSENT:
        return _defaults()
    if data is _DOUBT:
        return _strictest()

    out = {}
    for out_key, setting_key, kind, spec, default, strictest in _SPECS:
        try:
            raw = data.get(setting_key, None)
        except Exception:
            raw = None
        try:
            if kind == "choice":
                out[out_key] = _parse_choice(raw, spec, default, strictest)
            else:
                out[out_key] = _parse_int(raw, spec, default, strictest)
        except Exception:
            out[out_key] = strictest
    return out
