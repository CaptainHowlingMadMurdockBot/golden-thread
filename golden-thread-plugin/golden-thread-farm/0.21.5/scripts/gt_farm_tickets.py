#!/usr/bin/env python3
"""gt_farm_tickets -- the model calls of one DART job, one file each, counted on disk. A library: no CLI, no network.

A job may make call_limit(job) calls: the owner's `dart.job_calls` (default LIMIT), or `dart.agent_job_calls` (default
AGENT_LIMIT) for a multi-step job, one holding a ticket a tool run took (admit's `agent`). Both are read from
~/.claude/vault-config.json at each call (gt_settings.py keeps them locked; only a person raises one). Just before a call, take(job, engine) creates <root>/dart-jobs/<job>/calls/<n> with
O_CREAT|O_EXCL, so ticket n is made once whoever asks, and syncs the file and every folder that leads to it: a restart,
a crash or a second run cannot make an extra call. A ticket is removed only by the one that made it, and only when it
is certain nothing was sent (give_back); an answer that was merely lost keeps its ticket.

    take(job, engine) -> n or None            used(job) -> [{"n", "engine", "at"}, ..]
    give_back(job, n) -> bool                 mark_broken(job, engine) / broken(job) -> {engine, ..}
    mark_empty(job, engine) / emptied(job) -> {engine, ..}
    configured(agent) / call_limit(job, agent) -> int

`root` defaults to ~/.claude/golden-thread/farm. ValueError: not a job id. OSError: the ticket could not be made or
synced, so the caller sends nothing."""
import json
import os
import re
import secrets
import stat
import time

LIMIT = 100                       # an ordinary job's calls when dart.job_calls does not say
AGENT_LIMIT = 350                 # a multi-step job's, when dart.agent_job_calls does not say
MAX_LIMIT = 1000                  # the most either setting takes (gt_settings.py holds the same)
_JOB = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,80}\Z")
_ENGINE = re.compile(r"\A[A-Za-z0-9._@:-]{1,80}\Z")
_NUMBER = re.compile(r"\A[1-9][0-9]{0,3}\Z")
_MARK = "e-"                      # a broken-engine mark's name: never "." or "..", whatever the engine is called
_EMPTY = "m-"                     # an engine that answered with nothing usable: asked again only as a last resort
_MAX_BYTES = 4096


def _root(root):
    return os.path.abspath(root or os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm"))


def _job_dir(job, root):
    if not isinstance(job, str) or not _JOB.match(job):
        raise ValueError("not a job id")
    return os.path.join(_root(root), "dart-jobs", job)


def _sync_dir(path):
    if os.name == "nt":                     # Windows has no way to sync a folder
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _own_dir(path):
    """`path` is a real folder, never a link to one; a missing one raises OSError too."""
    if not stat.S_ISDIR(os.lstat(path).st_mode):
        raise OSError("not a folder: %s" % path)


def _make(folder, root):
    """Make `folder` (and what leads to it) 0700 and put every new or job-owned name on disk. The folders from the
    farm's own up are synced on every call, not only when made here: another process may have made one and not yet
    synced it."""
    missing, path = [], folder
    while not os.path.isdir(path) and os.path.dirname(path) != path:
        missing.append(path)
        path = os.path.dirname(path)
    below = []                                  # the farm folder and each one under it, down to `folder`
    path = folder
    while path != root:
        below.insert(0, path)
        path = os.path.dirname(path)
    for path in [p for p in reversed(missing) if p not in below]:      # the farm folder and what leads to it
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
    for path in below:                          # checked one by one, so nothing is ever made through a link
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            _own_dir(path)
    todo = [os.path.dirname(p) for p in below] + [os.path.dirname(root)] + [os.path.dirname(p) for p in missing]
    for path in dict.fromkeys(todo):
        _sync_dir(path)


def configured(agent=False):
    """-> the owner's limit from ~/.claude/vault-config.json; the default when it cannot be read or is not a whole
    number from 1 to MAX_LIMIT."""
    key, default = ("dart.agent_job_calls", AGENT_LIMIT) if agent else ("dart.job_calls", LIMIT)
    try:
        with open(os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json"), encoding="utf-8") as fh:
            value = json.load(fh)[key].strip()
        if len(value) <= 4 and value.isascii() and value.isdigit() and 1 <= int(value) <= MAX_LIMIT:
            return int(value)
    except Exception:                       # a config that cannot be read never lifts the limit
        pass
    return default


def _numbers(calls):
    """-> the names of the tickets in `calls`."""
    try:
        return {x for x in os.listdir(calls) if _NUMBER.match(x)}
    except OSError:
        return set()


def call_limit(job, root=None, agent=False):
    """-> the calls `job` may make. `agent`: the call being asked for is a tool run's."""
    calls = os.path.join(_job_dir(job, root), "calls")
    if not agent:
        for name in _numbers(calls):
            ticket = _read_json(os.path.join(calls, name))
            if isinstance(ticket, dict) and ticket.get("agent") is True:
                agent = True
                break
    return configured(agent)


def take(job, engine, limit=None, root=None):
    """-> the number of a new ticket (the lowest free one up to `limit`), on disk when this returns; None when the job
    has none left."""
    calls = os.path.join(_job_dir(job, root), "calls")
    if not isinstance(engine, str) or not _ENGINE.match(engine):
        raise ValueError("not an engine name")
    _make(calls, _root(root))
    limit = call_limit(job, root=root) if limit is None else limit
    if len(_numbers(calls)) >= limit:       # a limit lowered mid-job: a returned low number is no free call
        return None
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    for n in range(1, limit + 1):
        path = os.path.join(calls, str(n))
        try:
            fd = os.open(path, flags, 0o600)
        except FileExistsError:
            continue
        try:
            try:
                os.write(fd, (json.dumps({"n": n, "engine": engine,
                                          "at": time.strftime("%Y-%m-%dT%H:%M:%S")}) + "\n").encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            _sync_dir(calls)
        except OSError:                     # nothing goes out on a ticket that may not survive: not a call
            try:
                os.unlink(path)
            except OSError:
                pass
            raise
        return n
    return None


def used(job, root=None):
    """-> the job's tickets in order of n. One that cannot be read still counts, with engine ""."""
    calls = os.path.join(_job_dir(job, root), "calls")
    try:
        names = os.listdir(calls)
    except FileNotFoundError:
        return []
    out = []
    for n in sorted(int(x) for x in names if _NUMBER.match(x)):
        engine, at = "", ""
        try:
            fd = os.open(os.path.join(calls, str(n)), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                row = json.loads(os.read(fd, _MAX_BYTES).decode("utf-8"))
            finally:
                os.close(fd)
            if isinstance(row, dict):
                engine = row["engine"] if isinstance(row.get("engine"), str) else ""
                at = row["at"] if isinstance(row.get("at"), str) else ""
        except (OSError, ValueError):
            pass
        out.append({"n": n, "engine": engine, "at": at})
    return out


def give_back(job, n, root=None):
    """Remove ticket `n`, for its maker only, when nothing was sent on it. -> True when it is gone. A failure keeps
    the ticket: the job then has one call fewer, never one more."""
    calls = os.path.join(_job_dir(job, root), "calls")
    try:
        os.unlink(os.path.join(calls, str(int(n))))
        _sync_dir(calls)
    except OSError:
        return False
    return True


def mark_broken(job, engine, root=None, mark=_MARK):
    """Remember that `engine` cannot do this job (it answered with an error status). Best effort."""
    folder = os.path.join(_job_dir(job, root), "broken")
    if not isinstance(engine, str) or not _ENGINE.match(engine):
        return
    try:
        _make(folder, _root(root))
        os.close(os.open(os.path.join(folder, mark + engine),
                         os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600))
        _sync_dir(folder)
    except OSError:
        pass


def mark_empty(job, engine, root=None):
    """Remember that `engine` gave this job an empty or unusable answer. Best effort."""
    mark_broken(job, engine, root=root, mark=_EMPTY)


def emptied(job, root=None):
    """-> the engines that gave this job an empty or unusable answer."""
    return broken(job, root=root, mark=_EMPTY)


def broken(job, root=None, mark=_MARK):
    """-> the engines marked broken for this job."""
    folder = os.path.join(_job_dir(job, root), "broken")
    try:
        names = os.listdir(folder)
    except OSError:
        return set()
    return {x[len(mark):] for x in names if x.startswith(mark)}


def _read_json(path):
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            data = os.read(fd, _MAX_BYTES)
        finally:
            os.close(fd)
        return json.loads(data.decode("utf-8"))
    except Exception:
        return None


def _alive(pid):
    """True when a process with this pid exists."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError, ValueError):
        return False
    return True


def _publish(path, record):
    """Write `record` whole under `path`; True when published, False when the name already exists."""
    folder = os.path.dirname(path)
    tmp = os.path.join(folder, ".tmp-%d-%s" % (os.getpid(), secrets.token_hex(8)))
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o600)
    published = False
    try:
        try:
            os.write(fd, (json.dumps(record) + "\n").encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(tmp, path)
            published = True
        except FileExistsError:
            return False
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    _sync_dir(folder)
    return published


def _valid_end(calls, name, disp):
    edata = _read_json(os.path.join(calls, name + ".end"))
    return (isinstance(edata, dict) and isinstance(disp, str) and bool(disp)
            and edata.get("dispatch") == disp)


def admit(job, engine, via, ask="", sha="", conn="", limit=None, root=None, agent=False):
    if not isinstance(engine, str) or not _ENGINE.match(engine):
        raise ValueError("not an engine name")
    if via not in ("lotr", "direct"):
        raise ValueError("via must be lotr or direct")
    job_dir = _job_dir(job, root)
    calls = os.path.join(job_dir, "calls")
    _make(calls, _root(root))
    closed_path = os.path.join(job_dir, "closed")
    dispatch = secrets.token_hex(8)
    limit = call_limit(job, root=root, agent=agent) if limit is None else limit
    for _ in range(20):
        taken = _numbers(calls)
        for n in range(1, limit + 1) if len(taken) < limit else ():
            if str(n) in taken:
                continue
            rec = {"n": n, "engine": engine, "via": via, "conn": conn,
                   "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "ask": ask, "sha": sha,
                   "dispatch": dispatch, "pid": os.getpid()}
            if agent:
                rec["agent"] = True
            ticket = os.path.join(calls, str(n))
            if not _publish(ticket, rec):
                continue
            if os.path.lexists(closed_path):
                try:
                    os.unlink(ticket)
                except OSError:
                    pass
                try:
                    _sync_dir(calls)
                except OSError:
                    pass
                return (None, "closed")
            return (n, dispatch)
        st = status(job, root=root, limit=limit)
        if st != "available":
            return (None, st)
    return (None, "full")


def status(job, root=None, limit=None):
    job_dir = _job_dir(job, root)
    closed_path = os.path.join(job_dir, "closed")
    calls = os.path.join(job_dir, "calls")
    while True:
        if os.path.lexists(closed_path):
            return "closed"
        try:
            names = os.listdir(calls)
        except OSError:
            names = []
        numbered = sorted((x for x in names if _NUMBER.match(x)), key=int)
        if len(numbered) < (call_limit(job, root=root) if limit is None else limit):
            return "available"
        flying = 0
        again = False
        for name in numbered:
            tpath = os.path.join(calls, name)
            t = _read_json(tpath)
            if not isinstance(t, dict):
                if not os.path.lexists(tpath):
                    again = True
                    break
                continue                       # cannot be parsed: spent
            disp = t.get("dispatch")
            if _valid_end(calls, name, disp):
                continue
            if _alive(t.get("pid")):
                flying += 1
                continue
            t2 = _read_json(tpath)
            if not isinstance(t2, dict):
                if not os.path.lexists(tpath):
                    again = True
                    break
                continue
            if t2.get("dispatch") != disp:
                again = True
                break
        if again:
            continue
        return "full" if flying else "exhausted"


def end(job, n, outcome, root=None):
    if outcome not in ("reply", "lost"):
        raise ValueError("outcome must be reply or lost")
    calls = os.path.join(_job_dir(job, root), "calls")
    try:
        name = str(int(n))
    except (ValueError, TypeError):
        return False
    if not _NUMBER.match(name):
        return False
    t = _read_json(os.path.join(calls, name))
    if not isinstance(t, dict):
        return False
    disp = t.get("dispatch")
    if not isinstance(disp, str) or not disp:
        return False
    try:
        return _publish(os.path.join(calls, name + ".end"),
                        {"dispatch": disp, "outcome": outcome,
                         "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    except FileNotFoundError:
        return False


def inflight(job, root=None):
    calls = os.path.join(_job_dir(job, root), "calls")
    try:
        names = os.listdir(calls)
    except OSError:
        return []
    out = []
    for name in sorted((x for x in names if _NUMBER.match(x)), key=int):
        t = _read_json(os.path.join(calls, name))
        if not isinstance(t, dict):
            continue
        if _valid_end(calls, name, t.get("dispatch")):
            continue
        if _alive(t.get("pid")):
            out.append(t)
    return out


def close(job, result, code, root=None):
    job_dir = _job_dir(job, root)
    _make(job_dir, _root(root))
    closed_path = os.path.join(job_dir, "closed")
    rec = {"result": result, "code": code, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if _publish(closed_path, rec):
        winning = rec
    else:
        winning = _read_json(closed_path)
        if not isinstance(winning, dict):
            winning = rec
    return (winning, inflight(job, root=root))
