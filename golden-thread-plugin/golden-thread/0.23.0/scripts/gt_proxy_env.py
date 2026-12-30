"""gt_proxy_env.py: the proxy's own login value and model names, read by name from Claude Code's settings.

A console session started through a model proxy (the model_proxy_url setting) must reach it with what Claude Code
itself uses for it. That lives in the "env" block of ~/.claude/settings.json. This module reads exactly the names in
NAMES and nothing else, and only for a loopback proxy. It never raises, never prints and never logs a value."""
import json
import os
import re
import stat

NAMES = ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL",
         "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_SMALL_FAST_MODEL")
_MAX_FILE = 262144
_MAX_VALUE = 512
_LOOPBACK = re.compile(r"https?://(localhost|127\.0\.0\.1|\[::1\])(:[0-9]{1,5})?(/[^\s@]*)?")
_VALUE = re.compile(r"[\x21-\x7e]+")


def loopback_only(url):
    """True only for an http(s) address whose host is exactly localhost, 127.0.0.1 or [::1]."""
    return isinstance(url, str) and _LOOPBACK.fullmatch(url) is not None


def proxy_env(home, proxy_url):
    """-> {name: value} for the NAMES found in <home>/.claude/settings.json's env block; {} for any other proxy
    address and on every error."""
    if not loopback_only(proxy_url):
        return {}
    fd = None
    try:
        path = os.path.join(home, ".claude", "settings.json")
        if os.path.islink(path):                        # Windows has no O_NOFOLLOW: a link is refused here too
            return {}
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_FILE:
            return {}
        with os.fdopen(fd, "rb") as fh:
            fd = None
            env = (json.loads(fh.read(_MAX_FILE + 1).decode("utf-8")) or {}).get("env")
    except Exception:                                   # noqa: BLE001 -- unreadable means nothing is passed
        return {}
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
    if not isinstance(env, dict):
        return {}
    out = {}
    for name in NAMES:
        value = env.get(name)
        if isinstance(value, str) and 0 < len(value) <= _MAX_VALUE and _VALUE.fullmatch(value):
            out[name] = value
    return out
