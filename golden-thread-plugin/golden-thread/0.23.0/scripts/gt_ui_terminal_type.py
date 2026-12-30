"""Type an owner-approved action into the session's iTerm2 terminal.

Standard library only.  Every failure is reported as ``TerminalTypeError``
carrying a single short machine readable code; no user input, stderr or typed
text is ever included in an error message.
"""

import hashlib
import json
import os
import re
import subprocess
import time


class TerminalTypeError(Exception):
    """Error that carries only a fixed machine readable code."""


_TTY_NAME_RE = re.compile(r"ttys[0-9]{1,4}")
_TTY_PATH_RE = re.compile(r"/dev/ttys[0-9]{1,4}")
_MAX_TEXT = 500


def tty_for_pid(pid, run=subprocess.run):
    """Return the ``/dev/tty*`` device attached to the process ``pid``."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise TerminalTypeError("bad_pid")
    result = run(
        ["ps", "-o", "tty=", "-p", str(pid)],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if result.returncode != 0:
        raise TerminalTypeError("no_tty")
    stdout = result.stdout or ""
    name = stdout.strip()
    if not _TTY_NAME_RE.fullmatch(name):
        raise TerminalTypeError("no_tty")
    return "/dev/" + name


def applescript_for(tty, text):
    """Return the AppleScript that writes ``text`` into the session ``tty``."""
    if not isinstance(tty, str) or not _TTY_PATH_RE.fullmatch(tty):
        raise TerminalTypeError("bad_tty")
    if not isinstance(text, str):
        raise TerminalTypeError("bad_text")
    stripped = text.strip()
    if not stripped:
        raise TerminalTypeError("bad_text")
    if len(text) > _MAX_TEXT or len(stripped) > _MAX_TEXT:
        raise TerminalTypeError("bad_text")
    for char in text:
        code = ord(char)
        if code < 32 or code == 127:
            raise TerminalTypeError("bad_text")
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    lines = [
        'tell application "iTerm2"',
        "  repeat with w in windows",
        "    repeat with t in tabs of w",
        "      repeat with s in sessions of t",
        '        if (tty of s) is "%s" then' % tty,
        '          tell s to write text "%s"' % escaped,
        '          return "ok"',
        "        end if",
        "      end repeat",
        "    end repeat",
        "  end repeat",
        '  return "none"',
        "end tell",
    ]
    return "\n".join(lines) + "\n"


def type_into_terminal(pid, text, run=subprocess.run, log_path=None, clock=time.time):
    """Type ``text`` into the iTerm2 session that owns the process ``pid``."""
    script = applescript_for(tty_for_pid(pid, run=run), text)
    result = run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if result.returncode != 0:
        raise TerminalTypeError("osascript_failed")
    stdout = result.stdout or ""
    if stdout.strip() != "ok":
        raise TerminalTypeError("no_window")
    if log_path is not None:
        folder = os.path.dirname(log_path)
        if folder:
            os.makedirs(folder, mode=0o700, exist_ok=True)
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        record = {
            "ts": clock(),
            "pid": pid,
            "chars": len(text),
            "sha256_16": digest,
        }
        line = json.dumps(record) + "\n"
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    return {"typed": True, "pid": pid, "chars": len(text)}
