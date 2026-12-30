#!/usr/bin/env python3
"""gt_farm_grades.py -- DART's grades: real build results, per engine and task class, that a class with
`pick: sampled` in farm-ladder.tsv is picked by (gt_farm_next SAMPLED PICK). A module; it has no command line.

    record(task_class, service, model, job, run, attempt, ok, ...)   one tested attempt -> True written, False ignored
    read()                                                      -> every grade line record() would write, oldest first
    for_class(lines, cls)                                       -> the lines of one task class
    counted(lines)                                              -> the lines that count towards an engine's record

WHO WRITES. The program that runs the tests on what an engine made, so the only one that knows the result
first-hand: gt core's job worker (gt_worker.py: each draft it checks, for a coder unit whose accept.check is `tests`
and that has an accept_cmd, graded agent-code from what the check found) and the owner's dev tool
`tools/dart_step.py`. The broker, gt_farm_next, calibration, the agent runner and every sender never write here, no
grade is taken from anything an engine wrote, and nothing is imported from older logs (their engine names are free text and they carry no model id).

WHAT IS A LINE. Exactly one per attempt, written after ALL of that attempt's tests: the job's own tests and the
existing tests the step program runs beside them. ok=True: the job's tests pass and no existing test fails that
passed on the unchanged copy. ok=False: a job test fails, or an existing test that passed on the unchanged copy now
fails, or the reply was the engine's own miss that left nothing to test (no code block, an edit that did not apply),
with `why` saying which. A test that fails on the unchanged copy as well is not the engine's: it decides nothing, and
an attempt whose only failures are such tests is not graded. Nothing is written for a send refused before contact, an
engine that never answered, a box that could not run the tests, or a preflight that stopped the job: they count
against nobody. A second record() of the same (job, run, attempt) is ignored, so one attempt can never hold two
verdicts.

GRADES ARE ADVICE, NOT A SECURITY BOUNDARY. The step program runs as the user, so any process of this user can also
add or delete lines, and a session can run easy or impossible jobs. What a skewed record buys is a worse or dearer
coder tried first on a job whose result must still pass its tests and the commit gate; and, by failing every other
row, a choice of WHICH calibrated standing row gets the code without the held approval that naming an engine needs
(the same choice the class route's `exclude` gives). No new trust level: every row's own release (class cap, key
refusal, trust mark for a vague match) still runs. Nothing but DART's sampled pick reads this file, and only for a
class the owner opted in. Calibration stays the only way in.

BEFORE A CLASS IS OPTED IN. There must be grades: with none every hosted row stays a newcomer
for good (at a bar of 0.40 each clears about one pick in five). Under gt sandbox mode the farm folder is
write-denied to the session, so record() raises OSError (PermissionError) there: the caller reports it, and never
carries on as if the grade was kept.

THE WINDOW (G4). DART reads, for an engine and a class, only the grades since its latest calibration pass for the
class, and puts an engine under the bar with 10 or more of them out until it passes again (gt_farm_next, DOWN OR OUT).

WHOSE FAULT (E1). A failed attempt carries `fault`: "engine" (the default), "brief" (our brief or the job's own
spec), "sandbox" (the box, or the harness around it) or "design". Every grade is kept; only a pass and an engine fault
count (counted()). A pass has no fault. `level` is the request's data level, L0 to L6 (a request with none is L2, A2);
`strength` the engine's own (small, mid, top), left out when its row has none. However many attempts a run made,
one grade per job, run and engine counts: a pass if any of them passed.

A BAD LINE. read() applies the checks record() applies (_problem, one rule for both) and drops any line that fails
one, and every key record() does not write, so a damaged or hand-written line never stops a pick or the next grade.

THE FILE. ~/.claude/golden-thread/farm/grades.jsonl, one JSON object per line: v, ts, task_class, service (the signed
row's name), model (that row's model id), job, run (the step program's id for this run of the job), attempt (1, 2,
... within the run), ok, why, fault (a fail only), level, strength (when known), usd_spent (when known). A line written
before these three had none of them: its fail counts as the engine's. A second line with the same job, run and attempt is ignored, by
record() and by read().
"""
import datetime
import json
import os
import re

_NAME = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._/:@+-]{0,199}\Z")
_CLASS = re.compile(r"\A[a-z][a-z0-9-]{0,31}\Z")
KEYS = ("v", "ts", "task_class", "service", "model", "job", "run", "attempt", "ok", "why", "fault", "level",
        "strength", "usd_spent")
FAULTS = ("engine", "brief", "sandbox", "design")
LEVELS = ("L0", "L1", "L2", "L3", "L4", "L5", "L6")      # gt_farm_levels.LEVELS
STRENGTHS = ("small", "mid", "top")                      # gt_farm_next.STRENGTHS


def grades_path():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", "grades.jsonl")


def _problem(ev):
    """-> why `ev` is not a grade line, else "". THE one rule: record() refuses such a line, read() skips it."""
    if not (isinstance(ev.get("task_class"), str) and _CLASS.match(ev["task_class"])):
        return "task_class is a farm task class"
    for label in ("service", "model", "job", "run"):
        if not (isinstance(ev.get(label), str) and _NAME.match(ev[label])):
            return "%s is a name of 1 to 200 characters" % label
    if type(ev.get("attempt")) is not int or ev["attempt"] < 1:
        return "attempt is 1, 2, ... within the job"
    if not isinstance(ev.get("ok"), bool):
        return "ok is True or False"
    if not (isinstance(ev.get("ts"), str) and 0 < len(ev["ts"]) <= 40):
        return "ts is a time as text"
    if "fault" in ev and (ev["ok"] or ev["fault"] not in FAULTS):
        return "fault is %s, on a failed attempt only" % ", ".join(FAULTS)
    if "level" in ev and ev["level"] not in LEVELS:
        return "level is a data level L0 to L6"
    if "strength" in ev and ev["strength"] not in STRENGTHS:
        return "strength is %s" % ", ".join(STRENGTHS)
    if "usd_spent" in ev and not _usd(ev["usd_spent"]):
        return "usd_spent is a number from 0 up to a million"
    return ""


def _usd(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 1e6     # NaN and inf fail this too


def _key(ev):
    return (ev.get("job"), ev.get("run"), ev.get("attempt"))


def read():
    """-> the grade lines, oldest first, a repeated (job, run, attempt) kept once (the first). A line that fails
    _problem is skipped, and only the keys record() writes are returned."""
    out, seen = [], set()
    try:
        with open(grades_path(), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    ev = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(ev, dict) or _problem(ev) or _key(ev) in seen:
                    continue
                seen.add(_key(ev))
                out.append({k: ev[k] for k in KEYS if k in ev})
    except OSError:
        return []
    return sorted(out, key=lambda e: e["ts"])


def for_class(lines, cls):
    return [e for e in lines if e.get("task_class") == cls]


def counted(lines):
    """-> the lines that count towards an engine's record, oldest first: of the passes and the engine's own fails, ONE
    per job, run and engine, its first pass, else its first fail. So retries of one job cannot outweigh other jobs."""
    best = {}
    for e in lines:
        if e.get("ok") is True or e.get("fault", "engine") == "engine":
            key = (e.get("task_class"), e.get("job"), e.get("run"), e.get("service"), e.get("model"))
            if key not in best or (e.get("ok") is True and best[key].get("ok") is not True):
                best[key] = e
    return sorted(best.values(), key=lambda e: e["ts"])


def record(task_class, service, model, job, run, attempt, ok, why="", usd_spent=None, ts=None, fault=None,
           level=None, strength=None):
    """Write one tested attempt (the step program's call, once per attempt, after all its tests). -> True written,
    False when that (job, run, attempt) already has its grade. ValueError for a line that would not be a grade (a
    usd_spent that is not a usable figure is left out instead); OSError when the file cannot be written."""
    ev = {"v": 1, "ts": ts or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
          "task_class": task_class, "service": service, "model": model, "job": job, "run": run, "attempt": attempt,
          "ok": ok, "why": str(why or "")[:160], "level": "L2" if level is None else level}
    if fault is not None or ok is False:
        ev["fault"] = "engine" if fault is None else fault
    if strength is not None:
        ev["strength"] = strength
    if _usd(usd_spent):
        ev["usd_spent"] = float(usd_spent)
    problem = _problem(ev)
    if problem:
        raise ValueError(problem)
    path = grades_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    import gt_farm_next as N                       # noqa: PLC0415 -- the farm's state lock
    with N.locked(path):
        if any(_key(e) == _key(ev) for e in read()):
            return False
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "a+b") as fh:
            end = fh.seek(0, os.SEEK_END)
            lead = b""
            if end:                                # an unfinished last line must not swallow this one
                fh.seek(end - 1)
                lead = b"" if fh.read(1) == b"\n" else b"\n"
            fh.write(lead + (json.dumps(ev, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"))
    return True
