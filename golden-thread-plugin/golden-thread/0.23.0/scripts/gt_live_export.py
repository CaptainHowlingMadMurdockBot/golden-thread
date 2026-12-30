#!/usr/bin/env python3
"""gt_live_export -- the collector of the phone's GT Live data (draft 5 §3.2). A child process of gt_live_gate.

One JSON request on stdin: {"want": {terminal id: {"sid", "transcript", "cwd"}, at most 20}, "literals": [...]}.
One answer on stdout: {"sessions": [S, ...]} or {"off": "locks"|"input"}. It runs no program and writes nothing.
Which session is which comes only from the binding the session's own hook recorded. The session's name and status
(owner, 2026-12-05) are looked up in ~/.claude/sessions by the sessionId each file CONTAINS; no pid is read, tested
or trusted, and the two words decide nothing: not whether a session is served, not whether it is locked. When two
files name one session the newer one wins; a killed terminal can leave an old status until the hook drops its row.

The cleaning is gt_live_data's, so the phone and the console page have one source of it. A session is "locked" (no
other field leaves) when its own registry file, its own tool calls or its working folder name a locked project;
"unknown" when an input for it could not be read. The whole answer is "off" when the lock marks cannot be read.
"""
import glob
import json
import os
import re
import sys

import gt_live_data as L

MAX_WANT = 20
MAX_REQUEST = 128 * 1024
MAX_ANSWER = 248 * 1024
MAX_ROW = 6000
MAX_REGISTRY = 1024 * 1024
_TID = re.compile(r"t-[0-9a-f]{16}\Z")
_SID = re.compile(r"[A-Za-z0-9-]{8,64}\Z")


class Off(Exception):
    pass


class Unknown(Exception):
    pass


def _request(raw):
    d = json.loads(raw)
    want, literals = d["want"], d["literals"]
    if not isinstance(want, dict) or len(want) > MAX_WANT or not isinstance(literals, list) \
            or not all(isinstance(x, str) for x in literals):
        raise ValueError("shape")
    for tid, b in want.items():
        if not _TID.match(tid) or not isinstance(b, dict) or set(b) != {"sid", "transcript", "cwd"} \
                or not all(isinstance(v, str) and v for v in b.values()) or not _SID.match(b["sid"]):
            raise ValueError("shape")
    return want, literals


def _vault(home):
    """-> (vault or None, vault view on). Off when the config exists and cannot be read."""
    path = os.path.join(home, ".claude", "vault-config.json")
    if not os.path.lexists(path):
        return None, False
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
        value = cfg.get("vault_path")
        view = cfg.get("ui_vault_view", "on") == "on"
        if value is None or value == "":
            return None, view
        return os.path.realpath(os.path.expanduser(value)), view
    except (OSError, ValueError, AttributeError, TypeError):
        raise Off("locks")


def _projects(vault):
    """-> (plain project names, every locked folder name whatever its spelling). Off when it cannot be told."""
    root = os.path.join(vault, "Projects")
    locked = set()
    try:
        for n in os.listdir(root):
            d = os.path.join(root, n)
            if not os.path.isdir(d):
                continue
            try:
                os.lstat(os.path.join(d, ".gt-locked"))
            except FileNotFoundError:
                continue
            locked.add(n)
    except OSError:
        raise Off("locks")
    return [n for n in L.projects_of(vault)[0] if n not in locked], locked


def _registry(vault):
    """-> the registry folder's file names. Absent: none. There and not listable: off."""
    folder = os.path.join(vault, "Projects", "golden-thread", "sessions")
    try:
        return folder, sorted(os.listdir(folder))
    except FileNotFoundError:
        return folder, []
    except OSError:
        raise Off("locks")


def _registration(folder, files, sid, locked, shut_rx):
    """-> (project or None, locked). Every registry file of this session is read."""
    project = None
    for n in files:
        if not (n == sid + ".md" or (n.startswith(sid + "_") and n.endswith(".md"))):
            continue
        path = os.path.join(folder, n)
        try:
            if os.lstat(path).st_size > MAX_REGISTRY:
                raise Unknown()
            text = L.read_tail(path, MAX_REGISTRY)
        except OSError:
            raise Unknown()
        got = L.registration_of(text)
        named = set(re.findall(r"(?m)^project: *(.+?)\s*$", text)) | ({got[1]} if got and got[1] else set())
        if any(L.locked_name(n, locked) for n in named) or (shut_rx and shut_rx.search(text)):
            return None, True
        if got and got[1]:
            project = got[1]
    return project, False


def _records(home, sid, path):
    """-> (records, last change) of the transcript the hook named, after the checks of draft 5 §3.1."""
    parent = os.path.dirname(path)
    if path != os.path.normpath(path) or not os.path.isabs(path) or os.path.basename(path) != sid + ".jsonl" \
            or os.path.islink(parent) \
            or os.path.realpath(os.path.dirname(parent)) != os.path.realpath(os.path.join(home, ".claude", "projects")):
        raise Unknown()
    try:
        text = L.read_tail(path)
        last = int(os.lstat(path).st_mtime)
    except OSError:
        raise Unknown()
    lines = text.split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    out = []
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            o = json.loads(line)
        except (ValueError, RecursionError):
            if i in (0, len(lines) - 1):                    # cut by the tail, or half written
                continue
            raise Unknown()
        if isinstance(o, dict):
            out.append(o)
    return out, max(last, 0)


def names_by_sid(home):
    """-> {sessionId: (name, status)} from ~/.claude/sessions, newest file per session. Display only."""
    best = {}
    for f in glob.glob(os.path.join(glob.escape(home), ".claude", "sessions", "*.json")):
        try:
            d = json.loads(L.read_tail(f, 64 * 1024))
            sid = d["sessionId"]
            at = d.get("updatedAt")
            at = at if isinstance(at, (int, float)) and not isinstance(at, bool) else os.lstat(f).st_mtime * 1000
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            continue
        if isinstance(sid, str) and (sid not in best or at >= best[sid][0]):
            best[sid] = (at, d.get("name"), d.get("status"))
    return {k: (v[1], v[2]) for k, v in best.items()}


def _fit(value, cap):
    """A display string within its wire bound (it was cleaned; a cut here is the last step)."""
    s = value.encode("utf-8", "replace").decode("utf-8")
    return s if len(s) <= cap else s[:cap - 1] + "…"


def _row(r):
    out = [r[0], _fit(r[1], MAX_ROW), r[2]]
    if r[0] == "asked":
        out.append({"options": [_fit(x, 80) for x in r[3]["options"][:4]], "got": _fit(r[3]["got"], 200)})
    elif len(r) > 3:
        out.append(r[3])
    return out


def _session(home, tid, b, ctx):
    names, locked, view, rx, shut_rx, reg_folder, reg_files, words = ctx
    sid = b["sid"]
    project, shut = _registration(reg_folder, reg_files, sid, locked, shut_rx) if reg_folder else (None, False)
    if shut or (shut_rx and shut_rx.search(b["cwd"])):
        return {"id": tid, "state": "locked"}
    records, last = _records(home, sid, b["transcript"])
    if L.guess_touched(records, shut_rx):
        return {"id": tid, "state": "locked"}
    how = "recorded"
    if not view or project not in names:
        project = None
    if not project:
        project, n = L.guess_project(records, names if view else [], rx)
        project = project if view and project in names else None
        how = "guess: the files it touched (%d)" % n if project else "no project found"
    stats = L.stats(records)
    name, status = words.get(sid, (None, None))
    return {"id": tid, "state": "ok", "name": _fit(L.clean(name or "(no name)", 60), 60),
            "status": _fit(L.clean(status or "unknown", 20), 20), "project": project, "how": _fit(how, 60),
            "folder": _fit(L.clean(L.tilde(b["cwd"], home), 120), 120), "last_at": last,
            "prompt": _fit(stats["prompt"], 140), "model": _fit(stats["model"], 40),
            "actions": min(stats["actions"], 1000000), "rows": [_row(r) for r in L.console(records, ends=False)],
            "cut": 0}


def _size(obj):
    return len(json.dumps(obj, sort_keys=True))             # the ASCII form the gate seals


def fit(answer, cap=MAX_ANSWER):
    """Under `cap`: the session with the most row bytes loses its oldest row; none left means "omitted"."""
    total = _size(answer)
    sizes = {s["id"]: [_size(r) + 2 for r in s["rows"]] for s in answer["sessions"] if s.get("rows")}
    by_id = {s["id"]: s for s in answer["sessions"]}
    while total > cap - 1024 and sizes:
        tid = max(sizes, key=lambda i: sum(sizes[i]))
        total -= sizes[tid].pop(0)
        s = by_id[tid]
        s["rows"].pop(0)
        s["cut"] = min(s["cut"] + 1, 100000)
        if not s["rows"]:
            s["state"] = "omitted"
            del sizes[tid]
    return answer


def collect(home, want):
    vault, view = _vault(home)
    names, locked, folder, files = [], set(), None, []
    if vault:
        names, locked = _projects(vault)
        folder, files = _registry(vault)
    words = names_by_sid(home)
    ctx = (names, locked, view, L._matcher(names), L.lock_matcher(locked), folder, files, words)
    out = []
    for tid in sorted(want):
        try:
            out.append(_session(home, tid, want[tid], ctx))
        except Exception:                                   # noqa: BLE001 -- one session's inputs: that one only
            out.append({"id": tid, "state": "unknown"})
    return fit({"sessions": out})


def main(stdin=None, stdout=None, home=None):
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    try:
        try:
            want, literals = _request(stdin.read(MAX_REQUEST))
        except (ValueError, KeyError, TypeError, RecursionError):
            raise Off("input")
        L.LITERALS = tuple(x for x in literals if x)
        answer = collect(home or os.path.expanduser("~"), want)
    except Off as exc:
        answer = {"off": str(exc)}
    stdout.write(json.dumps(answer, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
