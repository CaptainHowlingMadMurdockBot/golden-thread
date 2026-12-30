"""Read a remediation registry row or atomically update its status."""

import os
import re
import tempfile
import time


_FIELDS = ("id", "cause", "signature", "remedy", "status", "commit",
           "first_seen", "last_seen", "approval")
_STATUSES = ("needs-remedy", "candidate", "automatic", "blocked", "rejected", "resolved")


def _find(lines, row_id):
    for index, line in enumerate(lines):
        if index == 0:
            continue
        body = line.rstrip("\r\n")
        columns = body.split("\t")
        if len(columns) >= 8 and columns[0] == row_id:
            return index, columns, line[len(body):]
    return None


def get_row(path, row_id):
    try:
        if not isinstance(path, str) or not isinstance(row_id, str):
            return None
        with open(path, encoding="utf-8", errors="surrogateescape", newline="") as source:
            match = _find(source, row_id)
        if match is None:
            return None
        return dict(zip(_FIELDS, match[1] + [""]))
    except Exception:
        return None


def set_status(path, row_id, status, commit=None, now=None):
    try:
        if not all(isinstance(value, str) for value in (path, row_id, status)):
            return False
        if status not in _STATUSES:
            return False

        with open(path, encoding="utf-8", errors="surrogateescape", newline="") as source:
            lines = source.readlines()
        match = _find(lines, row_id)
        if match is None:
            return False
        index, columns, ending = match
        columns[4] = status
        if isinstance(commit, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", commit):
            columns[5] = commit
        if not isinstance(now, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", now):
            now = time.strftime("%Y-%m-%d %H:%M")
        columns[7] = now
        lines[index] = "\t".join(columns) + ending

        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=os.path.dirname(path) or ".", mode="w", encoding="utf-8",
                errors="surrogateescape", newline="", delete=False,
            ) as target:
                temporary = target.name
                os.fchmod(target.fileno(), 0o600)
                target.writelines(lines)
            os.replace(temporary, path)
            temporary = None
        finally:
            if temporary is not None:
                os.unlink(temporary)
        return True
    except Exception:
        return False
