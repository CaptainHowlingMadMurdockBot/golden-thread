"""Rows for the console's workers panel.

The one function that reads, ``panel_rows``, obtains the console's attach
list and turns it into panel rows.  The pure function, ``rows``, turns what
the console already knows (its attach list of sessions, its jobs and its
agents) into panel rows.  It reads no file, starts nothing and asks no
clock: everything comes in as arguments.  Standard library only.

Each row has exactly: key, name, kind, status, model, waits_on, since, open.
"""

import math
import re
import time
import unicodedata

MAX_TEXT = 200
_PRE_CUT = 4000

_ROW_KEYS = ("key", "name", "kind", "status", "model", "waits_on", "since", "open")
_RANK = {"waiting": 0, "running": 1, "done": 2}
UNKNOWN = "state not known"

_SESSION_RUNNING = {"running", "idle", "active", "busy", "starting", "started",
                    "working", "attached", "detached", "ready"}
_SESSION_DONE = {"done", "exited", "ended", "finished", "closed", "stopped",
                 "completed", "complete", "dead", "terminated"}
_WORK_RUNNING = {"running", "queued", "pending", "started", "starting", "active",
                 "working", "waiting", "blocked", "idle"}
_WORK_DONE = {"done", "finished", "completed", "complete", "succeeded", "success",
              "failed", "error", "errored", "cancelled", "canceled", "killed",
              "stopped", "exited", "ended"}

_PID_RE = re.compile(
    r"(?i)\b(?:pid|process\s+id)\b(?:\s*(?:is|=|:|#)\s*|\s+)?\d+")
_MONEY_RE = re.compile(
    r"(?i)(?:[$\u20ac\u00a3\u00a5]\s*\d[\d,]*(?:\.\d+)?"
    r"|\b\d[\d,]*(?:\.\d+)?\s*(?:usd|eur|gbp|dollars?|cents?)\b"
    r"|\bcost\s*[:=]?\s*[$\u20ac\u00a3\u00a5]?\s*\d[\d,]*(?:\.\d+)?)")
_SECRET_RE = re.compile(
    r"(?i)\b(?:[a-z0-9_.-]*[_.-])?(?:key|token|secret|password)\b"
    r"\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)")


def _text(value):
    """One line, no control characters; wrong type gives ""."""
    if not isinstance(value, str):
        return ""
    value = value[:_PRE_CUT]
    out = []
    for ch in value:
        cat = unicodedata.category(ch)
        if ch in "\n\r\t\v\f" or cat in ("Zl", "Zp") or ch == "\x85":
            out.append(" ")
        elif cat in ("Cc", "Cf", "Cs"):
            continue
        else:
            out.append(ch)
    return " ".join("".join(out).split())


def _pathish(token):
    return "/" in token or "\\" in token or token == "~"


def _free(value):
    """Free text (name, notice, desc, reason) with pids, costs and paths taken out."""
    s = _text(value)
    if not s:
        return ""
    s = _SECRET_RE.sub(" ", s)
    s = _PID_RE.sub(" ", s)
    s = _MONEY_RE.sub(" ", s)
    words = []
    for token in s.split():
        if _pathish(token):
            continue
        if (len(token) >= 16 and any(ch.isalpha() for ch in token)
                and any(ch.isdigit() for ch in token)):
            continue
        words.append(token)
    return " ".join(words)[:MAX_TEXT].strip()


def _model(value):
    """A model name such as "openai/gpt-4o" stays; anything path-like goes."""
    s = _text(value)
    if not s:
        return ""
    if (s.count("/") > 1 or "\\" in s or "~" in s or s.startswith(("/", "."))
            or ":/" in s or (" " in s and "/" in s)
            or _PID_RE.search(s) or _MONEY_RE.search(s)):
        return ""
    return s[:MAX_TEXT]


def _ident(value):
    """An id is only ever a string; never a path, pid or cost."""
    s = _text(value)
    if (not s or len(s) > 1000 or "/" in s or "\\" in s or s.startswith("~")
            or _PID_RE.search(s) or _MONEY_RE.search(s)):
        return ""
    return s


def _since(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        f = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
    return f if math.isfinite(f) else None


def _is_str(value):
    return isinstance(value, str)


def _is_time(value):
    return _since(value) is not None


def _corrupt(d, checks):
    """True only when every listed field is present and every one has the wrong type.

    A single wrong or missing field never counts: only a record with no
    usable structured field at all is treated as corrupt.
    """
    return all(f in d for f in checks) and not any(ok(d[f]) for f, ok in checks.items())


_JOB_CHECKS = {"status": _is_str, "started": _is_time}
_AGENT_CHECKS = {"model": _is_str, "state": _is_str, "started": _is_time}


def _items(seq):
    if seq is None or isinstance(seq, (str, bytes, bytearray, dict)):
        return []
    try:
        items = list(seq)
    except TypeError:
        return []
    return [i if isinstance(i, dict) else {} for i in items]


def _state(value, running, done):
    """(status, known) for a state value; unknown or wrong type is running."""
    if isinstance(value, str):
        s = _text(value).lower()
        if s in done:
            return "done", True
        if s in running:
            return "running", True
    return "running", False


def _row(key, name, kind, status, model, waits_on, since, open_):
    row = {"key": key, "name": name, "kind": kind, "status": status,
           "model": model, "waits_on": waits_on, "since": since, "open": open_}
    return {k: row[k] for k in _ROW_KEYS}


def _session_row(d, index):
    sid = _ident(d.get("id"))
    origin = _text(d.get("origin")).lower()
    skind = _text(d.get("kind")).lower()
    if skind == "background":
        kind = "background"
    elif origin == "console":
        kind = "console session"
    else:
        kind = "terminal"
    state = d.get("state")
    waiting = d.get("waiting") is True or (
        isinstance(state, str) and _text(state).lower() == "waiting")
    if waiting:
        status, waits_on = "waiting", _free(d.get("notice"))
    else:
        status, known = _state(state, _SESSION_RUNNING, _SESSION_DONE)
        waits_on = "" if known else UNKNOWN
    if not sid:
        open_ = {"how": "none", "id": None}
    elif origin == "console":
        open_ = {"how": "tab", "id": sid}
    else:
        open_ = {"how": "follow", "id": sid}
    key = "session:" + sid if sid else "session#%d" % index
    since = _since(d.get("started", d.get("since")))
    return _row(key, _free(d.get("name")), kind, status, _model(d.get("model")),
                waits_on, since, open_)


def _job_row(d, index):
    jid = _ident(d.get("id"))
    status, known = _state(d.get("status"), _WORK_RUNNING, _WORK_DONE)
    if isinstance(d.get("status"), str) and _text(d.get("status")).lower() == "waiting":
        status = "waiting"
    waits_on = _free(d.get("reason")) if known else UNKNOWN
    open_ = {"how": "job", "id": jid} if jid else {"how": "none", "id": None}
    key = "job#%d" % index + (":" + jid if jid else "")
    name = "" if _corrupt(d, _JOB_CHECKS) else _free(d.get("name"))
    return _row(key, name, "job", status, "",
                waits_on, _since(d.get("started")), open_)


def _agent_row(d, index):
    aid = _ident(d.get("id"))
    status, known = _state(d.get("state"), _WORK_RUNNING, _WORK_DONE)
    if isinstance(d.get("state"), str) and _text(d.get("state")).lower() == "waiting":
        status = "waiting"
    waits_on = _free(d.get("reason")) if known else UNKNOWN
    key = "agent#%d" % index + (":" + aid if aid else "")
    name = "" if _corrupt(d, _AGENT_CHECKS) else _free(d.get("desc"))
    return _row(key, name, "agent", status, _model(d.get("model")),
                waits_on, _since(d.get("started")), {"how": "none", "id": None})


def _order(row):
    since = row["since"]
    return (_RANK.get(row["status"], 1),
            0 if since is not None else 1,
            -since if since is not None else 0.0)


def rows(sessions, jobs=(), agents=(), now=0.0):
    """Rows of the workers panel: waiting, running, done; newest first in each.

    Only sessions are merged by id (the attach list may repeat one); every
    job and every agent gives its own row.  ``now`` is accepted so callers
    pass the time in; nothing here reads a clock.
    """
    out = []
    seen = set()
    for i, d in enumerate(_items(sessions)):
        row = _session_row(d, i)
        sid = row["open"]["id"]
        if sid:
            if sid in seen:
                continue
            seen.add(sid)
        out.append(row)
    for i, d in enumerate(_items(jobs)):
        out.append(_job_row(d, i))
    for i, d in enumerate(_items(agents)):
        out.append(_agent_row(d, i))
    out.sort(key=_order)
    return out


def panel_rows(home=None):
    import gt_ui_attach
    att = gt_ui_attach.Attacher(home=home)
    ok = att._agents()[1]
    sessions = att.list_sessions(with_model=True)
    return {"rows": rows(sessions, now=time.time()), "source": "agents" if ok else "registry"}
