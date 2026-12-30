"""Rows for the read-only GT Live jobs page."""

import base64
import contextlib
import importlib
import inspect
import json
import math
import os
import re
import stat
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gt_farm_link


def _clean(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("expected a string")
    return "".join(char for char in value if char.isprintable())[:120]


def _builder(value):
    """Return an engine or model name when it is a plain builder name.

    A builder is a short name of letters, digits and a few safe marks;
    a status line such as "who's next: no local engine ..." is not one.
    """
    if not isinstance(value, str):
        return None
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,119}", value):
        return value
    return None


STALL_S = 2400
_WINDOW = 48 * 60 * 60
_FILE_CAP = 1_000_000
_LOG_TAIL = 1_500_000
_MAX_DART = 50
_NEXT_LABELS = ("tests written", "in review", "rejected", "ready to merge",
                "needs you", "accepted", "committed")
# Windows has none of these flags and no dir_fd: jobs() then finds no DART rows (it catches the open's error).
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
# O_NONBLOCK keeps a planted FIFO from hanging the page.
_FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


@contextlib.contextmanager
def _folder(path, dir_fd=None):
    fd = os.open(path, _DIR_FLAGS, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


def _read_json(name, dir_fd):
    """Return (value, mtime) for a small regular file; raise otherwise."""
    fd = os.open(name, _FILE_FLAGS, dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("not a regular file")
        data = handle.read(_FILE_CAP + 1)
    if len(data) > _FILE_CAP:
        raise ValueError("file too large")
    return json.loads(data.decode("utf-8")), info.st_mtime


_VERDICT_CHARS = 3000
_CONSOLE_CHARS = 8000


def _read_text(name, dir_fd):
    """Return the text of a small regular file; raise otherwise."""
    fd = os.open(name, _FILE_FLAGS, dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("not a regular file")
        data = handle.read(_FILE_CAP + 1)
    if len(data) > _FILE_CAP:
        raise ValueError("file too large")
    return data.decode("utf-8", errors="replace")


def _console(job_fd, result):
    """Plain text of what one DART job did, read only from its own folder."""
    try:
        lines = []
        try:
            with _folder("replies", job_fd) as replies_fd:
                verdicts = []
                for name in os.listdir(replies_fd):
                    match = re.fullmatch(r"([0-9]+)\.verdict", name)
                    if not match:
                        continue
                    info = os.stat(name, dir_fd=replies_fd, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    verdicts.append((int(match.group(1)), name))
                verdicts.sort()
                for number, name in verdicts:
                    try:
                        text = _read_text(name, replies_fd)[:_VERDICT_CHARS]
                    except Exception:
                        continue
                    lines.append("round %d" % number)
                    lines.extend(text.splitlines())
        except Exception:
            pass
        if isinstance(result, str) and result:
            lines.append("result: %s" % result)
        text = "\n".join(_clean(line) for line in lines)
        return text[-_CONSOLE_CHARS:]
    except Exception:
        return ""


def _built_by(rounds):
    """Return the builder of a job: the first passing round, else the last one."""
    candidates = []
    for entry in rounds:
        if not isinstance(entry, dict):
            continue
        engine = _builder(entry.get("engine"))
        if engine is None:
            continue
        candidates.append((entry.get("passed") is True, engine))
    for passed, engine in candidates:
        if passed:
            return engine
    return candidates[-1][1] if candidates else None


def _log_records(path):
    """Map job_id to (engine, rounds, built_by) using the tail of the DART log."""
    found = {}
    try:
        fd = os.open(path, _FILE_FLAGS)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                return found
            # Start one byte early so that a whole first line is not dropped.
            offset = max(0, info.st_size - _LOG_TAIL - 1)
            handle.seek(offset)
            data = handle.read(_LOG_TAIL + 1)
    except Exception:
        return found
    lines = data.split(b"\n")
    if offset:
        lines = lines[1:]
    for line in lines:
        try:
            record = json.loads(line.decode("utf-8"))
            job_id = record["job_id"]
            rounds = record["rounds"]
            if not isinstance(job_id, str) or not isinstance(rounds, list):
                continue
            engine = rounds[-1].get("engine") if rounds else None
            engine = _clean(engine) if isinstance(engine, str) else None
            found[job_id] = (engine, len(rounds), _built_by(rounds))
        except Exception:
            continue
    return found


def _next_labels(path):
    """Map a hold name to its latest label using the tail of next.jsonl."""
    found = {}
    try:
        fd = os.open(path, _FILE_FLAGS)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                return found
            # Start one byte early so that a whole first line is not dropped.
            offset = max(0, info.st_size - _LOG_TAIL - 1)
            handle.seek(offset)
            data = handle.read(_LOG_TAIL + 1)
    except Exception:
        return found
    lines = data.split(b"\n")
    if offset:
        lines = lines[1:]
    for line in lines:
        try:
            record = json.loads(line.decode("utf-8"))
            held, label = record["held"], record["next"]
            if isinstance(held, str) and isinstance(label, str):
                found[held] = label
        except Exception:
            continue
    return found


def _held_status(result, labels):
    """Return what happens next for a held job.

    "needs you" is kept for the cases where the owner must act: the tree
    moved, or the result has no apply command. A held job with no recorded
    label is waiting for review by the session, so it is "in review".
    """
    if result.startswith("held: tree moved;"):
        return "needs you"
    if " then run dart_step.py --apply " not in result:
        return "needs you"
    path = result.rsplit(" --apply ", 1)[1]
    label = labels.get(os.path.basename(path))
    return label if label in _NEXT_LABELS else "in review"


def _applied_result(result):
    """Return the committed result for an applied held job, if present."""
    if " --apply " not in result:
        return None
    path = result.rsplit(" --apply ", 1)[1].strip()
    if not os.path.isabs(path) or not os.path.basename(path).endswith(".held"):
        return None
    try:
        fd = os.open(os.path.join(path, "applied.json"), _FILE_FLAGS)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > _FILE_CAP:
                return None
            chunks = []
            size = 0
            while size <= _FILE_CAP:
                chunk = os.read(fd, min(65536, _FILE_CAP + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
            if size > _FILE_CAP:
                return None
            applied = json.loads(b"".join(chunks).decode("utf-8"))
        finally:
            os.close(fd)
    except Exception:
        return None
    if not isinstance(applied, dict):
        return None
    value = applied.get("result")
    return value if isinstance(value, str) and value.startswith("committed") else None


def _numbered(dir_fd):
    """Names of the regular files in a folder that are plain numbers."""
    return [
        name for name in os.listdir(dir_fd)
        if re.fullmatch(r"[0-9]+", name)
        and stat.S_ISREG(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode)
    ]


def _live_progress(job_fd, job_id):
    """Engine and round count for a running job that is not in the log yet."""
    engine, rounds = None, 0
    try:
        base = os.path.expanduser("~/.claude/golden-thread/farm/dart-jobs")
        with _folder(base) as base_fd, _folder(job_id, base_fd) as farm_fd, \
                _folder("calls", farm_fd) as calls_fd:
            numbers = _numbered(calls_fd)
            if numbers:
                call, _ = _read_json(max(numbers, key=int), calls_fd)
                if isinstance(call.get("engine"), str):
                    engine = _clean(call["engine"])
    except Exception:
        pass
    try:
        with _folder("replies", job_fd) as replies_fd:
            rounds = len(_numbered(replies_fd))
    except Exception:
        pass
    return engine, rounds


def _alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    return True


def _dart_stage(item):
    """The stage gt_active_data gives a DART item (as the DART table shows it), or None."""
    try:
        stage = importlib.import_module("gt_active_data").dart_stage(
            os.path.expanduser("~"), item)
    except Exception:
        return None
    return _clean(stage) if isinstance(stage, str) and stage else None


def _status(code, result):
    """Map an exit code and its result text to a display status."""
    text = result if isinstance(result, str) else ""
    if type(code) is not int:
        return "failed"
    if code == 0:
        # A held run is finished history, not something waiting on the owner.
        return "held" if text.startswith("held") else "done"
    if code == 1:
        return "cancelled" if text.startswith("cancelled") else "failed"
    return {3: "not run", 5: "blocked"}.get(code, "failed")


def _dart_row(job_id, job_fd, info, records, now, labels):
    """Return a display row for one DART job, or None when it has no name.

    The row names its type ("DART") and the builder that made the job.
    """
    run, run_time = _read_json("run.json", job_fd)
    name = run["name"]
    if not isinstance(name, str):
        return None
    times = [info.st_mtime, getattr(info, "st_birthtime", None), run_time]

    pid, beat_end = None, None
    try:
        beat, beat_time = _read_json("heartbeat", job_fd)
        times.append(beat_time)
        beat_end = beat_time
        pid = beat.get("pid")
        at = beat.get("at")
        if type(at) in (int, float) and math.isfinite(at) and at > 0:
            times.append(at)
            beat_end = at
    except Exception:
        pass

    project = None
    try:
        job, _ = _read_json("job.json", job_fd)
        value = job.get("project")
        if isinstance(value, str) and value:
            project = _clean(value)
    except Exception:
        pass

    result, end = None, None
    next_status = None
    try:
        done, end = _read_json("done.json", job_fd)
    except FileNotFoundError:
        status = "running" if _alive(pid) else "stopped"
        if status == "running" and beat_end is not None and now - beat_end > STALL_S:
            status = "stalled"
        if status == "stopped":
            end = beat_end if beat_end is not None else info.st_mtime
    else:
        times.append(end)
        raw = done.get("result")
        status = _status(done.get("code"), raw)
        if isinstance(raw, str):
            result = _clean(raw)
        if status == "held":
            applied = _applied_result(raw)
            if applied is None:
                next_status = _held_status(raw, labels)
            else:
                status = "committed"
                result = _clean(applied)

    started = min(t for t in times if t is not None and t > 0)
    active = status in ("running", "stalled")
    stage = _dart_stage(name) if status in ("running", "stalled", "stopped") else None
    if stage == "queued" and status in ("running", "stalled", "stopped"):
        # in process, only waiting for its next stage to be picked up
        status = "waiting"
    if status == "stopped" and stage != "queued":
        stage = None
    if job_id in records:
        engine, rounds, built_by = records[job_id]
    elif active:
        engine, rounds = _live_progress(job_fd, job_id)
        built_by = _builder(engine)
    else:
        engine, rounds = None, 0
        built_by = None
    console = _console(job_fd, result)
    return {
        "id": job_id,
        "kind": "dart",
        "type": "DART",
        "name": _clean(name),
        "status": next_status or status,
        "stage": stage,
        "project": project,
        "engine": engine,
        "built_by": built_by,
        "route": None,
        "outcome": status,
        "reason": None,
        "result": result,
        "rounds": rounds,
        "started": started,
        "seconds": max(0, (now if active else end) - started),
        "beat_age": max(0, int(now - beat_end)) if active and beat_end is not None else None,
        "active": active,
        "console": console,
    }


def _dart_jobs(dart_run, dart_log, now):
    """Return DART rows; read-only, and a bad folder is skipped.

    Each row names its type ("DART") and the builder that made the job.
    """
    rows = []
    try:
        with _folder(dart_run) as run_fd:
            records = _log_records(dart_log)
            labels = _next_labels(
                os.path.join(os.path.dirname(dart_log), "next.jsonl"))
            for job_id in os.listdir(run_fd):
                try:
                    if (not job_id.isprintable()
                            or not re.fullmatch(r".+\.[0-9a-fA-F]+", job_id)):
                        continue
                    info = os.stat(job_id, dir_fd=run_fd, follow_symlinks=False)
                    if (not stat.S_ISDIR(info.st_mode)
                            or abs(now - info.st_mtime) > _WINDOW):
                        continue
                    with _folder(job_id, run_fd) as job_fd:
                        row = _dart_row(job_id, job_fd, info, records, now,
                                        labels)
                    if row is not None:
                        rows.append(row)
                except Exception:
                    continue
        order = {"running": 0, "stalled": 0, "waiting": 1}
        rows.sort(key=lambda row: (order.get(row["status"], 2), -row["started"]))
    except Exception:
        return []
    return rows[:_MAX_DART]


def jobs(root=None, dart_run=None, dart_log=None, now=None):
    """Return DART and farm rows, active ones first; never let failures escape.

    DART rows are always collected, even when only a farm root is given.
    The returned order is active DART rows, active farm rows, inactive
    DART rows, then inactive farm rows, each group keeping the order its
    collector produced.
    """
    dart_rows = []
    try:
        if dart_run is None:
            dart_run = os.path.expanduser("~/.gt-scratch/keep/dart/run")
        if dart_log is None:
            dart_log = os.path.expanduser("~/gt-worktrees/tools/jobs.jsonl")
            if not os.path.exists(dart_log):
                dart_log = os.path.expanduser("~/.gt-scratch/keep/dart/jobs.jsonl")
        dart_rows = _dart_jobs(dart_run, dart_log,
                               time.time() if now is None else now)
    except Exception:
        dart_rows = []
    farm_rows = _farm_jobs(root)
    return ([row for row in dart_rows if row.get("active")]
            + [row for row in farm_rows if row.get("active")]
            + [row for row in dart_rows if not row.get("active")]
            + [row for row in farm_rows if not row.get("active")])


def job_items(rows, dart_run=None):
    """Group DART tries into one row per project and item; never change the job rows."""
    try:
        if dart_run is None:
            dart_run = os.path.expanduser("~/.gt-scratch/keep/dart/run")

        def text(value):
            return _clean(value) if isinstance(value, str) else None

        tries = []
        for position, row in enumerate(rows if isinstance(rows, list) else []):
            if not isinstance(row, dict) or row.get("kind") != "dart":
                continue
            job_id, name = row.get("id"), row.get("name")
            if not isinstance(job_id, str) or not isinstance(name, str):
                continue

            job = {}
            try:
                with _folder(dart_run) as run_fd, \
                        _folder(job_id, run_fd) as job_fd:
                    value, _ = _read_json("job.json", job_fd)
                    if isinstance(value, dict):
                        job = value
            except Exception:
                pass

            tests = job.get("write_tests") is True or bool(
                re.search(r"-(?:t|tests[0-9]*)$", name))
            item = job.get("item")
            if not isinstance(item, str):
                item = name[4:] if name.startswith("row-") else name
                item = re.sub(r"-(?:t|tests[0-9]*|[0-9]+)$", "", item)

            build_id = job.get("build_id")
            if not (isinstance(build_id, str)
                    and re.fullmatch(r"B-[0-9a-f]{6}", build_id)):
                build_id = ""

            project = text(row.get("project"))
            tries.append({
                "row": row,
                "position": position,
                "project": project,
                "item": text(item),
                "build_id": build_id,
                "tests": tests,
            })

        # A name such as awayrelay2 loses its glued-on digits only when
        # awayrelay is independently present in the same project.
        known = {}
        for entry in tries:
            known.setdefault(entry["project"], set()).add(entry["item"])
        for entry in tries:
            match = re.fullmatch(r"(.+?)[0-9]+", entry["item"] or "")
            if match and match.group(1) in known.get(entry["project"], set()):
                entry["item"] = match.group(1)

        grouped, order = {}, []
        for entry in tries:
            key = (entry["project"], entry["item"])
            if key not in grouped:
                grouped[key] = []
                order.append(key)
            grouped[key].append(entry)

        def started(entry):
            value = entry["row"].get("started")
            if (type(value) in (int, float) and math.isfinite(value)):
                return (0, value, entry["position"])
            return (1, entry["position"], entry["position"])

        result = []
        for project, item in order:
            members = sorted(grouped[(project, item)], key=started)
            jobs_out = []
            for entry in members:
                row = entry["row"]
                seconds = row.get("seconds")
                if type(seconds) not in (int, float) or not math.isfinite(seconds):
                    seconds = 0
                rounds = row.get("rounds")
                if type(rounds) is not int:
                    rounds = 0
                jobs_out.append({
                    "id": text(row.get("id")),
                    "name": text(row.get("name")),
                    "status": text(row.get("status")),
                    "engine": text(row.get("engine")),
                    "result": text(row.get("result")),
                    "rounds": rounds,
                    "started": row.get("started"),
                    "seconds": seconds,
                    "tests": entry["tests"],
                })

            build_tries = [entry for entry in members
                           if not entry["tests"]]
            live_try = next(
                (entry for entry in members
                 if entry["row"].get("status") in ("running", "stalled")),
                None)
            needs_try = next(
                (entry for entry in members
                 if entry["row"].get("status") == "needs you"),
                None)
            committed_try = next(
                (entry for entry in reversed(build_tries)
                 if entry["row"].get("status") == "committed"),
                None)
            if live_try is not None:
                status = live_try["row"].get("status")
            elif needs_try is not None:
                status = "needs you"
            elif committed_try is not None:
                status = "committed"
            elif build_tries:
                status = build_tries[-1]["row"].get("status")
            else:
                status = members[-1]["row"].get("status")

            build_id = next(
                (entry["build_id"] for entry in reversed(members)
                 if entry["build_id"]), "")
            starts = [
                job["started"] for job in jobs_out
                if type(job["started"]) in (int, float)
                and math.isfinite(job["started"])
            ]
            result.append({
                "item": item,
                "build_id": build_id,
                "project": project,
                "status": text(status),
                "active": any(entry["row"].get("active") is True
                              for entry in members),
                "tries": len(members),
                "seconds": sum(job["seconds"] for job in jobs_out),
                "started": min(starts) if starts else None,
                "jobs": jobs_out,
            })
        return result
    except Exception:
        return []


_SESSION_PIECE = 256 * 1024
_SESSION_BLOCK = 256 * 1024
_SESSION_DEPTH = 16
_SESSION_AFTER = 8192
_SESSION_HELDOUT = "held-out test output is not shown"
_SESSION_SLOTS = {".packet": 0, None: 1, ".tests": 2, ".verdict": 3}


def _session_error(job_id, after, reason):
    """The answer for a refused or failed request: an error and no text."""
    return {
        "job": _clean(job_id) if isinstance(job_id, str) else None,
        "text": "",
        "next": after if isinstance(after, str) else "",
        "end": True,
        "running": False,
        "error": reason,
    }


def _session_scrub(scrub):
    """Turn the session scrub into one that takes one text and never cuts it.

    gt_ui_session.scrub_text(value, cap) cuts its INPUT only when the input is
    longer than cap. Redaction then swaps a whole line for a note, and that
    note is never cut. Here cap is always the full length of the text, so
    nothing is ever cut. A result that still carries the cut marker raises,
    so text is never lost without a word. A one-argument scrub is called as
    it is.
    """
    try:
        needed = [p for p in inspect.signature(scrub).parameters.values()
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
                  and p.default is p.empty]
        takes_cap = len(needed) >= 2
    except (TypeError, ValueError):
        takes_cap = False

    def run(text):
        if not takes_cap:
            return scrub(text)
        result = scrub(text, len(text))
        if (isinstance(result, str) and result.endswith(" [cut]")
                and not text.endswith(" [cut]")):
            raise ValueError("the scrub cut the text")
        return result

    return run


def _session_cursor(after):
    """Return (key, offset, sub) for a `next` value, None for the start; raise if bad."""
    if not isinstance(after, str) or len(after) > _SESSION_AFTER:
        raise ValueError("bad position")
    if after == "":
        return None
    value = json.loads(base64.urlsafe_b64decode(after.encode("ascii")).decode("utf-8"))
    if not isinstance(value, list) or len(value) != 6:
        raise ValueError("bad position")
    stage, number, slot, name, offset, sub = value
    for item in (stage, number, slot, offset, sub):
        if type(item) is not int or item < 0:
            raise ValueError("bad position")
    if not isinstance(name, str):
        raise ValueError("bad position")
    return (stage, number, slot, name), offset, sub


def _session_next(state):
    """Return the `next` value for a (key, offset, sub) position."""
    if state is None:
        return ""
    key, offset, sub = state
    data = json.dumps(list(key) + [offset, sub], separators=(",", ":"))
    return base64.urlsafe_b64encode(data.encode("utf-8")).decode("ascii")


def _session_line(text, scrub):
    """One whole line through _clean (in 120-character runs, nothing cut), then the scrub."""
    cleaned = "".join(_clean(text[start:start + 120])
                      for start in range(0, len(text), 120))
    result = scrub(cleaned)
    if not isinstance(result, str):
        raise ValueError("the scrub did not return text")
    return result.replace("\r", "").replace("\n", " ")


def _session_is_file(name, dir_fd):
    try:
        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except Exception:
        return False
    return stat.S_ISREG(info.st_mode)


def _session_tree(parent_fd, name, prefix, depth):
    """Paths of the regular files under one folder of the job; links are not followed."""
    found = []
    if depth > _SESSION_DEPTH:
        return found
    try:
        with _folder(name, parent_fd) as fd:
            for entry in sorted(os.listdir(fd)):
                if entry == "hidden" or entry.endswith(".heldout"):
                    continue
                try:
                    mode = os.stat(entry, dir_fd=fd, follow_symlinks=False).st_mode
                except Exception:
                    continue
                if stat.S_ISREG(mode):
                    found.append(prefix + (entry,))
                elif stat.S_ISDIR(mode):
                    found.extend(_session_tree(fd, entry, prefix + (entry,), depth + 1))
    except Exception:
        pass
    return found


def _session_parts(job_fd, done):
    """The parts of a job's session, in order.

    A part has a key that orders it, a label for its naming line, the path
    of its file inside the job folder (None for a notice), lines to put
    before its naming line and lines to put after it. Held-out output and
    the hidden folder are only seen as names; they are never opened.
    While the job runs only job.json, before.tests and the rounds are
    listed, so a position never moves past a round that is still to come.
    """
    parts = []

    def add(key, label, path, before=(), body=()):
        parts.append({"key": key, "label": label, "path": path,
                      "before": list(before), "body": list(body)})

    top_names = set(os.listdir(job_fd))
    top_files = {name for name in top_names if _session_is_file(name, job_fd)}
    reply_names, reply_files = set(), set()
    try:
        with _folder("replies", job_fd) as replies_fd:
            reply_names = set(os.listdir(replies_fd))
            reply_files = {name for name in reply_names
                           if _session_is_file(name, replies_fd)}
    except Exception:
        pass

    if "job.json" in top_files:
        add((0, 0, 0, ""), "job.json", ("job.json",))
    if "before.tests" in top_files:
        add((1, 0, 0, ""), "before.tests", ("before.tests",))
    elif "before.tests" in reply_files:
        add((1, 0, 0, ""), "before.tests", ("replies", "before.tests"))

    rounds = {}
    for where, names in ((("replies",), reply_files), ((), top_files)):
        for name in sorted(names):
            match = re.fullmatch(r"([0-9]+)(\.packet|\.tests|\.verdict)?", name)
            if not match:
                continue
            suffix = match.group(2)
            if suffix is None and not where:
                continue
            label = name if suffix else "%s (reply)" % name
            rounds.setdefault((int(match.group(1)), _SESSION_SLOTS[suffix]),
                              (label, where + (name,)))
    heldout = set()
    for name in top_names | reply_names:
        match = re.fullmatch(r"([0-9]+)\.heldout", name)
        if match:
            heldout.add(int(match.group(1)))
    with_verdict = {number for number, slot in rounds if slot == 3}
    for (number, slot), (label, path) in rounds.items():
        before = ()
        if slot == 3 and number in heldout:
            before = ("=== %d.heldout ===" % number, _SESSION_HELDOUT)
        add((2, number, slot, ""), label, path, before)

    if done:
        for number in heldout - with_verdict:
            add((2, number, 4, ""), "%d.heldout" % number, None,
                body=(_SESSION_HELDOUT,))
        if "pass" in top_files:
            add((3, 0, 0, ""), "pass", ("pass",))
        elif "pass" in top_names:
            for path in _session_tree(job_fd, "pass", ("pass",), 0):
                add((3, 0, 0, "/".join(path[1:])), "/".join(path), path)
        if "done.json" in top_files:
            before = ()
            if "hidden" in top_names or "hidden" in reply_names:
                before = ("=== hidden ===", _SESSION_HELDOUT)
            add((5, 0, 0, ""), "done.json", ("done.json",), before)

    parts.sort(key=lambda part: part["key"])
    return parts


def _session_open(job_fd, path):
    """Open one regular file inside the job folder; no link is followed."""
    opened = []
    try:
        current = job_fd
        for name in path[:-1]:
            current = os.open(name, _DIR_FLAGS, dir_fd=current)
            opened.append(current)
        fd = os.open(path[-1], _FILE_FLAGS, dir_fd=current)
    finally:
        for folder_fd in opened:
            os.close(folder_fd)
    handle = os.fdopen(fd, "rb")
    try:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("not a regular file")
    except Exception:
        handle.close()
        raise
    return handle


def _session_lines(handle, offset, settled):
    """Yield (line bytes, offset after it) for each whole line from offset.

    A last line with no line end is given only when the file is settled
    (nothing will be added to it); otherwise it waits for a later call.
    """
    pending = []
    position = offset
    while True:
        chunk = handle.read(_SESSION_BLOCK)
        if not chunk:
            break
        rows = chunk.split(b"\n")
        if len(rows) == 1:
            pending.append(chunk)
            continue
        pending.append(rows[0])
        line = b"".join(pending)
        pending = []
        position += len(line) + 1
        yield line, position
        for row in rows[1:-1]:
            position += len(row) + 1
            yield row, position
        if rows[-1]:
            pending.append(rows[-1])
    tail = b"".join(pending)
    if tail and settled:
        yield tail, position + len(tail)


def _session_read(job_id, job_fd, cursor, scrub):
    """Build one piece of the session of an opened job folder."""
    try:
        _read_json("done.json", job_fd)
        done = True
    except Exception:
        done = False
    parts = _session_parts(job_fd, done)
    out = []
    used = 0
    full = False
    state = cursor
    for index, part in enumerate(parts):
        key = part["key"]
        if cursor is not None and key < cursor[0]:
            continue
        if cursor is not None and key == cursor[0]:
            offset, sub = cursor[1], cursor[2]
        else:
            head = part["before"] + ["=== %s ===" % part["label"]] + part["body"]
            text = "".join(_session_line(line, scrub) + "\n" for line in head)
            size = len(text.encode("utf-8"))
            if used and used + size > _SESSION_PIECE:
                full = True
                break
            out.append(text)
            used += size
            offset, sub = 0, 0
            state = (key, 0, 0)
        if part["path"] is None:
            continue
        settled = done or any(later["path"] is not None
                              for later in parts[index + 1:])
        if not settled and key[0] == 0:
            try:
                _read_json("job.json", job_fd)
                settled = True
            except Exception:
                settled = False
        try:
            handle = _session_open(job_fd, part["path"])
        except Exception:
            continue
        with handle:
            handle.seek(offset)
            for raw, after_line in _session_lines(handle, offset, settled):
                # The whole line is cleaned and scrubbed before any cut is made.
                line = _session_line(raw.decode("utf-8", errors="replace"), scrub)
                size = len(line.encode("utf-8")) + 1
                if sub == 0 and size <= _SESSION_PIECE:
                    if used + size > _SESSION_PIECE:
                        full = True
                        break
                    out.append(line + "\n")
                    used += size
                    offset = after_line
                    state = (key, offset, 0)
                    continue
                # A line longer than one piece: it gets pieces of its own,
                # cut from the scrubbed text.
                if used:
                    full = True
                    break
                rest = line[sub:]
                data = rest.encode("utf-8")
                if len(data) + 1 <= _SESSION_PIECE:
                    out.append(rest + "\n")
                    used += len(data) + 1
                    offset, sub = after_line, 0
                    state = (key, offset, 0)
                    continue
                cut = data[:_SESSION_PIECE].decode("utf-8", errors="ignore")
                out.append(cut)
                used += len(cut.encode("utf-8"))
                sub += len(cut)
                state = (key, offset, sub)
                full = True
                break
        if full:
            break
    return {
        "job": job_id,
        "text": "".join(out),
        "next": _session_next(state),
        "end": not full,
        "running": not done,
    }


def session_piece(job_id, after="", root=None):
    """Return one piece of a DART job's full session; read-only.

    The session is one text: job.json, before.tests, each round's packet,
    reply, tests and verdict in number order, the kept change under pass,
    then done.json; each part starts with a line naming it. `after` is the
    `next` of the piece before ("" is the start). A piece is at most
    256 KB and holds whole lines only, except a single longer line, which
    is cut after it was scrubbed. While the job has no done.json,
    `running` is true, an unfinished last line is held back, and asking
    again with the last `next` gives only what was added. Every line goes
    through _clean and then scrub_text of gt_ui_session; any failure gives
    an error and no text.
    """
    try:
        if (not isinstance(job_id, str) or not job_id.isprintable()
                or not re.fullmatch(r".+\.[0-9a-fA-F]+", job_id)
                or "/" in job_id or "\\" in job_id
                or os.sep in job_id or (os.altsep and os.altsep in job_id)):
            return _session_error(job_id, after, "unknown job")
        try:
            cursor = _session_cursor(after)
        except Exception:
            return _session_error(job_id, after, "bad position")
        try:
            scrub = importlib.import_module("gt_ui_session").scrub_text
            if not callable(scrub):
                raise ValueError("scrub_text is not callable")
            scrub = _session_scrub(scrub)
        except Exception:
            return _session_error(job_id, after, "the credential scrub is not available")
        if root is None:
            root = os.path.expanduser("~/.gt-scratch/keep/dart/run")
        with _folder(root) as root_fd, _folder(job_id, root_fd) as job_fd:
            return _session_read(job_id, job_fd, cursor, scrub)
    except Exception:
        return _session_error(job_id, after, "the session cannot be read")


FARM_ROWS = 1000          # reading every record took 45 s at 199k jobs; the page gives up at 30
FARM_SCAN_S = 10          # stop asking the farm for more records after this long
FARM_WAIT_S = 30 * 60     # a job with no worker yet is still live for this long after it was accepted
_START_SLACK = 5          # seconds of give when two start times are compared


def _proc_start(pid):
    """Return when process `pid` started, in epoch seconds, or None when it cannot be told."""
    try:
        with open("/proc/%d/stat" % pid, "rb") as handle:
            fields = handle.read().rsplit(b")", 1)[1].split()
        ticks = int(fields[19])
        with open("/proc/stat", "rb") as handle:
            for line in handle:
                if line.startswith(b"btime "):
                    return int(line.split()[1]) + ticks / os.sysconf("SC_CLK_TCK")
    except Exception:
        pass
    try:
        ps = "/bin/ps" if os.path.exists("/bin/ps") else "ps"
        out = subprocess.run([ps, "-o", "lstart=", "-p", str(int(pid))],
                             capture_output=True, timeout=5, check=False,
                             env=dict(os.environ, LC_ALL="C")).stdout
        text = " ".join(out.decode("ascii", "replace").split())
        if text:
            return time.mktime(time.strptime(text, "%a %b %d %H:%M:%S %Y"))
    except Exception:
        pass
    return None


def _start_epoch(start):
    """The worker's recorded start as epoch seconds, when it reads as one; else None."""
    if type(start) in (int, float) and math.isfinite(start):
        if start > 1e11:                  # milliseconds
            return start / 1000.0
        if start > 1e9:
            return float(start)
        return None
    if isinstance(start, str):
        try:
            return time.mktime(time.strptime(" ".join(start.split()), "%a %b %d %H:%M:%S %Y"))
        except Exception:
            return None
    return None


def _worker_alive(pid, start, started):
    """True only when `pid` runs and is the same process that started the job.

    A pid alone is not enough: a dead worker's pid can be reused. The process
    now at `pid` must have begun when the record says (`start`, when it reads
    as a time) and no later than the job was marked started; when its start
    time cannot be told, it is not taken as the worker.
    """
    if not _alive(pid):
        return False
    began = _proc_start(pid)
    if began is None:
        return False
    claimed = _start_epoch(start)
    if claimed is not None and abs(began - claimed) > _START_SLACK:
        return False
    if (type(started) in (int, float) and math.isfinite(started)
            and began > started + _START_SLACK):
        return False
    return True


def _farm_live(farm, record, now):
    """True when an unfinished farm job is live: its own worker still runs, or it has
    no worker yet and was accepted less than FARM_WAIT_S ago."""
    worker = record.get("worker")
    if worker is None:
        return now - record["accepted"] < FARM_WAIT_S
    if not isinstance(worker, dict):
        return False
    started = record.get("started")

    def alive(pid, start):
        return _worker_alive(pid, start, started)

    judge = getattr(farm, "status", None)
    if callable(judge):
        try:
            return judge(record, alive) == "running"
        except Exception:
            return False
    return alive(worker.get("pid"), worker.get("start"))


def _hidden(record):
    """True for a farm record the jobs list leaves out: a finished, refused job."""
    try:
        return record["state"] == "finished" and record.get("outcome") == "refused"
    except Exception:
        return False


def _farm_records(farm, root):
    """Return up to FARM_ROWS farm records that are not hidden; read-only.

    Hidden records are dropped before the row limit is applied: the farm is
    asked for more records until enough visible ones are found, the listing
    runs out, or FARM_SCAN_S has passed.
    """
    limit = FARM_ROWS
    deadline = time.monotonic() + FARM_SCAN_S
    while True:
        try:
            records = list(farm.listing(root, limit=limit))
        except TypeError:                                   # an older farm module has no limit
            return [record for record in farm.listing(root) if not _hidden(record)]
        shown = [record for record in records if not _hidden(record)]
        if (len(shown) >= FARM_ROWS or len(records) < limit
                or time.monotonic() >= deadline):
            return shown[:FARM_ROWS]
        limit *= 2


def _farm_jobs(root):
    """Return safe display rows for farm jobs; never let farm failures escape.

    Each row names its type ("farm") and the builder that made the job.
    A finished job whose outcome is refused is left out, before the row
    limit is applied; the records on disk are not touched.
    """
    try:
        farm = gt_farm_link.farm_module("gt_farm_jobrecord")
        if farm is None:
            return []
        if root is None:
            root = os.path.expanduser("~/.claude/golden-thread/farm/jobs")
        records = _farm_records(farm, root)
        now = time.time()
        rows = []
        for record in records:
            try:
                state = record["state"]
                accepted = record["accepted"]
                ended = record.get("ended")
                if (type(accepted) not in (int, float)
                        or not math.isfinite(accepted)
                        or (ended is not None and
                            (type(ended) not in (int, float) or not math.isfinite(ended)))):
                    continue
                finished = state == "finished"
                live = False if finished else _farm_live(farm, record, now)
                if finished:
                    status = _clean(record["outcome"])
                else:
                    status = "waiting" if live else "stalled"
                seconds = max(0, (ended if finished and ended is not None else now) - accepted)
                rows.append({
                    "id": _clean(record["id"]),
                    "type": "farm",
                    "status": status,
                    "stage": _clean(state) if isinstance(state, str) and state else None,
                    "project": _clean(record.get("project")),
                    "engine": _clean(record.get("engine")),
                    "built_by": _builder(record.get("engine")),
                    "route": _clean(record.get("route")),
                    "outcome": _clean(record.get("outcome")),
                    "reason": _clean(record.get("reason")),
                    "started": accepted,
                    "seconds": seconds,
                    "active": live,
                })
            except Exception:
                continue
        return rows
    except Exception:
        return []
