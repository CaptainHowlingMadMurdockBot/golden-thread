"""Persist the stage results of a DART build job."""

import json
import os
import re
import sys
import tempfile

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import dart_jobs
import dart_stages


LIST = "_stages"                   # the job's stage list, kept beside its results
UNREADABLE = "the stage record cannot be read"


def key(title):
    """The record name of a build title: its letters and digits, 40 at most, lower case."""
    return re.sub(r"[^A-Za-z0-9]+", "", title)[:40].lower()


def path(title, root=None):
    """Return the results file path for a validated job title."""
    if not isinstance(title, str) or re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}", title
    ) is None:
        raise ValueError("Invalid job title")
    if root is None:
        root = os.path.join(dart_jobs.state_dir(), "stages")
    return os.path.join(root, title + ".json")


def _read(filename):
    """Read an object, treating missing or damaged files as empty."""
    try:
        with open(filename, "r", encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, UnicodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record(title, stage, passed, detail="", root=None):
    """Atomically store one stage result, retaining other entries."""
    filename = path(title, root)
    if stage not in dart_stages.STAGES:
        raise ValueError("Unknown stage")
    data = _read(filename)
    data[stage] = {
        "passed": passed is True,
        "detail": detail if isinstance(detail, str) else "",
    }
    _write(filename, data)


def _write(filename, data):
    """Replace the file in one step, so a reader never sees half of it."""
    folder = os.path.dirname(filename) or "."
    os.makedirs(folder, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=folder,
            prefix=".dart-stage-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = stream.name
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, filename)
        temporary = None
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def results(title, root=None):
    """Return strictly boolean outcomes for every stored stage."""
    data = _read(path(title, root))
    return {
        stage: isinstance(entry, dict) and entry.get("passed") is True
        for stage, entry in data.items()
        if stage != LIST
    }


def detail(title, stage, root=None):
    """The detail kept with a stage's result, or ""."""
    entry = _read(path(title, root)).get(stage)
    text = entry.get("detail") if isinstance(entry, dict) else ""
    return text if isinstance(text, str) else ""


def begin(title, stages, root=None):
    """Start a job's record: its stage list and no results."""
    _write(path(title, root), {LIST: list(stages)})


def _listed(data):
    """The stage list in a record; ValueError when it is not one."""
    names = data[LIST]
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ValueError("not a stage list")
    if dart_stages.parse(",".join(names)) != tuple(names):
        raise ValueError("not a stage list")
    return tuple(names)


def required(title, root=None):
    """The job's stage list, or () when it has none that can be read."""
    try:
        return _listed(_read(path(title, root)))
    except (KeyError, ValueError):
        return ()


def reset(title, first, root=None):
    """Drop the results of stage `first` and of every later one; keep the list and the earlier results."""
    filename = path(title, root)
    if not os.path.exists(filename):
        return
    later = dart_stages.STAGES[dart_stages.STAGES.index(first):]
    _write(filename, {k: v for k, v in _read(filename).items() if k not in later})


def commit_problem(title, root=None):
    """"" when the job may commit, else why not. A record that is there but damaged refuses."""
    filename = path(title, root)
    if not os.path.lexists(filename):
        return ""
    try:
        with open(filename, "r", encoding="utf-8") as stream:
            data = json.load(stream)
        if not isinstance(data, dict):
            return UNREADABLE
        if LIST not in data:
            return ""
        need = _listed(data)
    except (OSError, ValueError, RecursionError):
        return UNREADABLE
    return dart_stages.problem(results(title, root), need)


def note(title, stage, passed, detail="", root=None):
    """Record a stage of a job that has a stage list. True when written; never raises."""
    try:
        if not required(title, root):
            return False
        record(title, stage, passed, detail, root)
        return True
    except Exception:                                       # noqa: BLE001 -- a record never stops a build
        return False


def clear(title, root=None):
    """Remove stored results, tolerating an already missing file."""
    try:
        os.remove(path(title, root))
    except FileNotFoundError:
        pass
